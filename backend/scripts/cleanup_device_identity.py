"""Remove data left over from the anonymous-device identity model.

Until September 2026 a participant was a browser, identified by a random
device id (UUID v4). Accounts (email + password) replaced that model. The app
already drops the old *indexes* on startup (app/db_indexes.py), so it works
without this script; what remains are documents nothing can reach any more:

* ``users`` documents without an email (one per browser that ever visited);
* ``allergy_profiles`` keyed by a device id instead of an account;
* the device id in ``reports.user_id``. It is unset rather than the report
  deleted -- the observation stays in the dataset, exactly as when a
  participant erases their account.

Dry run by default: it only counts. Nothing changes without ``--apply``.

Usage (from the backend/ directory)::

    python scripts/cleanup_device_identity.py                 # count only
    python scripts/cleanup_device_identity.py --apply         # change
    python scripts/cleanup_device_identity.py --mongo-uri "mongodb+srv://..."

With Docker (from the docker/ directory)::

    docker compose run --rm backend python scripts/cleanup_device_identity.py
    docker compose run --rm backend python scripts/cleanup_device_identity.py --apply
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from pymongo import MongoClient
from pymongo.uri_parser import parse_uri

# Make `app` importable when the script is run as a file.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db_indexes import ensure_indexes  # noqa: E402

#: A device id as the old model stored it: canonical UUID version 4.
DEVICE_ID_REGEX = r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"

#: The queries that find leftovers, named for the report.
LEFTOVER_USERS = {"email": {"$exists": False}}
LEFTOVER_PROFILES = {"user_id": {"$exists": False}}
DEVICE_LINKED_REPORTS = {"user_id": {"$regex": DEVICE_ID_REGEX}}


def parse_args(argv=None) -> argparse.Namespace:
    """Read the command line.

    Args:
        argv: Arguments to parse; defaults to ``sys.argv[1:]``.

    Returns:
        The parsed namespace.
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--mongo-uri",
        default=os.getenv("MONGO_URI", "mongodb://localhost:27017/allergymap"),
        help="MongoDB connection string, including the database name "
             "(default: $MONGO_URI or mongodb://localhost:27017/allergymap)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="actually delete / unset; without it the script only counts",
    )
    return parser.parse_args(argv)


def count_leftovers(db) -> dict:
    """Count what a cleanup would touch.

    Args:
        db: A pymongo (or mongomock) database.

    Returns:
        ``{"users": n, "allergy_profiles": n, "reports_with_device_id": n}``.
    """
    return {
        "users": db.users.count_documents(LEFTOVER_USERS),
        "allergy_profiles": db.allergy_profiles.count_documents(LEFTOVER_PROFILES),
        "reports_with_device_id": db.reports.count_documents(DEVICE_LINKED_REPORTS),
    }


def apply_cleanup(db) -> dict:
    """Delete the leftover documents and unlink device ids from reports.

    Idempotent: a second run finds nothing to do.

    Args:
        db: A pymongo (or mongomock) database.

    Returns:
        What changed, in the same shape as `count_leftovers`.
    """
    users = db.users.delete_many(LEFTOVER_USERS).deleted_count
    profiles = db.allergy_profiles.delete_many(LEFTOVER_PROFILES).deleted_count
    reports = db.reports.update_many(
        DEVICE_LINKED_REPORTS, {"$unset": {"user_id": ""}}
    ).modified_count
    ensure_indexes(db)
    return {"users": users, "allergy_profiles": profiles, "reports_with_device_id": reports}


def main(argv=None) -> int:
    """Run the cleanup (or the dry run) and print a summary.

    Args:
        argv: Command-line arguments.

    Returns:
        Process exit code.
    """
    args = parse_args(argv)
    database = parse_uri(args.mongo_uri).get("database") or "allergymap"
    client = MongoClient(args.mongo_uri, serverSelectionTimeoutMS=10000)
    db = client[database]

    before = count_leftovers(db)
    print(f"Database: {database}")
    print(f"  users without an email ........... {before['users']}")
    print(f"  allergy profiles without user_id . {before['allergy_profiles']}")
    print(f"  reports linked to a device id .... {before['reports_with_device_id']}")

    if not args.apply:
        print("\nDry run: nothing was changed. Re-run with --apply to clean up.")
        return 0

    changed = apply_cleanup(db)
    print("\nApplied:")
    print(f"  deleted users .................... {changed['users']}")
    print(f"  deleted allergy profiles ......... {changed['allergy_profiles']}")
    print(f"  reports unlinked (kept) .......... {changed['reports_with_device_id']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
