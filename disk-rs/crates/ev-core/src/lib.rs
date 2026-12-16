//! Core data model for an Everything-compatible index.
//!
//! Deliberately dependency-free and platform-neutral so the query/index layers can be
//! unit-tested anywhere; Windows-specific acquisition lives in a separate crate.

pub type VolumeId = u16;
pub type EntryId = u32;

pub const ROOT: EntryId = 0;

pub const ATTR_READONLY: u32 = 0x0000_0001;
pub const ATTR_HIDDEN: u32 = 0x0000_0002;
pub const ATTR_SYSTEM: u32 = 0x0000_0004;
pub const ATTR_DIRECTORY: u32 = 0x0000_0010;
pub const ATTR_ARCHIVE: u32 = 0x0000_0020;
pub const ATTR_COMPRESSED: u32 = 0x0000_0800;
pub const ATTR_REPARSE_POINT: u32 = 0x0000_0400;

pub const FLAG_GHOST: u8 = 0x01;
pub const FLAG_DIR: u8 = 0x02;
pub const FLAG_HAS_CHILDREN: u8 = 0x04;

/// One indexed file or folder. Mirrors what the original stores per entry: parent link,
/// name, the always-present attribute word, and the optional size/time payloads that
/// `index_size` / `index_date_modified` gate.
#[derive(Clone, Debug)]
pub struct Entry {
    pub parent: EntryId,
    pub name: Box<str>,
    pub attrs: u32,
    pub size: u64,
    pub mtime: i64,
    pub ctime: i64,
    pub flags: u8,
}

impl Entry {
    pub fn is_dir(&self) -> bool {
        self.flags & FLAG_DIR != 0 || self.attrs & ATTR_DIRECTORY != 0
    }

    pub fn is_ghost(&self) -> bool {
        self.flags & FLAG_GHOST != 0
    }
}

/// A single volume's entry table. `id_map` translates NTFS FRNs (or ReFS 128-bit ids)
/// to entry indices so USN journal records can be applied without name lookups.
pub struct Volume {
    pub id: VolumeId,
    pub guid_path: String,
    pub drive: char,
    pub entries: Vec<Entry>,
    pub id_map: std::collections::HashMap<u64, EntryId>,
    pub id_map128: std::collections::HashMap<u128, EntryId>,
    free: Vec<EntryId>,
}

impl Volume {
    pub fn new(id: VolumeId, guid_path: impl Into<String>, drive: char) -> Self {
        let mut entries = Vec::with_capacity(1024);
        entries.push(Entry {
            parent: ROOT,
            name: Box::from(""),
            attrs: ATTR_DIRECTORY,
            size: 0,
            mtime: 0,
            ctime: 0,
            flags: FLAG_DIR,
        });
        Self {
            id,
            guid_path: guid_path.into(),
            drive,
            entries,
            id_map: Default::default(),
            id_map128: Default::default(),
            free: Vec::new(),
        }
    }

    pub fn push(&mut self, parent: EntryId, name: &str, attrs: u32, size: u64, mtime: i64, ctime: i64) -> EntryId {
        let id = self.free.pop().unwrap_or(self.entries.len() as EntryId);
        let is_dir = attrs & ATTR_DIRECTORY != 0;
        let entry = Entry {
            parent,
            name: Box::from(name),
            attrs,
            size,
            mtime,
            ctime,
            flags: if is_dir { FLAG_DIR } else { 0 },
        };
        if (id as usize) < self.entries.len() {
            self.entries[id as usize] = entry;
        } else {
            self.entries.push(entry);
        }
        id
    }

    pub fn get(&self, id: EntryId) -> Option<&Entry> {
        self.entries.get(id as usize)
    }

    /// Full path, built by walking parents. Callers should cache this when sorting by path.
    pub fn full_path(&self, id: EntryId) -> String {
        let mut parts: Vec<&str> = Vec::new();
        let mut cur = id;
        let mut guard = 0;
        while cur != ROOT && guard < 4096 {
            match self.get(cur) {
                Some(e) if !e.name.is_empty() => {
                    parts.push(e.name.as_ref());
                    cur = e.parent;
                }
                _ => break,
            }
            guard += 1;
        }
        parts.reverse();
        // Start from the volume's root path (guid_path, e.g. "\\\\?\\C:\\Windows\\System32"),
        // because entry 0's name is deliberately empty so it never shows up as a result.
        let mut out = {
            let g = self.guid_path.as_str();
            let trimmed = g.strip_prefix("\\\\?\\").unwrap_or(g).trim_end_matches('\\').to_string();
            let is_drive_path = trimmed.len() >= 2 && trimmed.as_bytes()[1] == b':';
            if is_drive_path { trimmed } else { format!("{}:", self.drive) }
        };
        for p in parts {
            out.push('\\');
            out.push_str(p);
        }
        out
    }

    pub fn mark_deleted(&mut self, id: EntryId) {
        if let Some(e) = self.entries.get_mut(id as usize) {
            e.flags |= FLAG_GHOST;
        }
    }
}

/// Bitmap used by the query planner: one bit per entry per volume.
#[derive(Clone)]
pub struct Bitmap {
    words: Vec<u64>,
    len: usize,
}

impl Bitmap {
    pub fn full(len: usize) -> Self {
        let words = (len + 63) / 64;
        let mut w = vec![u64::MAX; words];
        if let Some(last) = w.last_mut() {
            let rem = len % 64;
            if rem != 0 {
                *last = (1u64 << rem) - 1;
            }
        }
        Self { words: w, len }
    }

    pub fn empty(len: usize) -> Self {
        let words = (len + 63) / 64;
        Self { words: vec![0; words], len }
    }

    pub fn set(&mut self, i: usize) {
        if i < self.len {
            self.words[i >> 6] |= 1 << (i & 63);
        }
    }

    pub fn clear(&mut self, i: usize) {
        if i < self.len {
            self.words[i >> 6] &= !(1 << (i & 63));
        }
    }

    pub fn get(&self, i: usize) -> bool {
        i < self.len && (self.words[i >> 6] >> (i & 63)) & 1 == 1
    }

    pub fn and_assign(&mut self, other: &Bitmap) {
        for (a, b) in self.words.iter_mut().zip(other.words.iter()) {
            *a &= *b;
        }
    }

    pub fn iter_set(&self) -> impl Iterator<Item = usize> + '_ {
        self.words.iter().enumerate().flat_map(move |(wi, w)| {
            let mut bits = *w;
            std::iter::from_fn(move || {
                if bits == 0 {
                    return None;
                }
                let tz = bits.trailing_zeros() as usize;
                bits &= bits - 1;
                Some(wi * 64 + tz)
            })
        })
    }

    pub fn count(&self) -> usize {
        self.words.iter().map(|w| w.count_ones() as usize).sum()
    }
}

/// FILETIME (100 ns ticks since 1601-01-01) to Unix seconds. Kept here so every layer
/// formats dates identically.
pub fn filetime_to_unix(ft: i64) -> i64 {
    ft / 10_000_000 - 11_644_473_600
}

pub fn unix_to_filetime(secs: i64) -> i64 {
    (secs + 11_644_473_600) * 10_000_000
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bitmap_counts_and_iterates() {
        let mut b = Bitmap::empty(130);
        b.set(0);
        b.set(64);
        b.set(129);
        assert_eq!(b.count(), 3);
        assert_eq!(b.iter_set().collect::<Vec<_>>(), vec![0, 64, 129]);
    }

    #[test]
    fn path_is_walked_from_parents() {
        let mut v = Volume::new(0, "\\\\?\\Volume{x}", 'C');
        let root = ROOT;
        let win = v.push(root, "Windows", ATTR_DIRECTORY, 0, 0, 0);
        let sys = v.push(win, "System32", ATTR_DIRECTORY, 0, 0, 0);
        let exe = v.push(sys, "notepad.exe", ATTR_ARCHIVE, 123, 0, 0);
        assert_eq!(v.full_path(exe), r"C:\Windows\System32\notepad.exe");
    }
}
