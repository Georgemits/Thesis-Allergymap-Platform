"""MongoDB indexes, created when the app starts.

`docker/mongo-init/init.js` only runs when a brand-new Docker volume is
created, and never against MongoDB Atlas. Creating the indexes from the app
instead means a fresh clone, an existing local volume and the hosted database
all end up with the same set, with no command to remember. `create_index` is
idempotent, so running this on every start (and in both gunicorn workers) is
harmless.

Some indexes from the earlier anonymous-device model are *dropped* here,
because they would break the account model: a unique, non-sparse index on
``users.device_id`` lets only one document lack that field, so the second new
account would be rejected. Dropping an index removes no data. The leftover
device-era documents themselves are removed only by
backend/scripts/cleanup_device_identity.py, and only when someone runs it.
"""

from __future__ import annotations

import logging

from pymongo import ASCENDING, DESCENDING
from pymongo.errors import OperationFailure, PyMongoError

from .models.allergy_profile import COLLECTION_NAME as PROFILES
from .models.user import COLLECTION_NAME as USERS
from .services.grid_frames import DAILY_COLLECTION as GRID_DAILY
from .services.grid_frames import HOURLY_COLLECTION as GRID_HOURLY
from .services.otp import COLLECTION_NAME as EMAIL_CODES
from .services.sessions import COLLECTION_NAME as SESSIONS
from .services.station_frames import OBS_COLLECTION as STATION_OBS
from .services.station_frames import STATIONS_COLLECTION as STATIONS
from .utils.throttle import COLLECTION_NAME as RATE_LIMITS

log = logging.getLogger("allergymap.db")

#: Indexes of the device-identity model (schema v1) that must not survive.
OBSOLETE_INDEXES = (
    (USERS, "device_id_1"),
    (USERS, "username_1"),
    (USERS, "last_seen_at_-1"),
    (PROFILES, "device_id_1"),
)

#: (collection, keys, options). Names are left to MongoDB's defaults so they
#: match what init.js creates on a fresh volume.
INDEXES = (
    # Environmental data and reports -- unchanged from before.
    ("env_snapshots", [("location", "2dsphere")], {}),
    ("env_snapshots", [("city", ASCENDING), ("timestamp", DESCENDING)], {}),
    ("env_snapshots", [("timestamp", DESCENDING)], {}),
    ("reports", [("location", "2dsphere")], {}),
    ("reports", [("timestamp", DESCENDING)], {}),
    ("reports", [("city", ASCENDING)], {}),
    ("reports", [("user_id", ASCENDING)], {}),

    # Accounts. Partial rather than plain unique: documents left over from the
    # device model have no email/user_id, and a plain unique index would treat
    # all of them as sharing the value null and refuse to build.
    (USERS, [("email", ASCENDING)],
     {"unique": True, "partialFilterExpression": {"email": {"$exists": True}}}),
    (PROFILES, [("user_id", ASCENDING)],
     {"unique": True, "partialFilterExpression": {"user_id": {"$exists": True}}}),

    # Sessions, codes, counters: each expires on its own.
    (SESSIONS, [("token_hash", ASCENDING)], {"unique": True}),
    (SESSIONS, [("user_id", ASCENDING)], {}),
    (SESSIONS, [("expires_at", ASCENDING)], {"expireAfterSeconds": 0}),
    (EMAIL_CODES, [("email", ASCENDING), ("purpose", ASCENDING)], {"unique": True}),
    (EMAIL_CODES, [("expires_at", ASCENDING)], {"expireAfterSeconds": 0}),
    (RATE_LIMITS, [("expires_at", ASCENDING)], {"expireAfterSeconds": 0}),

    # Greece-wide grid frames (the heatmap). The collector creates the same
    # four (data_collection/grid_store.py, INDEXES), with the same key order
    # and directions, so both sides land on one index each and MongoDB's
    # default names match. One frame per (grid, variable, hour or day); the
    # single-key ones serve the retention deletes.
    (GRID_HOURLY, [("grid_id", ASCENDING), ("variable", ASCENDING), ("timestamp", DESCENDING)],
     {"unique": True}),
    (GRID_HOURLY, [("timestamp", DESCENDING)], {}),
    (GRID_DAILY, [("grid_id", ASCENDING), ("variable", ASCENDING), ("date", DESCENDING)],
     {"unique": True}),
    (GRID_DAILY, [("day_start", DESCENDING)], {}),

    # Measuring stations and their hourly observations (the collector's
    # data_collection/station_store.py creates the same ones). One station
    # document per provider id; one observation per station and UTC hour,
    # which the unique index enforces and the series query walks; the
    # single-key timestamp index serves the listing, the evaluation and the
    # retention deletes.
    (STATIONS, [("location", "2dsphere")], {}),
    (STATIONS, [("provider", ASCENDING)], {}),
    (STATIONS, [("variables", ASCENDING)], {}),
    (STATION_OBS, [("station_id", ASCENDING), ("timestamp", DESCENDING)], {"unique": True}),
    (STATION_OBS, [("timestamp", DESCENDING)], {}),
)


def drop_obsolete_indexes(db) -> list:
    """Remove indexes from the device-identity model, if present.

    Args:
        db: A pymongo (or mongomock) database.

    Returns:
        ``"collection.index"`` names that were dropped.
    """
    dropped = []
    for collection, name in OBSOLETE_INDEXES:
        try:
            if name in db[collection].index_information():
                db[collection].drop_index(name)
                dropped.append(f"{collection}.{name}")
        except OperationFailure as exc:
            log.warning("Could not drop obsolete index %s.%s: %s", collection, name, exc)
    return dropped


def ensure_indexes(db) -> None:
    """Drop obsolete indexes and create the current ones.

    Args:
        db: A pymongo (or mongomock) database.

    Raises:
        pymongo.errors.PyMongoError: When the database cannot be reached or an
            index cannot be built. `safe_ensure_indexes` logs instead.
    """
    for name in drop_obsolete_indexes(db):
        log.warning("Dropped obsolete index %s (anonymous-device model).", name)
    for collection, keys, options in INDEXES:
        db[collection].create_index(keys, **options)


def safe_ensure_indexes(db) -> bool:
    """`ensure_indexes`, but a database problem is logged, not raised.

    The public map should still come up while the database is briefly
    unreachable; the routes that need it will report their own errors.

    Args:
        db: A pymongo database.

    Returns:
        True when every index is in place.
    """
    try:
        ensure_indexes(db)
        return True
    except PyMongoError as exc:
        log.error("MongoDB indexes were not verified at startup: %s", exc)
        return False
