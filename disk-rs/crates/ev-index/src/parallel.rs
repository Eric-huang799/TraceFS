//! Portable parallel scan.
//!
//! The query engine is a full scan over the in-memory entries, which makes it trivially
//! data-parallel: split every volume's entry range into chunks, scan them on separate
//! threads, then merge the already-ordered shards.
//!
//! Portability notes (this is why the module exists instead of a `rayon` dependency):
//! * only `std` is used — `std::thread::scope`, `std::sync::Mutex`, `std::sync::Condvar`-free
//!   atomics and `std::collections::BinaryHeap`;
//! * thread count comes from the caller, so platforms where threading is unavailable
//!   (or undesirable, e.g. wasm) can pass 1 and get exactly the serial behaviour;
//! * no SIMD intrinsics and no platform-specific APIs, so the same code builds for
//!   x86_64, aarch64, armv7 and wasm targets;
//! * results are ordered with an explicit tie-break on `(volume, entry id)`, so the
//!   output order does **not** depend on the number of threads (see [`sort_hits`]).
//!
//! Shape of a query:
//!
//! ```text
//!  chunks ──► worker: scan + build hit + sort shard ──┐
//!            worker: scan + build hit + sort shard ──┼──► k-way merge (1 thread) ──► page
//!            worker: scan + build hit + sort shard ──┘
//! ```
//!
//! Only the merge is left on the calling thread, and it is a k-way merge over already
//! sorted shards instead of a full re-sort of the concatenated result.

use std::cmp::{Ordering, Reverse};
use std::collections::BinaryHeap;
use std::sync::atomic::{AtomicUsize, Ordering as AtomicOrdering};
use std::sync::Mutex;

use crate::{Hit, Plan, SortKey, Store};
use ev_core::{EntryId, FLAG_GHOST};
use ev_query::{matches, needs_path, Candidate};

/// Upper bound on worker threads; keeps memory (one `Vec<KeyedHit>` per chunk) predictable.
pub const MAX_THREADS: usize = 32;

/// Below this many entries the plain serial path is always taken.
///
/// Creating an OS thread costs ~40 µs on Windows (measured in-process, see
/// `re-deep/PARALLEL-BENCH.md`), so a query over a handful of thousands of entries is
/// dominated by thread startup, not by the scan. [`MIN_ENTRIES_PER_WORKER`] is what the
/// worker count is actually derived from; this constant is the floor below which we do not
/// even consider splitting.
pub const PARALLEL_MIN_ENTRIES: usize = 6_000;

/// Entries a worker must have before starting it pays for the ~40 µs of thread startup.
/// A query scan costs roughly 10–80 ns per entry (path building and the hit allocation
/// included), so one worker per 6 000 entries is the break-even point with a wide margin on
/// slower machines.
pub const MIN_ENTRIES_PER_WORKER: usize = 6_000;

/// Same break-even for `count_with_threads`, which is ~4x cheaper per entry than a query
/// (no hit to build, no path, nothing to order — measured 4 ns/entry against 18 ns/entry on
/// `C:\Windows`). Splitting a count over 4 workers on a 25 666-entry index costs 113 µs of
/// thread startup to save 83 µs of work, i.e. it is slower than just scanning it; this
/// constant is what keeps the classic "more threads is slower" cliff out of the table.
pub const MIN_ENTRIES_PER_WORKER_COUNT: usize = 24_000;

/// Chunks per worker. More chunks than workers keeps the tail balanced when volumes have
/// very different sizes, or when one worker gets descheduled mid-query.
pub const CHUNKS_PER_WORKER: usize = 4;

/// How many workers to use by default: all logical CPUs, clamped to a sane range.
pub fn default_threads() -> usize {
    std::thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(1)
        .clamp(1, MAX_THREADS)
}

/// How many workers a scan of `entries` entries with `threads` available should use.
///
/// This is the fix for "24 threads is slower than 2": a worker must have enough entries to
/// pay for the thread it lives in. The result is clamped to at least 1, so indexes too small
/// to split run on the calling thread.
pub fn workers_for(entries: usize, threads: usize) -> usize {
    workers_for_with(entries, threads, MIN_ENTRIES_PER_WORKER)
}

/// Worker count for a counting scan (see [`MIN_ENTRIES_PER_WORKER_COUNT`]).
pub fn workers_for_count(entries: usize, threads: usize) -> usize {
    workers_for_with(entries, threads, MIN_ENTRIES_PER_WORKER_COUNT)
}

fn workers_for_with(entries: usize, threads: usize, entries_per_worker: usize) -> usize {
    let threads = threads.clamp(1, MAX_THREADS);
    if entries == 0 {
        return 1;
    }
    let by_work = entries / entries_per_worker.max(1);
    threads.min(by_work.max(1))
}

// ---------------------------------------------------------------------------------------
// Ordering
// ---------------------------------------------------------------------------------------

/// The precomputed ordering key of one hit.
///
/// Building it inside the worker that produced the hit is what removes `to_lowercase()`
/// from the critical path: the merge thread only ever compares values.
#[derive(Debug, Clone)]
pub enum SortVal {
    None,
    Num(u64),
    Time(i64),
    Text(String),
}

impl SortVal {
    fn rank(&self) -> u8 {
        match self {
            SortVal::None => 0,
            SortVal::Num(_) => 1,
            SortVal::Time(_) => 2,
            SortVal::Text(_) => 3,
        }
    }
}

impl Ord for SortVal {
    fn cmp(&self, other: &Self) -> Ordering {
        match (self, other) {
            (SortVal::None, SortVal::None) => Ordering::Equal,
            (SortVal::Num(a), SortVal::Num(b)) => a.cmp(b),
            (SortVal::Time(a), SortVal::Time(b)) => a.cmp(b),
            (SortVal::Text(a), SortVal::Text(b)) => a.cmp(b),
            // All rows of one query share one key kind; keep a total order anyway so a
            // programming mistake shows up as a wrong order, never as a panic.
            (a, b) => a.rank().cmp(&b.rank()),
        }
    }
}

impl PartialOrd for SortVal {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl PartialEq for SortVal {
    fn eq(&self, other: &Self) -> bool {
        self.cmp(other) == Ordering::Equal
    }
}

impl Eq for SortVal {}

/// One result row plus its ordering key. The comparison is exactly the one [`sort_hits`]
/// uses: sort key first, then `(volume, entry id)` as tie-break, so two rows that tie on the
/// sort key are never ordered by insertion or thread timing.
#[derive(Debug)]
pub struct KeyedHit {
    pub key: SortVal,
    pub hit: Hit,
}

impl KeyedHit {
    /// Derive the key from a fully materialised hit (used by tests and by callers that
    /// already have hits in hand).
    pub fn new(hit: Hit, plan: &Plan) -> Self {
        let key = match plan.sort {
            SortKey::Name => SortVal::Text(hit.name.to_lowercase()),
            SortKey::Path => SortVal::Text(hit.path.to_lowercase()),
            SortKey::Size => SortVal::Num(hit.size),
            SortKey::DateModified => SortVal::Time(hit.mtime),
            SortKey::None => SortVal::None,
        };
        Self { key, hit }
    }

    pub fn into_hit(self) -> Hit {
        self.hit
    }
}

impl Ord for KeyedHit {
    fn cmp(&self, other: &Self) -> Ordering {
        self.key
            .cmp(&other.key)
            .then_with(|| self.hit.volume.cmp(&other.hit.volume))
            .then_with(|| self.hit.id.cmp(&other.hit.id))
    }
}

impl PartialOrd for KeyedHit {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl PartialEq for KeyedHit {
    fn eq(&self, other: &Self) -> bool {
        self.cmp(other) == Ordering::Equal
    }
}

impl Eq for KeyedHit {}

/// Order one shard in the same total order the whole result set uses.
pub fn sort_shard(shard: &mut [KeyedHit]) {
    // The key includes `(volume, id)`, so all comparisons here are total: an unstable sort
    // produces the same sequence a stable one would.
    shard.sort_unstable_by(|a, b| a.cmp(b));
}

// ---------------------------------------------------------------------------------------
// Executor
// ---------------------------------------------------------------------------------------

/// Everything the scan needs to know about the plan, resolved once per query.
struct Ctx<'a> {
    node: &'a ev_query::Node,
    /// The predicate itself reads path / parent / depth, so matching needs a built path.
    match_path: bool,
    /// A path is stored in the hit (the caller asked for it, or the sort key is the path).
    store_path: bool,
    sort: SortKey,
}

impl<'a> Ctx<'a> {
    fn new(plan: &'a Plan) -> Self {
        Self {
            node: &plan.node,
            match_path: needs_path(&plan.node),
            // `SortKey::Path` has to build paths to order by them; storing them is then the
            // only sane thing to do, otherwise the caller gets rows sorted by nothing.
            store_path: plan.include_path || plan.sort == SortKey::Path,
            sort: plan.sort,
        }
    }

    fn needs_full_path(&self) -> bool {
        self.match_path || self.store_path
    }
}

// Counts `full_path` calls so a test can prove that `include_path = false` really never
// builds one. Thread-local: the counter of the thread that ran a chunk is read back on that
// same thread, and every other test keeps its own counter.
#[cfg(test)]
thread_local! {
    static PATH_BUILDS: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
}

fn build_path(vol: &ev_core::Volume, id: EntryId) -> String {
    #[cfg(test)]
    PATH_BUILDS.with(|c| c.set(c.get() + 1));
    vol.full_path(id)
}

/// One chunk of work: `(volume index, start, end)`.
type Chunk = (usize, usize, usize);

/// Run `f` over every chunk on at most `workers` threads and return the results in chunk
/// order.
///
/// Workers are created once per query — [`workers_for`] keeps that number proportional to
/// the work — and then pull chunks off an atomic cursor, so a chunk that happens to be slow
/// does not stall the others the way a static per-thread split would.
fn run_chunks<R, F>(chunks: &[Chunk], workers: usize, f: F) -> Vec<R>
where
    R: Send,
    F: Fn(Chunk) -> R + Sync,
{
    if workers <= 1 || chunks.len() <= 1 {
        return chunks.iter().copied().map(&f).collect();
    }
    let workers = workers.min(chunks.len());
    let slots: Vec<Mutex<Option<R>>> = chunks.iter().map(|_| Mutex::new(None)).collect();
    let cursor = AtomicUsize::new(0);
    std::thread::scope(|scope| {
        for _ in 0..workers {
            scope.spawn(|| loop {
                let ci = cursor.fetch_add(1, AtomicOrdering::Relaxed);
                if ci >= chunks.len() {
                    break;
                }
                let result = f(chunks[ci]);
                *slots[ci].lock().unwrap() = Some(result);
            });
        }
    });
    // `thread::scope` re-raises a worker panic, so a `None` slot below can only mean a bug
    // in this function rather than a swallowed failure.
    slots
        .into_iter()
        .map(|slot| slot.into_inner().unwrap().expect("chunk was not executed"))
        .collect()
}

impl Store {
    /// Query using `threads` workers (1 = serial). Output is identical for any thread count.
    pub fn query_with_threads(&self, plan: &Plan, threads: usize) -> Vec<Hit> {
        let total = self.total_entries();
        if self.volumes.is_empty() || total < PARALLEL_MIN_ENTRIES {
            return self.query(plan);
        }
        let workers = workers_for(total, threads);
        if workers <= 1 {
            return self.query(plan);
        }
        self.query_chunked(plan, workers)
    }

    /// Always take the chunked path, even for a single worker or a tiny index.
    ///
    /// Exists for tests and benchmarks, which need to exercise the parallel executor on
    /// indexes far below [`PARALLEL_MIN_ENTRIES`].
    pub fn query_parallel(&self, plan: &Plan, threads: usize) -> Vec<Hit> {
        self.query_chunked(plan, threads.clamp(1, MAX_THREADS))
    }

    /// Count matches using `threads` workers — no hit materialisation, no sorting.
    pub fn count_with_threads(&self, plan: &Plan, threads: usize) -> usize {
        let total = self.total_entries();
        if self.volumes.is_empty() || total < PARALLEL_MIN_ENTRIES {
            return self.count_matches(plan);
        }
        let workers = workers_for_count(total, threads);
        if workers <= 1 {
            return self.count_matches(plan);
        }
        self.count_chunked(plan, workers)
    }

    /// Always take the chunked counting path (see [`Store::query_parallel`]).
    pub fn count_parallel(&self, plan: &Plan, threads: usize) -> usize {
        self.count_chunked(plan, threads.clamp(1, MAX_THREADS))
    }

    fn query_chunked(&self, plan: &Plan, workers: usize) -> Vec<Hit> {
        let chunks = self.chunks(workers);
        if chunks.is_empty() {
            return Vec::new();
        }
        let ctx = Ctx::new(plan);
        let shards = run_chunks(&chunks, workers, |(vi, start, end)| {
            self.scan_shard(vi, start, end, &ctx)
        });
        merge_shards(shards, plan)
    }

    fn count_chunked(&self, plan: &Plan, workers: usize) -> usize {
        let chunks = self.chunks(workers);
        if chunks.is_empty() {
            return 0;
        }
        let node = &plan.node;
        let match_path = needs_path(node);
        run_chunks(&chunks, workers, |(vi, start, end)| {
            self.count_shard(vi, start, end, node, match_path)
        })
        .into_iter()
        .sum()
    }

    /// Split every volume into roughly equal index ranges.
    fn chunks(&self, workers: usize) -> Vec<Chunk> {
        let total: usize = self.volumes.iter().map(|v| v.entries.len()).sum();
        if total == 0 {
            return Vec::new();
        }
        let target_chunks = workers.saturating_mul(CHUNKS_PER_WORKER).min(total).max(1);
        let per = (total + target_chunks - 1) / target_chunks;
        let mut out = Vec::with_capacity(target_chunks);
        for (vi, vol) in self.volumes.iter().enumerate() {
            let n = vol.entries.len();
            let mut s = 0usize;
            while s < n {
                let e = (s + per).min(n);
                out.push((vi, s, e));
                s = e;
            }
        }
        out
    }

    /// Scan one chunk and return its rows **already ordered**, so the caller only has to
    /// merge shards.
    fn scan_shard(&self, vi: usize, start: usize, end: usize, ctx: &Ctx<'_>) -> Vec<KeyedHit> {
        let vol = &self.volumes[vi];
        let build_paths = ctx.needs_full_path();
        let mut out: Vec<KeyedHit> = Vec::new();
        for i in start..end {
            let e = &vol.entries[i];
            if e.flags & FLAG_GHOST != 0 || e.name.is_empty() {
                continue;
            }
            if !ctx.match_path {
                // The predicate never looks at the path, so decide with a borrowed-name
                // candidate and only pay for a path string on the rows that survive.
                let probe = Candidate {
                    name: &e.name,
                    path: "",
                    parent_name: "",
                    size: e.size,
                    mtime: e.mtime,
                    ctime: e.ctime,
                    is_dir: e.is_dir(),
                    depth: 0,
                    attrs: e.attrs,
                };
                if !matches(ctx.node, &probe) {
                    continue;
                }
            }
            // Built once and reused for matching, ordering and the output row — the old
            // code walked the parent chain twice on a hit when the query used `path:`.
            let path = if build_paths { build_path(vol, i as EntryId) } else { String::new() };
            if ctx.match_path {
                let parent_name = vol.get(e.parent).map(|p| p.name.as_ref()).unwrap_or("");
                let cand = Candidate {
                    name: &e.name,
                    path: &path,
                    parent_name,
                    size: e.size,
                    mtime: e.mtime,
                    ctime: e.ctime,
                    is_dir: e.is_dir(),
                    depth: path.matches('\\').count() as u32,
                    attrs: e.attrs,
                };
                if !matches(ctx.node, &cand) {
                    continue;
                }
            }
            // The key is built here, on this worker, instead of after the join.
            let key = match ctx.sort {
                SortKey::Name => SortVal::Text(e.name.to_lowercase()),
                SortKey::Path => SortVal::Text(path.to_lowercase()),
                SortKey::Size => SortVal::Num(e.size),
                SortKey::DateModified => SortVal::Time(e.mtime),
                SortKey::None => SortVal::None,
            };
            out.push(KeyedHit {
                key,
                hit: Hit {
                    volume: vol.id,
                    id: i as EntryId,
                    name: e.name.to_string(),
                    path: if ctx.store_path { path } else { String::new() },
                    size: e.size,
                    mtime: e.mtime,
                    is_dir: e.is_dir(),
                },
            });
        }
        sort_shard(&mut out);
        out
    }

    fn count_shard(&self, vi: usize, start: usize, end: usize, node: &ev_query::Node, match_path: bool) -> usize {
        let vol = &self.volumes[vi];
        let mut n = 0usize;
        for i in start..end {
            let e = &vol.entries[i];
            if e.flags & FLAG_GHOST != 0 || e.name.is_empty() {
                continue;
            }
            if !match_path {
                let probe = Candidate {
                    name: &e.name,
                    path: "",
                    parent_name: "",
                    size: e.size,
                    mtime: e.mtime,
                    ctime: e.ctime,
                    is_dir: e.is_dir(),
                    depth: 0,
                    attrs: e.attrs,
                };
                if matches(node, &probe) {
                    n += 1;
                }
                continue;
            }
            let path = build_path(vol, i as EntryId);
            let parent_name = vol.get(e.parent).map(|p| p.name.as_ref()).unwrap_or("");
            let cand = Candidate {
                name: &e.name,
                path: &path,
                parent_name,
                size: e.size,
                mtime: e.mtime,
                ctime: e.ctime,
                is_dir: e.is_dir(),
                depth: path.matches('\\').count() as u32,
                attrs: e.attrs,
            };
            if matches(node, &cand) {
                n += 1;
            }
        }
        n
    }
}

// ---------------------------------------------------------------------------------------
// Merge and paging
// ---------------------------------------------------------------------------------------

/// Merge ordered shards into the final page.
///
/// This replaces "concatenate everything, then sort": each shard arrives sorted, so a k-way
/// merge only needs `log2(shards)` comparisons per row. Descending order is the exact
/// reverse of the ascending total order — same rows, same tie-break — which is what
/// [`sort_hits`] produces with its trailing `reverse()`.
pub fn merge_shards(shards: Vec<Vec<KeyedHit>>, plan: &Plan) -> Vec<Hit> {
    if plan.limit == Some(0) {
        return Vec::new();
    }
    // Only the rows the page can contain have to leave the shards at all.
    let take = match plan.limit {
        Some(limit) => plan.offset.saturating_add(limit),
        None => usize::MAX,
    };
    let ordered = if plan.ascending {
        merge_ascending(shards, take)
    } else {
        merge_descending(shards, take)
    };
    slice_page(ordered, plan)
}

fn merge_ascending(shards: Vec<Vec<KeyedHit>>, take: usize) -> Vec<Hit> {
    let mut iters: Vec<std::vec::IntoIter<KeyedHit>> = shards.into_iter().map(Vec::into_iter).collect();
    // `BinaryHeap` is a max-heap, `Reverse` turns it into the min-heap a merge needs.
    let mut heap: BinaryHeap<Reverse<(KeyedHit, usize)>> = BinaryHeap::with_capacity(iters.len());
    for (i, it) in iters.iter_mut().enumerate() {
        if let Some(next) = it.next() {
            heap.push(Reverse((next, i)));
        }
    }
    let mut out = Vec::new();
    while out.len() < take {
        let Some(Reverse((keyed, i))) = heap.pop() else { break };
        out.push(keyed.into_hit());
        if let Some(next) = iters[i].next() {
            heap.push(Reverse((next, i)));
        }
    }
    out
}

fn merge_descending(shards: Vec<Vec<KeyedHit>>, take: usize) -> Vec<Hit> {
    let mut iters: Vec<std::vec::IntoIter<KeyedHit>> = shards.into_iter().map(Vec::into_iter).collect();
    let mut heap: BinaryHeap<(KeyedHit, usize)> = BinaryHeap::with_capacity(iters.len());
    for i in 0..iters.len() {
        if let Some(next) = iters[i].next_back() {
            heap.push((next, i));
        }
    }
    let mut out = Vec::new();
    while out.len() < take {
        let Some((keyed, i)) = heap.pop() else { break };
        out.push(keyed.into_hit());
        if let Some(next) = iters[i].next_back() {
            heap.push((next, i));
        }
    }
    out
}

/// Sort with an explicit tie-break so the order is independent of the thread count.
///
/// This is the reference implementation of the result order: `(sort key, volume, id)`,
/// reversed for descending output. The chunked executor must produce exactly this sequence.
pub fn sort_hits(hits: &mut Vec<Hit>, plan: &Plan) {
    match plan.sort {
        SortKey::Name => hits.sort_by_cached_key(|h| (h.name.to_lowercase(), h.volume, h.id)),
        SortKey::Path => hits.sort_by_cached_key(|h| (h.path.to_lowercase(), h.volume, h.id)),
        SortKey::Size => hits.sort_by_cached_key(|h| (h.size, h.volume, h.id)),
        SortKey::DateModified => hits.sort_by_cached_key(|h| (h.mtime, h.volume, h.id)),
        SortKey::None => hits.sort_by_cached_key(|h| (h.volume, h.id)),
    }
    if !plan.ascending {
        hits.reverse();
    }
}

/// Apply `offset`/`limit` to an already ordered result set (in place — no second copy).
pub fn slice_page(mut hits: Vec<Hit>, plan: &Plan) -> Vec<Hit> {
    let start = plan.offset.min(hits.len());
    if start > 0 {
        hits.drain(..start);
    }
    if let Some(limit) = plan.limit {
        hits.truncate(limit);
    }
    hits
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{plan_from_search, plan_from_search_with};
    use std::io::Write;

    fn fixture(tag: &str) -> std::path::PathBuf {
        let base = std::env::current_dir().unwrap().join("target").join("test-fixtures");
        let dir = base.join(format!("evpar{}{}", tag, std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("sub")).unwrap();
        for name in ["alpha.exe", "beta.exe", "gamma.ini", "delta.txt", "epsilon.exe"] {
            std::fs::File::create(dir.join(name)).unwrap().write_all(b"x").unwrap();
        }
        std::fs::File::create(dir.join("sub").join("zeta.exe")).unwrap().write_all(&vec![0u8; 2048]).unwrap();
        dir
    }

    /// In-memory index with everything the ordering code can trip over: two volumes, mixed
    /// case names (so the lowercased sort key ties), duplicate names in different folders,
    /// several sizes and several timestamps, files and directories.
    fn synthetic_store(per_volume: usize) -> Store {
        use ev_core::{Volume, ATTR_ARCHIVE, ATTR_DIRECTORY, ROOT};
        let mut store = Store::new();
        for (vol_id, tag) in [(0u16, "a"), (1u16, "b")] {
            let mut vol = Volume::new(vol_id, format!("\\\\?\\C:\\bench{tag}"), 'C');
            for d in 0..8u32 {
                vol.push(ROOT, &format!("dir{d}"), ATTR_DIRECTORY, 0, 0, 0);
            }
            for i in 0..per_volume {
                let ext = match i % 4 {
                    0 => "exe",
                    1 => "dll",
                    2 => "txt",
                    _ => "ini",
                };
                // Even/odd pairs deliberately share a name and every seventh name is
                // upper-cased, so the lowercased sort key ties across several entries: the
                // order of those rows can only come from the `(volume, id)` tie-break.
                let base = format!("file{:06}.{ext}", i / 2);
                let name = if i % 7 == 0 { base.to_uppercase() } else { base };
                let attrs = if i % 13 == 0 { ATTR_DIRECTORY } else { ATTR_ARCHIVE };
                let parent = 1 + (i % 8) as u32;
                vol.push(
                    parent,
                    &name,
                    attrs,
                    (i as u64 * 7919) % 100_000,
                    (i as i64 * 3607) % 1_000_000,
                    0,
                );
            }
            store.add_volume(vol);
        }
        store
    }

    fn ids(hits: &[Hit]) -> Vec<(ev_core::VolumeId, EntryId)> {
        hits.iter().map(|h| (h.volume, h.id)).collect()
    }

    /// Everything a caller can observe except the (deliberately absent) path text.
    fn rows(hits: &[Hit]) -> Vec<(ev_core::VolumeId, EntryId, String, u64, i64, bool)> {
        hits.iter()
            .map(|h| (h.volume, h.id, h.name.clone(), h.size, h.mtime, h.is_dir))
            .collect()
    }

    #[test]
    fn parallel_matches_serial_for_queries() {
        let dir = fixture("q");
        let mut store = Store::new();
        store.scan_dir(&dir, true).unwrap();
        for q in ["", "ext:exe", "ext:ini", "a", "size:>1kb", "zzz"] {
            for sort in ["name", "path", "size", "date_modified"] {
                let plan = plan_from_search(q, None, 0, Some(sort), true);
                let serial: Vec<(u16, u32, String)> = store
                    .query(&plan)
                    .into_iter()
                    .map(|h| (h.volume, h.id, h.name))
                    .collect();
                for threads in [2usize, 3, 8] {
                    let par: Vec<(u16, u32, String)> = store
                        .query_with_threads(&plan, threads)
                        .into_iter()
                        .map(|h| (h.volume, h.id, h.name))
                        .collect();
                    assert_eq!(serial, par, "query {q:?} sort {sort} threads {threads}");
                }
            }
        }
    }

    #[test]
    fn parallel_count_matches_serial() {
        let dir = fixture("c");
        let mut store = Store::new();
        store.scan_dir(&dir, true).unwrap();
        for q in ["", "ext:exe", "size:>1kb", "zzz"] {
            let plan = plan_from_search(q, None, 0, Some("name"), true);
            let serial = store.count_matches(&plan);
            for threads in [1usize, 2, 7] {
                assert_eq!(serial, store.count_with_threads(&plan, threads), "q={q} threads={threads}");
            }
        }
    }

    #[test]
    fn pagination_is_stable_across_thread_counts() {
        let dir = fixture("p");
        let mut store = Store::new();
        store.scan_dir(&dir, true).unwrap();
        let plan = plan_from_search("ext:exe", Some(2), 1, Some("name"), true);
        let serial: Vec<String> = store.query(&plan).into_iter().map(|h| h.name).collect();
        let par: Vec<String> = store.query_with_threads(&plan, 4).into_iter().map(|h| h.name).collect();
        assert_eq!(serial, par);
    }

    /// Acceptance ①: every thread count produces the same rows, in the same order.
    ///
    /// This goes through `query_with_threads` (so the threshold logic and the worker count
    /// are exercised too), on an index big enough that the worker count actually varies:
    /// 24 016 entries / 6 000 per worker = 4 workers, which is what the 4- and 8-thread
    /// configurations get.
    #[test]
    fn any_thread_count_returns_the_same_rows() {
        let store = synthetic_store(12_000);
        assert!(store.total_entries() > PARALLEL_MIN_ENTRIES);
        for q in ["ext:exe", "size:>50000", "file0042"] {
            for sort in ["name", "path", "size", "date_modified"] {
                for ascending in [true, false] {
                    let plan = plan_from_search(q, None, 0, Some(sort), ascending);
                    let expected = ids(&store.query(&plan));
                    for threads in [1usize, 2, 4, 8] {
                        let got = ids(&store.query_with_threads(&plan, threads));
                        assert_eq!(
                            expected.len(),
                            got.len(),
                            "hit count changed: q={q:?} sort={sort} asc={ascending} threads={threads}"
                        );
                        assert_eq!(
                            expected, got,
                            "row order changed: q={q:?} sort={sort} asc={ascending} threads={threads}"
                        );
                    }
                }
            }
        }
    }

    /// Same guarantee as above, but forced through the chunked executor with up to 12
    /// workers so the k-way merge is fed many shards even on a small index.
    #[test]
    fn chunked_executor_is_thread_count_independent() {
        let store = synthetic_store(12_000);
        for q in ["ext:exe", "file0042", "size:>50000"] {
            for sort in ["name", "path", "size", "date_modified"] {
                for ascending in [true, false] {
                    let plan = plan_from_search(q, Some(50), 7, Some(sort), ascending);
                    let expected = store.query(&plan);
                    for threads in [1usize, 2, 3, 4, 8, 12] {
                        let got = store.query_parallel(&plan, threads);
                        assert_eq!(
                            rows(&expected),
                            rows(&got),
                            "q={q:?} sort={sort} asc={ascending} threads={threads}"
                        );
                    }
                }
            }
        }
        // Counting has the same chunked structure and must agree too.
        for q in ["ext:exe", "", "size:>50000"] {
            let plan = plan_from_search(q, None, 0, Some("name"), true);
            let expected = store.count_matches(&plan);
            for threads in [1usize, 2, 5, 12] {
                assert_eq!(expected, store.count_parallel(&plan, threads), "count q={q:?} threads={threads}");
            }
        }
    }

    /// `sort=None` (no ordering key) in both directions. The serial path used to skip the
    /// descending reversal for that one case, which made the result depend on the thread
    /// count; it now follows `sort_hits`.
    #[test]
    fn no_sort_key_agrees_across_thread_counts() {
        let store = synthetic_store(12_000);
        for ascending in [true, false] {
            let plan = plan_from_search("file0042", None, 0, None, ascending);
            let expected = ids(&store.query(&plan));
            assert!(!expected.is_empty());
            for threads in [1usize, 2, 4, 8] {
                assert_eq!(expected, ids(&store.query_with_threads(&plan, threads)), "asc={ascending} threads={threads}");
            }
            if !ascending {
                // Descending with no sort key is the exact reverse of insertion order.
                let mut reversed = ids(&store.query(&plan_from_search("file0042", None, 0, None, true)));
                reversed.reverse();
                assert_eq!(expected, reversed);
            }
        }
    }

    /// Acceptance ②: without paths the rows are identical, and no path string is built —
    /// not "built and then dropped".
    #[test]
    fn include_path_false_returns_the_same_rows_without_paths() {
        let store = synthetic_store(12_000);
        for sort in ["name", "size", "date_modified"] {
            for ascending in [true, false] {
                let with_paths = plan_from_search("ext:exe", None, 0, Some(sort), ascending);
                let without = plan_from_search_with("ext:exe", None, 0, Some(sort), ascending, false);
                let a = store.query_with_threads(&with_paths, 4);
                let b = store.query_with_threads(&without, 4);
                assert_eq!(ids(&a), ids(&b), "row set/order changed: sort={sort} asc={ascending}");
                assert_eq!(rows(&a), rows(&b), "row payload changed: sort={sort} asc={ascending}");
                assert!(b.iter().all(|h| h.path.is_empty()), "include_path=false leaked a path: sort={sort}");
                assert!(
                    a.iter().all(|h| h.path.starts_with("C:\\bench")),
                    "include_path=true should have real paths: sort={sort}"
                );
            }
        }
    }

    #[test]
    fn include_path_false_builds_no_path_strings() {
        let store = synthetic_store(12_000);
        // Single worker: `build_path` runs on this thread, so the thread-local counter is
        // an exact count for the whole query.
        let without = plan_from_search_with("ext:exe", None, 0, Some("name"), true, false);
        PATH_BUILDS.with(|c| c.set(0));
        let hits = store.query_parallel(&without, 1);
        assert!(!hits.is_empty());
        assert_eq!(PATH_BUILDS.with(|c| c.get()), 0, "include_path=false still walked parent chains");

        // The same query with paths on does build them, so the counter is not stuck at 0.
        let with_paths = plan_from_search("ext:exe", None, 0, Some("name"), true);
        PATH_BUILDS.with(|c| c.set(0));
        let hits = store.query_parallel(&with_paths, 1);
        assert_eq!(PATH_BUILDS.with(|c| c.get()), hits.len());

        // Counting never materialises rows, so it never needs a path either.
        let plan = plan_from_search("ext:exe", None, 0, Some("name"), true);
        PATH_BUILDS.with(|c| c.set(0));
        assert_eq!(store.count_parallel(&plan, 1), hits.len());
        assert_eq!(PATH_BUILDS.with(|c| c.get()), 0);
    }

    /// Ordering by path is the one case where a path is needed without being asked for:
    /// it must still be built, and it must still be ordered correctly.
    #[test]
    fn path_sort_still_works_without_requesting_paths() {
        let store = synthetic_store(12_000);
        let plan = plan_from_search_with("ext:exe", None, 0, Some("path"), true, false);
        let hits = store.query_with_threads(&plan, 4);
        assert!(!hits.is_empty());
        let keys: Vec<String> = hits.iter().map(|h| h.path.to_lowercase()).collect();
        let mut sorted = keys.clone();
        sorted.sort();
        assert_eq!(keys, sorted, "path sort must be ordered even when paths are not requested");
    }

    /// Acceptance ③: the k-way merge reproduces `sort_hits` exactly for every sort key, in
    /// both directions, with the rows scattered over shards in a scrambled order.
    #[test]
    fn kway_merge_matches_sort_hits_for_every_sort_key() {
        let store = synthetic_store(12_000);
        let q = "ext:exe";
        for sort in ["name", "path", "size", "date_modified"] {
            for ascending in [true, false] {
                for (limit, offset) in [(None, 0usize), (Some(7usize), 3), (Some(0), 5)] {
                    let plan = plan_from_search(q, limit, offset, Some(sort), ascending);
                    let unordered = store.query(&plan_from_search(q, None, 0, Some(sort), ascending));

                    // Reference: full materialisation, sorted the way the engine always has.
                    let mut expected = unordered.clone();
                    sort_hits(&mut expected, &plan);
                    let expected = slice_page(expected, &plan);

                    // Five shards, rows dealt out round-robin so no shard holds a range.
                    let mut shards: Vec<Vec<KeyedHit>> = (0..5).map(|_| Vec::new()).collect();
                    for (i, hit) in unordered.iter().cloned().enumerate() {
                        shards[(i * 3) % 5].push(KeyedHit::new(hit, &plan));
                    }
                    for shard in shards.iter_mut() {
                        sort_shard(shard);
                    }
                    let merged = merge_shards(shards, &plan);

                    assert_eq!(
                        rows(&expected),
                        rows(&merged),
                        "sort={sort} asc={ascending} limit={limit:?} offset={offset}"
                    );
                }
            }
        }
    }

    #[test]
    fn merge_handles_empty_and_single_shards() {
        let plan = plan_from_search("", None, 0, Some("name"), true);
        assert!(merge_shards(Vec::new(), &plan).is_empty());
        assert!(merge_shards(vec![Vec::new()], &plan).is_empty());
        let plan = plan_from_search("", None, 0, Some("name"), false);
        assert!(merge_shards(vec![Vec::new(), Vec::new()], &plan).is_empty());
    }

    #[test]
    fn worker_count_follows_the_work_not_the_request() {
        assert_eq!(workers_for(0, 24), 1, "an empty index has nothing to split");
        assert_eq!(workers_for(1_000, 24), 1, "a tiny index must not spawn threads");
        assert_eq!(workers_for(PARALLEL_MIN_ENTRIES - 1, 24), 1);
        assert_eq!(workers_for(MIN_ENTRIES_PER_WORKER * 2, 24), 2);
        assert_eq!(workers_for(MIN_ENTRIES_PER_WORKER * 4, 4), 4);
        assert_eq!(workers_for(1_000_000, 1), 1, "the caller can always force serial");
        assert_eq!(workers_for(1_000_000, 999), MAX_THREADS);

        // Counting is much cheaper per entry, so it needs more entries per worker: the
        // 25 666-entry `C:\Windows\System32` index must stay on one worker for a count.
        assert_eq!(workers_for_count(25_666, 24), 1);
        assert_eq!(workers_for_count(MIN_ENTRIES_PER_WORKER_COUNT * 3, 24), 3);
        assert_eq!(workers_for_count(342_192, 24), 14);
        assert_eq!(workers_for_count(342_192, 8), 8);
    }
}
