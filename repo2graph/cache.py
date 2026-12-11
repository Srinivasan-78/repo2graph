"""A bounded, expiring result cache for repeated tool calls.

Agents re-ask the same question within a loop; the cache turns the repeat into a
dict lookup instead of re-scoring the index. It is bounded (LRU), expiring (the
index on disk may be rebuilt by something else), and cleared on any rebuild
this process makes.
"""

import hashlib
import json
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

# Entries kept before the least recently used is evicted.
DEFAULT_MAX_SIZE = 256
# Seconds an entry is served before it is recomputed.
DEFAULT_TTL = 60.0

# Cache metadata advertised on MCP list/read responses, in milliseconds.
# The tool set does not change while a process lives.
TOOLS_LIST_TTL_MS = 3_600_000
# resources/list and resources/read answer from the index on disk, which can be
# rebuilt under a running server, so they are cached briefly and per session.
RESOURCES_LIST_TTL_MS = 60_000
RESOURCES_READ_TTL_MS = 30_000

CACHE_METADATA: dict[str, dict[str, Any]] = {
    "tools/list": {"ttlMs": TOOLS_LIST_TTL_MS, "cacheScope": "global"},
    "prompts/list": {"ttlMs": TOOLS_LIST_TTL_MS, "cacheScope": "global"},
    "resources/list": {"ttlMs": RESOURCES_LIST_TTL_MS, "cacheScope": "session"},
    "resources/read": {"ttlMs": RESOURCES_READ_TTL_MS, "cacheScope": "session"},
}

# Tool results worth caching. repo_map is cheap, but the most repeated call.
CACHEABLE_TOOLS = ("repo_map", "repo_search", "repo_neighbours")


def cache_metadata(method: str) -> dict[str, Any]:
    """The `ttlMs`/`cacheScope` hints for one MCP method.

    Args:
        method: An MCP method name, e.g. "tools/list".

    Returns:
        The hint mapping, or an empty dict for a method with no hints.
    """
    return dict(CACHE_METADATA.get(method, {}))


def make_key(tool: str, params: Any) -> str:
    """A total, stable cache key for one tool call.

    Args:
        tool: Tool name.
        params: The caller's arguments.

    Returns:
        A string key of bounded length. Equal arguments always produce equal
        keys, whatever the insertion order, and no argument value can make this
        raise.
    """
    try:
        body = json.dumps(
            params or {}, sort_keys=True, default=str, ensure_ascii=False, separators=(",", ":")
        )
    except (TypeError, ValueError):
        # Unserialisable arguments (mixed-type keys, a cycle).
        body = repr(params)
    # A digest, because `dispatch` keys on the raw arguments, before any handler
    # caps their length: kept whole, 256 one-megabyte queries hold 256 MB of keys.
    return f"{tool}\x00{hashlib.sha256(body.encode('utf8', 'surrogatepass')).hexdigest()}"


class ResultCache:
    """A thread-safe LRU cache with per-entry expiry.

    Args:
        max_size: Entries kept before the least recently used is evicted. 0 or
            less disables the cache entirely, which stays a valid configuration
            rather than an error.
        ttl: Seconds an entry may be served for.
        clock: Monotonic time source, injected so tests can advance it without
            sleeping.
    """

    def __init__(
        self,
        max_size: int = DEFAULT_MAX_SIZE,
        ttl: float = DEFAULT_TTL,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_size = int(max_size)
        self.ttl = float(ttl)
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self.hits = 0
        self.misses = 0
        self.evictions = 0

    @property
    def enabled(self) -> bool:
        """False when the cache is configured away; every call is then a miss."""
        return self.max_size > 0 and self.ttl > 0

    def get(self, key: str) -> Any:
        """Return the cached value for `key`, or None when there is none.

        An expired entry is dropped and counted as a miss, so a caller cannot
        tell "expired" from "never seen" -- which is the point.

        Args:
            key: A key from `make_key`.

        Returns:
            The cached value, or None.
        """
        if not self.enabled:
            with self._lock:
                self.misses += 1
            return None
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                self.misses += 1
                return None
            expires_at, value = entry
            if self._clock() >= expires_at:
                del self._entries[key]
                self.misses += 1
                return None
            self._entries.move_to_end(key)
            self.hits += 1
            return value

    def put(self, key: str, value: Any) -> None:
        """Store `value` under `key`, evicting the oldest entry if needed."""
        if not self.enabled:
            return
        with self._lock:
            if key in self._entries:
                self._entries.move_to_end(key)
            self._entries[key] = (self._clock() + self.ttl, value)
            while len(self._entries) > self.max_size:
                self._entries.popitem(last=False)
                self.evictions += 1

    def clear(self) -> int:
        """Drop every entry. Called whenever the index is rebuilt.

        Counters are deliberately *not* reset: they describe the life of the
        process, and zeroing them on every rebuild would hide exactly the churn
        an operator is looking at them to find.

        Returns:
            How many entries were dropped.
        """
        with self._lock:
            dropped = len(self._entries)
            self._entries.clear()
            return dropped

    def stats(self) -> dict[str, Any]:
        """Counters for the `repo_cache_stats` tool.

        Returns:
            hits, misses, size, max_size and ttl_s, plus eviction and hit-rate
            figures an operator needs to tell a working cache from a thrashing
            one. A cache at max_size with a hit rate near zero is sized wrong,
            and neither number says that alone.
        """
        with self._lock:
            total = self.hits + self.misses
            return {
                "hits": self.hits,
                "misses": self.misses,
                "size": len(self._entries),
                "max_size": self.max_size,
                "ttl_s": int(self.ttl),
                "evictions": self.evictions,
                "hit_rate": round(self.hits / total, 3) if total else 0.0,
                "enabled": self.enabled,
            }
