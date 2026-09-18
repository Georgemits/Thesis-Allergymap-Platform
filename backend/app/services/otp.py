"""One-time email codes: generation, storage form and checking.

A code is six digits, emailed to prove that the person at the keyboard can
read that inbox. It is used twice in the platform:

* ``verify_email`` -- the last step of creating an account;
* ``reset_password`` -- choosing a new password after forgetting the old one.

This module is pure (no Flask, no MongoDB) so the rules below can be tested
directly; routes/auth.py does the storing and the sending.

Storage (collection ``email_codes``)::

    {
        "email": str,
        "purpose": "verify_email" | "reset_password",
        "code_hash": str,      # HMAC-SHA256, see `hash_code`
        "attempts": int,       # wrong guesses so far
        "created_at": datetime,
        "expires_at": datetime,  # TTL index removes the document after this
    }

One document per (email, purpose): asking for a new code replaces the old
one, so only the most recent email ever works.

Why these numbers. Six digits give a million possibilities. A code lives ten
minutes and dies after five wrong guesses, and at most five codes can be sent
to one address per hour (routes/auth.py), so an attacker gets about 25
guesses an hour against one address -- a 1-in-40,000 chance.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta

#: Collection holding pending codes.
COLLECTION_NAME = "email_codes"

PURPOSE_VERIFY_EMAIL = "verify_email"
PURPOSE_RESET_PASSWORD = "reset_password"
PURPOSES = (PURPOSE_VERIFY_EMAIL, PURPOSE_RESET_PASSWORD)

CODE_LENGTH = 6
CODE_TTL_MINUTES = 10
MAX_ATTEMPTS = 5

#: A new code for the same address and purpose is not sent sooner than this.
#: The page shows the same countdown, so the limit is visible, not surprising.
RESEND_COOLDOWN_SECONDS = 60

#: At most this many codes (of either purpose) go to one address per hour, and
#: at most `MAX_CODE_SENDS_PER_IP` leave for any addresses from one client.
MAX_CODE_SENDS_PER_EMAIL = 5
MAX_CODE_SENDS_PER_IP = 30
CODE_SEND_WINDOW_SECONDS = 3600


def generate_code() -> str:
    """Return a new random code.

    `secrets` rather than `random`: the code is a credential, so it must come
    from the operating system's cryptographic generator.

    Returns:
        A string of exactly `CODE_LENGTH` digits, leading zeros kept.
    """
    return f"{secrets.randbelow(10 ** CODE_LENGTH):0{CODE_LENGTH}d}"


def normalize_code(raw) -> str | None:
    """Clean up a code as a person might type or paste it.

    Args:
        raw: The value from the request body.

    Returns:
        The digits, or None when the value is not a code at all.

    Examples:
        >>> normalize_code(' 123 456 ')
        '123456'
        >>> normalize_code('12345') is None
        True
    """
    if raw is None:
        return None
    candidate = "".join(str(raw).split()).replace("-", "")
    # isascii() as well: str.isdigit() also accepts digits from other scripts,
    # which would never match the code that was sent.
    if len(candidate) != CODE_LENGTH or not (candidate.isascii() and candidate.isdigit()):
        return None
    return candidate


def hash_code(code: str, key: str, email: str, purpose: str) -> str:
    """Return the stored form of a code.

    A keyed hash (HMAC with the app's SECRET_KEY) rather than a plain one:
    there are only a million codes, so a plain hash read from a leaked
    database would be reversed instantly. The address and the purpose are
    part of the message, so a code can never be replayed against a different
    account or for a different action.

    Args:
        code: The digits.
        key: The application secret.
        email: Canonical address the code was sent to.
        purpose: One of `PURPOSES`.

    Returns:
        A hex digest.
    """
    message = f"{purpose}:{email}:{code}".encode("utf-8")
    return hmac.new(key.encode("utf-8"), message, hashlib.sha256).hexdigest()


def code_matches(stored_hash: str, candidate: str, key: str, email: str, purpose: str) -> bool:
    """Check a submitted code against its stored hash in constant time.

    Args:
        stored_hash: `code_hash` from the database.
        candidate: The code as submitted (already normalised).
        key: The application secret.
        email: Canonical address.
        purpose: One of `PURPOSES`.

    Returns:
        True when they match.
    """
    if not stored_hash or not candidate:
        return False
    expected = hash_code(candidate, key, email, purpose)
    return hmac.compare_digest(stored_hash, expected)


def build_code_document(email: str, purpose: str, code_hash: str, now: datetime) -> dict:
    """Return the email_codes document for a newly issued code.

    Args:
        email: Canonical address.
        purpose: One of `PURPOSES`.
        code_hash: Output of `hash_code`.
        now: Issue instant (UTC).

    Returns:
        The document, ready to replace any previous one for this address and
        purpose.

    Raises:
        ValueError: If `purpose` is unknown.
    """
    if purpose not in PURPOSES:
        raise ValueError(f"Unknown code purpose: {purpose!r}.")
    return {
        "email": email,
        "purpose": purpose,
        "code_hash": code_hash,
        "attempts": 0,
        "created_at": now,
        "expires_at": now + timedelta(minutes=CODE_TTL_MINUTES),
    }


def in_cooldown(code_doc: dict | None, now: datetime) -> bool:
    """Whether a code was sent too recently to send another.

    Args:
        code_doc: The current email_codes document, or None.
        now: Current instant (UTC).

    Returns:
        True while `RESEND_COOLDOWN_SECONDS` have not passed since the last code.
    """
    if not code_doc or not code_doc.get("created_at"):
        return False
    created = _as_aware(code_doc["created_at"], now)
    return now - created < timedelta(seconds=RESEND_COOLDOWN_SECONDS)


def is_usable(code_doc: dict | None, now: datetime) -> bool:
    """Whether a stored code can still be tried.

    MongoDB removes expired documents on its own, but only about once a
    minute, so expiry is checked here as well.

    Args:
        code_doc: The email_codes document, or None.
        now: Current instant (UTC).

    Returns:
        False when there is no code, it has expired, or it has used up its
        attempts.
    """
    if not code_doc:
        return False
    if code_doc.get("attempts", 0) >= MAX_ATTEMPTS:
        return False
    expires = code_doc.get("expires_at")
    return bool(expires) and _as_aware(expires, now) > now


def _as_aware(value: datetime, reference: datetime) -> datetime:
    """Give a naive datetime (as pymongo returns them) the reference's zone."""
    if value.tzinfo is None and reference.tzinfo is not None:
        return value.replace(tzinfo=reference.tzinfo)
    return value
