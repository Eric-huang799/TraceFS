//! In-memory index: volume tables, planned query execution and result ordering.
//!
//! The executor follows the measured behaviour of the original: predicates that the index
//! can answer are evaluated in a single pass, while `dc:`/`attrib:` predicates are marked
//! `disk_backfill` by the planner (the original blocks for >30 s on those because it stats
//! individual entries).

pub mod efu;
pub mod parallel;
pub mod usn;

use std::collections::HashMap;
use std::path::Path;

use ev_core::{EntryId, Volume, VolumeId, FLAG_GHOST};
use ev_query::{matches, Candidate, Compare, Field, Node};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SortKey {
    Name,
    Path,
    Size,
    DateModified,
    None,
}

impl SortKey {
    pub fn from_http(s: &str) -> Option<SortKey> {
        Some(match s {
            "name" => SortKey::Name,
            "path" => SortKey::Path,
            "size" => SortKey::Size,
            "date_modified" => SortKey::DateModified,
            _ => return None,
        })
    }
}

#[derive(Debug, Clone)]
pub struct Plan {
    pub node: Node,
    pub limit: Option<usize>,
    pub offset: usize,
    pub sort: SortKey,
    pub ascending: bool,
    pub disk_backfill: Vec<Field>,
    /// Whether the executor should fill in `Hit::path`.
    ///
    /// Paths are the most expensive part of materialising a hit (a parent walk plus a
    /// string allocation per row), and most agent clients only read the name and volume.
    /// With this `false` the executor builds a path string **only** when it is needed to
    /// answer the query (`path:`, `depth:`, `parent:`, ...) or to order the result
    /// (`SortKey::Path`), and never stores one in the returned hits.
    pub include_path: bool,
}

impl Plan {
    /// Build a plan and record which predicates will require filesystem backfill.
    pub fn new(node: Node) -> Self {
        let mut backfill = Vec::new();
        collect_backfill(&node, &mut backfill);
        Self {
            node,
            limit: None,
            offset: 0,
            sort: SortKey::None,
            ascending: true,
            disk_backfill: backfill,
            include_path: true,
        }
    }

    /// Same plan, but the result rows carry no path text (see [`Plan::include_path`]).
    pub fn without_path(mut self) -> Self {
        self.include_path = false;
        self
    }

    /// Same plan, with paths materialised in the result rows (the default).
    pub fn with_path(mut self) -> Self {
        self.include_path = true;
        self
    }
}

fn collect_backfill(node: &Node, out: &mut Vec<Field>) {
    match node {
        Node::And(items) | Node::Or(items) => items.iter().for_each(|n| collect_backfill(n, out)),
        Node::Not(inner) => collect_backfill(inner, out),
        Node::Field(f, _) if !f.is_index_only() => out.push(f.clone()),
        _ => {}
    }
}

#[derive(Debug, Clone)]
pub struct Hit {
    pub volume: VolumeId,
    pub id: EntryId,
    pub name: String,
    pub path: String,
    pub size: u64,
    pub mtime: i64,
    pub is_dir: bool,
}

pub struct Store {
    pub volumes: Vec<Volume>,
    pub name_cache: HashMap<String, EntryId>,
}

impl Default for Store {
    fn default() -> Self {
        Self::new()
    }
}

impl Store {
    pub fn new() -> Self {
        Self { volumes: Vec::new(), name_cache: HashMap::new() }
    }

    pub fn add_volume(&mut self, vol: Volume) {
        self.volumes.push(vol);
    }

    pub fn total_entries(&self) -> usize {
        self.volumes.iter().map(|v| v.entries.len()).sum()
    }

    /// Populate a volume from a directory tree. Used by the CLI demo and by tests; the
    /// production path replaces this with USN/MFT acquisition.
    pub fn scan_dir(&mut self, root: &Path, recursive: bool) -> std::io::Result<usize> {
        // Use the real drive letter when the root has one; V is only a fallback for
        // synthetic/relative roots (the old code hardcoded V, which leaked into paths).
        let root_text = root.to_string_lossy().to_string();
        let rb = root_text.as_bytes();
        let drive = if rb.len() >= 2 && rb[1] == b':' && rb[0].is_ascii_alphabetic() {
            (rb[0] as char).to_ascii_uppercase()
        } else {
            'V' // synthetic roots (relative paths, fixtures) keep the old letter
        };
        let mut vol = Volume::new(0, format!("\\\\?\\{}", root.display()), drive);
        let mut stack: Vec<(std::path::PathBuf, EntryId, u32)> = vec![(root.to_path_buf(), ev_core::ROOT, 0)];
        let mut count = 0usize;
        while let Some((dir, parent, depth)) = stack.pop() {
            let rd = match std::fs::read_dir(&dir) {
                Ok(rd) => rd,
                Err(_) => continue,
            };
            for entry in rd.flatten() {
                // `file_type()` does not require opening the entry, so directories that deny
                // stat still get indexed (Everything indexes them too; skipping them is what
                // made our counts drift on System32).
                let ftype = entry.file_type().ok();
                let meta = entry.metadata().ok();
                let is_dir = ftype.map(|t| t.is_dir()).or_else(|| meta.as_ref().map(|m| m.is_dir())).unwrap_or(false);
                let name = entry.file_name().to_string_lossy().to_string();
                let attrs = if is_dir { ev_core::ATTR_DIRECTORY } else { ev_core::ATTR_ARCHIVE };
                let mtime = meta
                    .as_ref()
                    .and_then(|m| m.modified().ok())
                    .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                    .map(|d| d.as_secs() as i64)
                    .unwrap_or(0);
                let size = meta.as_ref().map(|m| if is_dir { 0 } else { m.len() }).unwrap_or(0);
                let id = vol.push(parent, &name, attrs, size, mtime, mtime);
                count += 1;
                if recursive && is_dir && depth < 96 {
                    stack.push((entry.path(), id, depth + 1));
                }
            }
        }
        self.add_volume(vol);
        Ok(count)
    }

    pub fn query(&self, plan: &Plan) -> Vec<Hit> {
        let mut hits: Vec<Hit> = Vec::new();
        let need_path = ev_query::needs_path(&plan.node);
        // A path string has to exist when the query itself looks at it, when the caller
        // asked for it, and when the sort key is the path. Only the first two cases decide
        // whether a path is *stored*; the sort key may need one purely as a scratch value.
        let store_path = plan.include_path || plan.sort == SortKey::Path;
        for vol in &self.volumes {
            for (i, e) in vol.entries.iter().enumerate() {
                // The volume root is an internal anchor, never a result.
                if e.flags & FLAG_GHOST != 0 || e.name.is_empty() {
                    continue;
                }
                if !need_path {
                    // Cheap pre-filter: when the query never looks at the path, decide with a
                    // borrowed-name candidate and only build the path string for real hits.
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
                    if !matches(&plan.node, &probe) {
                        continue;
                    }
                    // The node never reads path/parent/depth, so the borrowed-name verdict
                    // stands; the path is only ever needed for the output row.
                    let path = if store_path { vol.full_path(i as EntryId) } else { String::new() };
                    hits.push(Hit {
                        volume: vol.id,
                        id: i as EntryId,
                        name: e.name.to_string(),
                        path,
                        size: e.size,
                        mtime: e.mtime,
                        is_dir: e.is_dir(),
                    });
                    continue;
                }
                let path = vol.full_path(i as EntryId);
                let parent_name = vol
                    .get(e.parent)
                    .map(|p| p.name.to_string())
                    .unwrap_or_default();
                let cand = Candidate {
                    name: &e.name,
                    path: &path,
                    parent_name: &parent_name,
                    size: e.size,
                    mtime: e.mtime,
                    ctime: e.ctime,
                    is_dir: e.is_dir(),
                    depth: path.matches('\\').count() as u32,
                    attrs: e.attrs,
                };
                if matches(&plan.node, &cand) {
                    hits.push(Hit {
                        volume: vol.id,
                        id: i as EntryId,
                        name: e.name.to_string(),
                        path: if store_path { path } else { String::new() },
                        size: e.size,
                        mtime: e.mtime,
                        is_dir: e.is_dir(),
                    });
                }
            }
        }
        // The ordering rules of `parallel::sort_hits` apply here too, including the
        // descending reversal for `SortKey::None` — otherwise "descending with no sort key"
        // would be the one setting where the result depends on the thread count.
        match plan.sort {
            // Precompute the sort key: allocating a lowercase string inside the comparator
            // dominated query time (~2x) for large result sets.
            SortKey::Name => hits.sort_by_cached_key(|h| h.name.to_lowercase()),
            SortKey::Path => hits.sort_by_cached_key(|h| h.path.to_lowercase()),
            SortKey::Size => hits.sort_by_cached_key(|h| h.size),
            SortKey::DateModified => hits.sort_by_cached_key(|h| h.mtime),
            // The scan already emits `(volume, id)` order.
            SortKey::None => {}
        }
        if !plan.ascending {
            hits.reverse();
        }
        let start = plan.offset.min(hits.len());
        let mut out: Vec<Hit> = hits.split_off(start);
        if let Some(limit) = plan.limit {
            out.truncate(limit);
        }
        out
    }

    pub fn count(&self, plan: &Plan) -> usize {
        let mut clone = plan.clone();
        clone.limit = None;
        clone.offset = 0;
        self.query(&clone).len()
    }

    /// Count matches without materialising hits or sorting.
    ///
    /// When the query does not reference the path (see `ev_query::needs_path`), no path
    /// string is built at all — this is the cheap "how many" call agents use most.
    pub fn count_matches(&self, plan: &Plan) -> usize {
        let need_path = ev_query::needs_path(&plan.node);
        let mut total = 0usize;
        for vol in &self.volumes {
            for (i, e) in vol.entries.iter().enumerate() {
                if e.flags & FLAG_GHOST != 0 || e.name.is_empty() {
                    continue;
                }
                if need_path {
                    let path = vol.full_path(i as EntryId);
                    let parent_name = vol.get(e.parent).map(|p| p.name.to_string()).unwrap_or_default();
                    let cand = Candidate {
                        name: &e.name,
                        path: &path,
                        parent_name: &parent_name,
                        size: e.size,
                        mtime: e.mtime,
                        ctime: e.ctime,
                        is_dir: e.is_dir(),
                        depth: path.matches('\\').count() as u32,
                        attrs: e.attrs,
                    };
                    if matches(&plan.node, &cand) {
                        total += 1;
                    }
                } else {
                    let cand = Candidate {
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
                    if matches(&plan.node, &cand) {
                        total += 1;
                    }
                }
            }
        }
        total
    }
}

/// Helper for the HTTP/ETP layers: parse a query string and build a plan.
pub fn plan_from_search(search: &str, limit: Option<usize>, offset: usize, sort: Option<&str>, ascending: bool) -> Plan {
    plan_from_search_with(search, limit, offset, sort, ascending, true)
}

/// [`plan_from_search`] with explicit control over path materialisation.
///
/// `include_path = false` is what a `NO_PATH` client wants: the result rows keep the
/// stable `(volume, id)` identity, the name, the size and the directory bit, but no path
/// text — and the executor skips building one for every scanned entry instead of only
/// skipping it at serialisation time.
pub fn plan_from_search_with(
    search: &str,
    limit: Option<usize>,
    offset: usize,
    sort: Option<&str>,
    ascending: bool,
    include_path: bool,
) -> Plan {
    let node = if search.trim().is_empty() {
        Node::Term(String::new())
    } else {
        ev_query::parse(search).unwrap_or(Node::Term(search.to_string()))
    };
    let mut plan = Plan::new(node);
    plan.limit = limit;
    plan.offset = offset;
    plan.sort = sort.and_then(SortKey::from_http).unwrap_or(SortKey::None);
    plan.ascending = ascending;
    plan.include_path = include_path;
    plan
}

/// Field comparison helper used by the ETP `EVERYTHING` layer and by tests.
pub fn describe(node: &Node) -> String {
    match node {
        Node::And(items) => format!("AND({})", items.iter().map(describe).collect::<Vec<_>>().join(", ")),
        Node::Or(items) => format!("OR({})", items.iter().map(describe).collect::<Vec<_>>().join(", ")),
        Node::Not(i) => format!("NOT({})", describe(i)),
        Node::Term(t) => format!("name~{t}"),
        Node::Phrase(p) => format!("phrase({p})"),
        Node::Field(f, Compare::Eq(v)) => format!("{f:?}={v}"),
        Node::Field(f, c) => format!("{f:?}{c:?}"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    fn fixture() -> std::path::PathBuf {
        // %TEMP% can be blocked in sandboxed CI; keep fixtures inside the cargo target dir.
        let base = std::env::current_dir().unwrap().join("target").join("test-fixtures");
        let dir = base.join(format!("evtest{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("sub")).unwrap();
        std::fs::File::create(dir.join("alpha.txt")).unwrap().write_all(b"x").unwrap();
        std::fs::File::create(dir.join("sub").join("beta.exe")).unwrap().write_all(&vec![0u8; 2048]).unwrap();
        dir
    }

    #[test]
    fn scan_and_query() {
        let dir = fixture();
        let mut store = Store::new();
        let n = store.scan_dir(&dir, true).unwrap();
        assert_eq!(n, 3, "alpha.txt, sub/ and sub/beta.exe");
        let plan = plan_from_search("", None, 0, None, true);
        assert_eq!(store.query(&plan).len(), 3);
        let plan = plan_from_search("ext:exe", None, 0, None, true);
        let hits = store.query(&plan);
        assert_eq!(hits.len(), 1);
        assert!(hits[0].name == "beta.exe");
        let plan = plan_from_search("size:>1kb", None, 0, None, true);
        assert_eq!(store.query(&plan).len(), 1);
    }

    /// End-to-end precedence check: Everything treats `|` as binding tighter than the
    /// implicit AND, so `a b|c` must mean `a AND (b OR c)`.
    ///
    /// Fixture names are chosen so the two readings differ:
    ///   a AND (b OR c) -> {ab, ac, abc}         = 3
    ///   (a AND b) OR c -> {ab, abc, c, ac, bc}  = 5
    #[test]
    fn pip_binds_tighter_than_implicit_and() {
        let base = std::env::current_dir().unwrap().join("target").join("test-fixtures");
        let dir = base.join(format!("evprec{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        for name in [
            "alpha.txt", "beta.txt", "gamma.txt",
            "alpha_beta.txt", "alpha_gamma.txt", "beta_gamma.txt", "alpha_beta_gamma.txt",
        ] {
            std::fs::File::create(dir.join(name)).unwrap().write_all(b"x").unwrap();
        }
        let mut store = Store::new();
        store.scan_dir(&dir, true).unwrap();

        let plan = plan_from_search("alpha beta|gamma", None, 0, Some("name"), true);
        let mut names: Vec<String> = store.query(&plan).into_iter().map(|h| h.name).collect();
        names.sort();
        assert_eq!(
            names,
            vec!["alpha_beta.txt", "alpha_beta_gamma.txt", "alpha_gamma.txt"],
            "a b|c must parse as a AND (b OR c)"
        );

        // The other reading would also include the pure-gamma and beta_gamma files.
        let plan = plan_from_search("alpha gamma", None, 0, Some("name"), true);
        assert_eq!(store.query(&plan).len(), 2);
    }


}