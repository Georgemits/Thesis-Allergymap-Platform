"""Tests for app.utils.throttle against an in-memory MongoDB (mongomock)."""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from support import mongomock, requires_mongomock  # noqa: E402

from app.utils import throttle  # noqa: E402

T0 = datetime(2026, 9, 17, 9, 0, tzinfo=timezone.utc)


@requires_mongomock
class TestThrottle(unittest.TestCase):
    def setUp(self):
        self.col = mongomock.MongoClient().db[throttle.COLLECTION_NAME]
        self.key = throttle.throttle_key("login-email", "George@Example.com")

    def test_key_does_not_contain_the_value(self):
        self.assertNotIn("george", self.key.lower())
        self.assertTrue(self.key.startswith("login-email:"))
        self.assertEqual(self.key, throttle.throttle_key("login-email", " george@example.com "))

    def test_counts_within_a_window(self):
        for expected in (1, 2, 3):
            self.assertEqual(throttle.hit(self.col, self.key, 60, T0), expected)

    def test_limit_blocks_until_the_window_ends(self):
        for _ in range(3):
            throttle.hit(self.col, self.key, 60, T0)
        self.assertIsNone(throttle.retry_after(self.col, self.key, 4, T0))
        self.assertEqual(throttle.retry_after(self.col, self.key, 3, T0 + timedelta(seconds=15)), 45)
        self.assertIsNone(throttle.retry_after(self.col, self.key, 3, T0 + timedelta(seconds=60)))

    def test_a_new_window_starts_after_expiry(self):
        throttle.hit(self.col, self.key, 60, T0)
        throttle.hit(self.col, self.key, 60, T0)
        self.assertEqual(throttle.hit(self.col, self.key, 60, T0 + timedelta(seconds=61)), 1)

    def test_reset(self):
        throttle.hit(self.col, self.key, 60, T0)
        throttle.reset(self.col, self.key)
        self.assertIsNone(self.col.find_one({"_id": self.key}))
        throttle.reset(self.col, "unknown-key")  # no error

    def test_unknown_key_is_not_blocked(self):
        self.assertIsNone(throttle.retry_after(self.col, "nothing-yet", 1, T0))


if __name__ == "__main__":
    unittest.main()
