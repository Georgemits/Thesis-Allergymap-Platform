"""
redact_fallback_reasons.py -- remove the Google API key from data stored before the fix.

Until October 2026 every failed Google Pollen API call stored its raw error in
`env_snapshots.pollen_source_fallback_reason`, and that text contained the
request URL, `?key=<GOOGLE_POLLEN_API_KEY>` included. This one-off maintenance
script rewrites each such value through `redaction.redact_secrets()`. It only
touches that one field, and running it a second time changes nothing.

Usage (from data_collection/, or inside the collector container):
    python redact_fallback_reasons.py --dry-run     # report what would change
    python redact_fallback_reasons.py               # apply the redaction

MONGO_URI is read from the environment / .env like every other script here.
For a second database (e.g. MongoDB Atlas) set MONGO_URI for that one run,
or pass --mongo-uri.
"""

from __future__ import annotations

import argparse
import sys

from pymongo import MongoClient

from mongo_importer import get_mongo_uri
from redaction import mask_mongo_uri, redact_secrets

FIELD = "pollen_source_fallback_reason"
DEFAULT_COLLECTION = "env_snapshots"
DEFAULT_DATABASE = "allergymap"

#: Stored values that may still hold a key: a `key=` parameter or a Google-shaped key.
LEAK_QUERY = {FIELD: {"$regex": "key=|AIza"}}


def leaking_values(collection) -> list[str]:
    """Return the distinct stored reasons that still contain a secret.

    Args:
        collection: A pymongo collection (or anything with `distinct`).

    Returns:
        Every distinct value of FIELD that `redact_secrets()` would change.
        Values that are already redacted still match LEAK_QUERY (they contain
        `key=[REDACTED]`) and are left out here, which is what makes the
        script idempotent.
    """
    return [v for v in collection.distinct(FIELD, LEAK_QUERY) if redact_secrets(v) != v]


def redact_collection(collection, dry_run: bool = False) -> dict:
    """Redact every leaking fallback reason in `collection`.

    One `update_many` per distinct value: the collector stores the same
    reason on every hour of a city, so a few values cover thousands of
    documents.

    Args:
        collection: The env_snapshots collection.
        dry_run: Count what would change without writing.

    Returns:
        `{"values": distinct values redacted, "documents": documents changed
        (or that would change), "remaining": leaking values left afterwards}`.
    """
    values = leaking_values(collection)
    documents = 0
    for value in values:
        if dry_run:
            documents += collection.count_documents({FIELD: value})
        else:
            result = collection.update_many({FIELD: value}, {"$set": {FIELD: redact_secrets(value)}})
            documents += result.modified_count
    remaining = len(values) if dry_run else len(leaking_values(collection))
    return {"values": len(values), "documents": documents, "remaining": remaining}


def database_name(mongo_uri: str) -> str:
    """Pick the database the way mongo_importer.import_dataframe() does.

    Args:
        mongo_uri: The connection string.

    Returns:
        DEFAULT_DATABASE for URIs with options (Atlas style), otherwise the
        database named in the URI, falling back to DEFAULT_DATABASE.
    """
    if "?" in mongo_uri:
        return DEFAULT_DATABASE
    return MongoClient(mongo_uri, connect=False).get_default_database(DEFAULT_DATABASE).name


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Remove leaked API keys from env_snapshots.pollen_source_fallback_reason.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Report what would change, write nothing.")
    parser.add_argument("--mongo-uri", default=None, help="Override MONGO_URI for this run.")
    parser.add_argument("--database", default=None,
                        help="Database name (default: the one mongo_importer writes to).")
    parser.add_argument("--collection", default=DEFAULT_COLLECTION,
                        help=f"Collection name (default: {DEFAULT_COLLECTION}).")
    return parser.parse_args()


def main() -> int:
    """Run the redaction and return the process exit code."""
    args = _parse_args()
    mongo_uri = args.mongo_uri or get_mongo_uri()
    client = MongoClient(mongo_uri, serverSelectionTimeoutMS=5000)
    try:
        client.admin.command("ping")
    except Exception as exc:  # noqa: BLE001 - report any connection failure the same way
        print(f"Cannot connect to MongoDB ({mask_mongo_uri(mongo_uri)}): {exc}", file=sys.stderr)
        return 1

    db_name = args.database or database_name(mongo_uri)
    collection = client[db_name][args.collection]
    summary = redact_collection(collection, dry_run=args.dry_run)
    client.close()

    verb = "would change" if args.dry_run else "changed"
    print(f"{mask_mongo_uri(mongo_uri)} -> {db_name}.{args.collection}")
    print(f"  distinct leaking reasons : {summary['values']}")
    print(f"  documents {verb:<14}: {summary['documents']}")
    if not args.dry_run:
        print(f"  leaking reasons left     : {summary['remaining']}")
    return 0 if args.dry_run or summary["remaining"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
