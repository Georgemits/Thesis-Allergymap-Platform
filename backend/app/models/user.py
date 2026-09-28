"""Participant account schema (stored in MongoDB collection: users).

A participant is a person with an account: an email address and a password.
Symptom reports, the allergy profile and (later) personalised alerts are tied
to the account through its `_id`, so they follow the person to any device they
sign in on.

Document shape::

    {
        "_id": ObjectId,             # its string form is the `user_id` used
                                     # by reports and allergy_profiles
        "email": str,                # trimmed, lower-case, unique
        "password_hash": str,        # scrypt (werkzeug), never leaves the API
        "email_verified_at": datetime,   # UTC
        "created_at": datetime,          # UTC
        "last_login_at": datetime | None,
        "password_changed_at": datetime, # UTC
        "schema_version": int,           # 2
        "demo": True,                    # only on the demonstration account made
                                         # by scripts/seed_demo_account.py
    }

A document exists **only for a verified address**. Signing up does not create
one: it emails a code, and the account is written when that code comes back
together with the password (see routes/auth.py). That ordering is what stops
someone registering another person's address and choosing the password for
them.

`password_hash` must never leave the API: anything serialised into a response
goes through `public_user`.

Indexes (created at startup by app/db_indexes.py):
  - email (1), unique, partial on documents that have an email -- so leftover
    documents from the earlier anonymous-device model cannot block the build.
"""

import re
from datetime import datetime, timezone

#: MongoDB collection holding these documents.
COLLECTION_NAME = "users"

#: Current shape of a users document. Version 1 was the anonymous-device
#: record (device_id, alias, optional username); see
#: backend/scripts/cleanup_device_identity.py for removing those.
USER_SCHEMA_VERSION = 2

#: RFC 5321 limits: 254 characters in total, 64 before the @.
EMAIL_MAX_LENGTH = 254
EMAIL_LOCAL_MAX_LENGTH = 64

#: Deliberately pragmatic: one @, no spaces, and a dot somewhere in the
#: domain. Full RFC 5322 validation rejects nothing a person would type and
#: accepts things no mail server delivers; the emailed code is the real test.
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

#: A floor, not a policy. Long passphrases are welcome; the upper bound only
#: keeps a request from making the server hash megabytes.
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 128

#: Fields that may be serialised into an API response. A whitelist rather than
#: a blacklist: a field added to the document later stays private until
#: someone deliberately publishes it, which is the safe direction for a
#: collection that holds a password hash.
PUBLIC_USER_FIELDS = (
    "email",
    "email_verified_at",
    "created_at",
    "last_login_at",
    # Published so every page can say, plainly, that this account's symptom
    # data is simulated. Absent on every real account.
    "demo",
)

#: Datetime fields of a users document, for JSON rendering with an explicit
#: UTC offset (see app.utils.serialization).
USER_DATETIME_FIELDS = (
    "email_verified_at",
    "created_at",
    "last_login_at",
    "password_changed_at",
)


def normalize_email(raw) -> str:
    """Validate an email address and return its canonical form.

    Addresses are compared lower-cased. Strictly the part before the @ is
    case-sensitive, but no mainstream provider treats it that way, and
    "George@..." and "george@..." becoming two accounts would split one
    person's data in two.

    Args:
        raw: The value from the request body.

    Returns:
        The trimmed, lower-cased address.

    Raises:
        ValueError: If it is missing, too long, or not shaped like an
            address. Callers should return HTTP 400.

    Examples:
        >>> normalize_email('  George.M@Example.COM ')
        'george.m@example.com'
    """
    if raw is None or not isinstance(raw, str) or raw.strip() == "":
        raise ValueError("Email is required.")

    candidate = raw.strip().lower()
    if len(candidate) > EMAIL_MAX_LENGTH:
        raise ValueError(f"Email must be at most {EMAIL_MAX_LENGTH} characters.")
    if not EMAIL_PATTERN.match(candidate):
        raise ValueError("Enter a valid email address, like name@example.com.")
    if len(candidate.split("@", 1)[0]) > EMAIL_LOCAL_MAX_LENGTH:
        raise ValueError("The part before the @ is too long.")
    return candidate


def validate_password(raw) -> str:
    """Check a password meets the minimum requirements and return it.

    The password is never stored or logged in this form -- the caller hashes it
    immediately.

    Args:
        raw: The value from the request body.

    Returns:
        The password unchanged (deliberately not trimmed: leading and trailing
        spaces are legitimate characters and stripping them would silently
        change what the participant typed).

    Raises:
        ValueError: If it is missing or outside the length bounds.
    """
    if raw is None or not isinstance(raw, str) or raw == "":
        raise ValueError("Password is required.")
    if len(raw) < PASSWORD_MIN_LENGTH:
        raise ValueError(f"Password must be at least {PASSWORD_MIN_LENGTH} characters.")
    if len(raw) > PASSWORD_MAX_LENGTH:
        raise ValueError(f"Password must be at most {PASSWORD_MAX_LENGTH} characters.")
    return raw


def build_user(email: str, password_hash: str, now: datetime = None) -> dict:
    """Return a complete users document for a freshly verified address.

    Args:
        email: Canonical address (see `normalize_email`).
        password_hash: Hash produced by `werkzeug.security.generate_password_hash`.
        now: Creation instant; defaults to the current UTC time. Injectable so
            tests do not depend on the clock.

    Returns:
        The document to insert.
    """
    moment = now or datetime.now(timezone.utc)
    return {
        "email": str(email),
        "password_hash": str(password_hash),
        "email_verified_at": moment,
        "created_at": moment,
        "last_login_at": None,
        "password_changed_at": moment,
        "schema_version": USER_SCHEMA_VERSION,
    }


def public_user(doc: dict) -> dict:
    """Return the publishable subset of a users document.

    Args:
        doc: A users document straight from MongoDB.

    Returns:
        A new dict containing only the `PUBLIC_USER_FIELDS` that are present.

    Examples:
        >>> public_user({'email': 'a@b.gr', 'password_hash': 'secret'})
        {'email': 'a@b.gr'}
    """
    return {field: doc[field] for field in PUBLIC_USER_FIELDS if field in doc}
