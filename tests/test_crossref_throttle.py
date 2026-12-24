import threading
import time
import unittest
from datetime import date
from unittest.mock import Mock, patch

import requests

from integrations import crossref


def _response(status=200, headers=None):
    reply = Mock()
    reply.status_code = status
    reply.headers = headers or {}
    reply.json.return_value = {"message": {"items": [], "total-results": 0}}
    if status >= 400:
        reply.raise_for_status.side_effect = requests.HTTPError(str(status))
    return reply


class CrossrefThrottleTests(unittest.TestCase):
    def setUp(self):
        self._reset()
        self.now = 1000.0
        self.waits = []

        def fake_wait(seconds):
            self.waits.append(seconds)
            self.now += seconds

        self.clock_patch = patch.object(crossref, "_clock", lambda: self.now)
        self.wait_patch = patch.object(crossref, "_wait_for_slot", fake_wait)
        self.clock_patch.start()
        self.wait_patch.start()

    def tearDown(self):
        self.wait_patch.stop()
        self.clock_patch.stop()
        self._reset()

    @staticmethod
    def _reset():
        with crossref._throttle:
            crossref._inflight = 0
            crossref._next_start = 0.0
            crossref._cooldown_until = 0.0

    def _call(self, **kwargs):
        return crossref.journal_works_page(
            "0021-9606", today=date(2026, 9, 13), **kwargs
        )

    def test_shared_interval_and_timeout_deducts_wait(self):
        starts = []
        timeouts = []

        def fake_get(url, **kwargs):
            starts.append(self.now)
            timeouts.append(kwargs["timeout"])
            return _response()

        with patch.object(crossref.requests, "get", side_effect=fake_get):
            self._call()
            self._call(timeout=1.5)
        self.assertEqual(starts, [1000.0, 1001.0])
        self.assertEqual(timeouts[0], 15)
        self.assertAlmostEqual(timeouts[1], 0.5)
        self.assertEqual(self.waits, [1.0])

    def test_wait_exhausting_timeout_raises_without_request(self):
        with patch.object(crossref.requests, "get", return_value=_response()) as get:
            self._call()
            with self.assertRaises(TimeoutError):
                self._call(timeout=0.5)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(self.waits, [0.5])

    def test_429_cooldown_and_fast_failure(self):
        responses = [_response(429, {"Retry-After": "5"}), _response()]
        with patch.object(crossref.requests, "get", side_effect=responses) as get:
            with self.assertRaises(requests.HTTPError):
                self._call()
            with self.assertRaises(RuntimeError) as ctx:
                self._call()
            self.assertIn("rate limited", str(ctx.exception).lower())
            self.assertEqual(get.call_count, 1)
            self.assertEqual(self.waits, [])
            self.now = 1005.0
            self._call()
        self.assertEqual(get.call_count, 2)

    def test_429_missing_retry_after_defaults_to_ten_seconds(self):
        responses = [_response(429), _response()]
        with patch.object(crossref.requests, "get", side_effect=responses) as get:
            with self.assertRaises(requests.HTTPError):
                self._call()
            self.now = 1009.9
            with self.assertRaises(RuntimeError):
                self._call()
            self.assertEqual(get.call_count, 1)
            self.now = 1010.0
            self._call()
        self.assertEqual(get.call_count, 2)

    def test_at_most_two_inflight_requests(self):
        lock = threading.Lock()
        state = {"active": 0, "max_active": 0, "calls": 0}
        two_in = threading.Event()
        release = threading.Event()

        def fake_get(url, **kwargs):
            with lock:
                state["active"] += 1
                state["calls"] += 1
                state["max_active"] = max(state["max_active"], state["active"])
                if state["active"] == 2:
                    two_in.set()
            release.wait(5)
            with lock:
                state["active"] -= 1
            return _response()

        errors = []

        def worker():
            try:
                self._call()
            except Exception as exc:  # pragma: no cover - surfaced by assertion
                errors.append(exc)

        with patch.object(crossref, "_MIN_INTERVAL", 0.0), patch.object(
            crossref, "_wait_for_slot", crossref._throttle.wait
        ), patch.object(crossref.requests, "get", side_effect=fake_get):
            first = threading.Thread(target=worker)
            second = threading.Thread(target=worker)
            third = threading.Thread(target=worker)
            first.start()
            second.start()
            self.assertTrue(two_in.wait(5))
            third.start()
            time.sleep(0.05)
            self.assertEqual(state["calls"], 2)
            release.set()
            for thread in (first, second, third):
                thread.join(5)
        self.assertEqual(errors, [])
        self.assertEqual(state["calls"], 3)
        self.assertEqual(state["max_active"], 2)

    def test_doi_lookup_is_not_throttled(self):
        with crossref._throttle:
            crossref._inflight = 2
            crossref._cooldown_until = 2000.0
        with patch.object(crossref.requests, "get", return_value=_response(404)) as get:
            self.assertIsNone(crossref.work_by_doi("10.1/example"))
        self.assertEqual(get.call_count, 1)


if __name__ == "__main__":
    unittest.main()
