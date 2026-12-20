"""Per-account and per-partner-key limits on Connect runs (in-process sliding window)."""

from __future__ import annotations

import hashlib
import time
from collections import defaultdict, deque


def key_fingerprint(secret: str) -> str:
    """Rate-limit by a hash of the key, so the key itself is never held here."""
    return hashlib.sha256(secret.encode()).hexdigest()[:16]


class RateLimiter:
    def __init__(self, limit: int, window_seconds: float) -> None:
        self._limit = limit
        self._window = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, *keys: str) -> bool:
        """Record one hit against every key, only if all of them are under the limit."""
        now = time.monotonic()
        for key in keys:
            hits = self._hits[key]
            while hits and now - hits[0] >= self._window:
                hits.popleft()
            if len(hits) >= self._limit:
                return False
        for key in keys:
            self._hits[key].append(now)
        return True
