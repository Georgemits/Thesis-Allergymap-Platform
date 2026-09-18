"""Unit tests for app.services.sessions (pure)."""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.sessions import (  # noqa: E402
    LAST_SEEN_RESOLUTION,
    USER_AGENT_MAX_LENGTH,
    build_session,
    hash_token,
    is_active,
    needs_touch,
    new_token,
)

T0 = datetime(2026, 9, 17, 9, 0, tzinfo=timezone.utc)
LIFETIME = timedelta(days=14)


class TestTokens(unittest.TestCase):
    def test_tokens_are_long_and_unique(self):
        tokens = {new_token() for _ in range(1000)}
        self.assertEqual(len(tokens), 1000)
        self.assertTrue(all(len(t) >= 43 for t in tokens))

    def test_hash_is_stable_and_not_the_token(self):
        token = new_token()
        self.assertEqual(hash_token(token), hash_token(token))
        self.assertNotEqual(hash_token(token), token)
        self.assertEqual(len(hash_token(token)), 64)


class TestBuildSession(unittest.TestCase):
    def test_only_the_hash_is_stored(self):
        token = new_token()
        doc = build_session("user-1", token, T0, LIFETIME, "Mozilla/5.0")
        self.assertNotIn(token, doc.values())
        self.assertEqual(doc["token_hash"], hash_token(token))
        self.assertEqual(doc["user_id"], "user-1")
        self.assertEqual(doc["expires_at"], T0 + LIFETIME)

    def test_user_agent_is_truncated(self):
        doc = build_session("u", new_token(), T0, LIFETIME, "x" * 1000)
        self.assertEqual(len(doc["user_agent"]), USER_AGENT_MAX_LENGTH)

    def test_missing_user_agent_is_fine(self):
        self.assertEqual(build_session("u", new_token(), T0, LIFETIME)["user_agent"], "")


class TestActivity(unittest.TestCase):
    def setUp(self):
        self.doc = build_session("u", new_token(), T0, LIFETIME)

    def test_active_until_expiry(self):
        self.assertTrue(is_active(self.doc, T0 + LIFETIME - timedelta(seconds=1)))
        self.assertFalse(is_active(self.doc, T0 + LIFETIME))

    def test_naive_expiry_from_mongo_is_understood(self):
        self.doc["expires_at"] = self.doc["expires_at"].replace(tzinfo=None)
        self.assertTrue(is_active(self.doc, T0))

    def test_missing_session_is_not_active(self):
        self.assertFalse(is_active(None, T0))
        self.assertFalse(is_active({}, T0))

    def test_last_seen_is_refreshed_sparingly(self):
        self.assertFalse(needs_touch(self.doc, T0 + LAST_SEEN_RESOLUTION - timedelta(seconds=1)))
        self.assertTrue(needs_touch(self.doc, T0 + LAST_SEEN_RESOLUTION))
        self.assertTrue(needs_touch({}, T0))


if __name__ == "__main__":
    unittest.main()
