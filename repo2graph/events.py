"""Structured events on stderr: one JSON object per line, never fatal.

stderr, never stdout. stdout carries either the answer a user is piping into a
file or the MCP server's JSON-RPC stream, and one stray line on either ends the
session. Everything here writes to stderr for that reason alone.

Two rules hold for every function in this module:

* **It cannot raise.** These are diagnostics. A logger that takes down the
  command it was reporting on is worse than no logger, so encoding failures,
  closed pipes and unserialisable payloads all degrade to something printable
  or to silence -- never to a traceback reaching the caller.
* **It cannot emit a partial line.** A SIEM tailing this parses line by line, so
  a record is assembled as one string and written once.

`write_safe` is the single stdout/stderr write path for the whole package. A
redirected Windows stdout is a cp1252 TextIOWrapper, and Git Bash hands a piped
one `errors='surrogateescape'` -- which still raises on any character cp1252
lacks. Both are handled here rather than at each call site.
"""

import json
import os
import re
import sys
from datetime import UTC, datetime
from typing import Any, TextIO


def shell_arg(path: str | os.PathLike[str]) -> str:
    """`path` quoted for pasting into this platform's shell, when it needs it."""
    path = str(path)
    # `~` expands only at the start; Windows short names (RUNNER~1) carry it mid-path.
    # A backslash separates on Windows; a POSIX shell drops it unless it is quoted.
    plain = r"[\w./\\:+@~-]+" if os.name == "nt" else r"[\w./:+@~-]+"
    if re.fullmatch(f"(?!~){plain}", path):
        return path
    if os.name == "nt":
        if re.search(r"[$`']", path):  # PowerShell expands these inside "..."
            return "'" + path.replace("'", "''") + "'"
        return f'"{path}"'  # cmd and PowerShell both take a double-quoted path
    import shlex

    return shlex.quote(path)


def is_debug_mode() -> bool:
    """Return True if REPO2GRAPH_DEBUG environment variable is enabled."""
    val = os.environ.get("REPO2GRAPH_DEBUG", "").strip().lower()
    return val in ("1", "true", "yes", "on")


def reraise_if_debug(exc: BaseException | None = None) -> None:
    """Re-raise the current or given exception if debug mode is active."""
    if is_debug_mode():
        if exc is not None:
            raise exc
        cur = sys.exc_info()[1]
        if cur is not None:
            raise cur


# Error handlers that cannot raise: each one maps an unencodable character to a
# substitute. "surrogateescape"/"surrogatepass" are absent on purpose -- they
# round-trip lone surrogates but still raise on, say, U+2192 under cp1252, which
# is exactly the piped-Git-Bash case this guard exists for.
SAFE_ERRORS = frozenset({"replace", "backslashreplace", "xmlcharrefreplace", "namereplace"})


def encodable(text: str, stream: Any) -> str:
    """Return `text` reduced to something `stream` is guaranteed to accept.

    The stream's encoding and error handler are read at call time, not at import
    time: tests replace `sys.stdout` after import, and a caller may reconfigure
    it mid-run.

    Args:
        text: The text about to be written.
        stream: The destination stream, inspected for `.encoding`/`.errors`.

    Returns:
        `text` unchanged when the stream can represent it, otherwise the same
        text with unrepresentable characters replaced.
    """
    errors = getattr(stream, "errors", "strict") or "strict"
    if errors in SAFE_ERRORS:
        return text
    enc = getattr(stream, "encoding", None) or "utf8"
    try:
        text.encode(enc, errors)
        return text
    except UnicodeEncodeError:
        try:
            return text.encode(enc, "replace").decode(enc, "replace")
        except (UnicodeDecodeError, LookupError):
            pass
    except LookupError:
        # The stream named an encoding Python does not have (Windows can
        # report "cp0"). That says nothing about what the stream can *accept*,
        # so round-trip through UTF-8 rather than flattening to ascii -- which
        # would replace characters like "é" that were never the problem.
        try:
            return text.encode("utf8", "replace").decode("utf8", "replace")
        except UnicodeDecodeError:
            pass
    except Exception:  # noqa: BLE001 - resilience boundary: mock or buggy stream must not crash caller
        # A mock stream whose .encode path misbehaves must not become the
        # caller's problem; fall through to the ascii floor.
        pass
    # The floor: ascii always exists, and "replace" always terminates.
    return text.encode("ascii", "replace").decode("ascii", "replace")


def write_safe(stream: Any, text: str, newline: str = "\n") -> None:
    """Write `text` to `stream`, replacing anything it cannot encode.

    Never raises: a UnicodeEncodeError, a closed stream or a broken pipe all end
    as silence rather than as an exception in the caller.

    Args:
        stream: Destination, typically `sys.stdout` or `sys.stderr`.
        text: The line to write, without a trailing newline.
        newline: Appended to `text`; pass "" to suppress it.
    """
    if stream is None:
        return
    try:
        stream.write(encodable(text, stream) + newline)
    except (UnicodeEncodeError, UnicodeDecodeError):
        # encodable() should have prevented this; if a stream lied about its
        # encoding, fall back to the hardest floor there is.
        try:
            stream.write(text.encode("ascii", "replace").decode("ascii") + newline)
        except Exception:  # noqa: BLE001 - resilience boundary: diagnostics writer must never raise
            return
    except Exception:  # noqa: BLE001 - resilience boundary: closed or broken pipe must end silently
        return
    try:
        stream.flush()
    except Exception:  # noqa: BLE001 - resilience boundary: stream.flush failure ignored
        pass


def diagnostic(text: str) -> None:
    """One human-readable line on stderr: a warning, a note or an error.

    The single way repo2graph talks to a person outside its JSON output (#43):
    `emit()` is for structured events a program reads; this is for sentences.
    Resolves `sys.stderr` at call time and, like `write_safe`, never raises.
    """
    write_safe(sys.stderr, text)


def timestamp() -> str:
    """An ISO-8601 UTC timestamp with millisecond precision.

    Returns:
        e.g. `"2026-09-16T10:31:07.482Z"`. Milliseconds rather than
        microseconds because that is what the audit record format specifies and
        what most SIEM ingesters expect.
    """
    now = datetime.now(UTC)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def emit(
    event: str, level: str = "warning", stream: TextIO | None = None, **fields: Any
) -> dict[str, Any]:
    """Write one structured event as a single JSON line on stderr.

    Args:
        event: Machine-readable event name, e.g. `"rag_fusion_disabled"`.
        level: Severity label; "warning" by default.
        stream: Destination; defaults to `sys.stderr` resolved at call time.
        **fields: Additional JSON-serialisable fields merged into the record.

    Returns:
        The record that was emitted, so callers and tests can assert on it
        without re-parsing stderr.
    """
    record: dict[str, Any] = {"ts": timestamp(), "level": level, "event": event}
    if fields:
        try:
            from . import security

            for k, v in fields.items():
                record[k] = security.sanitize_value(str(k), v)
        except Exception:  # noqa: BLE001 - resilience boundary: sanitizer failure fails closed
            # Fail closed: if the sanitiser itself breaks, the raw values are
            # exactly what must not reach stderr. Keep the keys so the event
            # stays diagnosable, drop every value (code-scanning #3/#4).
            record.update({str(k): "[unsanitised value dropped]" for k in fields})
    try:
        line = json.dumps(record, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        # A field that will not serialise must not lose the whole event.
        line = json.dumps(
            {
                "ts": record["ts"],
                "level": level,
                "event": event,
                "error": "unserialisable event fields",
            }
        )
    write_safe(sys.stderr if stream is None else stream, line)
    return record
