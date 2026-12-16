//! NTFS change-journal ingestion: USN record parsing plus the DeviceIoControl plumbing.
//!
//! This is the crate that replaces Everything's `_db_monitor_ntfs_process_usn_records_*`
//! path. Parsing is platform-independent and unit-tested; the ioctl layer is Windows-only
//! and returns `io::Error` when the volume cannot be opened (non-elevated, network drive,
//! non-NTFS filesystem).

use std::fmt;

// ---------------------------------------------------------------------------
// USN record model (platform independent)
// ---------------------------------------------------------------------------

pub const USN_REASON_DATA_OVERWRITE: u32 = 0x0000_0001;
pub const USN_REASON_DATA_EXTEND: u32 = 0x0000_0002;
pub const USN_REASON_DATA_TRUNCATION: u32 = 0x0000_0004;
pub const USN_REASON_NAMED_DATA_OVERWRITE: u32 = 0x0000_0010;
pub const USN_REASON_FILE_CREATE: u32 = 0x0000_0100;
pub const USN_REASON_FILE_DELETE: u32 = 0x0000_0200;
pub const USN_REASON_EA_CHANGE: u32 = 0x0000_0400;
pub const USN_REASON_SECURITY_CHANGE: u32 = 0x0000_0800;
pub const USN_REASON_RENAME_OLD_NAME: u32 = 0x0000_1000;
pub const USN_REASON_RENAME_NEW_NAME: u32 = 0x0000_2000;
pub const USN_REASON_INDEXABLE_CHANGE: u32 = 0x0000_4000;
pub const USN_REASON_BASIC_INFO_CHANGE: u32 = 0x0000_8000;
pub const USN_REASON_HARD_LINK_CHANGE: u32 = 0x0001_0000;
pub const USN_REASON_COMPRESSION_CHANGE: u32 = 0x0002_0000;
pub const USN_REASON_ENCRYPTION_CHANGE: u32 = 0x0004_0000;
pub const USN_REASON_OBJECT_ID_CHANGE: u32 = 0x0008_0000;
pub const USN_REASON_REPARSE_POINT_CHANGE: u32 = 0x0010_0000;
pub const USN_REASON_STREAM_CHANGE: u32 = 0x0020_0000;
pub const USN_REASON_CLOSE: u32 = 0x8000_0000;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UsnRecord {
    pub file_id: u128,
    pub parent_file_id: u128,
    pub usn: i64,
    pub reason: u32,
    pub attributes: u32,
    pub source_info: u32,
    pub security_id: u32,
    pub name: String,
}

impl UsnRecord {
    pub fn is_dir(&self) -> bool {
        self.attributes & 0x10 != 0
    }

    pub fn is_create(&self) -> bool {
        self.reason & USN_REASON_FILE_CREATE != 0
    }

    pub fn is_delete(&self) -> bool {
        self.reason & USN_REASON_FILE_DELETE != 0
    }

    pub fn is_rename(&self) -> bool {
        self.reason & (USN_REASON_RENAME_OLD_NAME | USN_REASON_RENAME_NEW_NAME) != 0
    }

    pub fn reason_names(&self) -> Vec<&'static str> {
        const NAMES: &[(u32, &str)] = &[
            (USN_REASON_FILE_CREATE, "CREATE"),
            (USN_REASON_FILE_DELETE, "DELETE"),
            (USN_REASON_RENAME_OLD_NAME, "RENAME_OLD_NAME"),
            (USN_REASON_RENAME_NEW_NAME, "RENAME_NEW_NAME"),
            (USN_REASON_DATA_EXTEND, "DATA_EXTEND"),
            (USN_REASON_DATA_OVERWRITE, "DATA_OVERWRITE"),
            (USN_REASON_DATA_TRUNCATION, "DATA_TRUNCATION"),
            (USN_REASON_BASIC_INFO_CHANGE, "BASIC_INFO_CHANGE"),
            (USN_REASON_EA_CHANGE, "EA_CHANGE"),
            (USN_REASON_SECURITY_CHANGE, "SECURITY_CHANGE"),
            (USN_REASON_HARD_LINK_CHANGE, "HARD_LINK_CHANGE"),
            (USN_REASON_COMPRESSION_CHANGE, "COMPRESSION_CHANGE"),
            (USN_REASON_ENCRYPTION_CHANGE, "ENCRYPTION_CHANGE"),
            (USN_REASON_OBJECT_ID_CHANGE, "OBJECT_ID_CHANGE"),
            (USN_REASON_REPARSE_POINT_CHANGE, "REPARSE_POINT_CHANGE"),
            (USN_REASON_STREAM_CHANGE, "STREAM_CHANGE"),
            (USN_REASON_CLOSE, "CLOSE"),
        ];
        NAMES.iter().filter(|(bit, _)| self.reason & bit != 0).map(|(_, n)| *n).collect()
    }
}

#[derive(Debug)]
pub struct ParseError(pub String);

impl fmt::Display for ParseError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "usn parse error: {}", self.0)
    }
}

fn u16le(b: &[u8], o: usize) -> u16 {
    u16::from_le_bytes([b[o], b[o + 1]])
}

fn u32le(b: &[u8], o: usize) -> u32 {
    u32::from_le_bytes([b[o], b[o + 1], b[o + 2], b[o + 3]])
}

fn u64le(b: &[u8], o: usize) -> u64 {
    u64::from_le_bytes([b[o], b[o + 1], b[o + 2], b[o + 3], b[o + 4], b[o + 5], b[o + 6], b[o + 7]])
}

/// Parse a buffer returned by FSCTL_ENUM_USN_DATA / FSCTL_READ_USN_JOURNAL.
///
/// The first 8 bytes are the "next USN" cursor; records follow. Version 2 records carry a
/// 64-bit file id, version 3 a 128-bit one. Unknown versions are reported, not guessed.
pub fn parse_usn_buffer(buf: &[u8]) -> Result<(i64, Vec<UsnRecord>), ParseError> {
    if buf.len() < 8 {
        return Err(ParseError("buffer shorter than the 8-byte USN cursor".into()));
    }
    let next_usn = u64le(buf, 0) as i64;
    let mut out = Vec::new();
    let mut off = 8usize;
    while off + 8 <= buf.len() {
        let len = u32le(buf, off) as usize;
        if len == 0 || off + len > buf.len() {
            break; // truncated tail: stop rather than misparse
        }
        let major = u16le(buf, off + 4);
        let rec = match major {
            2 => parse_v2(&buf[off..off + len])?,
            3 => parse_v3(&buf[off..off + len])?,
            other => return Err(ParseError(format!("unsupported USN record version {other}"))),
        };
        out.push(rec);
        off += len;
        // records are 8-byte aligned; malformed lengths would otherwise loop forever
        let aligned = (len + 7) & !7;
        if aligned == 0 {
            break;
        }
        off = off - len + aligned;
    }
    Ok((next_usn, out))
}

fn parse_v2(r: &[u8]) -> Result<UsnRecord, ParseError> {
    // USN_RECORD_COMMON_HEADER(8) + V2 fixed part(52) then name
    if r.len() < 60 {
        return Err(ParseError("V2 record shorter than 60 bytes".into()));
    }
    let name_len = u16le(r, 56) as usize;
    let name_off = u16le(r, 58) as usize;
    if name_off + name_len > r.len() {
        return Err(ParseError("V2 name out of bounds".into()));
    }
    let raw = &r[name_off..name_off + name_len];
    let name = utf16_name(raw);
    Ok(UsnRecord {
        file_id: u64le(r, 8) as u128,
        parent_file_id: u64le(r, 16) as u128,
        usn: u64le(r, 24) as i64,
        reason: u32le(r, 40),
        source_info: u32le(r, 44),
        security_id: u32le(r, 48),
        attributes: u32le(r, 52),
        name,
    })
}

fn parse_v3(r: &[u8]) -> Result<UsnRecord, ParseError> {
    // V3: 8-byte id + 8-byte parent + usn + reason/source/security/attrs then name
    if r.len() < 76 {
        return Err(ParseError("V3 record shorter than 76 bytes".into()));
    }
    let name_len = u16le(r, 72) as usize;
    let name_off = u16le(r, 74) as usize;
    if name_off + name_len > r.len() {
        return Err(ParseError("V3 name out of bounds".into()));
    }
    let name = utf16_name(&r[name_off..name_off + name_len]);
    let file_id = (u64le(r, 8) as u128) | ((u64le(r, 16) as u128) << 64);
    let parent = (u64le(r, 24) as u128) | ((u64le(r, 32) as u128) << 64);
    Ok(UsnRecord {
        file_id,
        parent_file_id: parent,
        usn: u64le(r, 40) as i64,
        reason: u32le(r, 56),
        source_info: u32le(r, 60),
        security_id: u32le(r, 64),
        attributes: u32le(r, 68),
        name,
    })
}

fn utf16_name(raw: &[u8]) -> String {
    let units: Vec<u16> = raw.chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect();
    String::from_utf16_lossy(&units)
}

// ---------------------------------------------------------------------------
// Windows ioctl layer
// ---------------------------------------------------------------------------

#[cfg(windows)]
pub mod win {
    use std::ffi::OsStr;
    use std::io;
    use std::os::windows::ffi::OsStrExt;

    use super::{parse_usn_buffer, UsnRecord};

    const GENERIC_READ: u32 = 0x8000_0000;
    const FILE_SHARE_READ: u32 = 0x0000_0001;
    const FILE_SHARE_WRITE: u32 = 0x0000_0002;
    const OPEN_EXISTING: u32 = 3;

    // FSCTL codes (CTL_CODE(FILE_DEVICE_FILE_SYSTEM=9, function, METHOD_NEITHER=3, ANY=0))
    pub const FSCTL_QUERY_USN_JOURNAL: u32 = 0x0009_0064;
    pub const FSCTL_ENUM_USN_DATA: u32 = 0x0009_00B3;
    pub const FSCTL_READ_USN_JOURNAL: u32 = 0x0009_00BB;

    #[repr(C)]
    #[derive(Default, Clone, Copy)]
    pub struct UsnJournalData {
        pub usn_journal_id: u64,
        pub first_usn: i64,
        pub next_usn: i64,
        pub max_usn: i64,
        pub maximum_size: u64,
        pub allocation_delta: u64,
    }

    #[repr(C)]
    #[derive(Default, Clone, Copy)]
    pub struct MftEnumData {
        pub start_file_reference_number: u64,
        pub lowest_usn: i64,
        pub max_file_reference_number: u64,
    }

    #[repr(C)]
    #[derive(Default, Clone, Copy)]
    pub struct ReadUsnJournalData {
        pub start_usn: i64,
        pub reason_mask: u32,
        pub return_only_on_close: u32,
        pub timeout: u64,
        pub bytes_to_wait_for: u64,
        pub usn_journal_id: u64,
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn CreateFileW(
            file_name: *const u16,
            desired_access: u32,
            share_mode: u32,
            security_attributes: *const std::ffi::c_void,
            creation_disposition: u32,
            flags_and_attributes: u32,
            template_file: isize,
        ) -> isize;
        fn DeviceIoControl(
            handle: isize,
            io_control_code: u32,
            in_buffer: *const std::ffi::c_void,
            in_size: u32,
            out_buffer: *mut std::ffi::c_void,
            out_size: u32,
            bytes_returned: *mut u32,
            overlapped: *mut std::ffi::c_void,
        ) -> i32;
        fn CloseHandle(handle: isize) -> i32;
        fn GetLogicalDrives() -> u32;
    }

    fn wide(s: &OsStr) -> Vec<u16> {
        s.encode_wide().chain(std::iter::once(0)).collect()
    }

    pub struct Volume {
        handle: isize,
        pub drive: char,
    }

    impl Drop for Volume {
        fn drop(&mut self) {
            if self.handle != 0 && self.handle != -1 {
                unsafe {
                    CloseHandle(self.handle);
                }
            }
        }
    }

    impl Volume {
        /// Open `\\.\<letter>:` for journal access. Requires elevation for a full volume;
        /// returns the raw OS error so callers can distinguish "not NTFS" from "no rights".
        pub fn open(drive: char) -> io::Result<Self> {
            let path = format!("\\\\.\\{}:", drive.to_ascii_uppercase());
            let w = wide(OsStr::new(&path));
            let handle = unsafe {
                CreateFileW(w.as_ptr(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, std::ptr::null(), OPEN_EXISTING, 0, 0)
            };
            if handle == -1 || handle == 0 {
                return Err(io::Error::last_os_error());
            }
            Ok(Self { handle, drive })
        }

        pub fn query_usn_journal(&self) -> io::Result<UsnJournalData> {
            let mut data = UsnJournalData::default();
            let mut returned: u32 = 0;
            let ok = unsafe {
                DeviceIoControl(
                    self.handle,
                    FSCTL_QUERY_USN_JOURNAL,
                    std::ptr::null(),
                    0,
                    &mut data as *mut UsnJournalData as *mut std::ffi::c_void,
                    std::mem::size_of::<UsnJournalData>() as u32,
                    &mut returned,
                    std::ptr::null_mut(),
                )
            };
            if ok == 0 {
                return Err(io::Error::last_os_error());
            }
            Ok(data)
        }

        /// Enumerate MFT records from the start of the journal (first-time index build).
        pub fn enum_usn_data(&self, lowest_usn: i64, buf_len: usize) -> io::Result<(i64, Vec<UsnRecord>)> {
            let input = MftEnumData { start_file_reference_number: 0, lowest_usn, max_file_reference_number: 0 };
            let mut out = vec![0u8; buf_len];
            let mut returned: u32 = 0;
            let ok = unsafe {
                DeviceIoControl(
                    self.handle,
                    FSCTL_ENUM_USN_DATA,
                    &input as *const MftEnumData as *const std::ffi::c_void,
                    std::mem::size_of::<MftEnumData>() as u32,
                    out.as_mut_ptr() as *mut std::ffi::c_void,
                    out.len() as u32,
                    &mut returned,
                    std::ptr::null_mut(),
                )
            };
            if ok == 0 {
                return Err(io::Error::last_os_error());
            }
            out.truncate(returned as usize);
            parse_usn_buffer(&out).map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e.to_string()))
        }

        /// Read incremental changes from `start_usn` (the monitor loop).
        pub fn read_usn_journal(
            &self,
            journal_id: u64,
            start_usn: i64,
            reason_mask: u32,
            buf_len: usize,
        ) -> io::Result<(i64, Vec<UsnRecord>)> {
            let input = ReadUsnJournalData {
                start_usn,
                reason_mask,
                return_only_on_close: 0,
                timeout: 0,
                bytes_to_wait_for: 0,
                usn_journal_id: journal_id,
            };
            let mut out = vec![0u8; buf_len];
            let mut returned: u32 = 0;
            let ok = unsafe {
                DeviceIoControl(
                    self.handle,
                    FSCTL_READ_USN_JOURNAL,
                    &input as *const ReadUsnJournalData as *const std::ffi::c_void,
                    std::mem::size_of::<ReadUsnJournalData>() as u32,
                    out.as_mut_ptr() as *mut std::ffi::c_void,
                    out.len() as u32,
                    &mut returned,
                    std::ptr::null_mut(),
                )
            };
            if ok == 0 {
                return Err(io::Error::last_os_error());
            }
            out.truncate(returned as usize);
            parse_usn_buffer(&out).map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e.to_string()))
        }
    }

    /// Bitmask of fixed drives (A=bit0).
    pub fn logical_drives() -> u32 {
        unsafe { GetLogicalDrives() }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn v2_record(name: &str, file_id: u64, parent: u64, reason: u32, attrs: u32) -> Vec<u8> {
        let name_units: Vec<u16> = name.encode_utf16().collect();
        let name_len = (name_units.len() * 2) as u16;
        let total = 60 + name_units.len() * 2;
        let mut r = vec![0u8; total];
        r[0..4].copy_from_slice(&(total as u32).to_le_bytes());
        r[4..6].copy_from_slice(&2u16.to_le_bytes());
        r[8..16].copy_from_slice(&file_id.to_le_bytes());
        r[16..24].copy_from_slice(&parent.to_le_bytes());
        r[24..32].copy_from_slice(&1234i64.to_le_bytes());
        r[40..44].copy_from_slice(&reason.to_le_bytes());
        r[52..56].copy_from_slice(&attrs.to_le_bytes());
        r[56..58].copy_from_slice(&name_len.to_le_bytes());
        r[58..60].copy_from_slice(&60u16.to_le_bytes());
        for (i, u) in name_units.iter().enumerate() {
            r[60 + i * 2..62 + i * 2].copy_from_slice(&u.to_le_bytes());
        }
        r
    }

    #[test]
    fn parses_a_v2_buffer_with_cursor() {
        let rec = v2_record("notepad.exe", 0x2A, 0x10, USN_REASON_FILE_CREATE, 0x20);
        let mut buf = Vec::new();
        buf.extend_from_slice(&(9999i64).to_le_bytes());
        buf.extend_from_slice(&rec);
        let (next, records) = parse_usn_buffer(&buf).unwrap();
        assert_eq!(next, 9999);
        assert_eq!(records.len(), 1);
        let r = &records[0];
        assert_eq!(r.name, "notepad.exe");
        assert_eq!(r.file_id, 0x2A);
        assert_eq!(r.parent_file_id, 0x10);
        assert!(r.is_create());
        assert!(!r.is_dir());
        assert_eq!(r.reason_names(), vec!["CREATE"]);
    }

    #[test]
    fn parses_multiple_records_and_alignment() {
        let a = v2_record("a.txt", 1, 0, USN_REASON_FILE_CREATE | USN_REASON_CLOSE, 0x20);
        let b = v2_record("dir", 2, 1, USN_REASON_FILE_CREATE, 0x10);
        let mut buf = Vec::new();
        buf.extend_from_slice(&(42i64).to_le_bytes());
        buf.extend_from_slice(&a);
        // pad to 8-byte alignment like the kernel does
        while buf.len() % 8 != 0 {
            buf.push(0);
        }
        buf.extend_from_slice(&b);
        let (next, records) = parse_usn_buffer(&buf).unwrap();
        assert_eq!(next, 42);
        assert_eq!(records.len(), 2);
        assert_eq!(records[1].name, "dir");
        assert!(records[1].is_dir());
    }

    #[test]
    fn truncated_tail_is_ignored() {
        let rec = v2_record("x.bin", 5, 1, USN_REASON_DATA_EXTEND, 0x20);
        let mut buf = Vec::new();
        buf.extend_from_slice(&(1i64).to_le_bytes());
        buf.extend_from_slice(&rec[..rec.len() - 3]);
        let (_, records) = parse_usn_buffer(&buf).unwrap();
        assert!(records.is_empty());
    }

    #[test]
    fn unsupported_version_is_an_error() {
        let mut rec = v2_record("x", 1, 0, 0, 0);
        rec[4..6].copy_from_slice(&9u16.to_le_bytes());
        let mut buf = Vec::new();
        buf.extend_from_slice(&(0i64).to_le_bytes());
        buf.extend_from_slice(&rec);
        assert!(parse_usn_buffer(&buf).is_err());
    }
}
