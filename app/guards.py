"""Lightweight in-memory rate limiting and TTL result caching for public deployments."""

from __future__ import annotations

from collections import deque
import ipaddress
import time
from typing import Any
from fastapi import HTTPException, Request


class SlidingWindowLimiter:
    """Per-IP sliding-window rate limiter with bounded client tracking."""

    def __init__(
        self,
        max_requests: int,
        window_seconds: int = 60,
        max_clients: int = 4096,
    ) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.max_clients = max(1, max_clients)
        self._hits: dict[str, deque[float]] = {}

    def clear(self) -> None:
        """Remove all tracked client buckets."""
        self._hits.clear()

    def _evict_if_needed(self, cutoff: float) -> None:
        stale_keys = [
            k for k, dq in self._hits.items()
            if not dq or dq[-1] <= cutoff
        ]
        for k in stale_keys:
            self._hits.pop(k, None)
        while len(self._hits) >= self.max_clients:
            oldest_key = min(
                self._hits,
                key=lambda k: self._hits[k][-1] if self._hits[k] else float("-inf"),
            )
            self._hits.pop(oldest_key, None)

    def check(self, key: str, now: float | None = None) -> None:
        """Record a request for `key` or raise HTTP 429 when limit is exceeded."""
        ts = time.monotonic() if now is None else now
        cutoff = ts - self.window_seconds
        bucket = self._hits.get(key)
        if bucket is not None:
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if not bucket:
                self._hits.pop(key, None)
                bucket = None

        if bucket is None:
            if len(self._hits) >= self.max_clients:
                self._evict_if_needed(cutoff)
            bucket = deque()
            self._hits[key] = bucket

        if len(bucket) >= self.max_requests:
            retry_after = max(1, int(self.window_seconds - (ts - bucket[0])))
            raise HTTPException(
                status_code=429,
                detail=f"Rate limit exceeded ({self.max_requests} requests / {self.window_seconds}s). Retry in {retry_after}s.",
                headers={"Retry-After": str(retry_after)},
            )
        bucket.append(ts)


class TTLCache:
    """Bounded in-memory TTL cache for deterministic responses."""

    def __init__(self, ttl_seconds: int = 90, max_entries: int = 256) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_entries = max(1, max_entries)
        self._store: dict[str, tuple[float, Any]] = {}

    def clear(self) -> None:
        """Remove all cached entries."""
        self._store.clear()

    def get(self, key: str, now: float | None = None) -> Any | None:
        if self.ttl_seconds <= 0:
            return None
        ts = time.monotonic() if now is None else now
        item = self._store.get(key)
        if item is None:
            return None
        created_at, value = item
        if (ts - created_at) >= self.ttl_seconds:
            self._store.pop(key, None)
            return None
        return value

    def set(self, key: str, value: Any, now: float | None = None) -> None:
        if self.ttl_seconds <= 0:
            return
        ts = time.monotonic() if now is None else now
        if key not in self._store and len(self._store) >= self.max_entries:
            expired = [
                k for k, (created_at, _) in self._store.items()
                if (ts - created_at) >= self.ttl_seconds
            ]
            for k in expired:
                self._store.pop(k, None)
            if len(self._store) >= self.max_entries:
                oldest_key = min(self._store, key=lambda k: self._store[k][0])
                self._store.pop(oldest_key, None)
        self._store[key] = (ts, value)


def _parse_ip(raw: str) -> str | None:
    candidate = raw.strip()
    if not candidate:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def client_ip_from_request(
    request: Request,
    trusted_proxies: frozenset[str] = frozenset(),
) -> str:
    """Extract client IP, honoring X-Forwarded-For only from trusted proxies."""
    peer_host = request.client.host if request.client and request.client.host else ""
    peer_ip = _parse_ip(peer_host) or (peer_host.strip() or "unknown")

    if peer_ip in trusted_proxies or peer_host in trusted_proxies:
        forwarded = request.headers.get("x-forwarded-for", "").strip()
        if forwarded:
            hops = [part.strip() for part in forwarded.split(",") if part.strip()]
            for hop in reversed(hops):
                parsed = _parse_ip(hop)
                if parsed is None:
                    continue
                if parsed not in trusted_proxies:
                    return parsed
    return peer_ip
