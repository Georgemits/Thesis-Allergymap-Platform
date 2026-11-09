"""
MongoDB storage for the measuring stations and their hourly observations.

Two collections, both small next to the grid frames (a few dozen stations,
two values per station and hour):

* ``env_stations`` -- one document per station, ``_id`` =
  ``"<provider>:<provider_id>"`` (``"openaq:2162"``), with its coordinates
  as GeoJSON, its sensors, the grid cell it falls in and ``updated_at``,
  the moment the station list was last refreshed. Indexed on ``location``
  (2dsphere), ``provider`` and ``variables``.
* ``env_station_obs`` -- one document per station and UTC hour:
  ``{station_id, timestamp, values: {pm10, pm2_5}, provider, fetched_at}``.
  Unique on ``(station_id, timestamp)``.

The write rule is the grid's, in the spirit of `grid_store.merge_values`: a
new value for an hour **overwrites** the stored one (providers revise
unverified data), but a missing variable never deletes a stored one, because
every write is a ``$set`` on ``values.<variable>`` for the variables present
and nothing else. NaN, None and infinities are never stored. Passes are
therefore order-independent: the hourly ``/latest`` pass and the evening
``/hours`` gap fill can write the same hour in either order.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta, timezone

from pymongo import ASCENDING, DESCENDING, GEOSPHERE, UpdateOne

# The connection helper and the single-write fallback (for mongomock) are the
# grid store's; they are re-exported so callers and tests use one name.
from grid_store import apply_one_by_one, connect  # noqa: F401

LOGGER = logging.getLogger("allergymap.stations")

STATIONS_COLLECTION = "env_stations"
OBS_COLLECTION = "env_station_obs"

INDEXES = (
    (STATIONS_COLLECTION, [("location", GEOSPHERE)], {}),
    (STATIONS_COLLECTION, [("provider", ASCENDING)], {}),
    (STATIONS_COLLECTION, [("variables", ASCENDING)], {}),
    (OBS_COLLECTION, [("station_id", ASCENDING), ("timestamp", DESCENDING)], {"unique": True}),
    (OBS_COLLECTION, [("timestamp", DESCENDING)], {}),
)


def ensure_indexes(db) -> None:
    """Create the station collections' indexes (idempotent)."""
    for collection, keys, options in INDEXES:
        db[collection].create_index(keys, **options)


def _as_utc(value: datetime) -> datetime:
    """Aware UTC datetime for a stored timestamp (pymongo may return naive UTC)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _apply(collection, upserts: list) -> tuple[int, int]:
    """Run ``(filter, update)`` upserts in one bulk write.

    Args:
        collection: Target collection.
        upserts: ``[(filter, update), ...]``, each applied with ``upsert=True``.

    Returns:
        ``(inserted, modified)``.
    """
    if not upserts:
        return 0, 0
    outcome = collection.bulk_write(
        [UpdateOne(key, update, upsert=True) for key, update in upserts], ordered=False)
    return outcome.upserted_count, outcome.modified_count


def provider_of(station_id: str) -> str:
    """The provider part of a station id.

    Examples:
        >>> provider_of("openaq:2162")
        'openaq'
    """
    return station_id.split(":", 1)[0]


# ---------------------------------------------------------------------------
# Stations
# ---------------------------------------------------------------------------

def upsert_stations(db, stations: list, now: datetime) -> tuple[int, int]:
    """Store (or refresh) station documents.

    Args:
        db: Database.
        stations: Documents from the provider (`station_fetcher.normalise_location`),
            each with an ``_id``.
        now: Current instant, recorded as ``updated_at``.

    Returns:
        ``(inserted, modified)``.
    """
    operations = []
    for station in stations:
        document = {key: value for key, value in station.items() if key != "_id"}
        document["updated_at"] = now
        operations.append(({"_id": station["_id"]}, {"$set": document}))
    return _apply(db[STATIONS_COLLECTION], operations)


def load_stations(db, provider: str) -> list:
    """The stored station documents of a provider, by id."""
    return list(db[STATIONS_COLLECTION].find({"provider": provider}).sort("_id", ASCENDING))


def station_ids(db, provider: str) -> list:
    """The ids of a provider's stored stations, sorted."""
    return sorted(doc["_id"] for doc in db[STATIONS_COLLECTION].find({"provider": provider}, {"_id": 1}))


def stations_updated_at(db, provider: str) -> datetime | None:
    """When a provider's station list was last refreshed (the newest ``updated_at``), or None."""
    doc = db[STATIONS_COLLECTION].find_one({"provider": provider, "updated_at": {"$ne": None}},
                                           {"updated_at": 1}, sort=[("updated_at", DESCENDING)])
    return None if doc is None else _as_utc(doc["updated_at"])


# ---------------------------------------------------------------------------
# Observations
# ---------------------------------------------------------------------------

def _storable(value) -> bool:
    """True for a finite number (never a bool)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def upsert_observations(db, rows, fetched_at: datetime) -> tuple[int, int]:
    """Write hourly observations, setting only the variables present.

    Args:
        db: Database.
        rows: ``(station_id, timestamp, variable, value)`` tuples; the
            timestamp is the aware UTC start of the hour. Several rows for
            one station and hour are merged into one write; a later row for
            the same variable wins.
        fetched_at: When the data was fetched, recorded on the document.

    Returns:
        ``(inserted, modified)``.
    """
    grouped: dict = {}
    for station_id, stamp, variable, value in rows:
        if not _storable(value):
            continue
        key = (station_id, _as_utc(stamp))
        grouped.setdefault(key, {})[variable] = float(value)
    operations = []
    for (station_id, stamp), values in grouped.items():
        update = {f"values.{variable}": value for variable, value in values.items()}
        update["provider"] = provider_of(station_id)
        update["fetched_at"] = fetched_at
        operations.append(({"station_id": station_id, "timestamp": stamp}, {"$set": update}))
    return _apply(db[OBS_COLLECTION], operations)


def latest_timestamp(db, station_id: str) -> datetime | None:
    """The newest observation hour stored for a station, or None.

    Args:
        db: Database.
        station_id: ``"<provider>:<provider_id>"``.

    Returns:
        An aware UTC datetime, or None without observations.
    """
    doc = db[OBS_COLLECTION].find_one({"station_id": station_id}, {"timestamp": 1},
                                      sort=[("timestamp", DESCENDING)])
    return None if doc is None else _as_utc(doc["timestamp"])


def prune_observations(db, now: datetime, retention_days: int | None) -> int:
    """Delete observations older than the retention window.

    Args:
        db: Database.
        now: Current instant.
        retention_days: Age limit; None or 0 keeps everything.

    Returns:
        Documents deleted.
    """
    if not retention_days:
        return 0
    cutoff = now - timedelta(days=retention_days)
    return db[OBS_COLLECTION].delete_many({"timestamp": {"$lt": cutoff}}).deleted_count
