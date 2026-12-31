"""The connection pool: waits for a free connection, keeps idle ones, and
replaces stale ones.

psycopg2.connect is replaced with an in-memory stub, so no database is used.
"""
import threading
import types
import unittest
from unittest import mock

import psycopg2
import psycopg2.extensions

from app import pg_compat
from app.busy import ServiceBusy

_SQL = "SELECT 1"


class _FakeCursor:
    """Context-manager cursor that always returns one row."""

    rowcount = 1
    description = None

    def __init__(self, conn):
        self._conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self._conn.server.run(self._conn, sql)

    def fetchone(self):
        return (1,)

    def fetchall(self):
        return [(1,)]

    def fetchmany(self, size=None):
        return [(1,)]

    def close(self):
        pass


class _FakeConn:
    """Stands in for a psycopg2 connection."""

    def __init__(self, server):
        self.server = server
        self.closed = 0
        self.autocommit = False
        self.stale = False
        self.info = types.SimpleNamespace(
            transaction_status=psycopg2.extensions.TRANSACTION_STATUS_IDLE
        )

    def cursor(self, **kwargs):
        return _FakeCursor(self)

    def rollback(self):
        pass

    def close(self):
        self.closed = self.closed or 1


class _Server:
    """Hands out fake connections and injects failures on request."""

    def __init__(self):
        self.lock = threading.Lock()
        self.conns = []
        self.statements = []
        self.fail_connect = False
        self.fail_config = False
        self.fail_next_query = None

    def connect(self, *args, **kwargs):
        with self.lock:
            if self.fail_connect:
                raise psycopg2.OperationalError("could not connect")
            conn = _FakeConn(self)
            self.conns.append(conn)
            return conn

    def run(self, conn, sql):
        with self.lock:
            self.statements.append(sql)
        if conn.stale:
            conn.closed = 2
            raise psycopg2.OperationalError("server closed the connection unexpectedly")
        if sql.startswith("SET"):
            if self.fail_config:
                raise RuntimeError("configuration failed")
            return
        if self.fail_next_query is not None:
            exc, self.fail_next_query = self.fail_next_query, None
            raise exc


class _SignalingSemaphore(threading.BoundedSemaphore):
    """Sets `entered` when a caller starts waiting for a permit."""

    def __init__(self, value):
        super().__init__(value)
        self.entered = threading.Event()

    def acquire(self, *args, **kwargs):
        self.entered.set()
        return super().acquire(*args, **kwargs)


class PoolTests(unittest.TestCase):
    def setUp(self):
        self.server = _Server()
        patcher = mock.patch("psycopg2.connect", side_effect=self.server.connect)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.pool = pg_compat._Pool("postgresql://stub/stub", "market", None)

    def _short_wait(self):
        """Make a caller give up after 0.05s instead of 5s."""
        patcher = mock.patch.object(pg_compat, "_POOL_WAIT_SECONDS", 0.05)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _hold(self, n):
        return [pg_compat.PgConnection(self.pool, set()) for _ in range(n)]

    def test_forty_simultaneous_callers_all_succeed(self):
        """40 callers at once all get a query through; never more than 10 in use."""
        start = threading.Barrier(40)
        lock = threading.Lock()
        state = {"in_use": 0, "peak": 0}
        results, errors = [], []

        def caller():
            try:
                start.wait()
                conn = pg_compat.PgConnection(self.pool, set())
                with lock:
                    state["in_use"] += 1
                    state["peak"] = max(state["peak"], state["in_use"])
                results.append(conn.execute(_SQL).fetchone()[0])
                with lock:
                    state["in_use"] -= 1
                conn.close()
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=caller) for _ in range(40)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertFalse(any(t.is_alive() for t in threads))
        self.assertEqual(errors, [])
        self.assertEqual(results, [1] * 40)
        self.assertLessEqual(state["peak"], pg_compat._POOL_MAX)

    def test_eleventh_caller_waits_then_succeeds(self):
        """An 11th caller waits for a permit and gets one when another is returned."""
        sem = _SignalingSemaphore(pg_compat._POOL_MAX)
        self.pool._permits = sem
        held = self._hold(10)
        results, errors = [], []

        def caller():
            try:
                conn = pg_compat.PgConnection(self.pool, set())
                results.append(conn.execute(_SQL).fetchone()[0])
                conn.close()
            except BaseException as exc:
                errors.append(exc)

        t = threading.Thread(target=caller)
        t.start()
        self.assertTrue(sem.entered.wait(timeout=5))
        held.pop().close()
        t.join(timeout=5)
        self.assertFalse(t.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(results, [1])
        for c in held:
            c.close()

    def test_eleventh_caller_times_out_then_recovers(self):
        """An 11th caller gets ServiceBusy; after a return, a new caller works."""
        self._short_wait()
        held = self._hold(10)
        with self.assertRaises(ServiceBusy):
            pg_compat.PgConnection(self.pool, set())
        held.pop().close()
        conn = pg_compat.PgConnection(self.pool, set())
        self.assertEqual(conn.execute(_SQL).fetchone()[0], 1)
        conn.close()
        for c in held:
            c.close()

    def test_configuration_failure_leaks_nothing(self):
        """Twelve failed configurations leave no permit taken and close each bad connection."""
        self._short_wait()
        self.server.fail_config = True
        for _ in range(12):
            with self.assertRaises(RuntimeError):
                pg_compat.PgConnection(self.pool, set())
        self.assertTrue(all(c.closed for c in self.server.conns))
        self.server.fail_config = False
        held = self._hold(10)
        with self.assertRaises(ServiceBusy):
            pg_compat.PgConnection(self.pool, set())
        for c in held:
            c.close()

    def test_connect_failure_leaks_no_permit(self):
        """Twelve failed connects leave no permit taken."""
        self._short_wait()
        first = pg_compat.PgConnection(self.pool, set())
        self.server.fail_connect = True
        for _ in range(12):
            with self.assertRaises(psycopg2.OperationalError):
                pg_compat.PgConnection(self.pool, set())
        self.server.fail_connect = False
        held = self._hold(9)
        with self.assertRaises(ServiceBusy):
            pg_compat.PgConnection(self.pool, set())
        first.close()
        for c in held:
            c.close()

    def test_three_stale_idle_connections_are_replaced(self):
        """Three dropped idle connections in a row are swapped out and the query succeeds."""
        held = self._hold(3)
        for c in held:
            c.close()
        for raw in self.server.conns:
            raw.stale = True
        conn = pg_compat.PgConnection(self.pool, set())
        self.assertEqual(conn.execute(_SQL).fetchone()[0], 1)
        conn.close()
        self.assertTrue(all(c.closed for c in self.server.conns[:3]))

    def test_failed_replacement_then_close_releases_once(self):
        """A failed replacement releases its permit once; close() after it does nothing."""
        self._short_wait()
        held = self._hold(1)
        held[0].close()
        self.server.conns[0].stale = True
        self.server.fail_connect = True
        conn = pg_compat.PgConnection(self.pool, set())
        with self.assertRaises(psycopg2.OperationalError):
            conn.execute(_SQL)
        conn.close()
        self.server.fail_connect = False
        held = self._hold(10)
        with self.assertRaises(ServiceBusy):
            pg_compat.PgConnection(self.pool, set())
        for c in held:
            c.close()

    def test_close_that_fails_does_not_release_twice(self):
        """If putconn fails in close(), a second close() does not release the permit again."""
        self._short_wait()
        conn = pg_compat.PgConnection(self.pool, set())
        real_putconn = self.pool._pool.putconn

        def returns_then_fails(raw, *args, **kwargs):
            real_putconn(raw, *args, **kwargs)
            raise psycopg2.pool.PoolError("pool closed")

        with mock.patch.object(self.pool._pool, "putconn", side_effect=returns_then_fails):
            with self.assertRaises(psycopg2.pool.PoolError):
                conn.close()
        conn.close()
        held = self._hold(10)
        with self.assertRaises(ServiceBusy):
            pg_compat.PgConnection(self.pool, set())
        for c in held:
            c.close()

    def test_error_after_first_statement_is_not_retried(self):
        """A non-connection OperationalError after the first statement is raised once."""
        conn = pg_compat.PgConnection(self.pool, set())
        conn.execute(_SQL)
        self.server.fail_next_query = psycopg2.OperationalError("disk full")
        before = len(self.server.statements)
        with self.assertRaises(psycopg2.OperationalError):
            conn.execute(_SQL)
        self.assertEqual(len(self.server.statements) - before, 1)
        self.assertEqual(len(self.server.conns), 1)
        conn.close()

    def test_ten_returned_keep_pool_idle_connections(self):
        """Returning 10 connections keeps _POOL_IDLE idle and closes the rest."""
        held = self._hold(10)
        for c in held:
            c.close()
        self.assertEqual(len(self.pool._pool._pool), pg_compat._POOL_IDLE)
        self.assertEqual(
            sum(c.closed for c in self.server.conns), 10 - pg_compat._POOL_IDLE
        )


if __name__ == "__main__":
    unittest.main()
