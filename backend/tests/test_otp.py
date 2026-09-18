"""Unit tests for app.services.otp (pure)."""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.otp import (  # noqa: E402
    CODE_LENGTH,
    CODE_TTL_MINUTES,
    MAX_ATTEMPTS,
    PURPOSE_RESET_PASSWORD,
    PURPOSE_VERIFY_EMAIL,
    RESEND_COOLDOWN_SECONDS,
    build_code_document,
    code_matches,
    generate_code,
    hash_code,
    in_cooldown,
    is_usable,
    normalize_code,
)

KEY = "unit-test-secret"
EMAIL = "george@example.com"
T0 = datetime(2026, 9, 17, 9, 0, tzinfo=timezone.utc)


class TestGenerateCode(unittest.TestCase):
    def test_always_six_digits(self):
        for _ in range(500):
            code = generate_code()
            self.assertEqual(len(code), CODE_LENGTH)
            self.assertTrue(code.isdigit())

    def test_leading_zeros_are_kept(self):
        # 500 draws make a code below 100000 near-certain (1 - 0.9^500).
        self.assertTrue(any(generate_code().startswith("0") for _ in range(500)))


class TestNormalizeCode(unittest.TestCase):
    def test_spaces_and_dashes_are_tolerated(self):
        for raw in ("123456", " 123 456 ", "123-456", "\t123456\n"):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_code(raw), "123456")

    def test_wrong_shapes_are_rejected(self):
        for raw in (None, "", "12345", "1234567", "12a456", "abcdef", "１２３４５６"):
            with self.subTest(raw=raw):
                self.assertIsNone(normalize_code(raw))

    def test_integers_are_accepted_as_text(self):
        self.assertEqual(normalize_code(123456), "123456")


class TestHashing(unittest.TestCase):
    def test_hash_is_not_the_code(self):
        self.assertNotIn("123456", hash_code("123456", KEY, EMAIL, PURPOSE_VERIFY_EMAIL))

    def test_right_code_matches(self):
        stored = hash_code("123456", KEY, EMAIL, PURPOSE_VERIFY_EMAIL)
        self.assertTrue(code_matches(stored, "123456", KEY, EMAIL, PURPOSE_VERIFY_EMAIL))

    def test_wrong_code_does_not_match(self):
        stored = hash_code("123456", KEY, EMAIL, PURPOSE_VERIFY_EMAIL)
        self.assertFalse(code_matches(stored, "123457", KEY, EMAIL, PURPOSE_VERIFY_EMAIL))

    def test_code_is_bound_to_address_purpose_and_key(self):
        stored = hash_code("123456", KEY, EMAIL, PURPOSE_VERIFY_EMAIL)
        self.assertFalse(code_matches(stored, "123456", KEY, "other@example.com", PURPOSE_VERIFY_EMAIL))
        self.assertFalse(code_matches(stored, "123456", KEY, EMAIL, PURPOSE_RESET_PASSWORD))
        self.assertFalse(code_matches(stored, "123456", "another-key", EMAIL, PURPOSE_VERIFY_EMAIL))

    def test_missing_values_never_match(self):
        self.assertFalse(code_matches("", "123456", KEY, EMAIL, PURPOSE_VERIFY_EMAIL))
        self.assertFalse(code_matches(None, "123456", KEY, EMAIL, PURPOSE_VERIFY_EMAIL))
        stored = hash_code("123456", KEY, EMAIL, PURPOSE_VERIFY_EMAIL)
        self.assertFalse(code_matches(stored, "", KEY, EMAIL, PURPOSE_VERIFY_EMAIL))


class TestCodeDocument(unittest.TestCase):
    def test_shape_and_expiry(self):
        doc = build_code_document(EMAIL, PURPOSE_VERIFY_EMAIL, "h", T0)
        self.assertEqual(doc["attempts"], 0)
        self.assertEqual(doc["expires_at"], T0 + timedelta(minutes=CODE_TTL_MINUTES))
        self.assertNotIn("code", doc)

    def test_unknown_purpose_is_refused(self):
        with self.assertRaises(ValueError):
            build_code_document(EMAIL, "make_me_admin", "h", T0)


class TestUsability(unittest.TestCase):
    def setUp(self):
        self.doc = build_code_document(EMAIL, PURPOSE_VERIFY_EMAIL, "h", T0)

    def test_fresh_code_is_usable(self):
        self.assertTrue(is_usable(self.doc, T0 + timedelta(minutes=1)))

    def test_expired_code_is_not(self):
        self.assertFalse(is_usable(self.doc, T0 + timedelta(minutes=CODE_TTL_MINUTES, seconds=1)))

    def test_used_up_code_is_not(self):
        self.doc["attempts"] = MAX_ATTEMPTS
        self.assertFalse(is_usable(self.doc, T0))

    def test_naive_timestamps_from_mongo_are_understood(self):
        self.doc["expires_at"] = self.doc["expires_at"].replace(tzinfo=None)
        self.assertTrue(is_usable(self.doc, T0))

    def test_no_code_is_not_usable(self):
        self.assertFalse(is_usable(None, T0))


class TestCooldown(unittest.TestCase):
    def test_within_and_after_cooldown(self):
        doc = build_code_document(EMAIL, PURPOSE_VERIFY_EMAIL, "h", T0)
        self.assertTrue(in_cooldown(doc, T0 + timedelta(seconds=RESEND_COOLDOWN_SECONDS - 1)))
        self.assertFalse(in_cooldown(doc, T0 + timedelta(seconds=RESEND_COOLDOWN_SECONDS)))

    def test_no_previous_code_means_no_cooldown(self):
        self.assertFalse(in_cooldown(None, T0))


if __name__ == "__main__":
    unittest.main()
