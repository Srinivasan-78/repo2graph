import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from repo2graph import parse as parse_mod
from repo2graph.chunks import _lines, build_chunks
from repo2graph.graph import build
from repo2graph.parse import parse_source


@pytest.fixture(autouse=True)
def _reset_cpp_probe_cache():
    """`_cpp_available()` memoizes a successful probe for the life of the
    process (issue #239), so a test that let the real probe through would
    otherwise decide how many times the *next* test sees `cpp --version`.
    Every test in this file starts from an unprobed state."""
    parse_mod._cpp_available_cache = None
    yield
    parse_mod._cpp_available_cache = None


_REAL_RUN_CPP = parse_mod._run_cpp


@pytest.fixture(autouse=True)
def _preprocess_via_subprocess_run(monkeypatch):
    """The tests below script cpp by patching `subprocess.run`. `_run_cpp`
    streams through Popen instead, so route it through `run` here, keeping
    its contract (None when over the limit). `_run_cpp` itself is exercised
    against a real cpp at the end of this file."""

    def via_run(source, limit, timeout=parse_mod.CPP_TIMEOUT):
        out = subprocess.run(
            ["cpp", "-w", "-P", "-undef", "-"],
            input=source,
            capture_output=True,
            timeout=timeout,
        )
        data = out.stdout
        return out.returncode, (None if len(data) > limit else data)

    monkeypatch.setattr(parse_mod, "_run_cpp", via_run)


def test_cpp_parse_pass_1():
    # Simple #define handled fine by tree-sitter (0 errors)
    source = b"#define FOO 1\nint main() { return FOO; }"
    pf = parse_source(source, "c", filepath=Path("test.c"))
    assert pf.parse_errors == 0
    assert not pf.used_cpp


@patch("subprocess.run")
def test_cpp_parse_pass_2(mock_run):
    # A macro that tree-sitter cannot handle produces an ERROR node
    # e.g., an unclosed bracket or weird token in macro
    source = b"#define MACRO { error \nint main() MACRO }"

    # Mock subprocess.run to first succeed for 'cpp --version', then for 'cpp -w ...'
    def mock_run_impl(cmd, **kwargs):
        if "--version" in cmd:
            return MagicMock(returncode=0)
        else:
            return MagicMock(returncode=0, stdout=b"int main() { return 0; }")

    mock_run.side_effect = mock_run_impl

    pf = parse_source(source, "c", filepath="test.c")
    # used_cpp records that the preprocessed parse was cleaner. cpp citation accuracy
    # stopped adopting that tree, so parse_errors may still be Pass 1's
    # count; the flag itself is unchanged.
    assert pf.used_cpp
    assert mock_run.call_count == 2


@patch("subprocess.run")
def test_cpp_parse_pass_2_non_ascii_output(mock_run):
    # raw UTF-8 bytes handling: cpp's stdout can contain raw UTF-8 bytes (e.g. a Unicode string
    # literal or non-ASCII comment preserved by -P). Previously `subprocess.run`
    # was called with text=True, which decodes using the platform locale (cp1252
    # on Windows) and raises UnicodeDecodeError on bytes like b"\xc3\xa9" (an
    # UTF-8 encoded "e"). With text=True removed, subprocess.run always
    # returns bytes here, so decoding never happens and the crash cannot occur.
    source = b"#define MACRO { error \nint main() MACRO }"
    non_ascii_stdout = b'int main() { char *s = "caf\xc3\xa9"; return 0; }'

    def mock_run_impl(cmd, **kwargs):
        if "--version" in cmd:
            return MagicMock(returncode=0)
        return MagicMock(returncode=0, stdout=non_ascii_stdout)

    mock_run.side_effect = mock_run_impl

    pf = parse_source(source, "c", filepath="test.c")

    assert pf.used_cpp
    assert mock_run.call_count == 2


@patch("subprocess.run")
def test_cpp_parse_cpp_unavailable(mock_run):
    source = b"#define MACRO { error \nint main() MACRO }"

    # Mock subprocess.run to raise FileNotFoundError for cpp
    mock_run.side_effect = FileNotFoundError

    pf = parse_source(source, "c", filepath="test.c")
    # Should fall back to Pass 1 result silently
    assert pf.parse_errors > 0
    assert not pf.used_cpp


@patch("subprocess.run")
def test_cpp_parse_cpp_too_large(mock_run, capsys):
    source = b"#define MACRO { error \nint main() MACRO }"

    def mock_run_impl(cmd, **kwargs):
        if "--version" in cmd:
            return MagicMock(returncode=0)
        else:
            # Return output larger than 2x original size
            return MagicMock(returncode=0, stdout=b"int main() { return 0; } " * 10)

    mock_run.side_effect = mock_run_impl

    pf = parse_source(source, "c", filepath="test.c")

    # Should skip cpp and use Pass 1
    assert pf.parse_errors > 0
    assert not pf.used_cpp
    assert "is too large, skipping" in capsys.readouterr().err


# X-macro at file scope that tree-sitter cannot parse (ERROR on the later
# `int`), plus comment lines cpp -P strips. After expansion the function sits
# at preprocessed rows 2-4; those same row numbers in the *original* file are
# the DECLARE / blank / FOREACH lines — not `real_fn`. Restoring
# `source = cpp_bytes` without translating rows fails the slice assertions.
_MACRO_C = """\
#define FOREACH_ITEM(X) X(a) X(b) X(c)
#define DECLARE(x) int x;

FOREACH_ITEM(DECLARE)

/* padding comment 1 */
/* padding comment 2 */
/* padding comment 3 */
/* padding comment 4 */
/* padding comment 5 */

int real_fn(void) {
    return 0x126;
}
"""


def _require_working_cpp(path: Path) -> None:
    """Skip unless this machine can actually run the fallback on `path`.

    `shutil.which("cpp") is not None` is not that condition and was the reason
    this test flaked: on macOS `/usr/bin/cpp` always exists (it shells out to
    the Xcode toolchain), and the two spawns `parse_source` makes -- the
    `cpp --version` probe on a 5s timeout, then `cpp -w -P -undef` on a 10s one
    -- can each fail or time out on a loaded runner. Both failures are
    swallowed into `used_cpp=False`, so the assertion below reported "cpp citation accuracy
    regressed" for an environment that simply could not preprocess. One macOS
    cell failed on a commit touching neither parse.py nor the test, while the
    other two Python versions on the same image passed, and a plain re-run went
    green.

    Running the real argv here rather than probing `--version` means the skip
    covers the preprocessor invocation the parser makes, not a cheaper proxy
    for it. What the test still asserts, whenever cpp works, is unchanged.
    """
    if shutil.which("cpp") is None:
        pytest.skip("cpp preprocessor not available")
    try:
        probe = subprocess.run(
            ["cpp", "-w", "-P", "-undef", str(path)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        pytest.skip(f"cpp on PATH but not usable here: {exc}")
    if probe.returncode != 0:
        pytest.skip(f"cpp exited {probe.returncode} on the fixture")
    # parse_source discards output over 2x the input; a cpp that ignores -P and
    # emits line markers can cross that, and then the fallback never engages.
    if len(probe.stdout) > 2 * len(_MACRO_C.encode("utf8")):
        pytest.skip("cpp output exceeds the size parse_source will accept")


def test_cpp_fallback_line_numbers_match_original(tmp_path):
    """Verify used_cpp=True must still cite the on-disk file, not cpp -P rows."""
    path = tmp_path / "macro.c"
    path.write_text(_MACRO_C, encoding="utf8")
    _require_working_cpp(path)

    orig_lines = _lines(_MACRO_C)
    # Fixture is a detector only if the preprocessed span (rows 2-4) is not
    # the function in the original file. Hand-counted, not from parse_source.
    trap = "\n".join(orig_lines[1:4])
    assert "real_fn" not in trap
    assert "0x126" not in trap

    pf = parse_source(path.read_bytes(), "c", filepath=path)
    assert pf.used_cpp
    real = next(s for s in pf.symbols if s.name == "real_fn")
    assert 1 <= real.start_line <= real.end_line <= len(orig_lines)
    claimed = "\n".join(orig_lines[real.start_line - 1 : real.end_line])
    assert "int real_fn" in claimed
    assert "0x126" in claimed
    assert "int a; int b; int c;" not in claimed

    g = build(tmp_path)
    assert g.stats.get("cpp_fallback_files", 0) >= 1
    node = next(n for n in g.nodes.values() if n.get("name") == "real_fn")
    node_claimed = "\n".join(orig_lines[node["start_line"] - 1 : node["end_line"]])
    assert "int real_fn" in node_claimed
    assert "0x126" in node_claimed

    chunk = next(c for c in build_chunks(g) if c["name"] == "real_fn")
    assert chunk["start_line"] == node["start_line"]
    assert chunk["end_line"] == node["end_line"]
    assert "int real_fn" in chunk["text"]
    assert "0x126" in chunk["text"]


# ==========================================================================
# Issues #239 / #240 -- the cost and the stdin handle of the cpp fallback
# ==========================================================================

# Pass 1 leaves an ERROR node on this, which is what arms the macro-aware
# retry. Every file below is a copy of it, so each one reaches the probe.
_ERRORING_C = b"#define MACRO { error \nint main() MACRO }"


def _cpp_calls(mock_run):
    """(version-probe argv list, preprocess argv list) out of a patched run."""
    argvs = [call.args[0] for call in mock_run.call_args_list]
    return (
        [a for a in argvs if "--version" in a],
        [a for a in argvs if "--version" not in a],
    )


@patch("subprocess.run")
def test_the_cpp_version_probe_runs_once_across_many_erroring_files(mock_run):
    """#239: `cpp --version` answers the same thing for the life of the
    process, so a macro-heavy tree must not pay a second spawn per file. The
    count asserted is a hand-derived literal -- one probe, one preprocess per
    file -- not a number the parser computed."""

    def mock_run_impl(cmd, **kwargs):
        if "--version" in cmd:
            return MagicMock(returncode=0)
        return MagicMock(returncode=0, stdout=b"int main() { return 0; }")

    mock_run.side_effect = mock_run_impl

    for name in ("a.c", "b.c", "c.cpp", "d.h"):
        parse_source(_ERRORING_C, "c", filepath=name)

    probes, preprocesses = _cpp_calls(mock_run)
    assert len(probes) == 1, probes
    assert len(preprocesses) == 4, preprocesses


@patch("subprocess.run")
def test_a_failed_probe_is_retried_rather_than_cached(mock_run):
    """#239: only a *successful* probe is memoized, exactly as
    fetch._git_version does it. A transient fd-exhaustion or fork failure must
    not disable the cpp fallback for the rest of the process's life -- which is
    precisely what functools.lru_cache would do here."""
    attempts = []

    def mock_run_impl(cmd, **kwargs):
        if "--version" in cmd:
            attempts.append(cmd)
            if len(attempts) == 1:
                raise OSError("fork: Resource temporarily unavailable")
            return MagicMock(returncode=0)
        return MagicMock(returncode=0, stdout=b"int main() { return 0; }")

    mock_run.side_effect = mock_run_impl

    first = parse_source(_ERRORING_C, "c", filepath="a.c")
    assert not first.used_cpp  # the probe failed, so no preprocess was run
    assert _cpp_calls(mock_run)[1] == []

    second = parse_source(_ERRORING_C, "c", filepath="b.c")
    assert second.used_cpp
    probes, preprocesses = _cpp_calls(mock_run)
    assert len(probes) == 2, probes
    assert len(preprocesses) == 1, preprocesses


@patch("subprocess.run")
def test_both_cpp_invocations_close_stdin(mock_run):
    """#240: capture_output redirects the child's stdout and stderr only, so
    without stdin=DEVNULL cpp inherits ours -- under repo2graph-mcp on stdio
    that handle is the client's JSON-RPC pipe. Asserted at the call site as
    well as in test_compat's whole-package AST sweep."""

    def mock_run_impl(cmd, **kwargs):
        if "--version" in cmd:
            return MagicMock(returncode=0)
        return MagicMock(returncode=0, stdout=b"int main() { return 0; }")

    mock_run.side_effect = mock_run_impl

    parse_source(_ERRORING_C, "c", filepath="a.c")

    assert mock_run.call_args_list, "the cpp fallback never ran"
    for call in mock_run.call_args_list:
        if "--version" in call.args[0]:
            assert call.kwargs.get("stdin") is subprocess.DEVNULL, call
        else:
            # #475: the source goes in on stdin, so the child never sees ours.
            assert isinstance(call.kwargs.get("input"), bytes), call
            assert "stdin" not in call.kwargs, call


@patch("subprocess.run")
def test_cpp_retry_never_names_the_file_or_follows_includes(mock_run):
    """#475: cpp resolves #include, so an untrusted file could point it at
    /dev/zero or any readable path. The retry feeds the source on stdin with
    every file-opening directive blanked, in all the spellings cpp accepts."""
    source = (
        b'#include "/dev/zero"\n'
        b"  # include </etc/passwd>\n"
        b'%:include "/dev/zero"\n'
        b'#/* c */include_next "/dev/zero"\n'
        b'#\\\ninclude "/dev/zero"\n'
        b'#embed "/dev/zero"\n'
        b"#import <x>\n"
        b"#define MACRO { error \nint main() MACRO }\n"
    )

    def mock_run_impl(cmd, **kwargs):
        if "--version" in cmd:
            return MagicMock(returncode=0)
        return MagicMock(returncode=0, stdout=b"int main() { return 0; }")

    mock_run.side_effect = mock_run_impl
    parse_source(source, "c", filepath="evil.c")

    (pre,) = [c for c in mock_run.call_args_list if "--version" not in c.args[0]]
    assert pre.args[0][-1] == "-" and "evil.c" not in pre.args[0]
    fed = pre.kwargs["input"]
    assert b"/dev/zero" not in fed and b"/etc/passwd" not in fed and b"<x>" not in fed
    assert b"#define MACRO" in fed


def _require_cpp():
    if shutil.which("cpp") is None:
        pytest.skip("cpp preprocessor not available")


def test_run_cpp_stops_a_macro_bomb_at_the_limit():
    """#456 P4: 40 doubling macros expand to ~2^40 tokens. capture_output held
    all of it in this process before the size check ran; the stream stops one
    byte past the limit and kills cpp."""
    _require_cpp()
    bomb = (
        b"#define A0 x\n"
        + b"".join(b"#define A%d A%d A%d\n" % (i, i - 1, i - 1) for i in range(1, 40))
        + b"A39\n"
    )
    _rc, out = _REAL_RUN_CPP(bomb, 2 * len(bomb), timeout=30)
    assert out is None


def test_the_cpp_child_is_refused_memory_past_its_cap():
    """The bomb above is stopped for its *output*; this is about what cpp spent
    getting there, which nothing bounded.

    cpp allocates while expanding and before it prints, so the output bound
    cannot see it. The same 40-deep doubling bomb drove `cc1` to **32.6 GB** on
    a CI runner whose commit limit is 33.6 GB -- which never failed a parse. It
    failed whatever else on the machine asked for memory next, surfacing as
    unrelated tests dying with `MemoryError`, `WinError 1455` and
    `RuntimeError: can't start new thread`, on a different test each run.

    Driven with a Python child rather than cpp so it runs on a machine with no
    compiler: what is under test is the job object, not cpp. Windows-only
    because that is where the mechanism is -- `parsepool._cap_memory` already
    covers Linux with RLIMIT_AS, and its comment that "Windows has no rlimits"
    is exactly the gap this fills.
    """
    if sys.platform != "win32":
        pytest.skip("job objects are the Windows mechanism; Linux uses RLIMIT_AS")
    child = (
        "blocks = []\n"
        "try:\n"
        "    for i in range(1, 49):\n"
        "        blocks.append(bytearray(64 * 1024 * 1024))\n"
        "        print(i * 64, flush=True)\n"
        "except MemoryError:\n"
        "    print('REFUSED', flush=True)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", child], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    )
    job = parse_mod._win_cap_child_memory(proc.pid, 256 * 1024 * 1024)
    assert job, "no job object was created, so nothing would bound cpp"
    try:
        out, _ = proc.communicate(timeout=120)
    finally:
        parse_mod._win_close_job(job)
    reached = [int(word) for word in out.split() if word.isdigit()]
    assert b"REFUSED" in out, f"the child was never refused; it reached {reached[-1:]} MB"
    # Generous: the cap counts the whole process, not just these buffers.
    assert reached[-1] <= 320, f"the 256 MB cap did not bind: reached {reached[-1]} MB"


def test_run_cpp_asks_for_the_memory_cap():
    """Platform-independent half: whatever the OS does with it, `_run_cpp` must
    request the cap for the pid it just spawned. A refactor that drops the call
    puts the 32.6 GB back."""
    _require_cpp()
    seen = []
    real = parse_mod._win_cap_child_memory
    parse_mod._win_cap_child_memory = lambda pid, cap: seen.append((pid, cap)) or real(pid, cap)
    try:
        _REAL_RUN_CPP(b"#define M {\nint main() M }\n", 1000)
    finally:
        parse_mod._win_cap_child_memory = real
    assert len(seen) == 1, seen
    assert seen[0][1] == parse_mod.CPP_MEMORY_MB * 1024 * 1024


def test_run_cpp_returns_small_output_whole():
    _require_cpp()
    rc, out = _REAL_RUN_CPP(b"#define M {\nint main() M }\n", 1000)
    assert rc == 0 and out is not None and b"int main() {" in out


def test_include_strip_is_linear_on_nested_comment_lookalikes():
    """CodeQL py/redos: `/\\*.*?\\*/` inside a repeated group backtracked
    exponentially on `#/*` followed by many `*//*`.

    CPU time, not wall clock, for the reason `test_secrets_hardening.py`'s
    three linearity checks give: under `-n auto` on a shared runner,
    preemption alone can stretch this work past a one-second wall bound, which
    turns a ReDoS detector into a test of how busy the machine is. The fixed
    form costs ~0.02 s of CPU here, so the bound keeps its 50x margin while
    the backtracking form takes seconds.
    """
    import time

    evil = b"#/*" + b"*//*" * 20000
    start = time.process_time()
    parse_mod._strip_cpp_includes(evil)
    elapsed = time.process_time() - start
    assert elapsed < 1.0, f"strip took {elapsed:.2f}s of CPU; the backtracking form is back"


#: Spellings cpp honours that a line-anchored pattern does not see; `{}` is the header.
_HIDDEN_INCLUDES = (
    '/* c */ #include "{}"',
    '/*\n*/ #include "{}"',
    'int x;\r#include "{}"',
    '\ufeff#include "{}"',
    '\f#include "{}"',
    '\v#include "{}"',
    '#\\ \ninclude "{}"',
    '/**/%:include "{}"',
    '#/*\n*/include "{}"',
    '/**/#define H "{}"\n#include H',
)


@pytest.mark.parametrize("spelling", _HIDDEN_INCLUDES)
def test_a_hidden_include_opens_nothing(tmp_path, spelling):
    """An include that survived the strip let an untrusted file point cpp at
    `/dev/zero` or a FIFO, and `build` then never ended."""
    _require_cpp()
    header = tmp_path / "h.h"
    header.write_text("int INCLUDED_MARKER;\n", encoding="utf8")
    source = spelling.format(header.as_posix()).encode("utf8") + b"\n"
    _rc, out = _REAL_RUN_CPP(parse_mod._strip_cpp_includes(source), 10_000)
    assert out is not None and b"INCLUDED_MARKER" not in out


posix_cpp = pytest.mark.skipif(sys.platform == "win32", reason="Windows uses a job object")


@posix_cpp
def test_the_cpp_timeout_ends_cc1_too(tmp_path):
    """Killing only the `cpp` driver left `cc1` holding the output pipe, so the
    read of it, and the build, never ended. A FIFO keeps `cc1` waiting for good."""
    _require_cpp()
    import os
    import threading

    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    raised = []

    def run():
        try:
            _REAL_RUN_CPP(f'#include "{fifo}"\n'.encode(), 100, timeout=1)
        except subprocess.TimeoutExpired:
            raised.append(True)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(60)  # a hang guard, not a speed limit
    ended = not worker.is_alive()
    if not ended:
        with open(fifo, "w"):  # give the stranded cc1 its end of file
            pass
    assert ended and raised


@posix_cpp
@pytest.mark.skipif(sys.platform == "darwin", reason="macOS does not enforce RLIMIT_AS")
def test_the_cpp_memory_cap_holds_outside_windows(monkeypatch):
    """A file parsed in the build's own process had no cap on what `cc1` used."""
    _require_cpp()
    monkeypatch.setattr(parse_mod, "CPP_MEMORY_MB", 100)
    bomb = b"#define A0 1\n" + b"".join(
        b"#define A%d (A%d+A%d)\n" % (i, i - 1, i - 1) for i in range(1, 21)
    )  # about 450 MB to expand, under a second
    rc, _out = _REAL_RUN_CPP(bomb + b"#if A20\nint z;\n#endif\n", 1000, timeout=60)
    assert rc != 0
    assert _REAL_RUN_CPP(b"int z;\n", 1000)[0] == 0
