"""Attempt counting for sign-in, code checks and code sending.

A fixed-window counter kept in MongoDB (collection ``rate_limits``) rather
than in process memory: gunicorn runs two worker processes, and an in-memory
counter would give an attacker two separate budgets without adding a Redis
service to a single free-tier deployment.

Document shape::

    {"_id": "login-email:3f2a…", "count": 4,
     "window_start": datetime, "expires_at": datetime}

Keys hash the thing they count (an email address, an IP address), so the
collection never holds a readable address. A TTL index on `expires_at` clears
finished windows; the code below also checks `expires_at` itself, because the
TTL monitor only runs about once a minute.

All functions take the collection as an argument so they can be tested
against mongomock without a Flask app.
"""

from __future__ import annotations

import hashlib
import math
from datetime import datetime, timedelta

from pymongo import ReturnDocument

#: Collection holding the counters.
COLLECTION_NAME = "rate_limits"

# ── Policies ───────────────────────────────────────────────────────────────
#: Wrong passwords per address, and from one client, before sign-in pauses.
#: The per-client figure is higher because several people can share one
#: address (a university network, a proxy that hides the real client).
LOGIN_FAILURES_PER_EMAIL = 5
LOGIN_FAILURES_PER_IP = 30
LOGIN_WINDOW_SECONDS = 15 * 60

#: Wrong email codes from one client, across all addresses. Each code also
#: dies on its own after five wrong guesses (app/services/otp.py).
CODE_FAILURES_PER_IP = 30
CODE_FAILURES_WINDOW_SECONDS = 15 * 60

#: Wrong "current password" answers per signed-in account (changing the
#: password, deleting the account), so a stolen session cannot be used to
#: guess the password behind it.
PASSWORD_CHECK_FAILURES_PER_USER = 5
PASSWORD_CHECK_WINDOW_SECONDS = 15 * 60


def throttle_key(kind: str, value: str) -> str:
    """Build a counter key without storing the counted value in the clear.

    Args:
        kind: What is being counted, e.g. ``"login-email"``.
        value: The address, IP or user id the count belongs to.

    Returns:
        ``"<kind>:<first 32 hex chars of SHA-256(value)>"``.
    """
    digest = hashlib.sha256(str(value).strip().lower().encode("utf-8")).hexdigest()
    return f"{kind}:{digest[:32]}"


def _aware(value: datetime, reference: datetime) -> datetime:
    """Give a naive datetime (as pymongo returns them) the reference's zone."""
    if value.tzinfo is None and reference.tzinfo is not None:
        return value.replace(tzinfo=reference.tzinfo)
    return value


def retry_after(collection, key: str, limit: int, now: datetime) -> int | None:
    """Whether a counter has reached its limit in the current window.

    Args:
        collection: The rate_limits collection.
        key: Counter key from `throttle_key`.
        limit: Maximum hits allowed per window.
        now: Current instant (UTC).

    Returns:
        Seconds until the window ends when the limit is reached, else None.
    """
    doc = collection.find_one({"_id": key})
    if not doc or doc.get("count", 0) < limit:
        return None
    expires = _aware(doc["expires_at"], now)
    if expires <= now:
        return None
    return max(1, math.ceil((expires - now).total_seconds()))


def hit(collection, key: str, window_seconds: int, now: datetime) -> int:
    """Count one event.

    Two concurrent first hits can both start a fresh window and count as one;
    for a limit meant to slow down thousands of guesses that is an acceptable
    imprecision, and it keeps the code free of multi-document transactions.

    Args:
        collection: The rate_limits collection.
        key: Counter key from `throttle_key`.
        window_seconds: Length of a window that starts with this hit.
        now: Current instant (UTC).

    Returns:
        The count in the current window, including this hit.
    """
    doc = collection.find_one_and_update(
        {"_id": key, "expires_at": {"$gt": now}},
        {"$inc": {"count": 1}},
        return_document=ReturnDocument.AFTER,
    )
    if doc is not None:
        return doc["count"]

    collection.replace_one(
        {"_id": key},
        {
            "_id": key,
            "count": 1,
            "window_start": now,
            "expires_at": now + timedelta(seconds=window_seconds),
        },
        upsert=True,
    )
    return 1


def reset(collection, key: str) -> None:
    """Forget a counter, e.g. an address's failed sign-ins after a success.

    Args:
        collection: The rate_limits collection.
        key: Counter key from `throttle_key`.
    """
    collection.delete_one({"_id": key})
