"""Parity and integration tests for the optional native Rust core (`repo2graph._rust`)."""

from __future__ import annotations

import dataclasses
import hashlib
import os
import random
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from repo2graph._native import get_rust_core
from repo2graph.chunks import iter_chunks
from repo2graph.discovery import (
    _inspect_candidates_python,
    _inspect_candidates_rust,
    _walk_files,
    discover,
)
from repo2graph.doctor import check_rust_core
from repo2graph.export import dump_all
from repo2graph.graph import build
from repo2graph.parse import BuildConfig
from repo2graph.query import Index, tokenize
from repo2graph.security import count_hidden_unicode


def test_doctor_reports_rust_core_ok() -> None:
    res = check_rust_core()
    assert res.status == "ok"
    assert res.name == "Rust Core"


def test_tokenize_parity_with_and_without_rust(monkeypatch: pytest.MonkeyPatch) -> None:
    if get_rust_core() is None:
        pytest.skip("native _rust extension not built")
    samples = [
        "getUserById snake_case_fn a1B2 x _private __dunder__ camelCaseHTMLParser",
        "def foo_bar(baz: int) -> str: return 'hello'\n",
        "non_ascii_café_ident a b _ ab",
        "",
    ]
    for s in samples:
        rust_tokens = tokenize(s)
        monkeypatch.setenv("REPO2GRAPH_NO_RUST", "1")
        py_tokens = tokenize(s)
        monkeypatch.delenv("REPO2GRAPH_NO_RUST", raising=False)
        assert rust_tokens == py_tokens


def test_count_hidden_unicode_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    if get_rust_core() is None:
        pytest.skip("native _rust extension not built")
    samples = [
        "plain ascii text 123",
        "café naïve résumé",
        "a\u200bb\u202ec\ufeffd\u061ce",
        "",
    ]
    for s in samples:
        rust_cnt = count_hidden_unicode(s)
        monkeypatch.setenv("REPO2GRAPH_NO_RUST", "1")
        py_cnt = count_hidden_unicode(s)
        monkeypatch.delenv("REPO2GRAPH_NO_RUST", raising=False)
        assert rust_cnt == py_cnt


def test_discovery_and_incremental_build_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if get_rust_core() is None:
        pytest.skip("native _rust extension not built")

    (tmp_path / "a.py").write_text("def alpha():\n    return 1\n", encoding="utf8")
    (tmp_path / "b.py").write_text(
        "from a import alpha\ndef beta():\n    return alpha()\n", encoding="utf8"
    )
    (tmp_path / "bin.dat").write_bytes(b"\x00\x01\x02\x03")
    (tmp_path / "utf8bom.txt").write_bytes(b"\xef\xbb\xbfhello\n")
    (tmp_path / "lfs.bin").write_bytes(
        b"version https://git-lfs.github.com/spec/v1\noid sha256:0000\nsize 10\n"
    )
    (tmp_path / "big.py").write_text("x = 1\n" * 500, encoding="utf8")

    cfg = BuildConfig(max_file_bytes=200)
    rust_stats: dict[str, int] = {
        "skipped_dotfile": 0,
        "skipped_vendor": 0,
        "skipped_too_large": 0,
        "skipped_secret": 0,
        "skipped_binary": 0,
        "skipped_lfs": 0,
    }
    rust_files = [rel for rel, _ in discover(tmp_path, stats=rust_stats, config=cfg)]

    monkeypatch.setenv("REPO2GRAPH_NO_RUST", "1")
    py_stats: dict[str, int] = {
        "skipped_dotfile": 0,
        "skipped_vendor": 0,
        "skipped_too_large": 0,
        "skipped_secret": 0,
        "skipped_binary": 0,
        "skipped_lfs": 0,
    }
    py_files = [rel for rel, _ in discover(tmp_path, stats=py_stats, config=cfg)]
    monkeypatch.delenv("REPO2GRAPH_NO_RUST", raising=False)

    assert rust_files == py_files
    assert rust_stats == py_stats

    g1 = build(tmp_path, jobs=1)
    g2 = build(tmp_path, jobs=1, cache=g1.parse_cache)
    assert g2.incremental == {"cached": len(g1.parse_cache), "reparsed": 0}
    assert set(g1.nodes) == set(g2.nodes)
    assert g1.file_hashes == g2.file_hashes


def test_bm25_parity_and_sqlite_materialisation_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    if get_rust_core() is None:
        pytest.skip("native _rust extension not built")

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "service.py").write_text(
        "class OrderService:\n    def calculate_total(self, x):\n        return x + 1\n",
        encoding="utf8",
    )
    out = tmp_path / "out"
    g = build(repo, jobs=1)
    dump_all(g, iter_chunks(g), out, {"jsonl", "chunks"})

    # Remove precomputed bm25 so Index._build_bm25() runs
    for p in (out / "agent" / "bm25.jsonl", out / "agent" / "bm25.meta.json"):
        if p.exists():
            p.unlink()

    idx_rust = Index(out)
    rust_scores = idx_rust.score("calculate_total")

    monkeypatch.setenv("REPO2GRAPH_NO_RUST", "1")
    idx_py = Index(out)
    py_scores = idx_py.score("calculate_total")
    monkeypatch.delenv("REPO2GRAPH_NO_RUST", raising=False)

    assert idx_rust.lengths == idx_py.lengths
    assert idx_rust.avgdl == pytest.approx(idx_py.avgdl)
    assert dict(idx_rust.df) == dict(idx_py.df)
    assert rust_scores == py_scores

    # Verify PERF-06 diagnostic warning when SqliteGraphStore materialises
    from repo2graph.store import open_graph_store

    store = open_graph_store(out, kind="sqlite")
    assert store is not None
    idx_sql = Index(out, store=store)
    _ = idx_sql.nodes
    captured = capsys.readouterr()
    assert "materialising sqlite-backed graph into memory" in captured.err


def test_chunks_and_lazy_version_parity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import repo2graph

    assert isinstance(repo2graph.__version__, str) and repo2graph.__version__

    if get_rust_core() is None:
        pytest.skip("native _rust extension not built")

    (tmp_path / "m1.py").write_text("def foo():\n    return 1\n", encoding="utf8")
    (tmp_path / "m2.py").write_text("def bar():\n    return 2\n", encoding="utf8")
    g = build(tmp_path, jobs=1)
    rust_chunks = list(iter_chunks(g))
    monkeypatch.setenv("REPO2GRAPH_NO_RUST", "1")
    py_chunks = list(iter_chunks(g))
    monkeypatch.delenv("REPO2GRAPH_NO_RUST", raising=False)
    assert rust_chunks == py_chunks


# --- differential tests: the native core and the Python fallback must agree ---

needs_native = pytest.mark.skipif(
    get_rust_core() is None, reason="native _rust extension not built"
)

ODD_TEXTS = [
    "",
    "_",
    "a",
    "9abc a_ _a A1b2C3 HTTPServer2Go __init__ ABC_def",
    "café_ident 漢字abc \U0001f600def ſist Kelvin",
    "crlf_one\r\ncrlf_two\r\n",
    "lone\ud800surrogate\udcffhere ​\ud800​",
    "﻿bom_at_start",
    " line_sep para_sep\x85next\x00nul",
    "x" * 300_000 + "_" + "y" * 300_000 + " tail_word",
    "camelCase_" * 20_000,
]


def _both(monkeypatch: pytest.MonkeyPatch, call: Callable[[], Any]) -> tuple[Any, Any]:
    """`call()` through the native core, then in Python."""
    native = call()
    with monkeypatch.context() as m:
        m.setenv("REPO2GRAPH_NO_RUST", "1")
        return native, call()


def _symlink(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except OSError as e:
        pytest.skip(f"cannot create symlinks here: {e}")


@needs_native
@pytest.mark.parametrize("text", ODD_TEXTS, ids=range(len(ODD_TEXTS)))
def test_odd_text_is_tokenized_and_scanned_alike(
    monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    native, pure = _both(monkeypatch, lambda: (tokenize(text), count_hidden_unicode(text)))
    assert native == pure


@needs_native
def test_random_text_is_tokenized_and_scanned_alike(monkeypatch: pytest.MonkeyPatch) -> None:
    rng = random.Random(7)
    alphabet = "aAbBzZ09__ .\né؜ ​‮⁥⁩﻿𐃿\U0001f600"
    texts = ["".join(rng.choices(alphabet, k=200)) for _ in range(300)]
    native, pure = _both(
        monkeypatch, lambda: [(tokenize(t), count_hidden_unicode(t)) for t in texts]
    )
    assert native == pure


@needs_native
def test_hidden_unicode_agrees_on_every_code_point(monkeypatch: pytest.MonkeyPatch) -> None:
    def counts() -> list[int]:
        return [
            count_hidden_unicode("".join(map(chr, range(i, i + 16)))) for i in range(0, 0x11000, 16)
        ]

    native, pure = _both(monkeypatch, counts)
    assert native == pure


@needs_native
def test_an_index_with_surrogates_in_its_chunks_agrees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.py").write_text("def alpha():\n    return 1\n", encoding="utf8")
    out = tmp_path / "out"
    g = build(tmp_path, jobs=1)
    dump_all(g, iter_chunks(g), out, {"jsonl", "chunks"})
    idx = Index(out)
    idx.chunks = [
        {"id": "a", "text": "alpha \udcff beta", "qualname": "x.T", "name": "T"},
        {"id": "b", "text": None, "qualname": None, "name": "_"},
        {"id": "c", "text": "alpha alphaBeta", "name": "é"},
        {"id": "d"},
    ]

    def index() -> tuple[Any, ...]:
        idx._build_bm25()
        return dict(idx.df), dict(idx.postings), idx.lengths, idx.avgdl

    native, pure = _both(monkeypatch, index)
    assert native == pure


@needs_native
def test_bm25_lists_of_different_lengths_are_an_ordinary_error() -> None:
    rust = get_rust_core()
    assert rust is not None
    with pytest.raises(ValueError, match="same length"):
        rust.build_bm25(["a", "b"], ["a"], ["a", "b"], 1.0)


@needs_native
def test_walk_agrees_where_ignore_files_and_nested_repos_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for rel in (
        "a.py",
        "b.gen.py",
        ".hidden/c.py",
        "sub/d.py",
        "vendor/skipped.py",
        "nested/.git/HEAD",
        "nested/in_submodule.py",
        "sub/nested2/.git",
        "sub/nested2/in_worktree.py",
    ):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x = 1\n", encoding="utf8")
    for name in (".ignore", ".gitignore", ".rgignore", "sub/.ignore"):
        (tmp_path / name).write_text("*.gen.py\nd.py\na.py\n", encoding="utf8")

    native, pure = _both(monkeypatch, lambda: sorted(_walk_files(tmp_path, ["vendor"])))
    assert native == pure
    assert tmp_path / "a.py" in native
    assert _both(monkeypatch, lambda: _walk_files(tmp_path / "missing")) == ([], [])
    assert _both(monkeypatch, lambda: _walk_files(tmp_path / "a.py")) == ([], [])


@needs_native
def test_walk_and_discovery_agree_on_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "a.py").write_text("x = 1\n", encoding="utf8")
    _symlink(tmp_path / "file_link.py", tmp_path / "real" / "a.py")
    _symlink(tmp_path / "dir_link", tmp_path / "real")
    _symlink(tmp_path / "broken.py", tmp_path / "gone.py")
    _symlink(tmp_path / "id_rsa", tmp_path / "real" / "a.py")

    native, pure = _both(monkeypatch, lambda: sorted(_walk_files(tmp_path)))
    assert native == pure

    def found() -> tuple[list[str], dict[str, Any]]:
        stats: dict[str, Any] = defaultdict(int)
        return [rel for rel, _ in discover(tmp_path, stats=stats)], dict(stats)

    native, pure = _both(monkeypatch, found)
    assert native == pure
    assert native[0] == ["real/a.py"]


def _headers() -> list[bytes]:
    rng = random.Random(2)
    boms = [
        b"\xef\xbb\xbf",
        b"\xff\xfe\x00\x00",
        b"\x00\x00\xfe\xff",
        b"\xff\xfe",
        b"\xfe\xff",
        b"",
    ]
    tails = [
        b"",
        b"\0",
        b"a\0",
        b"a\0b\0",
        b"\0a\0b",
        b"a\0b",
        b"\x00\xd8",
        b"\xd8\x00",
        b"a\0\0\0",
        b"\0\0\0a",
        b"\xff\xff\xff\xff",
        b"caf\xc3\xa9",
        b"caf\xe9\0",
        "漢".encode() * 2000,  # cut mid-character at 4096
        "漢\U0001f600".encode("utf-16-le") * 2000,
        b"x" * 5000 + b"\0",
        b"one\r\ntwo\r\n",
    ]
    out = [bom + tail for bom in boms for tail in tails]
    out += [rng.choice(boms) + rng.randbytes(rng.randrange(12)) for _ in range(400)]
    lfs = b"version https://git-lfs.github.com/spec/v1"
    out += [lfs + b"\n", lfs + b"\r\n", lfs + b"\r", lfs + b"\n" + b"x" * 600, lfs + b"\n\0"]
    return out


@needs_native
@pytest.mark.parametrize("config", [BuildConfig(), BuildConfig(max_file_bytes=64)], ids=["", "cap"])
def test_headers_are_judged_alike(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: BuildConfig
) -> None:
    candidates = []
    for i, header in enumerate(_headers()):
        path = tmp_path / f"f{i:04}.txt"
        path.write_bytes(header)
        candidates.append((path.name, path))
    candidates.append(("directory", tmp_path))
    candidates.append(("missing", tmp_path / "missing"))
    rust = get_rust_core()
    keys = ("skipped_too_large", "skipped_lfs", "skipped_binary", "skipped_unreadable")
    for large in (True, False):
        cfg = dataclasses.replace(config, chunk_large_files=large)
        native_stats: dict[str, Any] = dict.fromkeys(keys, 0)
        pure_stats: dict[str, Any] = dict.fromkeys(keys, 0)
        native = list(_inspect_candidates_rust(rust, candidates, cfg, native_stats))
        pure = list(_inspect_candidates_python(candidates, cfg, pure_stats))
        assert native == pure
        assert native_stats == pure_stats


@needs_native
@pytest.mark.parametrize("cap", [-1, 0, 2**70])
def test_any_integer_file_size_cap_is_accepted(tmp_path: Path, cap: int) -> None:
    rust = get_rust_core()
    assert rust is not None
    (tmp_path / "a.py").write_bytes(b"x = 1\n")
    status = rust.inspect_files([str(tmp_path / "a.py")], cap, False, 0)[0][0]
    assert status == (0 if cap > 6 else 3)


@needs_native
def test_inspecting_headers_neither_hashes_nor_returns_the_file(tmp_path: Path) -> None:
    rust = get_rust_core()
    assert rust is not None
    path = tmp_path / "a.py"
    path.write_bytes(b"x = 1\n")
    assert rust.inspect_files([str(path)], 100, True, 0) == [(0, 6, 0, "", None)]
    digest = hashlib.sha256(b"x = 1\n").hexdigest()
    assert rust.inspect_files([str(path)], 100, True, 6) == [(0, 6, 2, digest, b"x = 1\n")]
    assert rust.inspect_files([str(tmp_path), str(path) + "x"], 100, True, 0) == [
        (2, 0, 0, "", None),
        (1, 0, 0, "", None),
    ]


@needs_native
def test_files_are_hashed_and_read_exactly(tmp_path: Path) -> None:
    rust = get_rust_core()
    assert rust is not None
    blobs = [
        b"",
        b"\n",
        b"one\r\ntwo\r\n",
        b"\xef\xbb\xbfbom\n",
        b"\xff\xfea\0\n\0",
        b"\n" * 65536 + b"x" * 65536 + b"\n",
        b"z" * 1_000_003,
    ]
    paths = []
    for i, blob in enumerate(blobs):
        path = tmp_path / f"café \U0001f600 {i}.bin"
        path.write_bytes(blob)
        paths.append(str(path))
    bad = [str(tmp_path), str(tmp_path / "missing")]
    assert rust.hash_files(paths + bad) == [
        *((len(b), b.count(b"\n") + 1, hashlib.sha256(b).hexdigest()) for b in blobs),
        None,
        None,
    ]
    assert rust.read_files_bytes(paths + bad) == [*blobs, None, None]


@needs_native
@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="no O_NOFOLLOW on this platform")
def test_a_symlinked_file_is_neither_hashed_nor_read(tmp_path: Path) -> None:
    rust = get_rust_core()
    assert rust is not None
    (tmp_path / "secret").write_text("s", encoding="utf8")
    _symlink(tmp_path / "link.py", tmp_path / "secret")
    link = [str(tmp_path / "link.py")]
    assert rust.hash_files(link) == [None]
    assert rust.read_files_bytes(link) == [None]
    assert rust.inspect_files(link, 100, True, 100)[0][0] == 2


@needs_native
def test_a_symlink_past_the_long_path_limit_is_not_a_regular_file(tmp_path: Path) -> None:
    rust = get_rust_core()
    assert rust is not None
    deep = tmp_path.joinpath(*["d" * 100] * 3)
    raw = ("\\\\?\\" if os.name == "nt" else "") + str(deep)
    os.makedirs(raw)
    with open(os.path.join(raw, "a.py"), "wb") as fh:
        fh.write(b"x = 1\n")
    assert rust.inspect_files([str(deep / "a.py")], 100, True, 0)[0][0] == 0
    assert rust.read_files_bytes([str(deep / "a.py")]) == [b"x = 1\n"]
    try:
        os.symlink(os.path.join(raw, "a.py"), os.path.join(raw, "link.py"))
    except OSError as e:
        pytest.skip(f"cannot create symlinks here: {e}")
    assert rust.inspect_files([str(deep / "link.py")], 100, True, 0)[0][0] == 2


@needs_native
def test_builds_of_oddly_encoded_files_agree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, raw in {
        "bom.py": b"\xef\xbb\xbfdef bom():\n    return 1\n",
        "crlf.py": b"def crlf():\r\n    return bom()\r\n",
        "utf16.py": "def wide():\n    return 1\n".encode("utf-16"),
        "latin.py": b"# caf\xe9\ndef latin():\n    return 'na\xefve'\n",
        "empty.py": b"",
        "huge_line.py": b"X = '" + b"a" * 200_000 + b"'\n",
        "notes.ipynb": b'{"cells": [{"cell_type": "code", "source": ["x = 1"]}]}',
        "hidden.py": "def hidden():\n    return '​‮'\n".encode(),
    }.items():
        (tmp_path / name).write_bytes(raw)

    def run() -> tuple[Any, ...]:
        g = build(tmp_path, jobs=1)
        again = build(tmp_path, jobs=1, cache=g.parse_cache)
        return g.nodes, g.edges, g.file_hashes, list(iter_chunks(g)), again.nodes, again.incremental

    native, pure = _both(monkeypatch, run)
    assert native == pure
