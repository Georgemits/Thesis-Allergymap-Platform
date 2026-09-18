"""Unit tests for app.models.user (pure, no Mongo)."""

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.models.user import (  # noqa: E402
    EMAIL_MAX_LENGTH,
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
    PUBLIC_USER_FIELDS,
    USER_SCHEMA_VERSION,
    build_user,
    normalize_email,
    public_user,
    validate_password,
)

T0 = datetime(2026, 9, 17, 9, 30, tzinfo=timezone.utc)


class TestNormalizeEmail(unittest.TestCase):
    def test_trimmed_and_lower_cased(self):
        self.assertEqual(normalize_email("  George.M@Example.COM "), "george.m@example.com")

    def test_common_valid_shapes_pass(self):
        for raw in ("a@b.gr", "first.last+tag@upatras.gr", "x_y-z@sub.domain.eu"):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_email(raw), raw.lower())

    def test_missing_or_blank_is_rejected(self):
        for raw in (None, "", "   "):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    normalize_email(raw)

    def test_non_strings_are_rejected(self):
        for raw in (123, ["a@b.gr"], {"email": "a@b.gr"}, True):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    normalize_email(raw)

    def test_malformed_addresses_are_rejected(self):
        for raw in ("george", "george@", "@example.com", "a@b", "a b@c.gr", "a@b@c.gr"):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    normalize_email(raw)

    def test_length_limits(self):
        local = "a" * 64
        domain = "b" * (EMAIL_MAX_LENGTH - len(local) - 1 - 3) + ".gr"
        self.assertEqual(len(f"{local}@{domain}"), EMAIL_MAX_LENGTH)
        normalize_email(f"{local}@{domain}")
        with self.assertRaises(ValueError):
            normalize_email(f"{local}@x{domain}")          # one over the total
        with self.assertRaises(ValueError):
            normalize_email(f"{'a' * 65}@example.com")      # local part too long


class TestValidatePassword(unittest.TestCase):
    def test_valid_password_is_returned_unchanged(self):
        self.assertEqual(validate_password("  spaced out  "), "  spaced out  ")

    def test_too_short_is_rejected(self):
        with self.assertRaises(ValueError):
            validate_password("x" * (PASSWORD_MIN_LENGTH - 1))

    def test_bounds_are_inclusive(self):
        validate_password("x" * PASSWORD_MIN_LENGTH)
        validate_password("x" * PASSWORD_MAX_LENGTH)

    def test_too_long_is_rejected(self):
        with self.assertRaises(ValueError):
            validate_password("x" * (PASSWORD_MAX_LENGTH + 1))

    def test_missing_or_wrong_type_is_rejected(self):
        for raw in (None, "", 12345678, ["password1"]):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    validate_password(raw)


class TestBuildUser(unittest.TestCase):
    def test_document_shape(self):
        doc = build_user("a@b.gr", "hash", now=T0)
        self.assertEqual(doc["email"], "a@b.gr")
        self.assertEqual(doc["password_hash"], "hash")
        self.assertEqual(doc["created_at"], T0)
        self.assertEqual(doc["email_verified_at"], T0)
        self.assertEqual(doc["password_changed_at"], T0)
        self.assertIsNone(doc["last_login_at"])
        self.assertEqual(doc["schema_version"], USER_SCHEMA_VERSION)

    def test_no_device_era_fields(self):
        doc = build_user("a@b.gr", "hash", now=T0)
        for field in ("device_id", "alias", "username"):
            self.assertNotIn(field, doc)


class TestPublicUser(unittest.TestCase):
    def test_password_hash_never_leaves(self):
        doc = build_user("a@b.gr", "scrypt:secret", now=T0)
        doc["_id"] = "internal"
        public = public_user(doc)
        self.assertNotIn("password_hash", public)
        self.assertNotIn("_id", public)
        self.assertEqual(public["email"], "a@b.gr")

    def test_whitelist_hides_fields_added_later(self):
        public = public_user({"email": "a@b.gr", "some_new_secret": "x"})
        self.assertEqual(public, {"email": "a@b.gr"})

    def test_only_whitelisted_fields(self):
        doc = build_user("a@b.gr", "hash", now=T0)
        self.assertTrue(set(public_user(doc)) <= set(PUBLIC_USER_FIELDS))


if __name__ == "__main__":
    unittest.main()
