"""Supervised parse workers: a per-file parse budget that can actually stop a parse (#81).

tree-sitter cannot be interrupted from Python. py-tree-sitter 0.25 dropped
`Parser.timeout_micros`; 0.26 ignores `progress_callback` when given bytes and
segfaults when given one alongside a read callback; and `Parser.parse` holds the
GIL, so a watchdog thread in the same process never gets to run. The only bound
that holds is a process that can be killed, so a file that may be expensive is
parsed in a worker the parent watches, and the parent kills the worker when the
file runs over budget.

The budget is CPU time the parse itself used, not time on the clock: on a loaded
machine a wall-clock budget dropped ordinary files, so the same repository built
a different graph. A parse that hangs without using CPU is still stopped, by a
far longer wall-clock backstop (`wall_backstop`).

The budget is not hypothetical. `x = a<b<a<b<...;` as C++ is quadratic in both
time and memory: 32 KB takes 1 s and 640 MB, 300 KB was killed by the OOM killer
at 13.8 GB. Hence two bounds per worker -- CPU time (`PARSE_TIMEOUT_S`, enforced
by the parent) and memory (`WORKER_MEMORY_MB`, enforced by supervisor RSS polling
across macOS, Linux and Windows, supplemented on Linux by `RLIMIT_AS` and on Windows
by Job Objects).

Calibration: across the five benchmark corpora (Django, and the indexed scopes of
Kubernetes, TensorFlow, VS Code and Linux; 18,608 files) the slowest single
parse was 0.74 s (linux/kernel/bpf/verifier.c, 657 KB) and the largest peak RSS
under 100 MB (a 1.2 MB VS Code test file), so the defaults leave more than 10x
headroom on both.

A file that runs over its budget, or takes its worker down, is skipped the way
an oversized file is: it keeps its file node, contributes no symbols, and is
counted (`skipped_parse_timeout` / `skipped_parse_crash`) rather than silently
truncated.
"""

from __future__ import annotations

import ctypes
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from ctypes import wintypes
from typing import TYPE_CHECKING, Any

from .cli_common import PARSE_TIMEOUT_S as PARSE_TIMEOUT_S
from .lock import _is_pid_alive

if TYPE_CHECKING:
    from concurrent.futures import Future, ProcessPoolExecutor

#: Memory budget in MB per worker process across platforms.
WORKER_MEMORY_MB = 2048
#: Files at most this large may be parsed in the calling process when the build
#: is serial. Larger ones always go to a supervised worker: the quadratic input
#: above costs 0.3 s and 200 MB at 16 KB, so this caps what an unsupervised
#: parse can cost.
INPROCESS_MAX_BYTES = 16 * 1024

#: A pool with work queued in which no worker starts up, finishes an item or
#: starts one for this long (or three parse budgets, if longer) is abandoned as
#: wedged. Generous: a starved Windows runner can take a minute to spawn workers.
STALL_S = 120.0

#: How long a worker whose CPU time stopped being readable has to finish exiting.
EXIT_GRACE_S = 5.0

#: The wall-clock limit on one file, as a multiple of the CPU budget and at least
#: this many seconds: only for a worker that is stuck without using the CPU.
WALL_BACKSTOP_FACTOR = 30.0
WALL_BACKSTOP_MIN_S = 60.0

TIMEOUT = "timeout"
CRASH = "crash"

# Per worker slot in the shared watch array: pid, index of the item being
# parsed, when it started (time.monotonic, which is system-wide on every
# platform CPython supports) and the worker's CPU seconds at that point. A start
# of 0 means idle.
_FIELDS = 4
_slot = -1
_watch: Any = None


def _context() -> Any:
    """Where workers come from: forkserver on POSIX, the platform default elsewhere.

    Not plain fork: the parent is often multi-threaded (pytest-xdist, the MCP
    server, a previous pool's management threads), and a child forked while
    another thread holds a lock can wedge before it runs a line. forkserver
    forks from a clean single-threaded server instead, and preloading the
    parser module keeps each worker's start-up cheap.
    """
    import multiprocessing

    if sys.platform != "win32" and "forkserver" in multiprocessing.get_all_start_methods():
        ctx = multiprocessing.get_context("forkserver")
        ctx.set_forkserver_preload(["repo2graph.graph"])
        return ctx
    return multiprocessing.get_context()


class PoolUnavailable(RuntimeError):
    """The pool broke before it parsed anything: no workers to supervise."""


def claim_slot(watch: Any) -> None:
    """In a new worker: take a free slot in `watch` and cap this process's memory.

    `watch` is `(shared array, memory cap in MB)` as `_round` builds it: the cap
    travels with it because a worker started by forkserver or spawn sees this
    module's defaults, not whatever the parent set.
    """
    global _slot, _watch
    watch, memory_mb = watch
    with watch.get_lock():
        for k in range(len(watch) // _FIELDS):
            if watch[k * _FIELDS] == 0:
                watch[k * _FIELDS] = os.getpid()
                _slot, _watch = k, watch
                break
    _exit_with_parent()
    _cap_memory(memory_mb)


def _exit_with_parent() -> None:
    """In a worker: exit once the build that started it is gone.

    A killed build left its workers waiting on the task queue for ever, holding
    its stderr, so whoever captured the build's output never saw it end.
    """
    import multiprocessing
    import threading

    parent = multiprocessing.parent_process()
    if parent is None:
        return

    def watch_parent() -> None:
        parent.join()
        os._exit(1)

    threading.Thread(target=watch_parent, daemon=True).start()


# Windows Job Object: the rlimit equivalent.
_JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001


def _win_cap_child_memory(pid: int, cap_bytes: int) -> int | None:
    """Put `pid` and its descendants under a job capping per-process memory.

    Returns the job handle, which the caller must keep alive (closing it kills
    the job's processes). Best effort: None on any failure, leaving only the
    RSS polling in the supervisor.
    """
    if sys.platform != "win32":  # pragma: no cover - platform-guarded
        return None
    try:

        class _IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rt", "wt", "ot")]

        class _BASIC(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_void_p),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _EXTENDED(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BASIC),
                ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]

        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _EXTENDED()
        info.BasicLimitInformation.LimitFlags = (
            _JOB_OBJECT_LIMIT_PROCESS_MEMORY | _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        info.ProcessMemoryLimit = cap_bytes
        if not k32.SetInformationJobObject(
            wintypes.HANDLE(job),
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        ):
            k32.CloseHandle(wintypes.HANDLE(job))
            return None
        handle = k32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
        if not handle:
            k32.CloseHandle(wintypes.HANDLE(job))
            return None
        try:
            if not k32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(handle)):
                k32.CloseHandle(wintypes.HANDLE(job))
                return None
        finally:
            k32.CloseHandle(wintypes.HANDLE(handle))
        return int(job)  # HANDLE is typed Any under `mypy --platform win32`
    except (OSError, AttributeError, ValueError):  # pragma: no cover - defensive
        return None


_worker_job: int | None = None


def _cap_memory(memory_mb: int) -> None:
    """Bound this worker's address space, so a runaway parse kills only it."""
    global _worker_job
    if sys.platform == "win32":
        _worker_job = _win_cap_child_memory(os.getpid(), memory_mb * 1024 * 1024)
        return
    if not sys.platform.startswith("linux"):
        return  # macOS does not enforce RLIMIT_AS; bounded via supervisor RSS polling
    try:
        import resource

        with open("/proc/self/statm", encoding="ascii") as fh:
            current = int(fh.read().split()[0]) * os.sysconf("SC_PAGE_SIZE")
        limit = current + memory_mb * 1024 * 1024
        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        if hard != resource.RLIM_INFINITY:
            limit = min(limit, hard)
        if soft == resource.RLIM_INFINITY or soft > limit:
            resource.setrlimit(resource.RLIMIT_AS, (limit, hard))
    except (ImportError, OSError, ValueError, IndexError):
        pass  # best effort: the time budget still applies


class _ProcTaskInfo(ctypes.Structure):
    _fields_ = [
        ("pti_virtual_size", ctypes.c_uint64),
        ("pti_resident_size", ctypes.c_uint64),
        ("pti_total_user", ctypes.c_uint64),
        ("pti_total_system", ctypes.c_uint64),
        ("pti_threads_user", ctypes.c_uint64),
        ("pti_threads_system", ctypes.c_uint64),
        ("pti_policy", ctypes.c_int32),
        ("pti_faults", ctypes.c_int32),
        ("pti_pageins", ctypes.c_int32),
        ("pti_cow_faults", ctypes.c_int32),
        ("pti_messages_sent", ctypes.c_int32),
        ("pti_messages_received", ctypes.c_int32),
        ("pti_syscalls_mach", ctypes.c_int32),
        ("pti_syscalls_unix", ctypes.c_int32),
        ("pti_csw", ctypes.c_int32),
        ("pti_threadnum", ctypes.c_int32),
        ("pti_numrunning", ctypes.c_int32),
        ("pti_priority", ctypes.c_int32),
    ]


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


_PROC_PIDTASKINFO = 4
_darwin_libproc_fn: Any = None


def _get_darwin_proc_pidinfo() -> Any:
    global _darwin_libproc_fn
    if _darwin_libproc_fn is not None:
        return _darwin_libproc_fn
    try:
        import ctypes.util

        path = ctypes.util.find_library("proc") or "/usr/lib/libproc.dylib"
        try:
            lib = ctypes.CDLL(path)
        except OSError:
            lib = ctypes.CDLL("libproc.dylib")
        fn = getattr(lib, "proc_pidinfo", None)
        if fn is None:
            return None
        fn.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint64,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        fn.restype = ctypes.c_int
        _darwin_libproc_fn = fn
        return _darwin_libproc_fn
    except (OSError, AttributeError):
        return None


def _darwin_rss_bytes(pid: int) -> int | None:
    fn = _get_darwin_proc_pidinfo()
    if fn is not None:
        try:
            info = _ProcTaskInfo()
            nb = fn(
                pid,
                _PROC_PIDTASKINFO,
                ctypes.c_uint64(0),
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            if nb >= ctypes.sizeof(info):
                return int(info.pti_resident_size)
        except (OSError, ValueError):
            pass
    # Fallback to /bin/ps
    try:
        out = subprocess.check_output(  # noqa: S603
            ["/bin/ps", "-o", "rss=", "-p", str(pid)],
            timeout=1,
            stderr=subprocess.DEVNULL,
        )
        val = out.strip()
        if val:
            return int(val) * 1024
    except (subprocess.SubprocessError, OSError, ValueError):
        pass
    return None


def _linux_rss_bytes(pid: int) -> int | None:
    try:
        with open(f"/proc/{pid}/statm", encoding="ascii") as fh:
            pages = int(fh.read().split()[1])
        page_size = getattr(os, "sysconf", lambda _: 4096)("SC_PAGE_SIZE")
        return pages * page_size
    except (OSError, ValueError, IndexError):
        pass
    try:
        with open(f"/proc/{pid}/status", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def _win32_rss_bytes(pid: int) -> int | None:
    try:
        windll = getattr(ctypes, "windll", None)
        if windll is None:
            return None
        kernel32 = windll.kernel32
        psapi = windll.psapi
        h = kernel32.OpenProcess(0x0410, False, pid)
        if not h:
            h = kernel32.OpenProcess(0x1000, False, pid)
        if not h:
            return None
        try:
            counters = _PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(counters)
            if psapi.GetProcessMemoryInfo(h, ctypes.byref(counters), counters.cb):
                return int(counters.WorkingSetSize)
        finally:
            kernel32.CloseHandle(h)
    except (OSError, AttributeError, ValueError):
        pass
    return None


def _rss_bytes(pid: int) -> int | None:
    """Return resident set size (RSS) in bytes for process `pid`, or None if unavailable."""
    if sys.platform == "darwin":
        return _darwin_rss_bytes(pid)
    if sys.platform.startswith("linux"):
        return _linux_rss_bytes(pid)
    if sys.platform == "win32":
        return _win32_rss_bytes(pid)
    try:
        out = subprocess.check_output(  # noqa: S603
            ["ps", "-o", "rss=", "-p", str(pid)],  # noqa: S607
            timeout=1,
            stderr=subprocess.DEVNULL,
        )
        val = out.strip()
        if val:
            return int(val) * 1024
    except (subprocess.SubprocessError, OSError, ValueError):
        pass
    return None


def _linux_cpu_seconds(pid: int) -> float | None:
    if sys.platform == "win32":  # no os.sysconf there
        return None
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as fh:
            # utime and stime, counted past the parenthesised name, which may hold spaces
            fields = fh.read().rpartition(")")[2].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        return None


class _MachTimebase(ctypes.Structure):
    _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]


def _darwin_cpu_seconds(pid: int) -> float | None:
    fn = _get_darwin_proc_pidinfo()
    if fn is None:
        return None
    try:
        info, base = _ProcTaskInfo(), _MachTimebase()
        size = ctypes.sizeof(info)
        if fn(pid, _PROC_PIDTASKINFO, ctypes.c_uint64(0), ctypes.byref(info), size) < size:
            return None
        ctypes.CDLL(None).mach_timebase_info(ctypes.byref(base))
        ticks = info.pti_total_user + info.pti_total_system
        return float(ticks * base.numer / base.denom / 1e9) if base.denom else None
    except (OSError, ValueError, AttributeError):
        return None


def _win32_cpu_seconds(pid: int) -> float | None:
    try:
        windll = getattr(ctypes, "windll", None)
        if windll is None:
            return None
        kernel32 = windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            # creation, exit, kernel, user: FILETIMEs, in 100 ns units
            times = [wintypes.FILETIME() for _ in range(4)]
            if not kernel32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
                return None
            return sum((t.dwHighDateTime << 32) + t.dwLowDateTime for t in times[2:]) / 1e7
        finally:
            kernel32.CloseHandle(handle)
    except (OSError, AttributeError, ValueError):
        return None


def _cpu_seconds(pid: int) -> float | None:
    """CPU seconds process `pid` has used so far, or None where that cannot be read."""
    if sys.platform == "darwin":
        return _darwin_cpu_seconds(pid)
    if sys.platform == "win32":
        return _win32_cpu_seconds(pid)
    return _linux_cpu_seconds(pid)


def wall_backstop(timeout: float) -> float:
    """The wall-clock limit that goes with a CPU budget of `timeout` seconds."""
    return max(timeout * WALL_BACKSTOP_FACTOR, WALL_BACKSTOP_MIN_S)


def run_batch(
    fn: Callable[[Any], Any], batch: list[tuple[int, Any]]
) -> list[tuple[int, Any, float]]:
    """In a worker: `fn` over each item, publishing which one is running and since when.
    Each result carries the CPU seconds it took."""
    out = []
    for idx, item in batch:
        started = time.process_time()
        if _slot >= 0:
            # From the same source the parent reads, so the two are comparable.
            used = _cpu_seconds(os.getpid())
            with _watch.get_lock():
                _watch[_slot * _FIELDS + 1] = idx
                _watch[_slot * _FIELDS + 2] = time.monotonic()
                _watch[_slot * _FIELDS + 3] = -1.0 if used is None else used
        try:
            out.append((idx, fn(item), time.process_time() - started))
        finally:
            if _slot >= 0:
                _watch[_slot * _FIELDS + 2] = 0.0
    return out


def _claimed(watch: Any) -> int:
    """How many workers have started up and claimed a slot."""
    with watch.get_lock():
        snap = watch[:]
    return sum(1 for k in range(0, len(snap), _FIELDS) if snap[k])


def _running(watch: Any) -> list[tuple[int, int, float, float]]:
    """(pid, item index, start, CPU seconds at start) for every worker that is mid-item."""
    with watch.get_lock():
        snap = watch[:]
    return [
        (int(snap[k]), int(snap[k + 1]), snap[k + 2], snap[k + 3])
        for k in range(0, len(snap), _FIELDS)
        if snap[k] and snap[k + 2]
    ]


def _kill(pid: int) -> None:
    try:
        os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
    except OSError:
        pass  # already gone


class _Round:
    """One pool over `todo`, watched until it finishes, breaks or wedges.

    After `run()`, by item index:

    `finished` maps to `(result, seconds)`.
    `overrun` had its worker killed for exceeding `timeout`.
    `crashed` had its worker killed for exceeding `WORKER_MEMORY_MB`.
    `lost` was in flight when the pool broke for any other reason (an unhandled
    crash, an OS kill): one of them did it.
    Items in none of these did not get to run and can simply be retried.
    """

    def __init__(
        self,
        fn: Callable[[Any], Any],
        items: Sequence[Any],
        todo: list[int],
        jobs: int,
        timeout: float,
        initializer: Callable[[Any], None],
    ) -> None:
        import concurrent.futures

        ctx = _context()
        chunk = max(1, len(todo) // (jobs * 8))
        self._fn = fn
        self._batches = [
            [(i, items[i]) for i in todo[k : k + chunk]] for k in range(0, len(todo), chunk)
        ]
        self._timeout = timeout
        self._watch = ctx.Array("d", _FIELDS * jobs)
        # Accessed as concurrent.futures.ProcessPoolExecutor so tests can substitute it.
        # Not a `with`: its exit joins the workers, which is exactly what must not
        # happen when one of them is wedged.
        self._pool: ProcessPoolExecutor = concurrent.futures.ProcessPoolExecutor(
            max_workers=jobs,
            mp_context=ctx,
            initializer=initializer,
            initargs=((self._watch, WORKER_MEMORY_MB),),
        )
        self._pending: set[Future[Any]] = set()
        self._broken = False
        self.finished: dict[int, tuple[Any, float]] = {}
        self.overrun: set[int] = set()
        self.crashed: set[int] = set()
        self.lost: set[int] = set()

    def run(self) -> None:
        """Raises PoolUnavailable when the workers never got going."""
        stall_after = max(STALL_S, 3 * self._timeout)
        stalled = False
        try:
            stalled = self._supervise(stall_after)
        finally:
            # On a break or an error (a strict-policy ParseError out of a
            # worker), drop what has not started rather than parse it for nothing.
            for fut in self._pending:
                fut.cancel()
            if stalled or self._broken:
                for proc in list(getattr(self._pool, "_processes", {}).values()):
                    proc.kill()
            self._pool.shutdown(wait=not stalled, cancel_futures=True)
        if stalled:
            raise PoolUnavailable(f"parse workers made no progress for {stall_after:g}s")

    def _supervise(self, stall_after: float) -> bool:
        """Until every batch is done or the pool breaks; True if it stalled instead."""
        from concurrent.futures.process import BrokenProcessPool

        try:
            for batch in self._batches:
                self._pending.add(self._pool.submit(run_batch, self._fn, batch))
        except BrokenProcessPool:
            self._broken = True  # a worker died while the rest were still being queued
        progress = time.monotonic()
        claimed = 0
        while True:
            if self._pending and not self._broken and self._collect():
                progress = time.monotonic()
            running = _running(self._watch)
            now = time.monotonic()
            started_up = _claimed(self._watch)
            if started_up > claimed:  # a slow start-up is not a wedge
                claimed, progress = started_up, now
            if running:
                progress = max(progress, max(start for _, _, start, _ in running))
            self._kill_over_time(running, now)
            self._kill_over_memory(running)
            if self._broken and not self.overrun and not self.crashed:
                # Nothing was killed for time or memory, so a worker died on its own
                # and one of the files in flight did it. (After a kill the
                # other in-flight files are just collateral: retried as usual.)
                self.lost = {idx for _, idx, _, _ in running if idx not in self.finished}
            if self._broken or not self._pending:
                return False
            if not running and now - progress > stall_after:
                # Work is queued, nothing finishes and no worker is on a file:
                # the workers never got going (e.g. wedged at start-up). No
                # per-file deadline can see that, so give up on the pool.
                return True

    def _collect(self) -> bool:
        """Wait one poll for finished batches; True if there were any."""
        import concurrent.futures
        from concurrent.futures.process import BrokenProcessPool

        poll = min(0.25, self._timeout / 4) if self._timeout > 0 else 0.25
        done, self._pending = concurrent.futures.wait(
            self._pending, timeout=poll, return_when=concurrent.futures.FIRST_COMPLETED
        )
        for fut in done:
            try:
                for idx, res, elapsed in fut.result():
                    self.finished[idx] = (res, elapsed)
            except (BrokenProcessPool, MemoryError):
                self._broken = True
        return bool(done)

    def _died(self, pid: int, grace: float) -> bool:
        from multiprocessing.connection import wait

        proc = (getattr(self._pool, "_processes", None) or {}).get(pid)
        # The sentinel, not the pid: a dead child keeps its pid until it is reaped.
        return bool(wait([proc.sentinel], grace)) if proc else not _is_pid_alive(pid)

    def _kill_over_time(self, running: list[tuple[int, int, float, float]], now: float) -> None:
        if self._timeout <= 0:
            return
        for pid, idx, start, cpu_at_start in running:
            # Less than the budget on the clock cannot be more than it in CPU.
            if idx in self.finished or now - start <= self._timeout:
                continue
            used = _cpu_seconds(pid) if cpu_at_start >= 0 else None
            # Readable before and not now: it is exiting, a moment before its sentinel says so.
            exiting = used is None and cpu_at_start >= 0
            if self._died(pid, EXIT_GRACE_S if exiting else 0):
                continue  # by itself: the pool reports that, and the pid may be reused
            if (
                used is None  # unreadable here: the clock is all there is
                or used - cpu_at_start > self._timeout
                or now - start > wall_backstop(self._timeout)
            ):
                _kill(pid)
                self.overrun.add(idx)
                self._broken = True

    def _kill_over_memory(self, running: list[tuple[int, int, float, float]]) -> None:
        if WORKER_MEMORY_MB <= 0 or self._broken:
            return
        limit_bytes = WORKER_MEMORY_MB * 1024 * 1024
        for pid, idx, _, _ in running:
            if idx in self.finished or idx in self.crashed:
                continue
            rss = _rss_bytes(pid)
            if rss is not None and rss > limit_bytes:
                _kill(pid)
                self.crashed.add(idx)
                self._broken = True


def _round(
    fn: Callable[[Any], Any],
    items: Sequence[Any],
    todo: list[int],
    jobs: int,
    timeout: float,
    initializer: Callable[[Any], None],
) -> _Round:
    """One finished `_Round` over `todo`."""
    with _safe_path():
        this = _Round(fn, items, todo, jobs, timeout, initializer)
        this.run()
    return this


# Builds can overlap in one process; the last one out restores the variable.
_safe_path_lock = threading.Lock()
_safe_path_users = 0
_safe_path_before: str | None = None


@contextmanager
def _safe_path() -> Iterator[None]:
    """Start workers without the current directory on `sys.path`.

    multiprocessing launches them with `python -c`, which puts it first: a
    `multiprocessing/` folder in the repository being indexed would be executed.
    """
    global _safe_path_users, _safe_path_before
    with _safe_path_lock:
        if _safe_path_users == 0:
            _safe_path_before = os.environ.get("PYTHONSAFEPATH")
            os.environ["PYTHONSAFEPATH"] = "1"
        _safe_path_users += 1
    try:
        yield
    finally:
        with _safe_path_lock:
            _safe_path_users -= 1
            if _safe_path_users == 0:
                if _safe_path_before is None:
                    os.environ.pop("PYTHONSAFEPATH", None)
                else:
                    os.environ["PYTHONSAFEPATH"] = _safe_path_before


def _refuse_to_nest() -> None:
    """Exit if this process is itself a worker that is still starting up.

    A spawned worker re-imports the parent's main script first. A script that
    builds at module level, with no `__main__` guard, therefore runs the whole
    build again in every worker before that worker takes its first file. The
    nested pool cannot start, so each of them would parse the repository
    in-process -- and write its artifacts -- while the real build waits.
    SystemExit, because callers treat any Exception as "parse in-process".
    """
    import multiprocessing

    if getattr(multiprocessing.current_process(), "_inheriting", False):
        raise SystemExit(
            "repo2graph: build() was called while a parse worker was importing the main "
            'script; put the call under `if __name__ == "__main__":`'
        )


def supervised_map(
    fn: Callable[[Any], Any],
    items: Sequence[Any],
    jobs: int,
    timeout: float,
    initializer: Callable[[Any], None],
) -> list[tuple[Any, float] | str]:
    """`fn` over `items` in killable worker processes, results in input order.

    Each result is `(fn(item), seconds)`, or `TIMEOUT` / `CRASH` for an item
    whose worker had to be killed or died under it. `initializer` runs once per
    worker with the shared watch array and must call `claim_slot` on it.

    A pool that breaks with an item in flight is retried without it: the items
    other workers were running are re-run one at a time in a pool of their own,
    so a crash is pinned on the file that causes it, not on its neighbours.

    Raises:
        PoolUnavailable: the pool broke without finishing or blaming anything,
            i.e. it cannot run here at all; the caller falls back to serial.
    """
    _refuse_to_nest()
    out: dict[int, tuple[Any, float] | str] = {}
    todo = list(range(len(items)))
    while todo:
        pool = _round(fn, items, todo, jobs, timeout, initializer)
        out.update(pool.finished)
        out.update(dict.fromkeys(pool.overrun, TIMEOUT))
        out.update(dict.fromkeys(pool.crashed, CRASH))
        for idx in sorted(pool.lost):
            alone = _round(fn, items, [idx], 1, timeout, initializer)
            if idx in alone.finished:
                out[idx] = alone.finished[idx]
            elif idx in alone.overrun:
                out[idx] = TIMEOUT
            elif alone.lost or alone.crashed:
                out[idx] = CRASH
            # else: the solo pool never ran it either; the next round retries it
        rest = [i for i in todo if i not in out]
        if len(rest) == len(todo):
            raise PoolUnavailable("the parse pool broke before finishing any file")
        todo = rest
    return [out[i] for i in range(len(items))]
