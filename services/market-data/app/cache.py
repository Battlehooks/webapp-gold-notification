"""In-process cache of encoded JSON responses. Concurrent callers for the same
key share one computation, so a burst of identical requests costs one db read.
Has no FastAPI dependency; main.py decides what goes in the key."""
from __future__ import annotations

import time
from collections import OrderedDict
from threading import Event, Lock

from app.busy import ServiceBusy


class _Flight:
    """One computation in progress. Followers wait on `event`, then read
    `value` or re-raise `error`; both are set before the event is."""

    __slots__ = ("event", "value", "error")

    def __init__(self) -> None:
        self.event = Event()
        self.value = None
        self.error = None


class ResponseCache:
    def __init__(
        self,
        ttl: float = 30.0,
        max_entries: int = 256,
        max_bytes: int = 16 * 1024 * 1024,
        max_item_bytes: int = 1024 * 1024,
        wait_seconds: float = 25.0,
        clock=time.monotonic,
    ) -> None:
        self._ttl = ttl
        self._max_entries = max_entries
        self._max_bytes = max_bytes
        self._max_item_bytes = max_item_bytes
        self._wait_seconds = wait_seconds
        self._clock = clock
        self._lock = Lock()
        # key -> (expires, body), least recently used first.
        self._entries: OrderedDict = OrderedDict()
        self._bytes = 0
        self._inflight: dict = {}

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._bytes = 0

    def get(self, key, compute) -> bytes:
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                expires, body = entry
                if self._clock() < expires:
                    self._entries.move_to_end(key)
                    return body
                self._drop(key)
            flight = self._inflight.get(key)
            if flight is None:
                flight = _Flight()
                self._inflight[key] = flight
                leader = True
            else:
                leader = False
        if not leader:
            return self._follow(flight)
        return self._lead(key, flight, compute)

    def _follow(self, flight: _Flight) -> bytes:
        # Waiting outside the lock, so other keys and the leader's store go on.
        if not flight.event.wait(self._wait_seconds):
            raise ServiceBusy("this result is still being computed, try again shortly")
        if flight.error is not None:
            raise flight.error
        return flight.value

    def _lead(self, key, flight: _Flight, compute) -> bytes:
        try:
            # Taken before compute, so the entry never outlives ttl from the read.
            started = self._clock()
            flight.value = compute()
            return flight.value
        except BaseException as exc:
            flight.error = exc
            raise
        finally:
            with self._lock:
                try:
                    if flight.error is None:
                        self._store(key, flight.value, started)
                finally:
                    # Same lock block as the store, so no second leader can start in between.
                    if self._inflight.get(key) is flight:
                        del self._inflight[key]
                    flight.event.set()

    def _store(self, key, body: bytes, started: float) -> None:
        now = self._clock()
        expires = started + self._ttl
        if now >= expires or len(body) > self._max_item_bytes:
            return
        if key in self._entries:
            self._drop(key)
        for stale in [k for k, (exp, _) in self._entries.items() if now >= exp]:
            self._drop(stale)
        self._entries[key] = (expires, body)
        self._bytes += len(body)
        while self._entries and (
            len(self._entries) > self._max_entries or self._bytes > self._max_bytes
        ):
            self._drop(next(iter(self._entries)))

    def _drop(self, key) -> None:
        _, body = self._entries.pop(key)
        self._bytes -= len(body)
