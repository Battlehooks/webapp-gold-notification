"""ResponseCache, and the endpoint behaviour main.py builds on it.

Fake clocks and events stand in for time: nothing here sleeps. Every join and
wait has a timeout, so a bug fails the test instead of hanging the run.
"""
import asyncio
import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from app import cache, db, main
from app.busy import ServiceBusy

JOIN = 10  # seconds


class FakeClock:
    def __init__(self, now: float = 0.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


class Recorder:
    """A compute() that counts calls, can block on a gate, and can fail."""

    def __init__(self, value=b"v", gate=None, error=None):
        self.value = value
        self.gate = gate
        self.error = error
        self.calls = 0
        self.entered = threading.Event()

    def __call__(self):
        self.calls += 1
        self.entered.set()
        if self.gate is not None:
            self.gate.wait(JOIN)
        if self.error is not None:
            raise self.error
        return self.value


class WaitCounter:
    """Set `ready` once `expected` threads have entered Event.wait()."""

    def __init__(self, expected: int):
        self.expected = expected
        self.count = 0
        self.lock = threading.Lock()
        self.ready = threading.Event()

    def entered(self) -> None:
        with self.lock:
            self.count += 1
            if self.count == self.expected:
                self.ready.set()


def counting_event(counter: WaitCounter):
    class CountingEvent(threading.Event):
        def wait(self, timeout=None):
            counter.entered()
            return super().wait(timeout)

    return CountingEvent


class Race:
    """`callers` threads ask for one key at the same moment. The leader's
    compute blocks on `gate` until every follower is inside Event.wait(), so
    none of them can start a second computation."""

    def __init__(self, response_cache, key, compute, callers: int, gate: threading.Event):
        self.cache = response_cache
        self.key = key
        self.compute = compute
        self.callers = callers
        self.gate = gate
        self.results: list = []
        self.errors: list = []
        self._lock = threading.Lock()

    def _caller(self, barrier: threading.Barrier) -> None:
        try:
            barrier.wait(JOIN)
            value = self.cache.get(self.key, self.compute)
            with self._lock:
                self.results.append(value)
        except BaseException as exc:
            with self._lock:
                self.errors.append(exc)

    def run(self):
        """Returns (all followers blocked, results, errors)."""
        counter = WaitCounter(self.callers - 1)
        barrier = threading.Barrier(self.callers)
        threads = [
            threading.Thread(target=self._caller, args=(barrier,), daemon=True)
            for _ in range(self.callers)
        ]
        with mock.patch.object(cache, "Event", counting_event(counter)):
            for t in threads:
                t.start()
            ready = counter.ready.wait(JOIN)
            self.gate.set()
            for t in threads:
                t.join(JOIN)
        return ready, self.results, self.errors


def asgi_get(path: str):
    """GET through the real ASGI app (routing, middleware, exception handlers).
    The lifespan is not run, so the scheduler stays off."""

    async def run():
        messages = []
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [],
            "client": ("test", 0),
            "server": ("test", 80),
        }

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            messages.append(message)

        await main.app(scope, receive, send)
        start = messages[0]
        headers = {k.decode().lower(): v.decode() for k, v in start["headers"]}
        body = b"".join(m.get("body", b"") for m in messages[1:])
        return start["status"], headers, body

    return asyncio.run(run())


def stamp(delta: timedelta) -> str:
    """A UTC 'YYYY-MM-DD HH:MM:SS' time, `delta` before now, as stored."""
    return (datetime.now(timezone.utc) - delta).strftime("%Y-%m-%d %H:%M:%S")


def add_prices(rows) -> None:
    conn = db.connect()
    try:
        conn.executemany(
            "INSERT INTO prices (source, sell, buyback, source_updated_at, fetched_at) "
            "VALUES (?, ?, ?, ?, ?)",
            [(source, sell, sell, None, at) for source, sell, at in rows],
        )
        conn.commit()
    finally:
        conn.close()


class DbCase(unittest.TestCase):
    """Points the service at a temp SQLite file and starts with an empty cache."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for patcher in (
            mock.patch.object(db, "DB_PATH", Path(tmp.name) / "market.db"),
            mock.patch.object(db, "DATABASE_URL", ""),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        main._cache.clear()


class CacheTests(unittest.TestCase):
    def test_hit_returns_stored_bytes_without_computing(self):
        c = cache.ResponseCache(clock=FakeClock())
        first = Recorder(b"one")
        self.assertEqual(c.get("k", first), b"one")
        second = Recorder(b"two")
        self.assertEqual(c.get("k", second), b"one")
        self.assertEqual((first.calls, second.calls), (1, 0))

    def test_entry_expires_exactly_at_ttl(self):
        clock = FakeClock(100.0)
        c = cache.ResponseCache(ttl=30, clock=clock)
        compute = Recorder(b"v")
        c.get("k", compute)
        clock.now = 129.999
        c.get("k", compute)
        self.assertEqual(compute.calls, 1)
        clock.now = 130.0
        c.get("k", compute)
        self.assertEqual(compute.calls, 2)

    def test_lifetime_counts_from_start_of_computation(self):
        clock = FakeClock(0.0)
        c = cache.ResponseCache(ttl=30, clock=clock)

        def slow():
            clock.now = 10.0  # the computation itself takes 10 s
            return b"v"

        c.get("k", slow)
        clock.now = 29.0
        self.assertEqual(c.get("k", Recorder(b"new")), b"v")
        clock.now = 30.0
        self.assertEqual(c.get("k", Recorder(b"new")), b"new")

    def test_result_already_expired_at_store_is_not_kept(self):
        clock = FakeClock(0.0)
        c = cache.ResponseCache(ttl=30, clock=clock)

        def too_slow():
            clock.now = 31.0
            return b"late"

        self.assertEqual(c.get("k", too_slow), b"late")
        self.assertEqual(len(c), 0)

    def test_errors_are_not_cached(self):
        c = cache.ResponseCache(clock=FakeClock())
        failing = Recorder(error=RuntimeError("boom"))
        with self.assertRaises(RuntimeError):
            c.get("k", failing)
        self.assertEqual(c.get("k", Recorder(b"ok")), b"ok")
        self.assertEqual(len(c), 1)

    def test_twenty_simultaneous_callers_compute_once(self):
        gate = threading.Event()
        compute = Recorder(b"v", gate=gate)
        race = Race(cache.ResponseCache(wait_seconds=JOIN), "k", compute, 20, gate)
        ready, results, errors = race.run()
        self.assertTrue(ready, "followers never all blocked")
        self.assertEqual(errors, [])
        self.assertEqual(compute.calls, 1)
        self.assertEqual(results, [b"v"] * 20)

    def test_different_keys_do_not_block_each_other(self):
        c = cache.ResponseCache(wait_seconds=JOIN, clock=FakeClock())
        gate = threading.Event()
        slow = Recorder(b"slow", gate=gate)
        leader = threading.Thread(target=c.get, args=("a", slow), daemon=True)
        leader.start()
        self.assertTrue(slow.entered.wait(JOIN))
        self.assertEqual(c.get("b", Recorder(b"fast")), b"fast")
        gate.set()
        leader.join(JOIN)
        self.assertFalse(leader.is_alive())
        self.assertEqual(c.get("a", Recorder(b"x")), b"slow")

    def test_error_reaches_waiters_and_is_not_cached(self):
        gate = threading.Event()
        compute = Recorder(gate=gate, error=ValueError("nope"))
        race = Race(cache.ResponseCache(wait_seconds=JOIN), "k", compute, 3, gate)
        ready, results, errors = race.run()
        self.assertTrue(ready)
        self.assertEqual(results, [])
        self.assertEqual(len(errors), 3)
        self.assertTrue(all(isinstance(e, ValueError) for e in errors))
        self.assertEqual(compute.calls, 1)

    def test_waiter_timeout_raises_service_busy(self):
        c = cache.ResponseCache(wait_seconds=0, clock=FakeClock())
        gate = threading.Event()
        slow = Recorder(b"slow", gate=gate)
        leader = threading.Thread(target=c.get, args=("k", slow), daemon=True)
        leader.start()
        self.assertTrue(slow.entered.wait(JOIN))
        with self.assertRaises(ServiceBusy) as ctx:
            c.get("k", Recorder(b"never"))
        self.assertIn("try again shortly", str(ctx.exception))
        gate.set()
        leader.join(JOIN)
        self.assertEqual(c.get("k", Recorder(b"x")), b"slow")

    def test_entry_bound_evicts_least_recently_used(self):
        c = cache.ResponseCache(max_entries=2, clock=FakeClock())
        c.get("a", Recorder(b"a"))
        c.get("b", Recorder(b"b"))
        c.get("a", Recorder(b"x"))  # a hit: a becomes the most recent
        c.get("c", Recorder(b"c"))  # over the bound: b goes
        self.assertEqual(len(c), 2)
        a, b = Recorder(b"A2"), Recorder(b"B2")
        self.assertEqual(c.get("a", a), b"a")
        self.assertEqual(c.get("b", b), b"B2")
        self.assertEqual((a.calls, b.calls), (0, 1))

    def test_byte_bound_evicts_until_within_limit(self):
        c = cache.ResponseCache(max_bytes=10, clock=FakeClock())
        c.get("a", Recorder(b"123456"))
        c.get("b", Recorder(b"123456"))  # 12 bytes: a goes
        self.assertEqual(len(c), 1)
        again = Recorder(b"123456")
        c.get("a", again)
        self.assertEqual(again.calls, 1)

    def test_clear_empties_the_cache(self):
        c = cache.ResponseCache(max_bytes=10, clock=FakeClock())
        c.get("a", Recorder(b"12345"))
        c.clear()
        self.assertEqual(len(c), 0)
        c.get("b", Recorder(b"12345"))
        c.get("c", Recorder(b"12345"))  # still 10 bytes, so nothing is evicted
        self.assertEqual(len(c), 2)

    def test_oversize_body_is_shared_but_not_stored(self):
        gate = threading.Event()
        compute = Recorder(b"0123456789", gate=gate)
        c = cache.ResponseCache(max_item_bytes=5, wait_seconds=JOIN, clock=FakeClock())
        ready, results, errors = Race(c, "k", compute, 3, gate).run()
        self.assertTrue(ready)
        self.assertEqual(errors, [])
        self.assertEqual(results, [b"0123456789"] * 3)
        self.assertEqual(len(c), 0)
        self.assertEqual(c.get("k", compute), b"0123456789")
        self.assertEqual(compute.calls, 2)


class EndpointCacheTests(DbCase):
    def test_new_price_appears_after_expiry_and_hits_open_no_db(self):
        clock = FakeClock(1000.0)
        with mock.patch.object(main, "_cache", cache.ResponseCache(ttl=30, clock=clock)):
            add_prices([("btc", 100.0, stamp(timedelta(minutes=10)))])
            first = json.loads(main.prices("btc", 30, None).body)
            add_prices([("btc", 200.0, stamp(timedelta(minutes=5)))])
            with mock.patch.object(db, "connect", wraps=db.connect) as connect:
                clock.now = 1029.0
                hit = json.loads(main.prices("btc", 30, None).body)
                self.assertEqual(connect.call_count, 0)
                clock.now = 1030.0
                fresh = json.loads(main.prices("btc", 30, None).body)
                self.assertEqual(connect.call_count, 1)
        self.assertEqual([p["sell"] for p in first["points"]], [100.0])
        self.assertEqual(hit, first)
        self.assertEqual([p["sell"] for p in fresh["points"]], [100.0, 200.0])

    def test_unknown_source_is_404_and_not_cached(self):
        with self.assertRaises(HTTPException) as ctx:
            main.prices("nope", 30, None)
        self.assertEqual(ctx.exception.status_code, 404)
        self.assertEqual(len(main._cache), 0)

    def test_no_price_history_404_is_not_cached(self):
        with self.assertRaises(HTTPException) as ctx:
            main.signal_for_source("btc", 30)
        self.assertEqual(ctx.exception.status_code, 404)
        self.assertEqual(len(main._cache), 0)
        add_prices([("btc", 100.0 + k, stamp(timedelta(days=k))) for k in range(60, 0, -1)])
        body = json.loads(main.signal_for_source("btc", 30).body)
        self.assertEqual(body["source"], "btc")

    def test_health_is_async_and_not_cached(self):
        self.assertTrue(asyncio.iscoroutinefunction(main.health))
        status, _, body = asgi_get("/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"status": "ok"})
        self.assertEqual(len(main._cache), 0)

    def test_busy_handler_returns_503_with_retry_after(self):
        handler = main.app.exception_handlers[ServiceBusy]
        response = asyncio.run(handler(None, ServiceBusy("busy for now")))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers["retry-after"], "2")
        self.assertEqual(json.loads(response.body), {"detail": "busy for now"})

    def test_busy_from_a_waiting_request_is_503_end_to_end(self):
        gate = threading.Event()
        compute = Recorder(b"{}", gate=gate)
        patched = cache.ResponseCache(wait_seconds=0)
        with mock.patch.object(main, "_cache", patched):
            leader = threading.Thread(
                target=patched.get, args=(("prices", "btc", 30, None), compute), daemon=True
            )
            leader.start()
            self.assertTrue(compute.entered.wait(JOIN))
            status, headers, body = asgi_get("/prices/btc")
            gate.set()
            leader.join(JOIN)
        self.assertEqual(status, 503)
        self.assertEqual(headers["retry-after"], "2")
        self.assertIn("try again shortly", json.loads(body)["detail"])

    def test_health_answers_while_a_price_build_is_in_flight(self):
        gate = threading.Event()
        compute = Recorder(b"{}", gate=gate)
        patched = cache.ResponseCache(wait_seconds=JOIN)
        with mock.patch.object(main, "_cache", patched):
            leader = threading.Thread(
                target=patched.get, args=(("prices", "btc", 30, None), compute), daemon=True
            )
            leader.start()
            self.assertTrue(compute.entered.wait(JOIN))
            status, _, _ = asgi_get("/health")
            gate.set()
            leader.join(JOIN)
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
