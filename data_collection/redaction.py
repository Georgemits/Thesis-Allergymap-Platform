"""
redaction.py -- keep secrets out of anything the collector stores or prints.

Until October 2026 a failed Google Pollen API call was stored in
`env_snapshots.pollen_source_fallback_reason` as the raw `requests` error,
and that text contains the request URL, `?key=<GOOGLE_POLLEN_API_KEY>`
included. The key therefore ended up in MongoDB and in every export of it.

Two changes close that hole:

1. google_pollen_fetcher.py sends the key in the `X-Goog-Api-Key` header,
   so it is never part of a URL, an exception message or a proxy log.
2. Every error text that is stored or printed goes through
   `redact_secrets()` first, as a second line of defence.

`mask_mongo_uri()` does the same for MongoDB connection strings, whose
password must not be printed when a connection fails.
"""

from __future__ import annotations

import re

REDACTED = "[REDACTED]"

#: `key=<value>` inside a URL query string (how the key used to be sent).
_QUERY_KEY = re.compile(r"(?i)([?&]key=)[^&#\s'\"]+")

#: A Google API key: "AIza" followed by 35 URL-safe characters.
_GOOGLE_API_KEY = re.compile(r"AIza[0-9A-Za-z_\-]{35}")

#: The password part of `scheme://user:password@host`.
_URI_PASSWORD = re.compile(r"(?P<head>[a-z][a-z0-9+.\-]*://[^:/@\s]+:)[^@\s]+(?P<tail>@)", re.IGNORECASE)


def redact_secrets(text: str | None, secrets: tuple[str, ...] = ()) -> str | None:
    """Return `text` with API keys and the given secrets replaced by `REDACTED`.

    Args:
        text: Any message that may be logged or stored. None and "" are
            returned unchanged.
        secrets: Exact secret values to remove as well, for example the API
            key the caller is using. Empty values are ignored.

    Returns:
        The redacted text.

    Examples:
        >>> redact_secrets("403 for url: https://x.example/v1?key=abc123&days=5")
        '403 for url: https://x.example/v1?key=[REDACTED]&days=5'
        >>> redact_secrets("token s3cret expired", secrets=("s3cret",))
        'token [REDACTED] expired'
    """
    if not text:
        return text
    for secret in secrets:
        if secret:
            text = text.replace(secret, REDACTED)
    text = _QUERY_KEY.sub(lambda m: m.group(1) + REDACTED, text)
    return _GOOGLE_API_KEY.sub(REDACTED, text)


def mask_mongo_uri(uri: str | None) -> str | None:
    """Return a MongoDB connection string with its password hidden.

    Args:
        uri: A connection string such as `mongodb+srv://user:pass@host/db`.

    Returns:
        The same string with the password replaced by `REDACTED`, safe to
        print in an error message.

    Examples:
        >>> mask_mongo_uri("mongodb+srv://george:pa55@cluster0.example.net/allergymap")
        'mongodb+srv://george:[REDACTED]@cluster0.example.net/allergymap'
        >>> mask_mongo_uri("mongodb://mongo:27017/allergymap")
        'mongodb://mongo:27017/allergymap'
    """
    if not uri:
        return uri
    return _URI_PASSWORD.sub(lambda m: m.group("head") + REDACTED + m.group("tail"), uri)
