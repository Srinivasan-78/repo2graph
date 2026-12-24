"""The per-file parse budget (#81): it stops a real runaway parse, never a legitimate one.

The runaway input is real, not mocked: `x = a<b<a<b<...;` parsed as C++ grows
quadratically in time and memory (32 KB: ~1 s and ~640 MB). The legitimate
fixture is deep and large but ordinary, and must parse under the default budget.
"""

from __future__ import annotations

import ctypes
import json
import multiprocessing.connection
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from repo2graph import parsepool
from repo2graph.cli import main
from repo2graph.graph import PARALLEL_MIN_FILES, build, parse_all
from repo2graph.parse import BuildConfig, ParseError, entry_read
from repo2graph.parsepool import CRASH, PARSE_TIMEOUT_S, TIMEOUT, supervised_map

# ~5 s to parse unsupervised on a laptop core (quadratic), so a 1 s budget always
# fires. The budget is not tighter because it also covers a fresh worker's first
# parse, grammar load included, which takes a few hundred ms on a slow runner.
RUNAWAY = b"x = " + b"a<b<" * 18_000 + b";\n"


def _repo(tmp_path: Path, extra: int = 0) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "bad.cpp").write_bytes(RUNAWAY)
    (root / "ok.py").write_text("def fine():\n    return 1\n", encoding="utf8")
    for i in range(extra):
        (root / f"m{i}.py").write_text(f"def f{i}():\n    return {i}\n", encoding="utf8")
    return root


def _symbols_in(g, rel: str) -> list[str]:
    return [n for n in g.nodes if n.startswith(f"sym:{rel}::")]


@pytest.mark.parametrize("extra", [0, PARALLEL_MIN_FILES])
def test_a_runaway_parse_is_stopped_and_counted(tmp_path, capsys, monkeypatch, extra):
    root = _repo(tmp_path, extra)
    # The parent kills the worker; record that it did, rather than timing the
    # build -- a CI runner's speed says nothing about whether the parse was
    # interrupted or merely discarded after running to the end.
    killed = []
    real_kill = parsepool._kill
    monkeypatch.setattr(parsepool, "_kill", lambda pid: (killed.append(pid), real_kill(pid)))
    g = build(root, jobs=2, config=BuildConfig(parse_timeout=1.0))
    # *Either* bound may trip, and which one is a property of the runner rather
    # than of the input. The worker carries a wall clock and, since #507, a
    # memory cap (`WORKER_MEMORY_MB`, a Windows Job Object), and this input
    # blows both -- it is quadratic in time *and* space. On a constrained runner
    # the cap is reached before the 1 s clock, and then the *worker dies to its
    # own limit*: the parent never calls `_kill`, so `killed` stays empty while
    # the file lands in `skipped_parse_crash`. Requiring a parent kill therefore
    # made this a measure of the machine, which is what failed on Windows
    # 3.10/3.14 in CI while 3.11-3.13 passed on the same commit.
    #
    # `_abandoned` gives both bounds the same per-file result, so the contract
    # is that the runaway was stopped exactly once and the file came out
    # symbol-less -- not which mechanism got there.
    crashed = g.stats.get("skipped_parse_crash", 0)
    assert killed or crashed, "the runaway parse was neither killed nor stopped by its own cap"
    stopped = g.stats.get("skipped_parse_timeout", 0) + crashed
    assert stopped == 1, dict(g.stats)
    assert "file:bad.cpp" in g.nodes and not _symbols_in(g, "bad.cpp")
    assert g.nodes["file:bad.cpp"]["size"] == len(RUNAWAY)
    assert _symbols_in(g, "ok.py") == ["sym:ok.py::fine"]
    assert g.stats["parsed"] == 1 + extra
    assert "bad.cpp" not in g.parse_cache  # never cached: the next build retries it
    err = capsys.readouterr().err
    assert "'bad.cpp' indexed without symbols: parse " in err
    assert ("exceeded the 1s budget" in err) or ("exhausted its worker's memory" in err), err


def test_the_default_parse_budget_leaves_room_for_the_slowest_real_file():
    """The budget is a static promise, so assert it statically.

    The slowest real file across the five benchmark corpora took 0.74 s, so the
    10 s default is a >13x margin. This used to be checked by parsing a deep
    fixture under the default budget and asserting it was not flagged -- which
    made the runner's speed part of the assertion and failed intermittently on
    a contended CI box (seen on ubuntu/3.12 under `-n auto --cov`). The margin
    is what the test is really about, and it does not need a stopwatch.
    """
    assert PARSE_TIMEOUT_S >= 10.0, PARSE_TIMEOUT_S


def test_a_deep_legitimate_file_is_not_a_false_positive(tmp_path):
    """Deep-but-ordinary content must not trip the runaway heuristic.

    The budget here is explicit and generous rather than the default, because
    what is under test is the *content* -- 425 KB of literals nested 200 deep
    parses in ~0.8 s on a developer machine -- not how fast the runner is
    today. See `test_the_default_parse_budget_leaves_room_for_the_slowest_real_file`
    for the margin the default actually carries.
    """
    root = tmp_path / "repo"
    root.mkdir()
    nest = "[" * 200 + "1" + "]" * 200
    body = "".join(f"def f{i}():\n    return {nest}\n" for i in range(1_000))
    (root / "deep.py").write_text(body, encoding="utf8")
    g = build(root, jobs=1, config=BuildConfig(parse_timeout=120.0))
    assert "skipped_parse_timeout" not in g.stats
    assert len(_symbols_in(g, "deep.py")) == 1_000


def test_strict_policy_fails_instead_of_skipping(tmp_path):
    # Either bound, for the reason given in
    # `test_a_runaway_parse_is_stopped_and_counted`: what strict policy promises
    # is that a skip becomes an error naming the file, not which bound caught it.
    pattern = r"(exceeded the 1s budget|exhausted its worker's memory).*bad\.cpp"
    with pytest.raises(ParseError, match=pattern):
        build(
            _repo(tmp_path),
            jobs=1,
            config=BuildConfig(parse_timeout=1.0, parse_policy="strict"),
        )


def test_an_in_process_parse_over_budget_is_discarded_too(tmp_path, monkeypatch):
    """Small files in a serial build parse in-process, where the budget can only
    discard the result afterwards; the outcome is the same as a kill."""
    from repo2graph import graph as graph_mod

    p = tmp_path / "small.py"
    p.write_text("def f():\n    return 1\n", encoding="utf8")
    real = graph_mod._read_and_parse

    def slow(item):
        _burn(0.2)
        return real(item)

    monkeypatch.setattr(graph_mod, "_read_and_parse", slow)
    ((_rel, _lang, read),) = parse_all([("small.py", p)], 1, BuildConfig(parse_timeout=0.05))
    monkeypatch.setattr(graph_mod, "_read_and_parse", real)
    assert read is not None and read[2].parse_skipped == TIMEOUT and read[2].symbols == []
    ((_, _, read),) = parse_all([("small.py", p)], 1, BuildConfig())
    assert read[2].parse_skipped == "" and read[2].symbols


def test_a_small_swift_file_is_parsed_where_it_can_be_stopped(tmp_path, monkeypatch):
    """Unclosed nested comments cost the Swift grammar cubic time (2 KB took 12 s), and
    an in-process parse cannot be interrupted."""
    from repo2graph import graph as graph_mod

    swift, py = tmp_path / "a.swift", tmp_path / "b.py"
    swift.write_text("func f() {}\n", encoding="utf8")
    py.write_text("def f():\n    pass\n", encoding="utf8")
    real, sent = graph_mod.supervised_map, []

    def spy(func, items, *args):
        sent.extend(item[0] for item in items)
        return real(func, items, *args)

    monkeypatch.setattr(graph_mod, "supervised_map", spy)
    results = parse_all([("a.swift", swift), ("b.py", py)], 1, BuildConfig())
    assert sent == ["a.swift"]
    assert [read[2].symbols[0].name for _, _, read in results] == ["f", "f"]


def test_an_in_process_parse_that_only_waited_is_kept(tmp_path, monkeypatch):
    from repo2graph import graph as graph_mod

    p = tmp_path / "small.py"
    p.write_text("def f():\n    return 1\n", encoding="utf8")
    real = graph_mod._read_and_parse

    def waited(item):
        time.sleep(0.3)
        return real(item)

    monkeypatch.setattr(graph_mod, "_read_and_parse", waited)
    ((_rel, _lang, read),) = parse_all([("small.py", p)], 1, BuildConfig(parse_timeout=0.2))
    assert read is not None and not read[2].parse_skipped and read[2].symbols


def test_cli_flag_reaches_the_build(tmp_path, capsys):
    root = _repo(tmp_path)
    out = tmp_path / "out"
    main(["build", str(root), "-o", str(out), "--formats", "jsonl", "--parse-timeout", "1"])
    stats = json.loads(capsys.readouterr().out)["stats"]
    # Either bound, as in `test_a_runaway_parse_is_stopped_and_counted`: what
    # this test is about is that `--parse-timeout` reaches the build at all,
    # which a `KeyError` on one specific stat name does not measure.
    stopped = stats.get("skipped_parse_timeout", 0) + stats.get("skipped_parse_crash", 0)
    assert stopped == 1, stats
    assert PARSE_TIMEOUT_S == BuildConfig().parse_timeout == 10.0


# ---------- the supervisor itself ----------


def _burn(seconds):
    """Use `seconds` of this process's CPU, however long that takes on the clock."""
    end = time.process_time() + seconds
    while time.process_time() < end:
        pass


def _work(item):
    kind, value = item
    if kind == "sleep":
        time.sleep(value)
    elif kind == "spin":
        _burn(value)
    elif kind == "die":
        time.sleep(value)
        os._exit(3)
    elif kind == "exit":
        os._exit(3)  # a worker that dies under its file, like a parser crash
    elif kind == "mem":
        blob = bytearray(value * 1024 * 1024)
        time.sleep(1.0)
        return len(blob)
    return value


def _init(watch):
    parsepool.claim_slot(watch)


def _init_no_cap(watch):
    watch, _ = watch
    with watch.get_lock():
        for k in range(len(watch) // parsepool._FIELDS):
            if watch[k * parsepool._FIELDS] == 0:
                watch[k * parsepool._FIELDS] = os.getpid()
                parsepool._slot, parsepool._watch = k, watch
                break


# A hung item sleeps far longer than the supervisor should ever wait for it;
# the clock bound is far longer than starting the pool can plausibly cost.
# Both numbers are loose on purpose. What these two tests assert is that a hung
# item is *abandoned*, and what proves it is the gap between the two bounds,
# not a tight reading of the clock -- #480 and #481 converted this suite's
# other timing assertions for the same reason and missed these. A 60 s item
# under a 30 s bound then failed on a Windows runner that spent 50 s of that
# budget starting three coverage-traced worker processes, with the supervisor
# behaving correctly throughout.
HUNG_S = 300
ABANDONED_WITHIN_S = 120


def test_supervisor_names_the_item_that_hung_or_died_and_keeps_order(monkeypatch):
    monkeypatch.setattr(parsepool, "WALL_BACKSTOP_MIN_S", 2.0)  # the sleeper uses no CPU
    monkeypatch.setattr(parsepool, "WALL_BACKSTOP_FACTOR", 10.0)
    items = [("ok", 0), ("sleep", HUNG_S), ("ok", 2), ("exit", 0), ("ok", 4), ("ok", 5)]
    started = time.monotonic()
    got = supervised_map(_work, items, 2, 0.5, _init)
    elapsed = time.monotonic() - started
    assert elapsed < ABANDONED_WITHIN_S, (
        f"waited {elapsed:.1f}s, so the {HUNG_S}s item was waited on rather than abandoned"
    )
    # The real contract: the hung item reports TIMEOUT rather than its own
    # return value, which it could not do if the supervisor had sat through it.
    assert [g if isinstance(g, str) else g[0] for g in got] == [0, TIMEOUT, 2, CRASH, 4, 5]


def test_the_budget_is_cpu_time_not_time_on_the_clock():
    # Waiting three budgets on the clock is what a loaded machine does to a normal file.
    got = supervised_map(_work, [("sleep", 1.5), ("ok", 1)], 2, 0.5, _init)
    assert [g if isinstance(g, str) else g[0] for g in got] == [1.5, 1]


def test_a_parse_that_keeps_the_cpu_busy_is_stopped():
    items = [("spin", HUNG_S), ("ok", 1)]
    got = supervised_map(_work, items, 2, 0.5, _init)
    assert [g if isinstance(g, str) else g[0] for g in got] == [TIMEOUT, 1]


def test_a_worker_that_dies_late_is_a_crash_and_its_pid_is_left_alone(monkeypatch):
    # Past the budget on the clock but not in CPU: the slot of the dead worker still
    # names its pid, which the system may already have given to another process.
    killed = []
    monkeypatch.setattr(parsepool, "_kill", killed.append)
    got = supervised_map(_work, [("die", 1.0), ("ok", 1)], 2, 0.3, _init)
    assert [g if isinstance(g, str) else g[0] for g in got] == [CRASH, 1]
    assert killed == []


def _exit_when_told(ready, told):
    ready.set()
    told.wait(60)


@pytest.mark.parametrize("dead", [True, False], ids=["dead", "exiting"])
def test_a_dead_worker_not_yet_reaped_is_not_a_timeout(monkeypatch, dead):
    # macOS: the pid of a zombie still answers, and its CPU time cannot be read, from a
    # moment before its sentinel closes.
    ctx = multiprocessing.get_context("spawn")
    ready, told, killed = ctx.Event(), ctx.Event(), []
    proc = ctx.Process(target=_exit_when_told, args=(ready, told))
    proc.start()
    assert ready.wait(60)
    if dead:
        told.set()
        assert multiprocessing.connection.wait([proc.sentinel], 60)
    monkeypatch.setattr(parsepool, "_kill", killed.append)
    monkeypatch.setattr(parsepool, "_is_pid_alive", lambda pid: True)
    monkeypatch.setattr(parsepool, "_cpu_seconds", lambda pid: told.set())
    this = SimpleNamespace(
        _timeout=0.3,
        _pool=SimpleNamespace(_processes={proc.pid: proc}),
        finished={},
        overrun=set(),
    )
    this._died = lambda *args: parsepool._Round._died(this, *args)
    parsepool._Round._kill_over_time(this, [(proc.pid, 0, 0.0, 0.0)], 100.0)
    proc.join()
    assert (killed, this.overrun) == ([], set())


def test_supervisor_without_a_time_budget_waits():
    got = supervised_map(_work, [("sleep", 0.6), ("ok", 1)], 2, 0, _init)
    assert [g[0] for g in got] == [0.6, 1]  # type: ignore[index]


def test_a_parse_that_exhausts_worker_memory_is_a_crash_not_an_oom(tmp_path, monkeypatch):
    # The runaway input needs hundreds of MB, far over a 64 MB cap, and far
    # under the time budget.
    # The cap is read in the parent and handed to each worker, so patching it
    # here reaches workers however they are started.
    monkeypatch.setattr(parsepool, "WORKER_MEMORY_MB", 64)
    root = _repo(tmp_path)
    g = build(root, jobs=1)
    assert g.stats["skipped_parse_crash"] == 1
    assert _symbols_in(g, "ok.py") == ["sym:ok.py::fine"]


def _wedged(watch):
    time.sleep(3600)  # a worker that never gets as far as its first file


def test_a_pool_whose_workers_never_start_is_abandoned_not_waited_on(monkeypatch):
    monkeypatch.setattr(parsepool, "STALL_S", 1.0)
    started = time.monotonic()
    with pytest.raises(parsepool.PoolUnavailable, match="no progress"):
        supervised_map(_work, [("ok", 1)], 1, 0, _wedged)
    elapsed = time.monotonic() - started
    assert elapsed < ABANDONED_WITHIN_S, (
        f"waited {elapsed:.1f}s on a worker that sleeps for an hour before its first file"
    )


def test_windows_cap_memory_invoked_on_win32(monkeypatch):
    """parsepool._cap_memory binds worker process to Windows Job Object with memory limit."""
    calls = []

    def fake_win_cap(pid, cap_bytes):
        calls.append((pid, cap_bytes))
        return 1234

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(parsepool, "_win_cap_child_memory", fake_win_cap)
    parsepool._cap_memory(64)
    assert calls == [(os.getpid(), 64 * 1024 * 1024)]
    assert parsepool._worker_job == 1234


@pytest.mark.skipif(sys.platform != "win32", reason="job objects are Windows; Linux uses RLIMIT_AS")
def test_a_process_under_the_job_object_is_refused_memory_past_its_cap():
    """The real job object, on a child that asks for 3 GB under a 256 MB cap."""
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
    try:
        assert parsepool._win_cap_child_memory(proc.pid, 256 * 1024 * 1024), "no job object"
        out, _ = proc.communicate(timeout=120)
    finally:
        proc.kill()
    reached = [int(word) for word in out.split() if word.isdigit()]
    assert b"REFUSED" in out, f"the child was never refused; it reached {reached[-1:]} MB"
    # Generous: the cap counts the whole process, not just these buffers.
    assert reached[-1] <= 320, f"the 256 MB cap did not bind: reached {reached[-1]} MB"


def test_a_c_file_with_errors_is_only_parsed_and_an_old_cache_entry_still_loads(tmp_path):
    (tmp_path / "m.c").write_text("#define M { error \nint main() M }\n", encoding="utf8")
    assert build(tmp_path).stats["parse_errors_summary"] == "Files with parse errors: 1"
    old = {"lang": "c", "symbols": [], "imports": [], "parse_errors": 1, "used_cpp": True}
    entry = {"sha256": "x", "size": 1, "lines": 1, "parsed": old}
    assert entry_read(entry)[2].parse_errors == 1


def test_supervisor_rss_kill_stops_worker_exceeding_memory(monkeypatch):
    """Supervisor RSS polling kills worker exceeding WORKER_MEMORY_MB and returns CRASH."""
    monkeypatch.setattr(parsepool, "WORKER_MEMORY_MB", 35)
    killed = []
    real_kill = parsepool._kill
    monkeypatch.setattr(parsepool, "_kill", lambda pid: (killed.append(pid), real_kill(pid)))
    items = [("ok", 1), ("mem", 80), ("ok", 2)]
    got = supervised_map(_work, items, 1, 5.0, _init_no_cap)
    res = [g if isinstance(g, str) else g[0] for g in got]
    assert res == [1, CRASH, 2]
    assert killed, "the memory-exceeding worker was not killed by the supervisor"


def test_rss_bytes_returns_positive_integer_for_current_process():
    rss = parsepool._rss_bytes(os.getpid())
    assert isinstance(rss, int)
    assert rss > 1024 * 1024  # At least 1 MB for active Python process


def test_darwin_proc_taskinfo_structure_layout():
    assert ctypes.sizeof(parsepool._ProcTaskInfo) == 96
    assert parsepool._ProcTaskInfo.pti_resident_size.offset == 8


@pytest.mark.skipif(sys.platform != "darwin", reason="libproc is macOS Darwin specific")
def test_darwin_rss_bytes_real_call_on_macos():
    rss = parsepool._darwin_rss_bytes(os.getpid())
    assert isinstance(rss, int)
    assert rss > 1024 * 1024
    assert parsepool._get_darwin_proc_pidinfo() is not None


def test_darwin_rss_bytes_fallback_to_ps(monkeypatch):
    monkeypatch.setattr(parsepool, "_get_darwin_proc_pidinfo", lambda: None)
    import subprocess

    fake_output = b"  12345 \n"
    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kwargs: fake_output)
    rss = parsepool._darwin_rss_bytes(1234)
    assert rss == 12345 * 1024


def test_linux_rss_bytes_parsing(tmp_path, monkeypatch):
    proc_dir = tmp_path / "proc" / "9999"
    proc_dir.mkdir(parents=True)
    (proc_dir / "statm").write_text("1000 500 200 100 0 50 0\n", encoding="ascii")

    real_open = open

    def fake_open(file, *args, **kwargs):
        if str(file).startswith("/proc/9999/"):
            rel = str(file).replace("/proc/9999/", "")
            return real_open(proc_dir / rel, *args, **kwargs)
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", fake_open)
    rss = parsepool._linux_rss_bytes(9999)
    page_size = getattr(os, "sysconf", lambda _: 4096)("SC_PAGE_SIZE")
    assert rss == 500 * page_size


@pytest.mark.skipif(sys.platform != "win32", reason="Windows psapi specific")
def test_win32_rss_bytes_returns_working_set():
    rss = parsepool._win32_rss_bytes(os.getpid())
    assert isinstance(rss, int)
    assert rss > 1024 * 1024
