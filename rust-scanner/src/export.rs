//! Native renderers for the artifacts `repo2graph/export.py` writes.
//!
//! The Python writers are the specification and the output here is byte for byte
//! theirs. Anything whose Python rendering is not reproduced exactly (a subclass
//! of a built-in, an unknown type, a lone surrogate) is `Unsupported`, and the
//! caller renders that file or batch in Python instead.
//!
//! No Python code runs while a dict is being walked: only exact built-in types
//! are read, so nothing can mutate it mid-iteration.

use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};
use std::collections::HashMap;
use std::io::Write;

/// Rendering this value is left to Python.
pub struct Unsupported;

impl From<PyErr> for Unsupported {
    fn from(_: PyErr) -> Self {
        Unsupported
    }
}

type Res<T = ()> = Result<T, Unsupported>;
type Obj<'py> = Bound<'py, PyAny>;

/// Past this, Python may raise RecursionError or find a cycle; let it.
const MAX_DEPTH: usize = 64;
const HEX: &[u8; 16] = b"0123456789abcdef";

fn text<'a>(v: &'a Obj<'_>) -> Res<&'a str> {
    let s = v.cast_exact::<PyString>().map_err(|_| Unsupported)?;
    Ok(s.to_str()?)
}

fn get<'py>(d: &Bound<'py, PyDict>, key: &Bound<'py, PyString>) -> Res<Obj<'py>> {
    d.get_item(key)?.ok_or(Unsupported)
}

// --- JSON -------------------------------------------------------------------

#[derive(Clone, Copy, PartialEq)]
enum Json {
    /// `json.dumps(v)`
    Ascii,
    /// `json.dumps(v, ensure_ascii=False)` as `write_jsonl` post-processes it:
    /// U+2028, U+2029 and `security.HIDDEN_UNICODE_RE` become `\uXXXX`.
    Jsonl,
}

const fn json_special(jsonl: bool) -> [bool; 256] {
    let mut t = [false; 256];
    let mut i = 0;
    while i < 256 {
        t[i] = i < 0x20 || i == b'"' as usize || i == b'\\' as usize;
        if !jsonl && i >= 0x7f {
            t[i] = true;
        }
        i += 1;
    }
    if jsonl {
        // The lead bytes of every character that is escaped.
        t[0xd8] = true;
        t[0xe2] = true;
        t[0xef] = true;
    }
    t
}

static SPECIAL_ASCII: [bool; 256] = json_special(false);
static SPECIAL_JSONL: [bool; 256] = json_special(true);

fn push_u16(out: &mut Vec<u8>, u: u16) {
    out.extend_from_slice(&[
        b'\\',
        b'u',
        HEX[(u >> 12) as usize],
        HEX[(u >> 8 & 15) as usize],
        HEX[(u >> 4 & 15) as usize],
        HEX[(u & 15) as usize],
    ]);
}

fn json_str(out: &mut Vec<u8>, s: &str, mode: Json) {
    let special = match mode {
        Json::Ascii => &SPECIAL_ASCII,
        Json::Jsonl => &SPECIAL_JSONL,
    };
    let b = s.as_bytes();
    out.push(b'"');
    let mut start = 0;
    let mut i = 0;
    while i < b.len() {
        if !special[b[i] as usize] {
            i += 1;
            continue;
        }
        let ch = s[i..].chars().next().expect("i is a char boundary");
        let len = ch.len_utf8();
        if mode == Json::Jsonl
            && len > 1
            && !matches!(ch, '\u{2028}' | '\u{2029}')
            && !crate::core::is_hidden_char(ch)
        {
            i += len;
            continue;
        }
        out.extend_from_slice(&b[start..i]);
        match ch {
            '"' => out.extend_from_slice(b"\\\""),
            '\\' => out.extend_from_slice(b"\\\\"),
            '\n' => out.extend_from_slice(b"\\n"),
            '\r' => out.extend_from_slice(b"\\r"),
            '\t' => out.extend_from_slice(b"\\t"),
            '\u{8}' => out.extend_from_slice(b"\\b"),
            '\u{c}' => out.extend_from_slice(b"\\f"),
            _ => {
                for u in ch.encode_utf16(&mut [0; 2]) {
                    push_u16(out, *u);
                }
            }
        }
        i += len;
        start = i;
    }
    out.extend_from_slice(&b[start..]);
    out.push(b'"');
}

/// An exact int or float, as `repr` spells it.
fn number(out: &mut Vec<u8>, v: &Obj<'_>) -> Res {
    if v.is_exact_instance_of::<PyInt>() {
        if let Ok(i) = v.extract::<i64>() {
            let _ = write!(out, "{i}");
            return Ok(());
        }
    } else if !v.is_exact_instance_of::<PyFloat>() {
        return Err(Unsupported);
    }
    out.extend_from_slice(v.repr()?.to_str()?.as_bytes());
    Ok(())
}

fn json_value(out: &mut Vec<u8>, v: &Obj<'_>, mode: Json, depth: usize) -> Res {
    if depth > MAX_DEPTH {
        return Err(Unsupported);
    }
    if let Ok(s) = v.cast_exact::<PyString>() {
        json_str(out, s.to_str()?, mode);
    } else if v.is_none() {
        out.extend_from_slice(b"null");
    } else if let Ok(b) = v.cast_exact::<PyBool>() {
        out.extend_from_slice(if b.is_true() { b"true" } else { b"false" });
    } else if let Ok(f) = v.cast_exact::<PyFloat>() {
        let x = f.value();
        if x.is_finite() {
            number(out, v)?;
        } else if x.is_nan() {
            out.extend_from_slice(b"NaN");
        } else {
            out.extend_from_slice(if x > 0.0 { b"Infinity" } else { b"-Infinity" });
        }
    } else if let Ok(d) = v.cast_exact::<PyDict>() {
        json_dict(out, d, mode, depth)?;
    } else if let Ok(l) = v.cast_exact::<PyList>() {
        json_seq(out, l.iter(), mode, depth)?;
    } else if let Ok(t) = v.cast_exact::<PyTuple>() {
        json_seq(out, t.iter(), mode, depth)?;
    } else {
        number(out, v)?;
    }
    Ok(())
}

fn json_dict(out: &mut Vec<u8>, d: &Bound<'_, PyDict>, mode: Json, depth: usize) -> Res {
    out.push(b'{');
    for (i, (k, v)) in d.iter().enumerate() {
        if i > 0 {
            out.extend_from_slice(b", ");
        }
        json_str(out, text(&k)?, mode);
        out.extend_from_slice(b": ");
        json_value(out, &v, mode, depth + 1)?;
    }
    out.push(b'}');
    Ok(())
}

fn json_seq<'py>(
    out: &mut Vec<u8>,
    items: impl Iterator<Item = Obj<'py>>,
    mode: Json,
    depth: usize,
) -> Res {
    out.push(b'[');
    for (i, v) in items.enumerate() {
        if i > 0 {
            out.extend_from_slice(b", ");
        }
        json_value(out, &v, mode, depth + 1)?;
    }
    out.push(b']');
    Ok(())
}

/// `export.write_jsonl`'s line for each row.
pub fn jsonl(rows: &Bound<'_, PyList>) -> Res<Vec<u8>> {
    let mut out = Vec::new();
    for row in rows.iter() {
        json_value(&mut out, &row, Json::Jsonl, 0)?;
        out.push(b'\n');
    }
    Ok(out)
}

// --- Cypher -----------------------------------------------------------------

fn cy_label(out: &mut Vec<u8>, label: &str) -> Res {
    let b = label.as_bytes();
    let ok = b
        .first()
        .is_some_and(|c| c.is_ascii_alphabetic() || *c == b'_')
        && b.iter().all(|c| c.is_ascii_alphanumeric() || *c == b'_');
    if !ok {
        return Err(Unsupported); // Python raises the ValueError
    }
    out.push(b'`');
    out.extend_from_slice(b);
    out.push(b'`');
    Ok(())
}

fn cy_value(out: &mut Vec<u8>, v: &Obj<'_>) -> Res {
    if v.is_none()
        || v.is_exact_instance_of::<PyDict>()
        || v.is_exact_instance_of::<PyList>()
        || v.is_exact_instance_of::<PyTuple>()
    {
        let mut inner = Vec::new();
        json_value(&mut inner, v, Json::Ascii, 0)?;
        let inner = String::from_utf8(inner).map_err(|_| Unsupported)?;
        json_str(out, &inner, Json::Ascii);
        return Ok(());
    }
    json_value(out, v, Json::Ascii, 0)
}

/// `` `k`: v, `k`: v `` for every item whose key is not in `skip`.
fn cy_props(out: &mut Vec<u8>, d: &Bound<'_, PyDict>, skip: &[&str]) -> Res<usize> {
    let mut n = 0;
    for (k, v) in d.iter() {
        let k = text(&k)?;
        if skip.contains(&k) {
            continue;
        }
        if n > 0 {
            out.extend_from_slice(b", ");
        }
        out.push(b'`');
        out.extend_from_slice(k.replace('`', "``").as_bytes());
        out.extend_from_slice(b"`: ");
        cy_value(out, &v)?;
        n += 1;
    }
    Ok(n)
}

/// `export.write_cypher`'s whole file.
pub fn cypher(nodes: &Bound<'_, PyDict>, edges: &Bound<'_, PyList>) -> Res<Vec<u8>> {
    let py = nodes.py();
    let (k_type, k_src, k_dst) = (
        PyString::intern(py, "type"),
        PyString::intern(py, "src"),
        PyString::intern(py, "dst"),
    );
    let mut out = Vec::new();
    out.extend_from_slice(
        b"CREATE CONSTRAINT r2g_id IF NOT EXISTS FOR (n:R2G) REQUIRE n.id IS UNIQUE;\n",
    );
    for (nid, n) in nodes.iter() {
        let n = n.cast_exact::<PyDict>().map_err(|_| Unsupported)?;
        let ty = get(n, &k_type)?;
        let ty = text(&ty)?;
        if !ty.is_ascii() || ty.is_empty() {
            return Err(Unsupported);
        }
        let label = ty[..1].to_ascii_uppercase() + &ty[1..].to_ascii_lowercase();
        out.extend_from_slice(b"MERGE (n:R2G:");
        cy_label(&mut out, &label)?;
        out.extend_from_slice(b" {id: ");
        json_str(&mut out, text(&nid)?, Json::Ascii);
        out.extend_from_slice(b"}) SET n += {");
        cy_props(&mut out, n, &["type"])?;
        out.extend_from_slice(b"};\n");
    }
    for e in edges.iter() {
        let e = e.cast_exact::<PyDict>().map_err(|_| Unsupported)?;
        out.extend_from_slice(b"MATCH (a:R2G {id: ");
        cy_value(&mut out, &get(e, &k_src)?)?;
        out.extend_from_slice(b"}), (b:R2G {id: ");
        cy_value(&mut out, &get(e, &k_dst)?)?;
        out.extend_from_slice(b"}) MERGE (a)-[:");
        cy_label(&mut out, text(&get(e, &k_type)?)?)?;
        let before_props = out.len();
        out.extend_from_slice(b" {");
        if cy_props(&mut out, e, &["src", "dst", "type"])? > 0 {
            out.push(b'}');
        } else {
            out.truncate(before_props);
        }
        out.extend_from_slice(b"]->(b);\n");
    }
    Ok(out)
}

// --- GraphML ----------------------------------------------------------------

/// `_xml_text`/`_xml_attr`, through `_xml_safe` first when `safe`.
fn xml(out: &mut Vec<u8>, s: &str, attr: bool, safe: bool) {
    let b = s.as_bytes();
    let mut start = 0;
    let mut i = 0;
    while i < b.len() {
        let (len, to): (usize, &[u8]) = match b[i] {
            b'&' => (1, b"&amp;"),
            b'<' => (1, b"&lt;"),
            b'>' => (1, b"&gt;"),
            b'"' if attr => (1, b"&quot;"),
            b'\r' if attr => (1, b"&#13;"),
            b'\n' if attr => (1, b"&#10;"),
            b'\t' if attr => (1, b"&#09;"),
            b'\t' | b'\n' | b'\r' => (0, b""),
            0..=0x1f if safe => (1, b""),
            // U+FFFE and U+FFFF, then the same pair on every other plane.
            0xef if safe && b[i + 1] == 0xbf && b[i + 2] >= 0xbe => (3, b""),
            0xf0.. if safe && b[i + 1] & 0xf == 0xf && b[i + 2] == 0xbf && b[i + 3] >= 0xbe => {
                (4, b"")
            }
            _ => (0, b""),
        };
        if len == 0 {
            i += 1;
            continue;
        }
        out.extend_from_slice(&b[start..i]);
        out.extend_from_slice(to);
        i += len;
        start = i;
    }
    out.extend_from_slice(&b[start..]);
}

const EDGE_GRAPHICS: &[u8] = br##"      <data key="d_edgegraphics">
        <y:PolyLineEdge>
          <y:LineStyle color="#a5adba" type="line" width="1.0" />
          <y:Arrows source="none" target="standard" />
          <y:BendStyle smoothed="false" />
        </y:PolyLineEdge>
      </data>
    </edge>
"##;

const NODE_GRAPHICS_TAIL: &[u8] =
    br##"          <y:BorderStyle color="#4a4f57" type="line" width="1.0" />
          <y:NodeLabel alignment="center" fontSize="11" textColor="#1c2330" visible="true""##;

/// The `<key>` declarations, one per (scope, attribute) in first-seen order.
#[derive(Default)]
struct Keys {
    ids: [HashMap<String, usize>; 2],
    lines: Vec<u8>,
}

#[derive(Clone, Copy)]
enum Scope {
    Node = 0,
    Edge = 1,
}

impl Keys {
    fn id(&mut self, scope: Scope, name: &str, value: &Obj<'_>) -> usize {
        if let Some(id) = self.ids[scope as usize].get(name) {
            return *id;
        }
        let id = self.ids[0].len() + self.ids[1].len();
        self.ids[scope as usize].insert(name.to_owned(), id);
        let kind = match scope {
            Scope::Node => "node",
            Scope::Edge => "edge",
        };
        let ty = if value.is_exact_instance_of::<PyBool>() {
            "boolean"
        } else if value.is_exact_instance_of::<PyInt>() {
            "long"
        } else if value.is_exact_instance_of::<PyFloat>() {
            "double"
        } else {
            "string"
        };
        let _ = write!(
            self.lines,
            "  <key id=\"d{id}\" for=\"{kind}\" attr.name=\""
        );
        xml(&mut self.lines, name, true, false);
        let _ = writeln!(self.lines, "\" attr.type=\"{ty}\" />");
        id
    }

    /// The `<data>` lines of one node or edge.
    fn data(
        &mut self,
        out: &mut Vec<u8>,
        scope: Scope,
        d: &Bound<'_, PyDict>,
        skip: &[&str],
    ) -> Res {
        for (k, v) in d.iter() {
            let name = text(&k)?;
            if v.is_none() || skip.contains(&name) {
                continue;
            }
            let id = self.id(scope, name, &v);
            let _ = write!(out, "      <data key=\"d{id}\"");
            let open = out.len();
            out.push(b'>');
            if let Ok(s) = v.cast_exact::<PyString>() {
                xml(out, s.to_str()?, false, true);
            } else if let Ok(b) = v.cast_exact::<PyBool>() {
                out.extend_from_slice(if b.is_true() { b"true" } else { b"false" });
            } else if v.is_exact_instance_of::<PyInt>() || v.is_exact_instance_of::<PyFloat>() {
                number(out, &v)?;
            } else {
                let mut inner = Vec::new();
                json_value(&mut inner, &v, Json::Ascii, 0)?;
                let inner = std::str::from_utf8(&inner).map_err(|_| Unsupported)?;
                xml(out, inner, false, true);
            }
            if out.len() == open + 1 {
                out.truncate(open);
                out.extend_from_slice(b" />\n");
            } else {
                out.extend_from_slice(b"</data>\n");
            }
        }
        Ok(())
    }
}

fn pair(d: &Bound<'_, PyDict>, key: &Obj<'_>) -> Res<(f64, f64)> {
    let v = d.get_item(key)?.ok_or(Unsupported)?;
    let t = v.cast_exact::<PyTuple>().map_err(|_| Unsupported)?;
    if t.len() != 2 {
        return Err(Unsupported);
    }
    let (a, b) = (t.get_item(0)?, t.get_item(1)?);
    let a = a.cast_exact::<PyFloat>().map_err(|_| Unsupported)?.value();
    let b = b.cast_exact::<PyFloat>().map_err(|_| Unsupported)?.value();
    if !a.is_finite() || !b.is_finite() {
        return Err(Unsupported);
    }
    Ok((a, b))
}

/// `export.write_graphml`'s key declarations and graph body.
pub fn graphml(
    nodes: &Bound<'_, PyDict>,
    edges: &Bound<'_, PyList>,
    labels: &Bound<'_, PyDict>,
    sizes: &Bound<'_, PyDict>,
    pos: &Bound<'_, PyDict>,
    colours: &Bound<'_, PyDict>,
    other_colour: &str,
) -> Res<(Vec<u8>, Vec<u8>)> {
    let py = nodes.py();
    let (k_type, k_src, k_dst) = (
        PyString::intern(py, "type"),
        PyString::intern(py, "src"),
        PyString::intern(py, "dst"),
    );
    let mut keys = Keys::default();
    keys.lines.extend_from_slice(
        b"  <key id=\"d_nodegraphics\" for=\"node\" yfiles.type=\"nodegraphics\" />\n\
          \x20 <key id=\"d_edgegraphics\" for=\"edge\" yfiles.type=\"edgegraphics\" />\n",
    );
    let mut out = Vec::new();
    for (nid, n) in nodes.iter() {
        let n = n.cast_exact::<PyDict>().map_err(|_| Unsupported)?;
        // An exact str first: a str subclass with its own __hash__ would run
        // Python code from inside the dict lookups below before being rejected.
        let nid_text = text(&nid)?;
        let (x, y) = pair(pos, &nid)?;
        let (w, h) = pair(sizes, &nid)?;
        let label = labels.get_item(&nid)?.ok_or(Unsupported)?;
        let ty = match n.get_item(&k_type)? {
            Some(t) if !t.is_none() => Some(t),
            _ => None,
        };
        let ty = ty.as_ref().map(text).transpose()?.unwrap_or("");
        let colour = colours.get_item(ty)?;
        let colour = colour
            .as_ref()
            .map(text)
            .transpose()?
            .unwrap_or(other_colour);

        out.extend_from_slice(b"    <node id=\"");
        xml(&mut out, nid_text, true, true);
        out.extend_from_slice(b"\">\n");
        keys.data(&mut out, Scope::Node, n, &[])?;
        out.extend_from_slice(b"      <data key=\"d_nodegraphics\">\n        <y:ShapeNode>\n");
        let _ = writeln!(
            out,
            "          <y:Geometry x=\"{:.2}\" y=\"{:.2}\" width=\"{w:.2}\" height=\"{h:.2}\" />",
            x - w / 2.0,
            y - h / 2.0
        );
        out.extend_from_slice(b"          <y:Fill color=\"");
        xml(&mut out, colour, true, false);
        out.extend_from_slice(b"\" transparent=\"false\" />\n");
        out.extend_from_slice(NODE_GRAPHICS_TAIL);
        let open = out.len();
        out.push(b'>');
        xml(&mut out, text(&label)?, false, true);
        if out.len() == open + 1 {
            out.truncate(open);
            out.extend_from_slice(b" />\n");
        } else {
            out.extend_from_slice(b"</y:NodeLabel>\n");
        }
        let shape = if ty == "symbol" {
            "ellipse"
        } else {
            "roundrectangle"
        };
        let _ = writeln!(out, "          <y:Shape type=\"{shape}\" />");
        out.extend_from_slice(b"        </y:ShapeNode>\n      </data>\n    </node>\n");
    }
    for e in edges.iter() {
        let e = e.cast_exact::<PyDict>().map_err(|_| Unsupported)?;
        out.extend_from_slice(b"    <edge source=\"");
        xml(&mut out, text(&get(e, &k_src)?)?, true, true);
        out.extend_from_slice(b"\" target=\"");
        xml(&mut out, text(&get(e, &k_dst)?)?, true, true);
        out.extend_from_slice(b"\">\n");
        keys.data(&mut out, Scope::Edge, e, &["src", "dst"])?;
        out.extend_from_slice(EDGE_GRAPHICS);
    }
    Ok((keys.lines, out))
}
