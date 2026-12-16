//! Everything-compatible query language: lexer, AST, parser, matcher and planner.
//!
//! Semantics were derived empirically from a live 1.4.1.1032 instance (see
//! `re-deep/REPORT-DEEP.md` §3): whitespace is AND, `|` is OR, `!` is NOT with the
//! precedence NOT > AND > OR, bare words are case-insensitive name substrings, and
//! `field:value` filters support comparisons (`>`, `<`), ranges (`a..b`), lists (`;`)
//! and unit/date literals.

use std::fmt;

#[derive(Debug, Clone, PartialEq)]
pub enum Token {
    Word(String),
    Phrase(String),
    Field(String, String),
    Not,
    Or,
    LParen,
    RParen,
}

#[derive(Debug)]
pub struct LexError(pub String);

impl fmt::Display for LexError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "lex error: {}", self.0)
    }
}

/// Split a query into tokens. Quotes group a phrase; `field:value` is split at the first
/// colon so values may contain colons (paths).
pub fn lex(input: &str) -> Result<Vec<Token>, LexError> {
    let mut out = Vec::new();
    let mut chars = input.chars().peekable();
    while let Some(c) = chars.next() {
        match c {
            c if c.is_whitespace() => continue,
            '|' => out.push(Token::Or),
            '!' => out.push(Token::Not),
            '(' => out.push(Token::LParen),
            ')' => out.push(Token::RParen),
            '"' => {
                let mut s = String::new();
                for ch in chars.by_ref() {
                    if ch == '"' {
                        break;
                    }
                    s.push(ch);
                }
                out.push(Token::Phrase(s));
            }
            _ => {
                let mut s = String::from(c);
                while let Some(&peek) = chars.peek() {
                    if peek.is_whitespace() || matches!(peek, '|' | '!' | '(' | '"') {
                        break;
                    }
                    if peek == ')' {
                        break;
                    }
                    s.push(peek);
                    chars.next();
                }
                if s.ends_with(':') && chars.peek()==Some(&'"') {
                    chars.next();
                    for ch in chars.by_ref() {
                        if ch=='"' {break}
                        s.push(ch);
                    }
                }
                match s.split_once(':') {
                    Some((f, v)) if !f.is_empty() && is_field_name(f) => {
                        out.push(Token::Field(f.to_ascii_lowercase(), v.to_string()))
                    }
                    _ => out.push(Token::Word(s)),
                }
            }
        }
    }
    Ok(out)
}

fn is_field_name(f: &str) -> bool {
    !f.is_empty() && f.chars().all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-')
}

#[derive(Debug, Clone, PartialEq)]
pub enum Compare {
    Eq(String),
    Gt(String),
    Lt(String),
    Ge(String),
    Le(String),
    Range(String, String),
    List(Vec<String>),
}

#[derive(Debug, Clone, PartialEq)]
pub enum Field {
    Name, Path, Ext, Size, DateModified, DateCreated, DateAccessed, Attributes,
    Depth, Parent, Child, ChildCount, Regex, WholeWord, WholeFileName, NoPath,
    StartWith, EndWith, Case, Diacritics, NameLength, FileOnly, FolderOnly,
    DupeSize, DupeDateModified,
}

impl Field {
    pub fn from_name(s: &str) -> Option<Field> {
        Some(match s {
            // NOTE: `filename:` is NOT an operator in 1.4 (measured: filename:win.ini -> 0).
            "path" => Field::Path,
            "ext" => Field::Ext,
            "size" => Field::Size,
            "dm" | "datemodified" => Field::DateModified,
            "dc" | "datecreated" => Field::DateCreated,
            "da" | "dateaccessed" => Field::DateAccessed,
            "attrib" | "attribute" | "attributes" => Field::Attributes,
            "depth" => Field::Depth,
            "parent" => Field::Parent,
            "child" => Field::Child,
            "childcount" => Field::ChildCount,
            "regex" => Field::Regex,
            "ww" | "wholeword" => Field::WholeWord,
            "wfn" => Field::WholeFileName,
            "nopath" => Field::NoPath,
            "startwith" => Field::StartWith,
            "endwith" => Field::EndWith,
            "case" => Field::Case,
            "diacritics" => Field::Diacritics,
            "len" => Field::NameLength,
            "file" => Field::FileOnly,
            "folder" => Field::FolderOnly,
            "sizedupe" => Field::DupeSize,
            "dmdupe" => Field::DupeDateModified,
            _ => return None,
        })
    }

    /// Whether this predicate can be answered from the in-memory index alone.
    /// `false` means the executor must backfill from the filesystem (the original
    /// hangs for >30 s on these unless the matching `index_*` setting is enabled).
    pub fn is_index_only(&self) -> bool {
        !matches!(self, Field::DateCreated | Field::DateAccessed | Field::Attributes)
    }
}

#[derive(Debug, Clone, PartialEq)]
pub enum Node {
    And(Vec<Node>),
    Or(Vec<Node>),
    Not(Box<Node>),
    Term(String),
    Phrase(String),
    Field(Field, Compare),
}

#[derive(Debug)]
pub struct ParseError(pub String);

impl fmt::Display for ParseError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "parse error: {}", self.0)
    }
}

/// Recursive-descent parser.
///
/// Precedence is measured, not assumed: unary NOT > `|` > implicit AND (space).
/// That means `a b|c` parses as `a (b|c)`, verified by the set identities in
/// `re-deep/capture3/QUERY-MATRIX.md` (10 identities, residual 0; the alternative
/// `(a b)|c` is off by 729,736).
pub fn parse(input: &str) -> Result<Node, ParseError> {
    let tokens = lex(input).map_err(|e| ParseError(e.0))?;
    let mut p = Parser { t: tokens, i: 0 };
    let node = p.parse_expr()?;
    if p.i != p.t.len() {
        return Err(ParseError(format!("trailing tokens at {}", p.i)));
    }
    Ok(node)
}

struct Parser {
    t: Vec<Token>,
    i: usize,
}

impl Parser {
    fn peek(&self) -> Option<&Token> {
        self.t.get(self.i)
    }

    /// Implicit AND — the lowest-precedence operator (plain adjacency).
    fn parse_expr(&mut self) -> Result<Node, ParseError> {
        let mut items = vec![self.parse_or()?];
        loop {
            match self.peek() {
                None | Some(Token::RParen) => break,
                _ => items.push(self.parse_or()?),
            }
        }
        Ok(if items.len() == 1 { items.pop().unwrap() } else { Node::And(items) })
    }

    /// `|` binds tighter than AND in Everything 1.4.
    fn parse_or(&mut self) -> Result<Node, ParseError> {
        let mut items = vec![self.parse_unary()?];
        while matches!(self.peek(), Some(Token::Or)) {
            self.i += 1;
            items.push(self.parse_unary()?);
        }
        Ok(if items.len() == 1 { items.pop().unwrap() } else { Node::Or(items) })
    }



    fn parse_unary(&mut self) -> Result<Node, ParseError> {
        if matches!(self.peek(), Some(Token::Not)) {
            self.i += 1;
            return Ok(Node::Not(Box::new(self.parse_unary()?)));
        }
        if matches!(self.peek(), Some(Token::LParen)) {
            self.i += 1;
            let inner = self.parse_expr()?;
            if !matches!(self.peek(), Some(Token::RParen)) {
                return Err(ParseError("missing ')'".into()));
            }
            self.i += 1;
            return Ok(inner);
        }
        match self.peek().cloned() {
            Some(Token::Word(w)) => {
                self.i += 1;
                Ok(Node::Term(w))
            }
            Some(Token::Phrase(p)) => {
                self.i += 1;
                Ok(Node::Phrase(p))
            }
            Some(Token::Field(name, value)) => {
                self.i += 1;
                let Some(field) = Field::from_name(&name) else {
                    // Unknown prefixes are literal text in Everything (name:win.ini -> 0).
                    return Ok(Node::Term(format!("{name}:{value}")));
                };
                // `file:` with a value filters on the file name; bare `file:` keeps FileOnly.
                let field = if field == Field::FileOnly && !value.is_empty() { Field::Name } else { field };
                Ok(Node::Field(field, parse_compare(&value)))
            }
            other => Err(ParseError(format!("unexpected token {other:?}"))),
        }
    }
}

pub fn parse_compare(v: &str) -> Compare {
    if let Some((a, b)) = v.split_once("..") {
        return Compare::Range(a.to_string(), b.to_string());
    }
    if v.contains(';') {
        return Compare::List(v.split(';').filter(|s| !s.is_empty()).map(|s| s.to_string()).collect());
    }
    if let Some(rest) = v.strip_prefix(">=") {
        return Compare::Ge(rest.to_string());
    }
    if let Some(rest) = v.strip_prefix("<=") {
        return Compare::Le(rest.to_string());
    }
    if let Some(rest) = v.strip_prefix('>') {
        return Compare::Gt(rest.to_string());
    }
    if let Some(rest) = v.strip_prefix('<') {
        return Compare::Lt(rest.to_string());
    }
    Compare::Eq(v.to_string())
}

/// Everything-style size literal: `123`, `1.5kb`, `2gb`. Decimal units, 1024 base.
pub fn parse_size(s: &str) -> Option<u64> {
    let s = s.trim();
    let lower = s.to_ascii_lowercase();
    let (num, mul) = if let Some(n) = lower.strip_suffix("tb") {
        (n, 1024u64.pow(4))
    } else if let Some(n) = lower.strip_suffix("gb") {
        (n, 1024u64.pow(3))
    } else if let Some(n) = lower.strip_suffix("mb") {
        (n, 1024u64.pow(2))
    } else if let Some(n) = lower.strip_suffix("kb") {
        (n, 1024u64)
    } else if let Some(n) = lower.strip_suffix('b') {
        (n, 1)
    } else {
        (lower.as_str(), 1)
    };
    num.trim().parse::<f64>().ok().map(|f| (f * mul as f64) as u64)
}

/// Date literal to a half-open unix-second range. Granularity follows the literal:
/// `2026` = the whole year, `2026-01` = the month, `2026-01-23` = the day.
pub fn parse_date_range(s: &str) -> Option<(i64, i64)> {
    let parts: Vec<&str> = s.trim().split('-').collect();
    let y: i64 = parts.first()?.parse().ok()?;
    match parts.len() {
        1 => Some((days_from_civil(y, 1, 1) * 86_400, days_from_civil(y + 1, 1, 1) * 86_400)),
        2 => {
            let m: i64 = parts[1].parse().ok()?;
            let (ny, nm) = if m == 12 { (y + 1, 1) } else { (y, m + 1) };
            Some((days_from_civil(y, m, 1) * 86_400, days_from_civil(ny, nm, 1) * 86_400))
        }
        3 => {
            let m: i64 = parts[1].parse().ok()?;
            let d: i64 = parts[2].parse().ok()?;
            Some((days_from_civil(y, m, d) * 86_400, days_from_civil(y, m, d + 1) * 86_400))
        }
        _ => None,
    }
}

fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let mp = (m + 9) % 12;
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146_097 + doe - 719_468
}

/// A searchable entry as seen by the matcher. The index layer fills these from `Entry`
/// plus parent lookups; tests can build them directly.
pub struct Candidate<'a> {
    pub name: &'a str,
    pub path: &'a str,
    pub parent_name: &'a str,
    pub size: u64,
    pub mtime: i64,
    pub ctime: i64,
    pub is_dir: bool,
    pub depth: u32,
    pub attrs: u32,
}

/// Case-insensitive substring search without per-call allocation.
///
/// The naive version allocated two lowercased strings for *every* candidate entry, which
/// dominated query time (~300 ns/entry, i.e. ~7.6 ms for a 25k-entry index).
pub fn contains_ci(haystack: &str, needle: &str) -> bool {
    let h = haystack.as_bytes();
    let n = needle.as_bytes();
    if n.is_empty() {
        return true;
    }
    if n.len() > h.len() {
        return false;
    }
    if h.is_ascii() && n.is_ascii() {
        h.windows(n.len()).any(|w| w.eq_ignore_ascii_case(n))
    } else {
        haystack.to_lowercase().contains(&needle.to_lowercase())
    }
}

// The `field:` predicates below all used to do
// `candidate.to_ascii_lowercase().contains(&value.to_ascii_lowercase())`, i.e. two `String`
// allocations per scanned entry. These helpers answer the same question on borrowed bytes:
// `eq_ignore_ascii_case` folds exactly the way `to_ascii_lowercase()` does, so the answers are
// identical, and the allocator is out of the hot loop (that scan is run over every entry of
// the index on every query).

/// `haystack.to_ascii_lowercase().contains(&needle.to_ascii_lowercase())`, allocation-free.
pub fn contains_ascii_ci(haystack: &str, needle: &str) -> bool {
    let h = haystack.as_bytes();
    let n = needle.as_bytes();
    if n.is_empty() {
        return true;
    }
    if n.len() > h.len() {
        return false;
    }
    h.windows(n.len()).any(|w| w.eq_ignore_ascii_case(n))
}

/// `haystack.to_ascii_lowercase().starts_with(&prefix.to_ascii_lowercase())`.
pub fn starts_with_ascii_ci(haystack: &str, prefix: &str) -> bool {
    let h = haystack.as_bytes();
    let p = prefix.as_bytes();
    p.len() <= h.len() && h[..p.len()].eq_ignore_ascii_case(p)
}

/// `haystack.to_ascii_lowercase().ends_with(&suffix.to_ascii_lowercase())`.
pub fn ends_with_ascii_ci(haystack: &str, suffix: &str) -> bool {
    let h = haystack.as_bytes();
    let s = suffix.as_bytes();
    s.len() <= h.len() && h[h.len() - s.len()..].eq_ignore_ascii_case(s)
}

/// `a.to_ascii_lowercase() == b.to_ascii_lowercase()`.
pub fn eq_ascii_ci(a: &str, b: &str) -> bool {
    a.as_bytes().eq_ignore_ascii_case(b.as_bytes())
}

/// The part after the last `.`, borrowed from the name (`""` when there is no name at all).
pub fn ext_of(name: &str) -> &str {
    name.rsplit('.').next().unwrap_or("")
}

/// `contains_word(hay.to_ascii_lowercase(), needle.to_ascii_lowercase())`, allocation-free.
fn contains_word_ci(hay: &str, needle: &str) -> bool {
    let h = hay.as_bytes();
    let n = needle.as_bytes();
    if n.is_empty() {
        return true;
    }
    if n.len() > h.len() {
        return false;
    }
    let mut start = 0usize;
    while start + n.len() <= h.len() {
        match h[start..].windows(n.len()).position(|w| w.eq_ignore_ascii_case(n)) {
            Some(rel) => {
                let abs = start + rel;
                let before_ok = abs == 0 || !h[abs - 1].is_ascii_alphanumeric();
                let after = abs + n.len();
                let after_ok = after >= h.len() || !h[after].is_ascii_alphanumeric();
                if before_ok && after_ok {
                    return true;
                }
                start = abs + 1;
            }
            None => return false,
        }
    }
    false
}

pub fn matches(node: &Node, c: &Candidate<'_>) -> bool {
    match node {
        Node::And(items) => items.iter().all(|n| matches(n, c)),
        Node::Or(items) => items.iter().any(|n| matches(n, c)),
        Node::Not(inner) => !matches(inner, c),
        Node::Term(w) => {
            if w.contains('*') || w.contains('?') {
                glob(c.name, w)
            } else {
                contains_ci(c.name, w)
            }
        }
        Node::Phrase(p) => contains_ci(c.name, p),
        Node::Field(f, cmp) => field_matches(f, cmp, c),
    }
}

fn field_matches(f: &Field, cmp: &Compare, c: &Candidate<'_>) -> bool {
    match f {
        Field::Name | Field::WholeFileName | Field::StartWith | Field::EndWith => match cmp {
            Compare::Eq(v) => match f {
                Field::StartWith => starts_with_ascii_ci(c.name, v),
                Field::EndWith => ends_with_ascii_ci(c.name, v),
                Field::WholeFileName => glob(c.name, v) || eq_ascii_ci(c.name, v),
                _ => contains_ascii_ci(c.name, v),
            },
            Compare::List(items) => items.iter().any(|i| contains_ascii_ci(c.name, i)),
            _ => false,
        },
        Field::NoPath => match cmp {
            Compare::Eq(v) => contains_ascii_ci(c.name, v),
            _ => false,
        },
        Field::Path => match cmp {
            Compare::Eq(v) => contains_ascii_ci(c.path, v),
            Compare::List(items) => items.iter().any(|i| contains_ascii_ci(c.path, i)),
            _ => false,
        },
        Field::Ext => {
            let ext = ext_of(c.name);
            match cmp {
                Compare::Eq(v) => eq_ascii_ci(ext, v),
                Compare::List(items) => items.iter().any(|i| eq_ascii_ci(ext, i)),
                _ => false,
            }
        }
        Field::Size => cmp_u64(cmp, c.size, parse_size),
        Field::DateModified => cmp_i64(cmp, c.mtime, parse_date_range),
        Field::DateCreated => cmp_i64(cmp, c.ctime, parse_date_range),
        Field::DateAccessed => false, // not indexed by default; planner decides
        Field::Attributes => false,   // ditto
        Field::Depth => cmp_u64(cmp, c.depth as u64, |s| s.parse().ok()),
        Field::Parent => match cmp {
            Compare::Eq(v) => contains_ascii_ci(c.parent_name, v),
            _ => false,
        },
        Field::Child => false, // needs child scan; index layer resolves
        Field::ChildCount => false,
        Field::NameLength => cmp_u64(cmp, c.name.chars().count() as u64, |s| s.parse().ok()),
        Field::FileOnly => !c.is_dir,
        Field::FolderOnly => c.is_dir,
        Field::DupeSize | Field::DupeDateModified => true, // post-processing pass
        Field::Regex => match cmp {
            Compare::Eq(p) => regex_is_match(p, c.name),
            _ => false,
        },
        Field::WholeWord => match cmp {
            Compare::Eq(v) => contains_word_ci(c.name, v),
            _ => false,
        },
        Field::Case | Field::Diacritics => true,
    }
}

fn cmp_u64<F: Fn(&str) -> Option<u64>>(cmp: &Compare, v: u64, parse: F) -> bool {
    match cmp {
        Compare::Eq(s) => parse(s).map(|x| v == x).unwrap_or(false),
        Compare::Gt(s) => parse(s).map(|x| v > x).unwrap_or(false),
        Compare::Lt(s) => parse(s).map(|x| v < x).unwrap_or(false),
        Compare::Ge(s) => parse(s).map(|x| v >= x).unwrap_or(false),
        Compare::Le(s) => parse(s).map(|x| v <= x).unwrap_or(false),
        Compare::Range(a, b) => match (parse(a), parse(b)) {
            (Some(lo), Some(hi)) => v >= lo && v <= hi,
            _ => false,
        },
        Compare::List(items) => items.iter().any(|i| parse(i).map(|x| v == x).unwrap_or(false)),
    }
}

fn cmp_i64<F: Fn(&str) -> Option<(i64, i64)>>(cmp: &Compare, v: i64, parse: F) -> bool {
    match cmp {
        Compare::Eq(s) => parse(s).map(|(lo, hi)| v >= lo && v < hi).unwrap_or(false),
        Compare::Gt(s) => parse(s).map(|(_, hi)| v >= hi).unwrap_or(false),
        Compare::Lt(s) => parse(s).map(|(lo, _)| v < lo).unwrap_or(false),
        Compare::Ge(s) => parse(s).map(|(lo, _)| v >= lo).unwrap_or(false),
        Compare::Le(s) => parse(s).map(|(_, hi)| v < hi).unwrap_or(false),
        Compare::Range(a, b) => match (parse(a), parse(b)) {
            (Some((lo, _)), Some((_, hi))) => v >= lo && v < hi,
            _ => false,
        },
        Compare::List(items) => items.iter().any(|i| parse(i).map(|(lo, hi)| v >= lo && v < hi).unwrap_or(false)),
    }
}

/// Minimal regular-expression matcher for `regex:` filters: `^ $ . * + ? [class] \d \w \s`
/// and top-level alternation, case-insensitive by default (Everything's default).
pub fn regex_is_match(pattern: &str, text: &str) -> bool {
    let p: Vec<char> = pattern.chars().flat_map(|c| c.to_lowercase()).collect();
    let t: Vec<char> = text.chars().flat_map(|c| c.to_lowercase()).collect();
    for branch in split_alternation(&p) {
        // Unanchored patterns match anywhere, like .NET's Regex.IsMatch.
        if branch.first() == Some(&'^') {
            if rx_here(&branch, 0, &t, 0) {
                return true;
            }
        } else {
            for start in 0..=t.len() {
                if rx_here(&branch, 0, &t, start) {
                    return true;
                }
            }
        }
    }
    false
}

fn split_alternation(p: &[char]) -> Vec<Vec<char>> {
    let mut out = Vec::new();
    let mut cur = Vec::new();
    let mut escaped = false;
    let mut in_class = false;
    for &c in p {
        if escaped {
            cur.push(c);
            escaped = false;
            continue;
        }
        match c {
            '\\' => {
                cur.push(c);
                escaped = true;
            }
            '[' => {
                in_class = true;
                cur.push(c);
            }
            ']' => {
                in_class = false;
                cur.push(c);
            }
            '|' if !in_class => {
                out.push(std::mem::take(&mut cur));
            }
            _ => cur.push(c),
        }
    }
    out.push(cur);
    out
}

fn rx_here(p: &[char], pi: usize, t: &[char], ti: usize) -> bool {
    if pi >= p.len() {
        return true;
    }
    if p[pi] == '$' && pi + 1 == p.len() {
        return ti == t.len();
    }
    // parse one atom and its quantifier
    let (atom_end, matched, any) = rx_atom(p, pi, t, ti);
    let quant = p.get(atom_end).copied();
    match quant {
        Some('*') => {
            let mut i = ti;
            loop {
                if rx_here(p, atom_end + 1, t, i) {
                    return true;
                }
                if i < t.len() && rx_atom(p, pi, t, i).1 {
                    i += 1;
                } else {
                    return false;
                }
            }
        }
        Some('+') => {
            if !matched {
                return false;
            }
            let mut i = ti;
            let mut first = true;
            loop {
                if !first && rx_here(p, atom_end + 1, t, i) {
                    return true;
                }
                if i < t.len() && rx_atom(p, pi, t, i).1 {
                    i += 1;
                    first = false;
                } else {
                    return false;
                }
            }
        }
        Some('?') => {
            if matched {
                let next_ti = if any { ti + 1 } else { ti };
                if rx_here(p, atom_end + 1, t, next_ti) {
                    return true;
                }
            }
            rx_here(p, atom_end + 1, t, ti)
        }
        _ => {
            if !matched {
                return false;
            }
            let next_ti = if any { ti + 1 } else { ti };
            rx_here(p, atom_end, t, next_ti)
        }
    }
}

/// Returns (index after atom, whether it matched at `ti`, whether it consumes one char).
fn rx_atom(p: &[char], pi: usize, t: &[char], ti: usize) -> (usize, bool, bool) {
    let c = p[pi];
    match c {
        '^' => {
            if pi == 0 {
                (pi + 1, ti == 0, false)
            } else {
                (pi + 1, false, false)
            }
        }
        '.' => (pi + 1, ti < t.len(), true),
        '[' => {
            let mut j = pi + 1;
            let negate = p.get(j) == Some(&'^');
            if negate {
                j += 1;
            }
            let mut set: Vec<(char, char)> = Vec::new();
            while j < p.len() && p[j] != ']' {
                if p[j] == '\\' && j + 1 < p.len() {
                    set.push((p[j + 1], p[j + 1]));
                    j += 2;
                    continue;
                }
                if j + 2 < p.len() && p[j + 1] == '-' && p[j + 2] != ']' {
                    set.push((p[j], p[j + 2]));
                    j += 3;
                    continue;
                }
                set.push((p[j], p[j]));
                j += 1;
            }
            let end = (j + 1).min(p.len());
            let hit = ti < t.len() && set.iter().any(|(lo, hi)| t[ti] >= *lo && t[ti] <= *hi);
            (end, hit != negate, true)
        }
        '\\' => {
            let esc = p.get(pi + 1).copied().unwrap_or('\\');
            let hit = ti < t.len()
                && match esc {
                    'd' => t[ti].is_ascii_digit(),
                    'D' => !t[ti].is_ascii_digit(),
                    'w' => t[ti].is_ascii_alphanumeric() || t[ti] == '_',
                    'W' => !(t[ti].is_ascii_alphanumeric() || t[ti] == '_'),
                    's' => t[ti].is_whitespace(),
                    'S' => !t[ti].is_whitespace(),
                    other => t[ti] == other,
                };
            (pi + 2, hit, true)
        }
        other => (pi + 1, ti < t.len() && t[ti] == other, true),
    }
}

/// Glob matcher for `*` and `?` (Everything pattern semantics, case-insensitive).
pub fn glob(text: &str, pattern: &str) -> bool {
    let t: Vec<char> = text.chars().flat_map(|c| c.to_lowercase()).collect();
    let p: Vec<char> = pattern.chars().flat_map(|c| c.to_lowercase()).collect();
    let (mut ti, mut pi) = (0usize, 0usize);
    let (mut star, mut mark) = (None::<usize>, 0usize);
    while ti < t.len() {
        if pi < p.len() && (p[pi] == '?' || p[pi] == t[ti]) {
            ti += 1;
            pi += 1;
        } else if pi < p.len() && p[pi] == '*' {
            star = Some(pi);
            mark = ti;
            pi += 1;
        } else if let Some(s) = star {
            pi = s + 1;
            mark += 1;
            ti = mark;
        } else {
            return false;
        }
    }
    while pi < p.len() && p[pi] == '*' {
        pi += 1;
    }
    pi == p.len()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cand<'a>(name: &'a str, path: &'a str) -> Candidate<'a> {
        Candidate { name, path, parent_name: "dir", size: 2 * 1024 * 1024, mtime: 0, ctime: 0, is_dir: false, depth: 3, attrs: 0 }
    }

    #[test]
    fn precedence_not_and_or() {
        let c = cand("setup.exe", r"C:\x\setup.exe");
        assert!(matches(&parse("exe !setup").unwrap(), &cand("foo.exe", "p")));
        assert!(!matches(&parse("exe !setup").unwrap(), &c));
        assert!(matches(&parse("aaa | exe").unwrap(), &c));
    }

    #[test]
    fn glob_and_fields() {
        assert!(glob("everything.exe", "*.exe"));
        assert!(glob("file1.txt", "file?.txt"));
        assert!(!glob("ab.txt", "file?.txt"));
        let c = cand("film.mkv", r"D:\media\film.mkv");
        assert!(matches(&parse("ext:mkv").unwrap(), &c));
        assert!(matches(&parse("size:>1mb").unwrap(), &c));
        assert!(matches(&parse("path:media").unwrap(), &c));
        assert!(!matches(&parse("folder:").unwrap(), &c));
    }

    #[test]
    fn size_and_date_literals() {
        assert_eq!(parse_size("1kb"), Some(1024));
        assert_eq!(parse_size("2.5mb"), Some((2.5 * 1024.0 * 1024.0) as u64));
        assert!(parse_date_range("2026-01-23").is_some());
        assert!(parse_date_range("2026").is_some());
    }

    #[test]
    fn date_granularity_sets_the_window() {
        let (y0, y1) = parse_date_range("2026").unwrap();
        assert_eq!(y1 - y0, 365 * 86_400, "2026 is not a leap year");
        let (m0, m1) = parse_date_range("2026-02").unwrap();
        assert_eq!(m1 - m0, 28 * 86_400);
        let (d0, d1) = parse_date_range("2026-01-23").unwrap();
        assert_eq!(d1 - d0, 86_400);
    }

    #[test]
    fn regex_subset_matches_like_everything() {
        assert!(regex_is_match("^a.*\\.exe$", "acrobat.exe"));
        assert!(!regex_is_match("^a.*\\.exe$", "zebra.exe"));
        assert!(regex_is_match("^[0-9]+$", "12345"));
        assert!(!regex_is_match("^[0-9]+$", "12a45"));
        assert!(regex_is_match("abc|xyz", "hello xyz world"));
        assert!(regex_is_match("^MS.*\\.dll$", "msvcrt.dll"));
        assert!(!regex_is_match("^MS.*\\.dll$", "notmsvcrt.dll"));
    }

    /// `wfn:` reads only the file name, so it must not be treated as a path predicate —
    /// otherwise every entry in the index pays for a parent walk to answer it.
    #[test]
    fn whole_file_name_does_not_need_the_path() {
        assert!(!needs_path(&parse("wfn:*.exe").unwrap()));
        assert!(!needs_path(&parse("ext:exe size:>1mb").unwrap()));
        assert!(!needs_path(&parse("!wfn:win.ini").unwrap()));
        assert!(needs_path(&parse("path:windows").unwrap()));
        assert!(needs_path(&parse("nopath:x").unwrap()));
        assert!(needs_path(&parse("parent:system32").unwrap()));
        assert!(needs_path(&parse("depth:2").unwrap()));
        assert!(needs_path(&parse("ext:exe path:windows").unwrap()));
        assert!(needs_path(&parse("a|path:b").unwrap()));
        assert!(needs_path(&parse("!path:b").unwrap()));
    }

    /// The allocation-free matchers must answer exactly what the old
    /// `to_ascii_lowercase()`-and-compare implementation answered, including for non-ASCII
    /// text (where `eq_ignore_ascii_case` and `to_ascii_lowercase` both leave the bytes
    /// alone, unlike full Unicode folding).
    #[test]
    fn allocation_free_matchers_agree_with_the_lowercase_versions() {
        let haystacks = [
            "",
            "a",
            "A",
            "Report.EXE",
            "r\u{e9}sum\u{e9}.PDF",
            "I\u{131}stanbul.txt",
            "dot",
            "double..dot",
            ".hidden",
            "no_ext",
            "MiXeD_Case_Name.Sys",
            "\u{4e2d}\u{6587}\u{6587}\u{4ef6}.txt",
        ];
        let needles = ["", "a", "A", "exe", "EXE", "r\u{e9}sum", "PDF", "dot", ".", "case", "\u{4e2d}\u{6587}", "zzz"];

        fn old_contains(hay: &str, needle: &str) -> bool {
            hay.to_ascii_lowercase().contains(&needle.to_ascii_lowercase())
        }
        fn old_starts(hay: &str, needle: &str) -> bool {
            hay.to_ascii_lowercase().starts_with(&needle.to_ascii_lowercase())
        }
        fn old_ends(hay: &str, needle: &str) -> bool {
            hay.to_ascii_lowercase().ends_with(&needle.to_ascii_lowercase())
        }

        for hay in haystacks {
            for needle in needles {
                assert_eq!(contains_ascii_ci(hay, needle), old_contains(hay, needle), "contains {hay:?} {needle:?}");
                assert_eq!(starts_with_ascii_ci(hay, needle), old_starts(hay, needle), "starts {hay:?} {needle:?}");
                assert_eq!(ends_with_ascii_ci(hay, needle), old_ends(hay, needle), "ends {hay:?} {needle:?}");
                assert_eq!(
                    eq_ascii_ci(hay, needle),
                    hay.to_ascii_lowercase() == needle.to_ascii_lowercase(),
                    "eq {hay:?} {needle:?}"
                );
            }
            // `ext:` used to lowercase the substring after the last dot.
            for needle in ["exe", "EXE", "pdf", ".hidden", "txt", "sys", ""] {
                let old = hay.rsplit('.').next().unwrap_or("").to_ascii_lowercase()
                    == needle.to_ascii_lowercase();
                assert_eq!(eq_ascii_ci(ext_of(hay), needle), old, "ext {hay:?} {needle:?}");
            }
        }

        // Whole-word matching is the one predicate with a boundary rule, so check it on the
        // shapes it exists for rather than on the whole cross product.
        for (hay, needle, want) in [
            ("foo bar baz", "bar", true),
            ("foobar baz", "bar", false),
            ("Foo-Bar.exe", "bar", true),
            ("a.b", "b", true),
            ("ab", "b", false),
            ("BAR", "bar", true),
        ] {
            assert_eq!(contains_word_ci(hay, needle), want, "word {hay:?} {needle:?}");
        }
    }
}

#[cfg(test)]
mod matrix_semantics {
    use super::*;

    /// Measured: `|` binds tighter than the implicit AND (space).
    /// `a b|c` must be `a AND (b OR c)`, not `(a AND b) OR c`.
    #[test]
    fn or_binds_tighter_than_implicit_and() {
        let node = parse("a b|c").expect("parses");
        match node {
            Node::And(items) => {
                assert_eq!(items.len(), 2, "expected two AND operands, got {items:?}");
                assert!(matches!(items[0], Node::Term(ref t) if t == "a"), "first operand: {:?}", items[0]);
                assert!(matches!(items[1], Node::Or(_)), "second operand must be OR: {:?}", items[1]);
            }
            other => panic!("expected And(..), got {other:?}"),
        }
    }

    /// Measured: `filename:` is not an operator (filename:win.ini -> 0 hits), so it must
    /// stay literal text rather than becoming a name filter.
    #[test]
    fn filename_prefix_is_literal() {
        match parse("filename:win.ini").expect("parses") {
            Node::Term(t) => assert_eq!(t, "filename:win.ini"),
            other => panic!("expected a literal term, got {other:?}"),
        }
    }

    /// Measured: `file:win.ini` behaves like a name match (2 hits, same as bare `win.ini`).
    #[test]
    fn file_prefix_with_value_matches_name() {
        match parse("file:win.ini").expect("parses") {
            Node::Field(Field::Name, _) => {}
            other => panic!("expected Field(Name, ..), got {other:?}"),
        }
        match parse("file:").expect("parses") {
            Node::Field(Field::FileOnly, _) => {}
            other => panic!("bare file: should stay FileOnly, got {other:?}"),
        }
    }
}

/// Does evaluating this node need the entry's full path (or its parent name / depth)?
///
/// The index uses this to skip building a path string for every candidate when the query
/// only looks at the name, size, timestamps or attributes.
///
/// `wfn:` (whole file name) is deliberately **not** in the list: its predicate only reads
/// `Candidate::name`, so a plan that uses it must not pay for a parent walk per scanned
/// entry. `child:` is also name-only as far as this matcher is concerned (`false`).
pub fn needs_path(node: &Node) -> bool {
    match node {
        Node::And(v) | Node::Or(v) => v.iter().any(needs_path),
        Node::Not(inner) => needs_path(inner),
        Node::Term(_) | Node::Phrase(_) => false,
        Node::Field(f, _) => matches!(
            f,
            Field::Path | Field::NoPath | Field::Parent | Field::Depth
        ),
    }
}
