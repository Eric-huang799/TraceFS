//! Build an index from an NTFS change journal stream.
//!
//! Counterpart of the original's `_db_monitor_ntfs_process_usn_records_*` path: records
//! arrive one at a time (initial `FSCTL_ENUM_USN_DATA`, then incremental
//! `FSCTL_READ_USN_JOURNAL`) and mutate the volume table in place.
//!
//! Ordering: the kernel emits a parent before its children during enumeration, but deletes
//! and renames can reference entries whose parent was never seen (trimmed journal). Parked
//! children are retried after every apply; anything still unresolved at `finish()` is
//! attached to the volume root and counted — never silently dropped.

use std::collections::HashMap;

use ev_core::{EntryId, Volume, ROOT};
use ev_ntfs::{UsnRecord, USN_REASON_FILE_CREATE, USN_REASON_FILE_DELETE, USN_REASON_RENAME_NEW_NAME};

#[derive(Debug, Default, Clone, Copy)]
pub struct UsnStats {
    pub records: u64,
    pub creates: u64,
    pub deletes: u64,
    pub renames: u64,
    pub unresolved_parents: u64,
    pub attached_to_root: u64,
}

type Pending = Vec<(u128, String, u32)>; // (file id, name, attributes)

pub struct UsnBuilder {
    volume: Volume,
    by_file_id: HashMap<u128, EntryId>,
    pending: HashMap<u128, Pending>, // keyed by parent file id
    stats: UsnStats,
}

impl UsnBuilder {
    pub fn new(volume: Volume) -> Self {
        Self { volume, by_file_id: HashMap::new(), pending: HashMap::new(), stats: UsnStats::default() }
    }

    pub fn volume(&self) -> &Volume {
        &self.volume
    }

    pub fn stats(&self) -> UsnStats {
        self.stats
    }

    pub fn apply(&mut self, rec: &UsnRecord) {
        self.stats.records += 1;
        if rec.reason & USN_REASON_FILE_DELETE != 0 {
            self.delete(rec);
        } else if rec.reason & USN_REASON_RENAME_NEW_NAME != 0 {
            self.rename(rec);
        } else if rec.reason & USN_REASON_FILE_CREATE != 0 {
            self.create(rec);
        } else if let Some(&id) = self.by_file_id.get(&rec.file_id) {
            if let Some(e) = self.volume.entries.get_mut(id as usize) {
                e.attrs = rec.attributes;
            }
        }
        self.drain_pending();
    }

    fn create(&mut self, rec: &UsnRecord) {
        if self.by_file_id.contains_key(&rec.file_id) {
            return;
        }
        self.stats.creates += 1;
        match self.resolve_parent(rec.parent_file_id) {
            Some(parent) => {
                self.attach(parent, rec.file_id, &rec.name, rec.attributes);
            }
            None => {
                self.stats.unresolved_parents += 1;
                self.pending.entry(rec.parent_file_id).or_default().push((
                    rec.file_id,
                    rec.name.clone(),
                    rec.attributes,
                ));
            }
        }
    }

    fn delete(&mut self, rec: &UsnRecord) {
        if let Some(id) = self.by_file_id.remove(&rec.file_id) {
            self.stats.deletes += 1;
            self.volume.mark_deleted(id);
        }
    }

    fn rename(&mut self, rec: &UsnRecord) {
        if let Some(&id) = self.by_file_id.get(&rec.file_id) {
            self.stats.renames += 1;
            if let Some(e) = self.volume.entries.get_mut(id as usize) {
                e.name = Box::from(rec.name.as_str());
            }
        } else {
            // rename of something never seen: treat it as a creation
            self.create(rec);
        }
    }

    fn resolve_parent(&self, parent_file_id: u128) -> Option<EntryId> {
        if parent_file_id == 0 {
            return Some(ROOT);
        }
        self.by_file_id.get(&parent_file_id).copied()
    }

    fn attach(&mut self, parent: EntryId, file_id: u128, name: &str, attrs: u32) -> EntryId {
        let id = self.volume.push(parent, name, attrs, 0, 0, 0);
        self.by_file_id.insert(file_id, id);
        id
    }

    /// Retry parked children until no more parents become known.
    fn drain_pending(&mut self) {
        loop {
            let ready: Vec<(u128, Pending)> = self
                .pending
                .iter()
                .filter(|(parent_fid, _)| self.by_file_id.contains_key(parent_fid))
                .map(|(&k, v)| (k, v.clone()))
                .collect();
            if ready.is_empty() {
                return;
            }
            for (parent_fid, items) in ready {
                self.pending.remove(&parent_fid);
                let parent = self.by_file_id[&parent_fid];
                for (file_id, name, attrs) in items {
                    self.attach(parent, file_id, &name, attrs);
                }
            }
        }
    }

    /// Finish and attach anything still parked to the volume root.
    pub fn finish(mut self) -> (Volume, UsnStats) {
        let orphans: Pending = self.pending.drain().flat_map(|(_, v)| v).collect();
        for (file_id, name, attrs) in orphans {
            self.stats.attached_to_root += 1;
            self.attach(ROOT, file_id, &name, attrs);
        }
        (self.volume, self.stats)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use ev_ntfs::{UsnRecord, USN_REASON_BASIC_INFO_CHANGE};

    fn rec(file: u128, parent: u128, name: &str, reason: u32, attrs: u32) -> UsnRecord {
        UsnRecord {
            file_id: file,
            parent_file_id: parent,
            usn: 0,
            reason,
            attributes: attrs,
            source_info: 0,
            security_id: 0,
            name: name.to_string(),
        }
    }

    fn builder() -> UsnBuilder {
        UsnBuilder::new(Volume::new(0, "\\\\?\\Volume{test}", 'C'))
    }

    fn id_of(vol: &Volume, name: &str) -> EntryId {
        vol.entries.iter().position(|e| e.name.as_ref() == name).expect("entry present") as EntryId
    }

    #[test]
    fn create_children_are_linked_to_parents() {
        let mut b = builder();
        b.apply(&rec(1, 0, "Windows", USN_REASON_FILE_CREATE, 0x10));
        b.apply(&rec(3, 1, "System32", USN_REASON_FILE_CREATE, 0x10));
        b.apply(&rec(4, 3, "drivers", USN_REASON_FILE_CREATE, 0x10));
        b.apply(&rec(2, 1, "notepad.exe", USN_REASON_FILE_CREATE, 0x20));
        let (vol, stats) = b.finish();
        assert_eq!(stats.records, 4);
        assert_eq!(stats.unresolved_parents, 0);
        assert_eq!(stats.attached_to_root, 0);
        let sys = id_of(&vol, "System32");
        let drv = id_of(&vol, "drivers");
        assert_eq!(vol.entries[drv as usize].parent, sys);
        assert!(vol.full_path(drv).ends_with(r"Windows\System32\drivers"));
    }

    #[test]
    fn rename_updates_name_and_delete_marks_ghost() {
        let mut b = builder();
        b.apply(&rec(10, 0, "dir", USN_REASON_FILE_CREATE, 0x10));
        b.apply(&rec(11, 10, "a.txt", USN_REASON_FILE_CREATE, 0x20));
        b.apply(&rec(11, 10, "b.txt", USN_REASON_RENAME_NEW_NAME, 0x20));
        b.apply(&rec(12, 10, "gone.tmp", USN_REASON_FILE_CREATE, 0x20));
        b.apply(&rec(12, 10, "gone.tmp", USN_REASON_FILE_DELETE, 0x20));
        let (vol, stats) = b.finish();
        assert_eq!(stats.renames, 1);
        assert_eq!(stats.deletes, 1);
        assert!(vol.entries.iter().all(|e| e.name.as_ref() != "a.txt"));
        let renamed = &vol.entries[id_of(&vol, "b.txt") as usize];
        assert!(!renamed.is_ghost());
        let deleted = &vol.entries[id_of(&vol, "gone.tmp") as usize];
        assert!(deleted.is_ghost());
    }

    #[test]
    fn out_of_order_children_are_parked_then_drained() {
        let mut b = builder();
        b.apply(&rec(31, 30, "orphan.txt", USN_REASON_FILE_CREATE, 0x20));
        assert_eq!(b.stats().unresolved_parents, 1);
        b.apply(&rec(30, 0, "parent", USN_REASON_FILE_CREATE, 0x10));
        let (vol, stats) = b.finish();
        assert_eq!(stats.attached_to_root, 0, "parent arrived later, child must be linked");
        let parent = id_of(&vol, "parent");
        assert_eq!(vol.entries[id_of(&vol, "orphan.txt") as usize].parent, parent);
    }

    #[test]
    fn never_resolved_parents_attach_to_root_and_are_counted() {
        let mut b = builder();
        b.apply(&rec(41, 40, "lost.txt", USN_REASON_FILE_CREATE, 0x20));
        let (vol, stats) = b.finish();
        assert_eq!(stats.attached_to_root, 1);
        assert_eq!(vol.entries[id_of(&vol, "lost.txt") as usize].parent, ROOT);
    }

    #[test]
    fn metadata_change_keeps_entry_alive() {
        let mut b = builder();
        b.apply(&rec(50, 0, "keep.bin", USN_REASON_FILE_CREATE, 0x20));
        b.apply(&rec(50, 0, "keep.bin", USN_REASON_BASIC_INFO_CHANGE, 0x01));
        let (vol, _) = b.finish();
        let e = &vol.entries[id_of(&vol, "keep.bin") as usize];
        assert_eq!(e.attrs, 0x01);
        assert!(!e.is_ghost());
    }
}
