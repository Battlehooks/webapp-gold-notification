"""Tests for /chat rate limiting and for /narrate staying open. Run from services/insight:

    python -m unittest discover -s tests -v

No HTTP client library is used: requests go straight to main.app as an ASGI app.
"""
from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
import unittest
import uuid
from unittest import mock

from app import main
from app.narration import GROUPS
from app.rate_limit import DAILY_DETAIL, ChatRateLimiter, RateLimited, client_key

# Noon UTC on a fixed day, so the seconds to the next UTC midnight are 43200.
DAY_NUMBER = 20000
BASE = DAY_NUMBER * 86400 + 43200
PEER = ("203.0.113.5", 50000)


class FakeClock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class SlowClock(FakeClock):
    def __call__(self) -> float:
        time.sleep(0.001)
        return self.now


def call(method, path, body=None, headers=(), client=PEER):
    """Drive main.app once and return (status, lowercased headers, parsed JSON)."""
    payload = b"" if body is None else json.dumps(body).encode()
    raw_headers = [(b"content-type", b"application/json")]
    # Lowercase byte names and a list of tuples, so repeated header lines survive.
    raw_headers += [(name.lower().encode("latin-1"), value.encode("latin-1")) for name, value in headers]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": raw_headers,
        "client": client,
        "server": ("testserver", 80),
    }
    inbox = [{"type": "http.request", "body": payload, "more_body": False}]
    sent = []

    async def receive():
        return inbox.pop(0) if inbox else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    asyncio.run(main.app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    out_headers = {k.decode().lower(): v.decode() for k, v in start["headers"]}
    raw = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], out_headers, json.loads(raw) if raw else None


class ChatHttpTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock(BASE)
        self.limiter = ChatRateLimiter(10, 600, 300, clock=self.clock)
        patched_limiter = mock.patch.object(main, "chat_limiter", self.limiter)
        patched_limiter.start()
        self.addCleanup(patched_limiter.stop)

        answer = mock.patch("app.main.chat.answer", return_value="ok")
        self.answer = answer.start()
        self.addCleanup(answer.stop)

        # Any real HTTP call from the chat path would be a bug: it spends quota.
        no_network = mock.patch(
            "requests.sessions.Session.request", side_effect=AssertionError("network call in test")
        )
        no_network.start()
        self.addCleanup(no_network.stop)

    def set_limiter(self, per_client: int, window: int, per_day: int) -> None:
        self.limiter = ChatRateLimiter(per_client, window, per_day, clock=self.clock)
        main.chat_limiter = self.limiter

    def chat(self, headers=(), client=PEER, message="hi", chat_id="c1"):
        body = {"chat_id": chat_id, "message": message}
        return call("POST", "/chat", body, headers, client)

    def ask_ok(self, headers=(), client=PEER):
        status, _, _ = self.chat(headers, client)
        self.assertEqual(status, 200)


class ChatLimitHttpTests(ChatHttpTestCase):
    def test_eleventh_request_in_window_is_429_and_skips_model(self) -> None:
        for _ in range(10):
            self.ask_ok()
        status, headers, body = self.chat()
        self.assertEqual(status, 429)
        self.assertIsInstance(body["detail"], str)
        self.assertEqual(body["detail"], "Too many questions from your connection. Please try again in 10 minutes.")
        self.assertEqual(headers["retry-after"], "600")
        self.assertEqual(self.answer.call_count, 10)

    def test_retry_after_uses_oldest_hit_in_window(self) -> None:
        self.ask_ok()  # oldest hit, at BASE
        self.clock.now = BASE + 100
        for _ in range(9):
            self.ask_ok()
        self.clock.now = BASE + 200
        status, headers, _ = self.chat()
        self.assertEqual(status, 429)
        # Oldest hit + window - now = BASE + 600 - (BASE + 200). Newest would give 500.
        self.assertEqual(headers["retry-after"], "400")

    def test_window_expiry_allows_again_at_exact_boundary(self) -> None:
        self.ask_ok()
        self.clock.now = BASE + 100
        for _ in range(9):
            self.ask_ok()
        self.clock.now = BASE + 599
        status, headers, _ = self.chat()
        self.assertEqual(status, 429)
        self.assertEqual(headers["retry-after"], "1")

        self.clock.now = BASE + 600  # the BASE hit is now exactly one window old, so expired
        self.ask_ok()
        status, headers, _ = self.chat()
        self.assertEqual(status, 429)
        self.assertEqual(headers["retry-after"], "100")  # oldest left is BASE+100

    def test_other_client_is_unaffected(self) -> None:
        for _ in range(10):
            self.ask_ok(client=("198.51.100.1", 1))
        status, _, _ = self.chat(client=("198.51.100.1", 1))
        self.assertEqual(status, 429)
        self.ask_ok(client=("198.51.100.2", 1))

    def test_spoofed_leftmost_entries_share_bucket_with_same_rightmost(self) -> None:
        # The peer stays fixed, as it would behind Caddy; only the header changes.
        for i in range(10):
            self.ask_ok(headers=[("X-Forwarded-For", f"192.0.2.{i}, 198.51.100.7")], client=("127.0.0.1", 1))
        status, _, _ = self.chat(
            headers=[("X-Forwarded-For", "192.0.2.99, 198.51.100.7")], client=("127.0.0.1", 1)
        )
        self.assertEqual(status, 429)
        # A different rightmost entry is a different bucket, even from the same peer.
        self.ask_ok(headers=[("X-Forwarded-For", "198.51.100.8")], client=("127.0.0.1", 1))

    def test_separate_header_lines_use_the_last_line(self) -> None:
        for _ in range(10):
            self.ask_ok(headers=[("X-Forwarded-For", "192.0.2.1"), ("X-Forwarded-For", "198.51.100.7")])
        status, _, _ = self.chat(headers=[("X-Forwarded-For", "198.51.100.7")])
        self.assertEqual(status, 429)

    def test_no_header_falls_back_to_peer(self) -> None:
        for _ in range(10):
            self.ask_ok(client=("203.0.113.9", 1))
        status, _, _ = self.chat(client=("203.0.113.9", 1))
        self.assertEqual(status, 429)
        self.ask_ok(client=("203.0.113.10", 1))

    def test_garbage_header_falls_back_to_peer(self) -> None:
        garbage = [("X-Forwarded-For", "not-an-ip, ")]
        for _ in range(10):
            self.ask_ok(headers=garbage, client=("203.0.113.9", 1))
        status, _, _ = self.chat(headers=garbage, client=("203.0.113.9", 1))
        self.assertEqual(status, 429)
        # Same garbage from a different peer must not share that bucket.
        self.ask_ok(headers=garbage, client=("203.0.113.10", 1))

    def test_ipv6_same_slash64_shares_and_other_slash64_does_not(self) -> None:
        for host in ("2001:db8:1:2::1", "2001:db8:1:2:ffff:ffff:ffff:ffff"):
            for _ in range(5):
                self.ask_ok(headers=[("X-Forwarded-For", host)])
        status, _, _ = self.chat(headers=[("X-Forwarded-For", "2001:db8:1:2::abcd")])
        self.assertEqual(status, 429)
        self.ask_ok(headers=[("X-Forwarded-For", "2001:db8:1:3::1")])

    def test_global_cap_across_clients_and_resets_next_utc_day(self) -> None:
        self.set_limiter(10, 600, 3)
        for i in range(3):
            self.ask_ok(client=(f"198.51.100.{i}", 1))
        status, headers, body = self.chat(client=("198.51.100.200", 1))
        self.assertEqual(status, 429)
        self.assertEqual(body["detail"], DAILY_DETAIL)
        self.assertEqual(headers["retry-after"], "43200")  # noon to next UTC midnight

        self.clock.now = BASE + 3600
        _, headers, _ = self.chat(client=("198.51.100.200", 1))
        self.assertEqual(headers["retry-after"], "39600")

        self.clock.now = BASE + 43200 + 1  # 00:00:01 UTC the next day
        self.ask_ok(client=("198.51.100.200", 1))

    def test_client_rejected_requests_do_not_consume_global_quota(self) -> None:
        self.set_limiter(1, 600, 2)
        self.ask_ok(client=("198.51.100.1", 1))
        status, _, body = self.chat(client=("198.51.100.1", 1))
        self.assertEqual(status, 429)
        self.assertNotEqual(body["detail"], DAILY_DETAIL)
        self.ask_ok(client=("198.51.100.2", 1))  # the second daily slot is still free
        status, _, body = self.chat(client=("198.51.100.3", 1))
        self.assertEqual(status, 429)
        self.assertEqual(body["detail"], DAILY_DETAIL)

    def test_oversize_message_is_422_and_2000_is_accepted(self) -> None:
        status, _, _ = self.chat(message="x" * 2001)
        self.assertEqual(status, 422)
        self.assertEqual(self.answer.call_count, 0)
        self.assertEqual(self.chat(message="x" * 2000)[0], 200)

    def test_chat_id_length_limits(self) -> None:
        status, _, _ = self.chat(chat_id="c" * 65)
        self.assertEqual(status, 422)
        self.assertEqual(self.chat(chat_id="c" * 64)[0], 200)
        self.assertEqual(self.chat(chat_id=f"web-{uuid.uuid4()}")[0], 200)

    def test_validation_failure_costs_no_quota(self) -> None:
        self.set_limiter(1, 600, 300)
        self.assertEqual(self.chat(message="x" * 2001, client=("198.51.100.1", 1))[0], 422)
        self.ask_ok(client=("198.51.100.1", 1))
        self.assertEqual(self.chat(client=("198.51.100.1", 1))[0], 429)

    def test_zero_per_client_limit_rejects_cleanly(self) -> None:
        self.set_limiter(0, 600, 300)
        status, headers, body = self.chat()
        self.assertEqual(status, 429)
        self.assertEqual(headers["retry-after"], "600")
        self.assertIn("minutes", body["detail"])

    def test_zero_daily_limit_rejects_cleanly(self) -> None:
        self.set_limiter(10, 600, 0)
        status, headers, body = self.chat()
        self.assertEqual(status, 429)
        self.assertEqual(body["detail"], DAILY_DETAIL)
        self.assertEqual(headers["retry-after"], "43200")

    def test_accepted_request_returns_reply(self) -> None:
        status, _, body = self.chat(chat_id="c9")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"chat_id": "c9", "reply": "ok"})


class NarrateStaysOpenTests(ChatHttpTestCase):
    def test_narrate_is_not_rate_limited_when_chat_limiter_is_exhausted(self) -> None:
        self.set_limiter(1, 600, 300)
        self.ask_ok()
        self.assertEqual(self.chat()[0], 429)

        stats = {"pegadaian": {"signal": "WAIT", "price": 1000}}
        group = sorted(GROUPS)[0]
        with mock.patch("app.main.market_data_client.get_group_signals", return_value={"sources": stats}), \
                mock.patch("app.main.news.context_headlines", return_value=[]), \
                mock.patch("app.main.llm_reasoning", return_value=None), \
                mock.patch("app.main.format_summary", return_value="summary"), \
                mock.patch("app.main.db.connect", return_value=mock.MagicMock()), \
                mock.patch("app.main.db.save_analysis_run"):
            for _ in range(2):
                status, _, body = call("POST", "/narrate", {"group": group})
                self.assertEqual(status, 200)
                self.assertEqual(body["group"], group)
                self.assertEqual(body["summary_text"], "summary")


class ClientKeyTests(unittest.TestCase):
    def test_rightmost_entry_of_last_line_wins(self) -> None:
        self.assertEqual(client_key(["1.1.1.1, 2.2.2.2"], "9.9.9.9"), "2.2.2.2")
        self.assertEqual(client_key(["1.1.1.1", " 2.2.2.2 "], "9.9.9.9"), "2.2.2.2")

    def test_ipv4_mapped_ipv6_is_the_ipv4_address(self) -> None:
        self.assertEqual(client_key(["::ffff:198.51.100.7"], None), "198.51.100.7")
        self.assertEqual(client_key([], "::ffff:198.51.100.7"), "198.51.100.7")

    def test_ipv6_is_its_slash64(self) -> None:
        self.assertEqual(client_key(["2001:db8:1:2::1"], None), "2001:db8:1:2::/64")
        self.assertEqual(client_key(["2001:db8:1:2:ffff::1"], None), "2001:db8:1:2::/64")

    def test_missing_or_invalid_header_uses_peer(self) -> None:
        self.assertEqual(client_key([], "203.0.113.5"), "203.0.113.5")
        self.assertEqual(client_key(["junk"], "203.0.113.5"), "203.0.113.5")
        self.assertEqual(client_key(["1.1.1.1, "], "203.0.113.5"), "203.0.113.5")

    def test_unparsable_peer_is_returned_as_text_and_none_is_unknown(self) -> None:
        self.assertEqual(client_key([], "not-a-host"), "not-a-host")
        self.assertEqual(client_key([], None), "unknown")
        self.assertEqual(client_key([], ""), "unknown")


class ChatRateLimiterTests(unittest.TestCase):
    def test_expired_clients_are_dropped_from_memory(self) -> None:
        clock = FakeClock(BASE)
        limiter = ChatRateLimiter(2, 600, 100, clock=clock)
        limiter.check("a")
        limiter.check("b")
        clock.now = BASE + 601
        limiter.check("c")
        self.assertEqual(list(limiter._hits), ["c"])

    def test_rejected_clients_are_never_stored(self) -> None:
        clock = FakeClock(BASE)
        limiter = ChatRateLimiter(1, 600, 1, clock=clock)
        limiter.check("a")
        with self.assertRaises(RateLimited):
            limiter.check("a")  # client limit
        with self.assertRaises(RateLimited):
            limiter.check("b")  # daily cap
        self.assertEqual(list(limiter._hits), ["a"])
        self.assertEqual(len(limiter._hits["a"]), 1)

        zero = ChatRateLimiter(0, 600, 10, clock=clock)
        with self.assertRaises(RateLimited):
            zero.check("x")
        self.assertEqual(list(zero._hits), [])

    def test_fifty_threads_on_one_client_get_exactly_the_limit(self) -> None:
        # The clock sleeps inside check, so other threads run mid-call if the lock is
        # missing. With the short switch interval below, that is likely to let extra requests through.
        limiter = ChatRateLimiter(10, 600, 300, clock=SlowClock(BASE))
        barrier = threading.Barrier(50)
        results: list[bool] = []

        def worker() -> None:
            barrier.wait()
            try:
                limiter.check("one")
                results.append(True)
            except RateLimited:
                results.append(False)

        # Switch threads far more often, so an unlocked check would interleave.
        old_interval = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        try:
            threads = [threading.Thread(target=worker) for _ in range(50)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        finally:
            sys.setswitchinterval(old_interval)
        self.assertEqual(len(results), 50)
        self.assertEqual(results.count(True), 10)


if __name__ == "__main__":
    unittest.main()
