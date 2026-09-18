"""Sign-in sessions: token generation and the stored record.

A session is what "signed in" means on this platform. When a participant
signs in, the server creates a long random token, keeps only a hash of it in
MongoDB, and hands the token itself to the browser in an HttpOnly cookie.
Every later request brings the cookie back; the server hashes it and looks
the session up.

Why this rather than a signed token (JWT) or Flask's cookie session:

* **It can be revoked.** Signing out, resetting a password or deleting the
  account removes the stored record, and the cookie stops working at once. A
  self-contained signed token stays valid until it expires.
* **The database never holds a usable credential.** It stores the SHA-256 of
  the token. The token has 256 bits of entropy, so a fast hash is enough --
  there is nothing to brute-force, unlike a password.
* **JavaScript cannot read it.** The cookie is HttpOnly, so a script injected
  into a page cannot steal the session.

This module is pure (no Flask, no MongoDB); app/utils/auth.py does the
storing and the cookie handling.

Storage (collection ``sessions``)::

    {
        "token_hash": str,     # SHA-256 hex of the cookie value, unique
        "user_id": str,        # string form of users._id
        "created_at": datetime,
        "expires_at": datetime,  # TTL index removes the document after this
        "last_seen_at": datetime,
        "user_agent": str,     # truncated, shown to nobody; aids debugging
    }
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta

#: Collection holding sessions.
COLLECTION_NAME = "sessions"

#: Name of the cookie carrying the token.
COOKIE_NAME = "allergymap_session"

#: Bytes of randomness in a token (256 bits).
TOKEN_BYTES = 32

#: How much of the User-Agent header is kept.
USER_AGENT_MAX_LENGTH = 200

#: `last_seen_at` is refreshed at most this often, so reading pages does not
#: turn into one database write per request.
LAST_SEEN_RESOLUTION = timedelta(minutes=5)


def new_token() -> str:
    """Return a fresh session token (URL-safe text, ~43 characters)."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_token(token: str) -> str:
    """Return the stored form of a token.

    Args:
        token: The cookie value.

    Returns:
        The SHA-256 hex digest.
    """
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def build_session(user_id: str, token: str, now: datetime, lifetime: timedelta,
                  user_agent: str | None = None) -> dict:
    """Return the sessions document for a new sign-in.

    Args:
        user_id: String form of the user's `_id`.
        token: The token that goes into the cookie (only its hash is kept).
        now: Sign-in instant (UTC).
        lifetime: How long the session lasts.
        user_agent: The request's User-Agent header, if any.

    Returns:
        The document to insert.
    """
    return {
        "token_hash": hash_token(token),
        "user_id": str(user_id),
        "created_at": now,
        "expires_at": now + lifetime,
        "last_seen_at": now,
        "user_agent": (user_agent or "")[:USER_AGENT_MAX_LENGTH],
    }


def is_active(session_doc: dict | None, now: datetime) -> bool:
    """Whether a stored session is still valid.

    MongoDB's TTL monitor deletes expired sessions only about once a minute,
    so expiry is checked here as well.

    Args:
        session_doc: The sessions document, or None.
        now: Current instant (UTC).

    Returns:
        True when the session exists and has not expired.
    """
    if not session_doc or not session_doc.get("expires_at"):
        return False
    expires = session_doc["expires_at"]
    if expires.tzinfo is None and now.tzinfo is not None:
        expires = expires.replace(tzinfo=now.tzinfo)
    return expires > now


def needs_touch(session_doc: dict, now: datetime) -> bool:
    """Whether `last_seen_at` is old enough to be worth updating.

    Args:
        session_doc: The sessions document.
        now: Current instant (UTC).

    Returns:
        True when the stored value is missing or older than
        `LAST_SEEN_RESOLUTION`.
    """
    seen = session_doc.get("last_seen_at")
    if seen is None:
        return True
    if seen.tzinfo is None and now.tzinfo is not None:
        seen = seen.replace(tzinfo=now.tzinfo)
    return now - seen >= LAST_SEEN_RESOLUTION
