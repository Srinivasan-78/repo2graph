"""Robust cross-platform file locking for concurrent builds and readers.

Implements exclusive build locking, owner metadata, timeout with backoff,
stale lock detection, and clean recovery.
"""

from __future__ import annotations

import errno
import json
import os
import platform
import sys
import time
from pathlib import Path
from types import TracebackType
from typing import Any, TextIO

from . import safeio

DEFAULT_LOCK_TIMEOUT = 60.0
DEFAULT_STALE_THRESHOLD = 3600.0  # 1 hour
LOCK_RETRY_INTERVAL = 0.1


def _is_pid_alive(pid: int) -> bool:
    """Return True if a process with `pid` is currently running on the local host."""
    if pid <= 0:
        return False
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
    else:
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32
            SYNCHRONIZE = 0x00100000
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, wintypes.DWORD(pid)
            )
            if not handle:
                return False
            exit_code = wintypes.DWORD()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                kernel32.CloseHandle(handle)
                return bool(exit_code.value == 259)  # STILL_ACTIVE
            kernel32.CloseHandle(handle)
            return False
        except (OSError, ValueError, AttributeError):
            return True


class LockTimeoutError(TimeoutError):
    """Raised when an index build lock cannot be acquired within the timeout."""


class LockUnavailableError(LockTimeoutError):
    """The lock file cannot be created at all (read-only mount, no permission).

    A subclass so every existing `except LockTimeoutError` still reports it.
    """


_UNWRITABLE_ERRNOS = frozenset(
    {errno.EROFS, errno.EACCES, errno.EPERM, errno.ENOSPC, errno.ENOENT, errno.ENOTDIR}
)

# On Windows EACCES/EPERM is also a transient sharing violation (antivirus,
# OneDrive, the indexer), so there they are retried until the timeout rather
# than reported at once as a read-only parent.
_RETRY_WHILE_HELD = (
    frozenset({errno.EACCES, errno.EPERM}) if platform.system() == "Windows" else frozenset()
)


def _no_follow_opener(path: str, flags: int) -> int:
    if hasattr(os, "O_NOFOLLOW"):
        return os.open(path, flags | os.O_NOFOLLOW, 0o600)
    import stat

    if Path(path).is_symlink():
        raise OSError(errno.ELOOP, "Refusing to follow lock-file symlink", path)
    fd = os.open(path, flags, 0o600)
    try:
        lst = os.lstat(path)
        fst = os.fstat(fd)
        if stat.S_ISLNK(lst.st_mode) or (fst.st_dev, fst.st_ino) != (lst.st_dev, lst.st_ino):
            raise OSError(errno.ELOOP, "Refusing to follow lock-file symlink", path)
    except BaseException:
        os.close(fd)
        raise
    return fd


class BuildLock:
    """Cross-platform advisory file lock for index builds."""

    def __init__(
        self,
        outdir: str | Path,
        *,
        timeout: float = DEFAULT_LOCK_TIMEOUT,
        stale_threshold: float = DEFAULT_STALE_THRESHOLD,
    ):
        target = Path(outdir).resolve()
        # A sibling, so the lock survives dump_all's swap of the directory itself.
        self.lock_file = target.parent / f".{target.name}.r2glock"
        # Fallback when the parent is read-only (`-o /out` in a read-only
        # container): weaker, but nothing can swap a directory whose parent is
        # read-only anyway.
        self._in_target_lock = target / ".r2glock"
        self._fell_back = False
        self.timeout = float(timeout)
        self.stale_threshold = float(stale_threshold)
        self._fh: TextIO | None = None
        self._acquired = False

    def _try_fall_back_into_target(self) -> bool:
        """Point the lock inside the target directory. True if that is usable.

        Only reached after the sibling failed with an unwritable errno, so it
        cannot mask contention: a held lock is a successful `open()`.
        """
        if self._in_target_lock == self.lock_file:
            return False
        try:
            self._in_target_lock.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            return False
        self.lock_file = self._in_target_lock
        self._fell_back = True
        return True

    def is_taken(self) -> bool:
        """Whether a lock file is there; a killed build's also counts, until the next one."""
        return self.lock_file.exists() or self._in_target_lock.exists()

    def acquire(self) -> None:
        """Acquire the build lock, retrying until timeout."""
        try:
            self.lock_file.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            self._try_fall_back_into_target()
        start_time = time.monotonic()
        # A retryable open() failure, so a timeout spent on it reports that
        # rather than blaming a holder that may not exist.
        held_open_exc: OSError | None = None

        while True:
            fh = None
            try:
                fh = self._open_lock_file()
                if self._try_os_lock(fh) and self._still_the_lock_file(fh):
                    self._fh = fh
                    self._write_metadata(fh)
                    self._acquired = True
                    return
                # Held elsewhere, or the name no longer points at what we locked.
                self._release_os_lock(fh)
                fh.close()
            except OSError as exc:
                if fh is None and exc.errno == errno.ELOOP:
                    raise LockUnavailableError(
                        f"build lock {self.lock_file} is a symlink; refusing to follow it"
                    ) from exc
                # A name the filesystem rejects never becomes openable.
                if fh is None and exc.errno in (errno.EINVAL, errno.ENAMETOOLONG):
                    raise LockUnavailableError(
                        f"cannot create build lock {self.lock_file}: {exc.strerror} "
                        f"-- is the output directory's name valid?"
                    ) from exc
                # Not contention: the lock file cannot be created at all.
                if fh is None and exc.errno in _UNWRITABLE_ERRNOS:
                    if exc.errno in _RETRY_WHILE_HELD:
                        held_open_exc = exc
                    elif not self._fell_back and self._try_fall_back_into_target():
                        continue
                    else:
                        raise LockUnavailableError(
                            f"cannot create build lock {self.lock_file}: {exc.strerror} "
                            f"-- is the output directory's parent read-only?"
                        ) from exc
                if fh is not None:
                    try:
                        fh.close()
                    except OSError:
                        pass

            elapsed = time.monotonic() - start_time
            if elapsed >= self.timeout:
                if held_open_exc is not None:
                    raise LockUnavailableError(
                        f"cannot create build lock {self.lock_file} after {self.timeout:.1f}s: "
                        f"{held_open_exc.strerror} -- another process is holding it open, or the "
                        f"output directory's parent is read-only"
                    ) from held_open_exc
                holder = self._read_holder_metadata()
                # Windows locks the byte a reader needs: a held lock cannot say who has it.
                shown = holder if "pid" in holder else "an unknown process."
                raise LockTimeoutError(
                    f"Timed out after {self.timeout:.1f}s waiting for build lock on {self.lock_file}. "
                    f"Currently held by: {shown}{self._staleness_hint()}"
                )

            time.sleep(LOCK_RETRY_INTERVAL)

    def release(self) -> None:
        """Release the build lock and remove the lock file."""
        if not self._acquired or self._fh is None:
            return

        # Bound before the `try` because the `finally` reads it; False (leave a
        # meaningless lock file behind) is the safe value.
        ours = False
        try:
            # Decided while the descriptor is still open to compare against.
            ours = self._still_the_lock_file(self._fh)
            self._release_os_lock(self._fh)
        finally:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None
            self._acquired = False
            try:
                # Only unlink our own file: after a reclaim the name may be
                # someone else's live lock, and removing it admits a third builder.
                if ours:
                    self.lock_file.unlink(missing_ok=True)
            except OSError:
                pass

    def __enter__(self) -> BuildLock:
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.release()

    def _open_lock_file(self) -> TextIO:
        """Open (creating) the lock file, never through a symlink where the OS allows.

        Following a link planted at the lock path would truncate its target in
        `_write_metadata`.
        """
        return open(self.lock_file, "a+", encoding="utf8", opener=_no_follow_opener)

    def _still_the_lock_file(self, fh: TextIO) -> bool:
        """Whether `fh` is still the file this lock's *name* refers to.

        OS locks attach to the open file, not the path, so a lock taken on a
        file whose name was unlinked (by `release()`, say, between a waiter's
        open and its lock) conflicts with nobody, and two builders would both
        hold the lock and swap one index concurrently. A mismatch discards the
        attempt.
        """
        try:
            locked = os.fstat(fh.fileno())
            named = os.stat(self.lock_file)
        except OSError:
            return False
        return (locked.st_dev, locked.st_ino) == (named.st_dev, named.st_ino)

    def _try_os_lock(self, fh: TextIO) -> bool:
        """Attempt non-blocking OS lock."""
        if sys.platform != "win32":
            try:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except (OSError, ImportError):
                return False
        else:
            try:
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                return True
            except (OSError, ImportError):
                return False

    def _release_os_lock(self, fh: TextIO) -> None:
        """Release OS lock."""
        if sys.platform != "win32":
            try:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except (OSError, ImportError):
                pass
        else:
            try:
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except (OSError, ImportError):
                pass

    def _write_metadata(self, fh: TextIO) -> None:
        """Write who holds the lock, for diagnostics.

        Never the command line: it can hold a `--token`, and a killed build leaves this file.
        """
        try:
            meta = {
                "pid": os.getpid(),
                "host": platform.node(),
                "created_at": time.time(),
            }
            fh.seek(0)
            fh.truncate()
            fh.write(json.dumps(meta, indent=2) + "\n")
            fh.flush()
        except OSError:
            pass

    def _read_holder_metadata(self) -> dict[str, Any]:
        """Read owner metadata from lock file if readable."""
        try:
            parsed = safeio.loads(safeio.read_text(self.lock_file) or "null")
            if isinstance(parsed, dict):
                parsed.pop("command", None)  # an older version's, printed by our caller
                return parsed
        except ValueError:
            pass
        return {"file": str(self.lock_file)}

    def _staleness_hint(self) -> str:
        """A diagnostic suffix for the timeout message, or "".

        Never reclaims: the OS lock is the only authority, and the kernel drops
        it when the holder dies. Deleting an old lock file displaced live holders.
        """
        try:
            age = time.time() - self.lock_file.stat().st_mtime
        except OSError:
            return ""
        if age <= self.stale_threshold:
            return ""
        meta = self._read_holder_metadata()
        pid, host = meta.get("pid"), meta.get("host")
        # Unreadable or another machine's: never "not running".
        if not isinstance(pid, int) or not host:
            state = "unknown"
        elif host != platform.node():
            state = "on another host, so its liveness cannot be checked from here"
        else:
            state = "still running" if _is_pid_alive(pid) else "no longer running"
        return (
            f" The lock has been held for {age / 60:.0f} minutes and its holder is {state}; "
            f"if that process is wedged, stop it rather than deleting the lock file -- "
            f"deleting it while a build is live allows a second build into the same index."
        )
