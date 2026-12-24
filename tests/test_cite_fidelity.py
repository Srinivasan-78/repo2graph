"""A chunk must not cite a line range it does not contain.

`[cite: path:start-end]` is the promise the README leads with: an agent uses it
to go and check the answer, so a range that does not describe the text beside it
is worse than no citation at all.

A symbol longer than `chunks.MAX_CHARS` is split into parts, and every part was
emitted carrying the *parent symbol's* whole range. So `jsonable_encoder`, 243
lines of FastAPI, became three chunks all citing `encoders.py:102-344`, two of
which begin somewhere in the middle of the body with no `def` line in sight.
When BM25 preferred part two -- which it does, because a slice of a long body
matches ordinary English words -- the pack said "lines 102-344" and showed the
middle of the function.

The file-residual path in the same module already computes a per-slice
`span_start`/`span_end`; only the symbol path inherited the parent's.

These tests assert the invariant directly: for every chunk, the first real line
of text is the source line at `start_line`, and parts tile their symbol in order
without overlapping.
"""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest

from repo2graph.chunks import MAX_CHARS, build_chunks
from repo2graph.graph import build

# A function long enough to split into several parts: each statement line is
# padded so the body passes MAX_CHARS without needing hundreds of lines.
_PAD = "x" * 90
_BODY = "\n".join(f"    v{i} = {i}  # {_PAD}" for i in range(140))
LONG_PY = f'''def long_function(a, b, c):
    """A docstring."""
{_BODY}
    return a


def after_it():
    return 1
'''


def _first_code_line(text: str) -> str:
    """The first line of a chunk's text that is not a generated `#` header."""
    for line in text.split("\n"):
        if line.startswith("#") or not line.strip():
            continue
        return line
    return ""


def _chunks_for(tmp_path: Path, name: str, source: str) -> tuple[list[dict], list[str]]:
    (tmp_path / name).write_text(source, encoding="utf8")
    g = build(tmp_path, git_history=0)
    chunks = list(build_chunks(g, tmp_path))
    lines = source.split("\n")
    return chunks, lines


def test_long_symbol_actually_splits(tmp_path: Path) -> None:
    """Guard the fixture: if it stopped splitting, the tests below prove nothing."""
    assert len(_BODY) > MAX_CHARS
    chunks, _ = _chunks_for(tmp_path, "m.py", LONG_PY)
    parts = [c for c in chunks if c.get("qualname") == "long_function"]
    assert len(parts) > 1, f"expected a split symbol, got {len(parts)} chunk(s)"


def test_every_chunk_starts_at_the_line_it_cites(tmp_path: Path) -> None:
    """start_line must name the line the chunk's text actually begins on."""
    chunks, lines = _chunks_for(tmp_path, "m.py", LONG_PY)
    offenders = []
    for c in chunks:
        first = _first_code_line(c["text"])
        if not first:
            continue
        cited = lines[c["start_line"] - 1] if c["start_line"] - 1 < len(lines) else "<past EOF>"
        if first.rstrip("\r") != cited.rstrip("\r"):
            offenders.append(
                f"{c['id']} cites {c['path']}:{c['start_line']}-{c['end_line']}\n"
                f"      text begins: {first!r}\n"
                f"      line {c['start_line']}:   {cited!r}"
            )
    assert not offenders, "chunks citing a line they do not begin on:\n  " + "\n  ".join(offenders)


def test_split_parts_tile_their_symbol_in_order(tmp_path: Path) -> None:
    """Parts must be contiguous, ordered, and inside the parent's range."""
    chunks, _ = _chunks_for(tmp_path, "m.py", LONG_PY)
    parts = [c for c in chunks if c.get("qualname") == "long_function"]
    parts.sort(key=lambda c: c["id"])
    assert len(parts) > 1

    first, last = parts[0], parts[-1]
    assert first["start_line"] == 1, "the first part must start where the symbol does"
    assert last["end_line"] >= last["start_line"]

    for earlier, later in itertools.pairwise(parts):
        assert earlier["end_line"] <= earlier["end_line"]
        assert later["start_line"] > earlier["start_line"], "parts must advance"
        assert later["start_line"] <= earlier["end_line"] + 1, "parts must not skip lines"
        assert later["end_line"] >= later["start_line"]


def test_a_short_symbol_keeps_its_full_range(tmp_path: Path) -> None:
    """The unsplit path must be untouched: one chunk, the symbol's own range."""
    chunks, _ = _chunks_for(tmp_path, "m.py", LONG_PY)
    short = [c for c in chunks if c.get("qualname") == "after_it"]
    assert len(short) == 1
    assert _first_code_line(short[0]["text"]) == "def after_it():"


# --------------------------------------------------------------------------
# The same invariant one level up: `repo_read` is the tool an agent uses to go
# and check a citation, so it has to serve the line it says it is serving.
#
# The chunk records were already correct here -- `_chunk_body_lines` derived the
# header length by subtracting the citation range from the line count, and every
# non-final part of a split chunk ends with its last body line's newline, so
# `split("\n")` produced one extra empty element and the window started one line
# late. `repo_read(path, 1, 3)` answered with lines 2-4 under a citation that
# said 1-3, silently dropping the `def`. Only `_aux`'s reader was wrong, which is
# why the chunk-level tests above could not see it.
# --------------------------------------------------------------------------


def _read_index(tmp_path: Path, name: str, source: str):
    """Build `source` into a real on-disk index and open it."""
    from conftest import build_mini_index

    from repo2graph.query import Index

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / name).write_text(source, encoding="utf8", newline="\n")
    return Index(build_mini_index(repo, tmp_path / "idx"))


def _served_lines(out: str) -> list[str]:
    """The source lines `tool_repo_read` returned, without its citation header."""
    return [ln for ln in out.split("\n") if ln.strip() and not ln.startswith(("###", "_note"))]


def test_repo_read_serves_the_lines_it_cites_across_a_split_symbol(tmp_path: Path) -> None:
    """Every single-line read must return that exact source line."""
    from repo2graph.mcp.retrieval import tool_repo_read

    index = _read_index(tmp_path, "m.py", LONG_PY)
    source = LONG_PY.split("\n")

    parts = [c for c in index.chunks if c.get("qualname") == "long_function"]
    assert len(parts) > 1, "fixture must split, or this proves nothing"

    offenders = []
    # Across part boundaries, not just inside the first part: the shift grew by
    # one line per part, so part one hid it least.
    for lineno in (1, 2, 3, 20, 60, 90, 120, len(source) - 3):
        want = source[lineno - 1]
        if not want.strip():
            continue
        got = _served_lines(tool_repo_read(index, "m.py", lineno, lineno, context=0))
        if not got or got[0].rstrip("\r") != want.rstrip("\r"):
            offenders.append(
                f"line {lineno}: asked for {want!r}, got {(got[0] if got else None)!r}"
            )
    assert not offenders, "repo_read served lines it did not cite:\n  " + "\n  ".join(offenders)


def test_repo_read_keeps_the_def_line_of_a_split_symbol(tmp_path: Path) -> None:
    """The reported symptom, pinned on its own: line 1 is the `def`."""
    from repo2graph.mcp.retrieval import tool_repo_read

    index = _read_index(tmp_path, "m.py", LONG_PY)
    got = _served_lines(tool_repo_read(index, "m.py", 1, 3, context=0))
    assert got[0] == "def long_function(a, b, c):"


LONG_TS = (
    "class C {\n"
    + "\n".join(f"  m{i}() {{ return {i} /* {_PAD} */ }}" for i in range(80))
    + "\n}\n"
)


# An explicit id: the default would be the whole fixture source, which turns a
# one-line failure into a screenful.
@pytest.mark.parametrize("name,source", [("m.ts", LONG_TS)], ids=["typescript-class"])
def test_cite_fidelity_holds_for_other_languages(tmp_path: Path, name: str, source: str) -> None:
    """The invariant is about chunking, not about Python."""
    chunks, lines = _chunks_for(tmp_path, name, source)
    for c in chunks:
        first = _first_code_line(c["text"])
        if not first:
            continue
        cited = lines[c["start_line"] - 1] if c["start_line"] - 1 < len(lines) else "<past EOF>"
        assert first.rstrip("\r") == cited.rstrip("\r"), (
            f"{c['id']} cites {c['path']}:{c['start_line']} but begins {first!r}"
        )


# --------------------------------------------------------------------------
# The pack itself: what an agent reads under `### [cite: p:a-b]` must be lines
# a..b. Two leaks broke it: a decorated method's `# decorated by:` header stayed
# in the body, and a file's leftover text read as contiguous lines under a cite
# that spanned the symbols cut out of it.
# --------------------------------------------------------------------------

_MIXED_PY = '''"""Environment helpers for the checkout flow."""
import os

CHECKOUT_LIMIT = 1


class Checkout:
    """Checkout flow."""

    @property
    def total(self):
        """Checkout total."""
        return CHECKOUT_LIMIT


def checkout_helper():
    return os.getcwd()


CHECKOUT_TAIL = "checkout end of file text"
'''


def test_every_pack_block_shows_the_lines_it_cites(tmp_path: Path) -> None:
    import re

    index = _read_index(tmp_path, "env.py", _MIXED_PY)
    source = _MIXED_PY.split("\n")
    pack = index.pack_context("checkout total helper environment tail", k=8)["markdown"]
    blocks = re.findall(r"### \[cite: env\.py:(\d+)-(\d+)\][^\n]*\n(.*?)(?=\n### |\Z)", pack, re.S)
    assert len(blocks) >= 2, pack
    for a, b, body in blocks:
        cited = source[int(a) - 1 : int(b)]
        shown = [ln for ln in body.rstrip("\n").split("\n") if ln.strip()]
        assert not any(ln.startswith("# decorated by") for ln in shown), body
        pos = 0
        for ln in shown:
            if ln.startswith("... (lines "):
                continue
            assert ln in cited[pos:], f"{ln!r} not in env.py:{a}-{b} in order\n{body}"
            pos = cited.index(ln, pos) + 1


def test_a_cp1252_file_is_quoted_as_written(tmp_path: Path) -> None:
    from repo2graph.chunks import _decode_source

    raw = 'def f():\n    return "naïve €"\n'.encode("cp1252")
    assert _decode_source(raw) == 'def f():\n    return "naïve €"\n'
    assert _decode_source("ü ok".encode()) == "ü ok"  # UTF-8 still wins
    # UTF-8 with one stray byte keeps its UTF-8 text rather than turning to mojibake.
    assert _decode_source("é ok \xff".encode()[:-2] + b"\xff").startswith("é ok")


def test_a_function_on_a_minified_line_is_one_chunk_not_hundreds(tmp_path: Path) -> None:
    chunks, _ = _chunks_for(tmp_path, "big.js", "var a=1;" * 20000 + "function bigfn(){return a}")
    mine = [c for c in chunks if c.get("qualname") == "bigfn"]
    assert len(mine) == 1 and "function bigfn" in mine[0]["text"]


def test_repo_read_serves_module_lines_between_cut_symbols(tmp_path: Path) -> None:
    """flask: `repo_read app.py 1-10` refused, the cut markers miscounting the residual."""
    from repo2graph.mcp.retrieval import tool_repo_read

    index = _read_index(tmp_path, "env.py", _MIXED_PY)
    got = _served_lines(tool_repo_read(index, "env.py", 1, 4, context=0))
    assert got[:2] == ['"""Environment helpers for the checkout flow."""', "import os"], got
    tail = _served_lines(tool_repo_read(index, "env.py", 20, 20, context=0))
    assert tail == ['CHECKOUT_TAIL = "checkout end of file text"'], tail


def test_a_short_name_on_a_minified_line_matches_whole_words_only(tmp_path: Path) -> None:
    src = "".join(f"function f{i}(a){{return a+{i}}}" for i in range(400))
    chunks, _ = _chunks_for(tmp_path, "b.js", src)
    assert len([c for c in chunks if c.get("qualname") == "f1"]) == 1


def test_repo_read_serves_a_residual_split_into_parts(tmp_path: Path) -> None:
    """flask `cli.py` 1-15: every residual part but the last kept its final newline,
    which counted as one more line, so the part was refused."""
    from repo2graph.mcp.retrieval import tool_repo_read

    consts = "\n".join(f"CONST_{i} = 'value number {i} {_PAD}'" for i in range(120))
    source = f"import os\n{consts}\n\n\ndef tail():\n    return os.sep\n"
    index = _read_index(tmp_path, "big.py", source)
    parts = [c for c in index.chunks if c.get("type") == "file_residual"]
    assert len(parts) > 1, "fixture must split, or this proves nothing"
    want = source.split("\n")
    for lineno in (1, 2, 40, 80, 121):
        got = _served_lines(tool_repo_read(index, "big.py", lineno, lineno, context=0))
        assert got == [want[lineno - 1]], (lineno, got)


def test_a_crlf_file_chunk_has_no_stray_carriage_returns(tmp_path: Path) -> None:
    (tmp_path / "notes.md").write_bytes(b"# Notes\r\n\r\nfirst line\r\nsecond line\r\n")
    chunks = list(build_chunks(build(tmp_path, git_history=0), tmp_path))
    assert chunks and not any("\r" in c["text"] for c in chunks)


def test_a_cut_repo_read_cites_only_the_lines_it_shows(tmp_path: Path) -> None:
    import re

    from repo2graph.mcp.retrieval import tool_repo_read

    body = "\n".join(f"    v{i} = {i}  # {_PAD}" for i in range(400))
    source = f"def long_function():\n{body}\n    return 0\n"
    index = _read_index(tmp_path, "m.py", source)
    out = tool_repo_read(index, "m.py", 1, 402, context=0)
    assert "truncated" in out, "fixture must hit the ceiling, or this proves nothing"
    last = list(re.finditer(r"### \[cite: m\.py:(\d+)-(\d+)\]\n\n", out))[-1]
    shown = out[last.end() :].rstrip("\n").split("\n")
    assert int(last[2]) - int(last[1]) + 1 == len(shown)
    assert shown == source.split("\n")[int(last[1]) - 1 : int(last[2])]
