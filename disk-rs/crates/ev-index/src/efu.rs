//! EFU ("Everything File List") reader/writer.
//!
//! Format measured from a real export (`Everything.exe -create-file-list out.efu <dir>`):
//!
//! ```text
//! Filename,Size,Date Modified,Date Created,Attributes\r\n
//! "C:\Windows\System32\drivers\acpi.sys",123456,134155398841452227,134155398841452227,32\r\n
//! ```
//!
//! * header line is exactly the five column names, comma separated, CRLF terminated;
//! * every row is CSV: the path is double-quoted (internal `"` doubled), the rest are
//!   plain decimal integers;
//! * `Size` is bytes, `0` for folders;
//! * the two date columns are **FILETIME** (100 ns ticks since 1601-01-01 UTC), decimal;
//! * `Attributes` is the Windows `FILE_ATTRIBUTE_*` bit mask, decimal
//!   (`16` = directory, `32` = archive, `128` = normal, `8196` = 0x2004 system + not-content-indexed).

use std::io::{BufRead, Write};

pub const HEADER: &str = "Filename,Size,Date Modified,Date Created,Attributes";

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EfuEntry {
    pub path: String,
    pub size: u64,
    pub modified: u64,
    pub created: u64,
    pub attributes: u32,
}

impl EfuEntry {
    pub fn is_dir(&self) -> bool {
        self.attributes & 0x10 != 0
    }
}

/// Parse an EFU stream. Lines that do not look like records are skipped, matching how
/// Everything tolerates hand-edited lists.
pub fn parse<R: BufRead>(reader: R) -> std::io::Result<Vec<EfuEntry>> {
    let mut out = Vec::new();
    for (i, line) in reader.lines().enumerate() {
        let line = line?;
        if i == 0 && line.starts_with("Filename,") {
            continue;
        }
        let line = line.trim_end_matches('\r');
        if line.is_empty() {
            continue;
        }
        if let Some(e) = parse_row(line) {
            out.push(e);
        }
    }
    Ok(out)
}

fn parse_row(line: &str) -> Option<EfuEntry> {
    let (path, rest) = parse_quoted(line)?;
    let mut it = rest.split(',');
    let size = it.next()?.trim().parse().ok()?;
    let modified = it.next()?.trim().parse().ok()?;
    let created = it.next()?.trim().parse().ok()?;
    let attributes = it.next()?.trim().parse().ok()?;
    Some(EfuEntry { path, size, modified, created, attributes })
}

fn parse_quoted(s: &str) -> Option<(String, &str)> {
    let s = s.strip_prefix('"')?;
    let mut out = String::new();
    let mut chars = s.char_indices();
    while let Some((i, c)) = chars.next() {
        if c == '"' {
            // A doubled quote is an escaped quote; a single one closes the field.
            if s[i + 1..].starts_with('"') {
                out.push('"');
                chars.next();
                continue;
            }
            let rest = &s[i + 1..];
            return Some((out, rest.strip_prefix(',')?));
        }
        out.push(c);
    }
    None
}

/// Write an EFU stream, quoting each path the way Everything does.
pub fn write<W: Write>(mut w: W, entries: &[EfuEntry]) -> std::io::Result<()> {
    write!(w, "{HEADER}\r\n")?;
    for e in entries {
        write!(
            w,
            "\"{}\",{},{},{},{}\r\n",
            e.path.replace('"', "\"\""),
            e.size,
            e.modified,
            e.created,
            e.attributes
        )?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_a_real_export_row() {
        let text = "Filename,Size,Date Modified,Date Created,Attributes\r\n\
                    \"C:\\Windows\\System32\\drivers\\acpi.sys\",245760,134155398841452227,134155398841452227,32\r\n\
                    \"C:\\Windows\\System32\\drivers\",0,134155398841452227,134155398841452227,16\r\n";
        let entries = parse(text.as_bytes()).unwrap();
        assert_eq!(entries.len(), 2);
        assert_eq!(entries[0].path, "C:\\Windows\\System32\\drivers\\acpi.sys");
        assert_eq!(entries[0].size, 245760);
        assert_eq!(entries[0].attributes, 32);
        assert!(!entries[0].is_dir());
        assert!(entries[1].is_dir());
    }

    #[test]
    fn roundtrip_handles_commas_and_quotes() {
        let entries = vec![
            EfuEntry { path: "C:\\a,b\\c\".txt".into(), size: 1, modified: 2, created: 3, attributes: 32 },
            EfuEntry { path: "C:\\dir".into(), size: 0, modified: 4, created: 5, attributes: 16 },
        ];
        let mut buf = Vec::new();
        write(&mut buf, &entries).unwrap();
        let text = String::from_utf8(buf.clone()).unwrap();
        assert!(text.starts_with(HEADER));
        assert!(text.contains("\"C:\\a,b\\c\"\".txt\""));
        let back = parse(buf.as_slice()).unwrap();
        assert_eq!(back, entries);
    }

    #[test]
    fn skips_header_and_blank_lines() {
        let text = format!("{HEADER}\r\n\r\n\"C:\\x\",1,2,3,32\r\n");
        let entries = parse(text.as_bytes()).unwrap();
        assert_eq!(entries.len(), 1);
    }
}
