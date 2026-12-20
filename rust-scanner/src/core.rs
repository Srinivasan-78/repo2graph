use ignore::WalkBuilder;
use rayon::prelude::*;
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};
use std::ffi::OsString;
use std::fs;
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct ScannedFile {
    pub path: String,
    pub bytes: u64,
    pub sha256: String,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct InspectedFile {
    /// 0 = ok, 1 = unreadable, 2 = not_regular_file, 3 = too_large, 4 = lfs_pointer, 5 = binary
    pub status: u8,
    pub size: u64,
    /// These three are filled in only when the whole file was read.
    pub lines: usize,
    pub sha256: String,
    pub bytes: Option<Vec<u8>>,
}

const HEADER_BYTES: u64 = 4096;
const LFS_LF: &[u8] = b"version https://git-lfs.github.com/spec/v1\n";
const LFS_CRLF: &[u8] = b"version https://git-lfs.github.com/spec/v1\r\n";

#[inline]
pub fn is_lfs_pointer(header: &[u8]) -> bool {
    header.starts_with(LFS_LF) || header.starts_with(LFS_CRLF)
}

/// Reads one code unit in a chosen byte order.
type ReadU16 = fn([u8; 2]) -> u16;
type ReadU32 = fn([u8; 4]) -> u32;

/// `bytes.decode("utf-16")` succeeds: a BOM picks the byte order, else it is native.
fn decodes_as_utf16(bytes: &[u8]) -> bool {
    let (rest, read): (&[u8], ReadU16) = match bytes {
        [0xff, 0xfe, rest @ ..] => (rest, u16::from_le_bytes),
        [0xfe, 0xff, rest @ ..] => (rest, u16::from_be_bytes),
        _ => (bytes, u16::from_ne_bytes),
    };
    let units = rest.as_chunks::<2>().0.iter().map(|c| read(*c));
    rest.len() % 2 == 0 && char::decode_utf16(units).all(|c| c.is_ok())
}

/// `bytes.decode("utf-32")` succeeds, with the same byte-order rule.
fn decodes_as_utf32(bytes: &[u8]) -> bool {
    let (rest, read): (&[u8], ReadU32) = match bytes {
        [0xff, 0xfe, 0, 0, rest @ ..] => (rest, u32::from_le_bytes),
        [0, 0, 0xfe, 0xff, rest @ ..] => (rest, u32::from_be_bytes),
        _ => (bytes, u32::from_ne_bytes),
    };
    rest.len() % 4 == 0
        && rest
            .as_chunks::<4>()
            .0
            .iter()
            .all(|c| char::from_u32(read(*c)).is_some())
}

/// `discovery._header_is_binary`: after any BOM, every Unicode encoding is tried.
pub fn is_binary_header(header: &[u8]) -> bool {
    let boms: [&[u8]; 4] = [
        b"\xef\xbb\xbf",
        b"\x00\x00\xfe\xff",
        b"\xff\xfe",
        b"\xfe\xff",
    ];
    if boms.iter().any(|bom| header.starts_with(bom))
        && (std::str::from_utf8(header).is_ok()
            || decodes_as_utf16(header)
            || decodes_as_utf32(header))
    {
        return false;
    }
    header.contains(&0)
}

#[inline]
pub fn count_lines(data: &[u8]) -> usize {
    data.iter().filter(|&&b| b == b'\n').count() + 1
}

/// Open for reading, refusing a symlinked final component where the platform
/// can, as `graph._safe_open` does. Long Windows paths need no help: std's own
/// `fs` functions spell them `\\?\`.
fn open_no_follow(path: &Path) -> io::Result<fs::File> {
    let mut options = fs::OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::custom_flags(&mut options, libc::O_NOFOLLOW);
    options.open(path)
}

fn read_no_follow(path: &Path) -> io::Result<Vec<u8>> {
    let mut data = Vec::new();
    open_no_follow(path)?.read_to_end(&mut data)?;
    Ok(data)
}

pub fn inspect_single_file(
    path: &Path,
    max_file_bytes: i128,
    chunk_large_files: bool,
    read_max_bytes: u64,
) -> InspectedFile {
    let verdict = |status, size| InspectedFile {
        status,
        size,
        ..Default::default()
    };
    let Ok(meta) = fs::symlink_metadata(path) else {
        return verdict(1, 0);
    };
    if !meta.is_file() {
        return verdict(2, 0);
    }
    let size = meta.len();
    let oversized = i128::from(size) > max_file_bytes;
    if oversized && !chunk_large_files {
        return verdict(3, size);
    }

    let whole = !oversized && size <= read_max_bytes;
    let mut data = Vec::new();
    let read = open_no_follow(path).and_then(|fh| {
        let limit = if whole { u64::MAX } else { HEADER_BYTES };
        fh.take(limit).read_to_end(&mut data)
    });
    if read.is_err() {
        return verdict(1, size);
    }
    let header = &data[..data.len().min(HEADER_BYTES as usize)];
    if size < 512 && is_lfs_pointer(header) {
        return verdict(4, size);
    }
    if is_binary_header(header) {
        return verdict(5, size);
    }
    if !whole {
        return verdict(0, size);
    }
    InspectedFile {
        status: 0,
        size: data.len() as u64,
        lines: count_lines(&data),
        sha256: hex::encode(Sha256::digest(&data)),
        bytes: Some(data),
    }
}

pub fn inspect_files_batch(
    paths: &[PathBuf],
    max_file_bytes: i128,
    chunk_large_files: bool,
    read_max_bytes: u64,
) -> Vec<InspectedFile> {
    paths
        .par_iter()
        .map(|p| inspect_single_file(p, max_file_bytes, chunk_large_files, read_max_bytes))
        .collect()
}

/// (size, line count, sha256), read in blocks: large files must not be held
/// whole by every thread at once.
fn hash_file(path: &Path) -> io::Result<(u64, usize, String)> {
    let mut fh = open_no_follow(path)?;
    let mut hasher = Sha256::new();
    let mut buf = vec![0u8; 1 << 16];
    let (mut size, mut lines) = (0u64, 1usize);
    loop {
        match fh.read(&mut buf) {
            Ok(0) => return Ok((size, lines, hex::encode(hasher.finalize()))),
            Ok(n) => {
                hasher.update(&buf[..n]);
                size += n as u64;
                lines += count_lines(&buf[..n]) - 1;
            }
            Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
            Err(e) => return Err(e),
        }
    }
}

pub fn hash_files_batch(paths: &[PathBuf]) -> Vec<Option<(u64, usize, String)>> {
    paths.par_iter().map(|p| hash_file(p).ok()).collect()
}

pub fn read_files_bytes_batch(paths: &[PathBuf]) -> Vec<Option<Vec<u8>>> {
    paths.par_iter().map(|p| read_no_follow(p).ok()).collect()
}

/// What `os.walk` lists as files under `root`, pruned as `discovery._walk_files`
/// prunes: everything but directories and symlinks to them. The counts are the
/// walk errors, which `os.walk` reports to `onerror` (directories it could not
/// list), and the non-dot directories pruned by name (`skipped_vendor_dir`).
pub fn walk_files(root: &Path, skip_dirs: HashSet<OsString>) -> (Vec<OsString>, usize, usize) {
    let is_dir = |e: &ignore::DirEntry| e.file_type().is_some_and(|ft| ft.is_dir());
    let mut errors = 0;
    let pruned = Arc::new(AtomicUsize::new(0));
    let pruned_in = Arc::clone(&pruned);
    let files = WalkBuilder::new(root)
        // Off: `.ignore` files, parent rules and hidden-file rules included.
        .standard_filters(false)
        .filter_entry(move |e| {
            if e.depth() == 0 || !is_dir(e) {
                return true;
            }
            let skip = skip_dirs.contains(e.file_name());
            if skip && !e.file_name().to_string_lossy().starts_with('.') {
                pruned_in.fetch_add(1, Ordering::Relaxed);
            }
            !(skip || e.path().join(".git").exists())
        })
        .build()
        .filter_map(|entry| entry.map_err(|_| errors += 1).ok())
        .filter(|e| {
            let link = e.file_type().is_some_and(|ft| ft.is_symlink());
            e.depth() > 0 && !is_dir(e) && !(link && e.path().is_dir())
        })
        .map(|e| e.into_path().into_os_string())
        .collect();
    (files, errors, pruned.load(Ordering::Relaxed))
}

pub fn scan_workspace(root: &Path) -> Vec<ScannedFile> {
    let mut paths: Vec<PathBuf> = Vec::new();
    for entry in WalkBuilder::new(root)
        .hidden(false)
        .git_ignore(true)
        .git_global(false)
        .git_exclude(true)
        .filter_entry(|e| {
            e.file_name() != ".git" && e.file_name() != "target" && e.file_name() != "node_modules"
        })
        .build()
        .flatten()
    {
        if entry.file_type().is_some_and(|ft| ft.is_file()) {
            paths.push(entry.into_path());
        }
    }

    let mut results: Vec<ScannedFile> = paths
        .par_iter()
        .filter_map(|p| {
            let (bytes, _, sha256) = hash_file(p).ok()?;
            let rel = p
                .strip_prefix(root)
                .ok()?
                .to_string_lossy()
                .replace('\\', "/");
            Some(ScannedFile {
                path: rel,
                bytes,
                sha256,
            })
        })
        .collect();

    results.sort_by(|a, b| a.path.cmp(&b.path));
    results
}

#[inline]
fn is_ident_start(b: u8) -> bool {
    b.is_ascii_alphabetic() || b == b'_'
}

#[inline]
fn is_ident_cont(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_'
}

/// Calls `emit` with each term of `repo2graph.query.tokenize(text)`, in order.
/// Tokens are ASCII, so `text` may be any superset of UTF-8.
fn for_each_term(text: &[u8], mut emit: impl FnMut(&str)) {
    let mut low = String::new();
    let mut i = 0;
    while i < text.len() {
        if !is_ident_start(text[i]) {
            i += 1;
            continue;
        }
        let start = i;
        while i < text.len() && is_ident_cont(text[i]) {
            i += 1;
        }
        let tok = &text[start..i];
        if tok.len() < 2 {
            continue;
        }
        low.clear();
        low.extend(tok.iter().map(|b| b.to_ascii_lowercase() as char));
        emit(&low);

        // Parts between `_` or `(?<=[a-z0-9])(?=[A-Z])`.
        let part = |from: usize, to: usize, emit: &mut dyn FnMut(&str)| {
            if to - from > 2 && to - from < low.len() {
                emit(&low[from..to]);
            }
        };
        let mut from = 0;
        for j in 0..tok.len() {
            if tok[j] == b'_' {
                part(from, j, &mut emit);
                from = j + 1;
            } else if j > from
                && tok[j].is_ascii_uppercase()
                && (tok[j - 1].is_ascii_lowercase() || tok[j - 1].is_ascii_digit())
            {
                part(from, j, &mut emit);
                from = j;
            }
        }
        part(from, tok.len(), &mut emit);
    }
}

pub fn tokenize(text: &[u8]) -> Vec<String> {
    let mut out = Vec::new();
    for_each_term(text, |t| out.push(t.to_owned()));
    out
}

pub type Postings = HashMap<String, Vec<(usize, usize)>>;

/// `query._chunk_term_counts`.
fn term_counts(text: &[u8], qualname: &[u8], name: &[u8]) -> HashMap<String, usize> {
    let mut counts: HashMap<String, usize> = HashMap::new();
    let mut add = |term: &str, n: usize| match counts.get_mut(term) {
        Some(c) => *c += n,
        None => {
            counts.insert(term.to_owned(), n);
        }
    };
    for_each_term(text, |t| add(t, 1));
    for_each_term(qualname, |t| add(t, 3));
    if let [b] = name {
        if is_ident_start(*b) {
            add((b.to_ascii_lowercase() as char).encode_utf8(&mut [0; 4]), 3);
        }
    }
    counts
}

/// (postings, document lengths). The three slices are parallel.
pub fn bm25_postings(
    texts: &[Vec<u8>],
    qualnames: &[Vec<u8>],
    names: &[Vec<u8>],
) -> (Postings, Vec<usize>) {
    let per_doc: Vec<HashMap<String, usize>> = texts
        .par_iter()
        .zip(qualnames)
        .zip(names)
        .map(|((text, qualname), name)| term_counts(text, qualname, name))
        .collect();

    let mut postings = Postings::new();
    let mut lengths = Vec::with_capacity(per_doc.len());
    for (i, counts) in per_doc.into_iter().enumerate() {
        lengths.push(counts.values().sum::<usize>().max(1));
        for (term, n) in counts {
            postings.entry(term).or_default().push((i, n));
        }
    }
    (postings, lengths)
}

/// The text of bm25.jsonl. Terms are ASCII identifiers, so nothing needs escaping.
pub fn bm25_jsonl(postings: &Postings) -> Vec<u8> {
    let mut terms: Vec<_> = postings.iter().collect();
    terms.sort_unstable_by_key(|(term, _)| *term);
    let mut out = Vec::new();
    for (term, docs) in terms {
        let _ = write!(out, "{{\"t\": \"{term}\", \"p\": [");
        for (i, (doc, n)) in docs.iter().enumerate() {
            let sep = if i > 0 { ", " } else { "" };
            let _ = write!(out, "{sep}[{doc}, {n}]");
        }
        out.extend_from_slice(b"]}\n");
    }
    out
}

/// `security.HIDDEN_UNICODE_RE`.
#[inline]
pub fn is_hidden_char(c: char) -> bool {
    matches!(
        c,
        '\u{061c}'
            | '\u{200b}'..='\u{200f}'
            | '\u{202a}'..='\u{202e}'
            | '\u{2060}'..='\u{2064}'
            | '\u{2066}'..='\u{2069}'
            | '\u{feff}'
    )
}

/// Hidden characters in UTF-8 text, which may carry encoded surrogates.
pub fn count_hidden_unicode(text: &[u8]) -> usize {
    if text.is_ascii() {
        return 0;
    }
    text.utf8_chunks()
        .flat_map(|chunk| chunk.valid().chars())
        .filter(|&c| is_hidden_char(c))
        .count()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::env;

    fn fixture(name: &str) -> PathBuf {
        let dir = env::temp_dir().join(format!("r2g-rust-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn scans_files_with_sha256_and_sorted_paths() {
        let dir = fixture("scan");
        fs::create_dir_all(dir.join("src")).unwrap();
        fs::write(dir.join("src/a.py"), "print(1)\n").unwrap();
        fs::write(dir.join("README.md"), "# hi\n").unwrap();

        let files = scan_workspace(&dir);
        assert_eq!(files.len(), 2);
        assert_eq!(files[0].path, "README.md");
        assert_eq!(files[1].path, "src/a.py");
        assert_eq!(files[1].sha256.len(), 64);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn walk_ignores_ignore_files() {
        let dir = fixture("walk");
        fs::write(dir.join(".ignore"), "*.py\n").unwrap();
        fs::write(dir.join("a.py"), "x = 1\n").unwrap();
        let (files, errors, _) = walk_files(&dir, HashSet::new());
        assert_eq!((files.len(), errors), (2, 0));
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn walk_counts_what_it_cannot_list() {
        let dir = fixture("walk_missing");
        let (files, errors, _) = walk_files(&dir.join("missing"), HashSet::new());
        assert!(files.is_empty());
        assert_eq!(errors, 1);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn inspecting_headers_does_not_hash() {
        let dir = fixture("inspect");
        let path = dir.join("a.py");
        fs::write(&path, "x = 1\n").unwrap();
        let header = inspect_single_file(&path, 100, true, 0);
        assert_eq!((header.status, header.size), (0, 6));
        assert!(header.sha256.is_empty() && header.bytes.is_none());
        let whole = inspect_single_file(&path, 100, true, 100);
        assert_eq!((whole.lines, whole.sha256.len()), (2, 64));
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn tokenize_matches_python_subtokens() {
        assert_eq!(
            tokenize(b"getUserById snake_case_fn a1B2 __init__ a"),
            [
                "getuserbyid",
                "get",
                "user",
                "snake_case_fn",
                "snake",
                "case",
                "a1b2",
                "__init__",
                "init"
            ]
        );
    }

    #[test]
    fn hidden_unicode_counts_correctly() {
        assert_eq!(count_hidden_unicode(b"hello world"), 0);
        assert_eq!(count_hidden_unicode("a\u{200b}b\u{feff}c".as_bytes()), 2);
        // A lone surrogate between them.
        assert_eq!(
            count_hidden_unicode(b"\xe2\x80\x8b\xed\xa0\x80\xe2\x80\x8b"),
            2
        );
    }
}
