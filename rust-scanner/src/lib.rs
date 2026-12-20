pub mod core;
mod export;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};
use pyo3::PyTypeInfo;
use std::borrow::Cow;
use std::collections::HashMap;
use std::ffi::OsString;
use std::path::PathBuf;

/// A str's UTF-8, with lone surrogates encoded rather than rejected: Python
/// strings decoded with `surrogateescape` carry them.
fn utf8<'a>(s: &'a Bound<'_, PyString>) -> PyResult<Cow<'a, [u8]>> {
    match s.to_str() {
        Ok(t) => Ok(Cow::Borrowed(t.as_bytes())),
        Err(_) => {
            // The built-in `str.encode`, not `s.encode`: a str subclass's own
            // `encode` could hand back bytes of some other text.
            let py = s.py();
            let encode = PyString::type_object(py).getattr("encode")?;
            let encoded = encode.call1((s, "utf-8", "surrogatepass"))?;
            Ok(Cow::Owned(encoded.cast::<PyBytes>()?.as_bytes().to_vec()))
        }
    }
}

fn utf8_all(strings: &[Bound<'_, PyString>]) -> PyResult<Vec<Vec<u8>>> {
    strings
        .iter()
        .map(|s| utf8(s).map(Cow::into_owned))
        .collect()
}

// Paths are `PathBuf` arguments and `OsString` results: those round-trip
// undecodable names, where `String` would mangle them.
#[pyfunction]
#[allow(clippy::type_complexity)]
fn inspect_files(
    py: Python<'_>,
    paths: Vec<PathBuf>,
    max_file_bytes: i128,
    chunk_large_files: bool,
    read_max_bytes: u64,
) -> Vec<(u8, u64, usize, String, Option<Py<PyBytes>>)> {
    let results = py.detach(|| {
        core::inspect_files_batch(&paths, max_file_bytes, chunk_large_files, read_max_bytes)
    });
    results
        .into_iter()
        .map(|r| {
            let py_bytes = r.bytes.map(|b| PyBytes::new(py, &b).unbind());
            (r.status, r.size, r.lines, r.sha256, py_bytes)
        })
        .collect()
}

#[pyfunction]
fn hash_files(py: Python<'_>, paths: Vec<PathBuf>) -> Vec<Option<(u64, usize, String)>> {
    py.detach(|| core::hash_files_batch(&paths))
}

#[pyfunction]
fn read_files_bytes(py: Python<'_>, paths: Vec<PathBuf>) -> Vec<Option<Py<PyBytes>>> {
    let raw = py.detach(|| core::read_files_bytes_batch(&paths));
    raw.into_iter()
        .map(|opt| opt.map(|b| PyBytes::new(py, &b).unbind()))
        .collect()
}

#[pyfunction]
fn walk_files_counted(
    py: Python<'_>,
    root: PathBuf,
    skip_dirs: Vec<OsString>,
) -> (Vec<OsString>, usize) {
    py.detach(|| core::walk_files(&root, skip_dirs.into_iter().collect()))
}

#[pyfunction]
fn tokenize(text: &Bound<'_, PyString>) -> PyResult<Vec<String>> {
    Ok(core::tokenize(&utf8(text)?))
}

#[pyfunction]
#[allow(clippy::type_complexity)]
fn build_bm25(
    py: Python<'_>,
    texts: Vec<Bound<'_, PyString>>,
    qualnames: Vec<Bound<'_, PyString>>,
    names: Vec<Bound<'_, PyString>>,
    default_avg_len: f64,
) -> PyResult<(
    HashMap<String, usize>,
    core::Postings,
    Vec<usize>,
    f64,
)> {
    if texts.len() != qualnames.len() || texts.len() != names.len() {
        return Err(PyValueError::new_err(
            "texts, qualnames and names must be the same length",
        ));
    }
    let (texts, qualnames, names) = (utf8_all(&texts)?, utf8_all(&qualnames)?, utf8_all(&names)?);
    let (postings, lengths) = py.detach(|| core::bm25_postings(&texts, &qualnames, &names));
    let df = postings.iter().map(|(t, p)| (t.clone(), p.len())).collect();
    let avgdl = if lengths.is_empty() {
        default_avg_len
    } else {
        lengths.iter().sum::<usize>() as f64 / lengths.len() as f64
    };
    Ok((df, postings, lengths, avgdl))
}

#[pyfunction]
fn count_hidden_unicode(text: &Bound<'_, PyString>) -> PyResult<usize> {
    Ok(core::count_hidden_unicode(&utf8(text)?))
}

/// The text of `export.write_jsonl` for these rows, or None to leave it to Python.
#[pyfunction]
fn jsonl_lines<'py>(py: Python<'py>, rows: &Bound<'py, PyList>) -> Option<Bound<'py, PyBytes>> {
    let out = export::jsonl(rows).ok()?;
    Some(PyBytes::new(py, &out))
}

/// The text of `export.write_cypher`, or None to leave it to Python.
#[pyfunction]
fn cypher<'py>(
    py: Python<'py>,
    nodes: &Bound<'py, PyDict>,
    edges: &Bound<'py, PyList>,
) -> Option<Bound<'py, PyBytes>> {
    let out = export::cypher(nodes, edges).ok()?;
    Some(PyBytes::new(py, &out))
}

/// (key declarations, graph body) of `export.write_graphml`, or None to leave
/// it to Python.
#[pyfunction]
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
fn graphml<'py>(
    py: Python<'py>,
    nodes: &Bound<'py, PyDict>,
    edges: &Bound<'py, PyList>,
    labels: &Bound<'py, PyDict>,
    sizes: &Bound<'py, PyDict>,
    pos: &Bound<'py, PyDict>,
    colours: &Bound<'py, PyDict>,
    other_colour: &str,
) -> Option<(Bound<'py, PyBytes>, Bound<'py, PyBytes>)> {
    let (keys, body) =
        export::graphml(nodes, edges, labels, sizes, pos, colours, other_colour).ok()?;
    Some((PyBytes::new(py, &keys), PyBytes::new(py, &body)))
}

/// (document lengths, text of bm25.jsonl) for `query.write_bm25`, or None to
/// leave it to Python.
/// Chunk text the native BM25 exporter will hold at once (64 MiB).
const BM25_NATIVE_BYTES: usize = 64 * 1024 * 1024;

#[pyfunction]
fn bm25_lines<'py>(
    py: Python<'py>,
    chunks: &Bound<'py, PyList>,
) -> PyResult<Option<(Vec<usize>, Bound<'py, PyBytes>)>> {
    let mut fields: [Vec<Vec<u8>>; 3] = Default::default();
    let mut held = 0usize;
    for c in chunks.iter() {
        let Ok(c) = c.cast_exact::<PyDict>() else {
            return Ok(None);
        };
        for (column, key) in fields.iter_mut().zip(["text", "qualname", "name"]) {
            let value = c.get_item(PyString::intern(py, key))?;
            let bytes = match value {
                Some(v) if !v.is_none() => match v.cast_exact::<PyString>() {
                    Ok(s) => utf8(s)?.into_owned(),
                    Err(_) => return Ok(None),
                },
                _ => Vec::new(),
            };
            held += bytes.len();
            // Every field is copied and kept until the postings are rendered, a
            // second copy of the chunk text beside Python's; past this much the
            // one-document-at-a-time Python writer is the cheaper path.
            if held > BM25_NATIVE_BYTES {
                return Ok(None);
            }
            column.push(bytes);
        }
    }
    let [texts, qualnames, names] = fields;
    let (lengths, out) = py.detach(|| {
        let (postings, lengths) = core::bm25_postings(&texts, &qualnames, &names);
        (lengths, core::bm25_jsonl(&postings))
    });
    Ok(Some((lengths, PyBytes::new(py, &out))))
}

#[pymodule]
fn _rust(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(inspect_files, m)?)?;
    m.add_function(wrap_pyfunction!(hash_files, m)?)?;
    m.add_function(wrap_pyfunction!(read_files_bytes, m)?)?;
    m.add_function(wrap_pyfunction!(walk_files_counted, m)?)?;
    m.add_function(wrap_pyfunction!(tokenize, m)?)?;
    m.add_function(wrap_pyfunction!(build_bm25, m)?)?;
    m.add_function(wrap_pyfunction!(count_hidden_unicode, m)?)?;
    m.add_function(wrap_pyfunction!(jsonl_lines, m)?)?;
    m.add_function(wrap_pyfunction!(cypher, m)?)?;
    m.add_function(wrap_pyfunction!(graphml, m)?)?;
    m.add_function(wrap_pyfunction!(bm25_lines, m)?)?;
    Ok(())
}
