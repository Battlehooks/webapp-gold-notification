"""In-memory rate limiting for /chat. Stdlib only.

Counters live in this process, so they reset on restart and assume the single
uvicorn worker in the Dockerfile; a second worker would get its own budget.
"""
from __future__ import annotations

import collections
import ipaddress
import math
import threading
import time
from collections import deque
from collections.abc import Callable

SECONDS_PER_DAY = 86400
DAILY_DETAIL = "The assistant has reached its daily question limit. Please try again tomorrow."


class RateLimited(Exception):
    def __init__(self, detail: str, retry_after: int) -> None:
        super().__init__(detail)
        self.detail = detail
        self.retry_after = retry_after


def _client_detail(retry_after: int) -> str:
    minutes = math.ceil(retry_after / 60)
    unit = "minute" if minutes == 1 else "minutes"
    return f"Too many questions from your connection. Please try again in {minutes} {unit}."


def _retry_after(seconds: float) -> int:
    return max(1, math.ceil(seconds))


def _normalize(text: str) -> str | None:
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    if ip.version == 4:
        return str(ip)
    if ip.ipv4_mapped is not None:
        return str(ip.ipv4_mapped)
    # One customer usually owns a whole /64, so rotating addresses inside it
    # must not buy a fresh bucket. Built from the int so a scope id can't break it.
    return str(ipaddress.IPv6Network((int(ip), 64), strict=False))


def client_key(forwarded_for: list[str], peer: str | None) -> str:
    # Use the rightmost entry of the last header line. Caddy (no trusted_proxies)
    # replaces the client's own X-Forwarded-For with the address it saw, and
    # even if a proxy appended instead, only the last entry is the one our
    # proxy wrote. Leftmost entries are client-supplied and would give a new
    # bucket per request.
    if forwarded_for:
        candidate = forwarded_for[-1].split(",")[-1].strip()
        key = _normalize(candidate)
        if key is not None:
            return key
    if peer and peer.strip():
        text = peer.strip()
        return _normalize(text) or text
    return "unknown"


class ChatRateLimiter:
    def __init__(
        self,
        per_client: int,
        window_seconds: int,
        per_day: int,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._per_client = per_client
        self._window = window_seconds
        self._per_day = per_day
        self._clock = clock
        self._lock = threading.Lock()
        # Clients ordered by their newest accepted hit, oldest first, so expired
        # clients can be dropped from the front. Only accepted requests get an entry.
        self._hits: collections.OrderedDict[str, deque[float]] = collections.OrderedDict()
        self._day = -1
        self._day_count = 0

    def check(self, client: str) -> None:
        # The clock is read under the lock so the ordering above holds across threads.
        with self._lock:
            now = self._clock()
            self._drop_expired_clients(now)

            day = int(now // SECONDS_PER_DAY)
            if day != self._day:
                self._day = day
                self._day_count = 0
            if self._day_count >= self._per_day:
                next_midnight = (day + 1) * SECONDS_PER_DAY
                raise RateLimited(DAILY_DETAIL, _retry_after(next_midnight - now))

            # A zero or negative limit can never be met, so there is no oldest
            # hit to wait on; fall back to the full window.
            if self._per_client <= 0:
                retry = _retry_after(self._window)
                raise RateLimited(_client_detail(retry), retry)

            hits = self._hits.get(client)
            if hits is None:
                hits = deque()
            cutoff = now - self._window
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= self._per_client:
                wait = hits[0] + self._window - now
                retry = _retry_after(wait)
                raise RateLimited(_client_detail(retry), retry)

            hits.append(now)
            self._hits[client] = hits
            self._hits.move_to_end(client)
            self._day_count += 1

    def _drop_expired_clients(self, now: float) -> None:
        cutoff = now - self._window
        while self._hits:
            newest = next(iter(self._hits.values()))[-1]
            if newest > cutoff:
                break
            self._hits.popitem(last=False)
