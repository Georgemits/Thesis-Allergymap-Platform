"""Unit tests for redaction.py -- secrets must never reach logs or MongoDB."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from redaction import REDACTED, mask_mongo_uri, redact_secrets  # noqa: E402

FAKE_KEY = "AIzaSyFAKE" + "0" * 29


class TestRedactSecrets(unittest.TestCase):
    def test_removes_key_from_a_query_string(self):
        text = "403 Client Error: Forbidden for url: https://pollen.googleapis.com/v1?key=abc123&days=5"
        self.assertEqual(
            redact_secrets(text),
            f"403 Client Error: Forbidden for url: https://pollen.googleapis.com/v1?key={REDACTED}&days=5",
        )

    def test_removes_google_shaped_keys_anywhere(self):
        self.assertEqual(redact_secrets(f"bad key {FAKE_KEY}."), f"bad key {REDACTED}.")

    def test_removes_explicit_secrets(self):
        self.assertEqual(redact_secrets("token s3cret expired", ("s3cret", "")), f"token {REDACTED} expired")

    def test_leaves_ordinary_text_alone(self):
        text = "date outside Google's 5-day forecast window"
        self.assertEqual(redact_secrets(text), text)

    def test_empty_values_pass_through(self):
        self.assertIsNone(redact_secrets(None))
        self.assertEqual(redact_secrets(""), "")

    def test_is_idempotent(self):
        once = redact_secrets(f"url?key={FAKE_KEY}&days=5")
        self.assertEqual(redact_secrets(once), once)


class TestMaskMongoUri(unittest.TestCase):
    def test_hides_the_password(self):
        self.assertEqual(
            mask_mongo_uri("mongodb+srv://george:pa55word@cluster0.example.net/allergymap?retryWrites=true"),
            f"mongodb+srv://george:{REDACTED}@cluster0.example.net/allergymap?retryWrites=true",
        )

    def test_uri_without_credentials_is_unchanged(self):
        uri = "mongodb://mongo:27017/allergymap"
        self.assertEqual(mask_mongo_uri(uri), uri)

    def test_empty_values_pass_through(self):
        self.assertIsNone(mask_mongo_uri(None))


if __name__ == "__main__":
    unittest.main()
