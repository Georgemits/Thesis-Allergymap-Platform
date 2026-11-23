"""
MongoDB storage for the Greece-wide grid: one frame per variable and hour.

``env_snapshots`` keeps one document per city and hour. The grid has ~3,000
cells, so the same layout would add ~70,000 documents per day; instead a
frame is **one document per (variable, hour)** holding every cell's value as
a compressed ``float32`` array (``float32le+zlib``, 12 KB raw, usually 2-4 KB
compressed because out-of-season pollen is mostly zeros). The order of the
values is the order of ``cells`` in ``greece_grid.json``, whose definition is
also stored (``env_grids``) so the backend never depends on the collector's
file.

Collections:

* ``env_grids`` -- the grid definition, keyed by ``grid_id``.
* ``env_grid_hourly`` -- hourly frames, kept for ``hourly_retention_days``.
  Unique on ``(grid_id, variable, timestamp)``.
* ``env_grid_daily`` -- daily mean and maximum per cell for each
  Europe/Athens calendar day, kept for ``daily_retention_days`` so the map
  can look back months. Unique on ``(grid_id, variable, date)``.

Writes merge, they never blank: a NaN in a new frame leaves the stored
value for that cell alone (``merge_values``). The lesson came from the city
collector, where a pass carrying nulls once blanked 6,000 hours of olive
pollen; here a batch that failed, or a pollen series that ends two days
before the particulate series, cannot destroy what an earlier pass stored.
The same rule makes passes order-independent: the newest answer for a cell
wins only when it is an actual number.

Daily aggregation uses local calendar days because the published pollen
thresholds (AAAAI National Allergy Bureau) are defined on daily values and
because a participant's "yesterday" is a local day. A day is written only
when it is complete (23-25 hours present, allowing for DST changes), and a
cell's mean/max only when at least ``MIN_VALID_HOURS_PER_DAY`` of its hours
hold a value.
"""

from __future__ import annotations

import logging
import sys
import warnings
import zlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
from bson.binary import Binary
from pymongo import ASCENDING, DESCENDING, MongoClient, UpdateOne

from redaction import mask_mongo_uri

LOGGER = logging.getLogger("allergymap.grid")

GRIDS_COLLECTION = "env_grids"
HOURLY_COLLECTION = "env_grid_hourly"
DAILY_COLLECTION = "env_grid_daily"

#: How the value arrays are stored; the backend decodes with the same tag.
ENCODING = "float32le+zlib"
#: Stored on every frame: the data is CAMS (Copernicus) served by Open-Meteo.
SOURCE = "open_meteo"

LOCAL_TIMEZONE = "Europe/Athens"
#: A local day is aggregated when this many hours were fetched for it.
COMPLETE_DAY_MIN_HOURS = 23
#: A cell gets a daily mean/max only with this many valid hours.
MIN_VALID_HOURS_PER_DAY = 18

INDEXES = (
    (HOURLY_COLLECTION,
     [("grid_id", ASCENDING), ("variable", ASCENDING), ("timestamp", DESCENDING)],
     {"unique": True}),
    (HOURLY_COLLECTION, [("timestamp", DESCENDING)], {}),
    (DAILY_COLLECTION, [("grid_id", ASCENDING), ("variable", ASCENDING), ("date", DESCENDING)],
     {"unique": True}),
    (DAILY_COLLECTION, [("day_start", DESCENDING)], {}),
)


# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------

def encode_values(values) -> bytes:
    """Compress a 1-D array of cell values for storage.

    Args:
        values: Numbers (NaN for missing), any float dtype.

    Returns:
        zlib-compressed little-endian float32 bytes.

    Examples:
        >>> decode_values(encode_values([1.5, float("nan")]), 2).tolist()[0]
        1.5
    """
    array = np.ascontiguousarray(np.asarray(values, dtype="<f4"))
    return zlib.compress(array.tobytes(), 6)


def decode_values(blob, n_cells: int) -> np.ndarray:
    """Inverse of `encode_values`.

    Args:
        blob: The stored bytes (``bytes`` or ``bson.Binary``).
        n_cells: Expected length, checked.

    Returns:
        A float32 array of length ``n_cells``.

    Raises:
        ValueError: If the decoded length differs from ``n_cells``.
    """
    array = np.frombuffer(zlib.decompress(bytes(blob)), dtype="<f4")
    if array.shape[0] != n_cells:
        raise ValueError(f"frame holds {array.shape[0]} values, grid has {n_cells} cells")
    return array


def merge_values(new, old) -> np.ndarray:
    """Overlay `new` on `old`, keeping the old value wherever `new` is NaN.

    Args:
        new: Freshly fetched values.
        old: Stored values, same length.

    Returns:
        The merged float32 array.

    Examples:
        >>> merge_values([1.0, float("nan")], [9.0, 9.0]).tolist()
        [1.0, 9.0]
    """
    new = np.asarray(new, dtype=np.float32)
    old = np.asarray(old, dtype=np.float32)
    return np.where(np.isnan(new), old, new)


def coverage(values) -> float:
    """Share of cells holding a value, 0..1."""
    array = np.asarray(values, dtype=np.float32)
    return float(np.count_nonzero(~np.isnan(array))) / array.size if array.size else 0.0


# ---------------------------------------------------------------------------
# Connection
# ---------------------------------------------------------------------------

def database_name(mongo_uri: str, default: str = "allergymap") -> str:
    """The database a connection string points at.

    Examples:
        >>> database_name("mongodb://mongo:27017/allergymap")
        'allergymap'
        >>> database_name("mongodb+srv://u:p@cluster.example.net/?retryWrites=true")
        'allergymap'
    """
    tail = mongo_uri.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
    return tail if tail and "@" not in tail and ":" not in tail else default


def connect(mongo_uri: str):
    """Open a client and return it with the target database.

    Args:
        mongo_uri: Connection string.

    Returns:
        ``(client, db)``. The caller closes the client.

    Raises:
        pymongo.errors.PyMongoError: When the server cannot be reached; the
            message printed first never contains the password.
    """
    client = MongoClient(mongo_uri, serverSelectionTimeoutMS=5000, tz_aware=True)
    try:
        client.admin.command("ping")
    except Exception as exc:
        print(f"  [grid] Cannot connect to MongoDB ({mask_mongo_uri(mongo_uri)}): {exc}",
              file=sys.stderr)
        client.close()
        raise
    return client, client[database_name(mongo_uri)]


def ensure_indexes(db) -> None:
    """Create the grid collections' indexes (idempotent)."""
    for collection, keys, options in INDEXES:
        db[collection].create_index(keys, **options)


def _as_utc(value) -> datetime:
    """Aware UTC datetime for a stored timestamp (pymongo may return naive UTC)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# Grid definition
# ---------------------------------------------------------------------------

def upsert_grid_definition(db, grid: dict, variables, now: datetime) -> None:
    """Store (or refresh) the grid definition the frames refer to.

    Two passes write frames for the same grid (air quality and weather), so
    the stored ``variables`` list is added to, never replaced: after both
    have run it names everything stored for the grid.

    Args:
        db: Database.
        grid: A grid from `grid_fetcher.load_grid`.
        variables: The variables this pass stores for it.
        now: Current instant, recorded as ``updated_at``.
    """
    document = {key: value for key, value in grid.items() if key != "grid_id"}
    document["updated_at"] = now
    db[GRIDS_COLLECTION].update_one(
        {"_id": grid["grid_id"]},
        {"$set": document, "$addToSet": {"variables": {"$each": list(variables)}}},
        upsert=True,
    )


# ---------------------------------------------------------------------------
# Hourly frames
# ---------------------------------------------------------------------------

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


def apply_one_by_one(collection, upserts: list) -> tuple[int, int]:
    """`_apply` with single writes, for databases without the bulk API (mongomock)."""
    inserted = modified = 0
    for key, update in upserts:
        outcome = collection.update_one(key, update, upsert=True)
        inserted += 1 if outcome.upserted_id is not None else 0
        modified += outcome.modified_count
    return inserted, modified


def upsert_hourly_frames(db, grid_id: str, times, values: dict, fetched_at: datetime,
                         not_before: datetime | None = None) -> tuple[int, int]:
    """Write hourly frames, merging into any frame already stored.

    Args:
        db: Database.
        grid_id: The grid the arrays belong to.
        times: Hour timestamps (aware UTC), one per array row.
        values: ``{variable: array (len(times), n_cells)}``.
        fetched_at: When the data was fetched; hours after it are forecasts.
        not_before: Skip hours before this instant (keeps a historical
            backfill from storing hourly frames the retention would delete
            at once).

    Returns:
        ``(inserted, modified)`` summed over the variables.
    """
    collection = db[HOURLY_COLLECTION]
    inserted = modified = 0
    for variable, array in values.items():
        keep = [index for index, stamp in enumerate(times)
                if not_before is None or stamp >= not_before]
        if not keep:
            continue
        wanted = [times[index] for index in keep]
        stored = {
            _as_utc(doc["timestamp"]): doc["values"]
            for doc in collection.find(
                {"grid_id": grid_id, "variable": variable, "timestamp": {"$in": wanted}},
                {"timestamp": 1, "values": 1},
            )
        }
        operations = []
        for index in keep:
            stamp = times[index]
            frame = np.asarray(array[index], dtype=np.float32)
            if stamp in stored:
                frame = merge_values(frame, decode_values(stored[stamp], frame.shape[0]))
            elif not np.any(~np.isnan(frame)):
                continue   # nothing to store and nothing to preserve
            operations.append((
                {"grid_id": grid_id, "variable": variable, "timestamp": stamp},
                {"$set": {
                    "values": Binary(encode_values(frame)),
                    "encoding": ENCODING,
                    "n_cells": int(frame.shape[0]),
                    "coverage": round(coverage(frame), 4),
                    "is_forecast": stamp > fetched_at,
                    "source": SOURCE,
                    "fetched_at": fetched_at,
                }},
            ))
        added, changed = _apply(collection, operations)
        inserted += added
        modified += changed
    return inserted, modified


# ---------------------------------------------------------------------------
# Daily aggregates
# ---------------------------------------------------------------------------

@dataclass
class DailyFrame:
    """One local calendar day of one variable, aggregated over its hours.

    Attributes:
        date: ``YYYY-MM-DD`` in the local time zone.
        day_start: The day's first instant, in UTC.
        day_end: The next day's first instant, in UTC.
        hours: Hour timestamps that were available for the day.
        variable: The variable.
        mean: Per-cell mean over the valid hours (NaN below the minimum).
        maximum: Per-cell maximum over the valid hours.
    """

    date: str
    day_start: datetime
    day_end: datetime
    hours: int
    variable: str
    mean: np.ndarray
    maximum: np.ndarray


def local_days(times, tz_name: str = LOCAL_TIMEZONE) -> dict:
    """Group hour timestamps by local calendar day.

    Args:
        times: Aware UTC datetimes.
        tz_name: IANA zone of the calendar.

    Returns:
        ``{date: [row indexes]}`` in time order.
    """
    zone = ZoneInfo(tz_name)
    groups: dict = {}
    for index, stamp in enumerate(times):
        groups.setdefault(stamp.astimezone(zone).date(), []).append(index)
    return groups


def daily_aggregates(times, values: dict, tz_name: str = LOCAL_TIMEZONE,
                     min_hours: int = COMPLETE_DAY_MIN_HOURS,
                     min_valid_hours: int = MIN_VALID_HOURS_PER_DAY) -> list:
    """Mean and maximum per cell for every complete local day.

    Args:
        times: Hour timestamps (aware UTC), one per array row.
        values: ``{variable: array (len(times), n_cells)}``.
        tz_name: IANA zone whose calendar days are used.
        min_hours: Hours a day needs to count as complete.
        min_valid_hours: Valid hours a cell needs for a value.

    Returns:
        One `DailyFrame` per (day, variable), days in order.
    """
    zone = ZoneInfo(tz_name)
    frames = []
    for day, rows in local_days(times, tz_name).items():
        if len(rows) < min_hours:
            continue
        start = datetime(day.year, day.month, day.day, tzinfo=zone)
        day_start = start.astimezone(timezone.utc)
        day_end = (start + timedelta(days=1)).astimezone(timezone.utc)
        for variable, array in values.items():
            block = np.asarray(array[rows], dtype=np.float32)
            valid = np.count_nonzero(~np.isnan(block), axis=0)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", category=RuntimeWarning)   # all-NaN columns
                mean = np.nanmean(block, axis=0)
                maximum = np.nanmax(block, axis=0)
            enough = valid >= min_valid_hours
            mean = np.where(enough, mean, np.nan).astype(np.float32)
            maximum = np.where(enough, maximum, np.nan).astype(np.float32)
            frames.append(DailyFrame(day.isoformat(), day_start, day_end, len(rows),
                                     variable, mean, maximum))
    return frames


def upsert_daily_frames(db, grid_id: str, frames: list, fetched_at: datetime,
                        tz_name: str = LOCAL_TIMEZONE) -> tuple[int, int]:
    """Write daily frames, merging into any already stored.

    Args:
        db: Database.
        grid_id: The grid the frames belong to.
        frames: From `daily_aggregates`.
        fetched_at: When the data was fetched; a day that has not ended by
            then is stored as a forecast.
        tz_name: Calendar zone, recorded on the document.

    Returns:
        ``(inserted, modified)``.
    """
    collection = db[DAILY_COLLECTION]
    operations = []
    by_variable: dict = {}
    for frame in frames:
        by_variable.setdefault(frame.variable, []).append(frame)
    for variable, items in by_variable.items():
        stored = {
            doc["date"]: doc
            for doc in collection.find(
                {"grid_id": grid_id, "variable": variable,
                 "date": {"$in": [f.date for f in items]}},
                {"date": 1, "mean": 1, "max": 1},
            )
        }
        for frame in items:
            mean, maximum = frame.mean, frame.maximum
            previous = stored.get(frame.date)
            if previous is not None:
                mean = merge_values(mean, decode_values(previous["mean"], mean.shape[0]))
                maximum = merge_values(maximum, decode_values(previous["max"], maximum.shape[0]))
            elif not np.any(~np.isnan(mean)):
                continue
            operations.append((
                {"grid_id": grid_id, "variable": variable, "date": frame.date},
                {"$set": {
                    "timezone": tz_name,
                    "day_start": frame.day_start,
                    "hours": frame.hours,
                    "mean": Binary(encode_values(mean)),
                    "max": Binary(encode_values(maximum)),
                    "encoding": ENCODING,
                    "n_cells": int(mean.shape[0]),
                    "coverage": round(coverage(mean), 4),
                    "is_forecast": frame.day_end > fetched_at,
                    "source": SOURCE,
                    "fetched_at": fetched_at,
                }},
            ))
    return _apply(collection, operations)


# ---------------------------------------------------------------------------
# Retention
# ---------------------------------------------------------------------------

def prune_frames(db, grid_id: str, now: datetime, hourly_retention_days: int | None,
                 daily_retention_days: int | None) -> tuple[int, int]:
    """Delete frames older than the retention windows.

    Args:
        db: Database.
        grid_id: The grid to prune.
        now: Current instant.
        hourly_retention_days: Age limit for hourly frames; None or 0 keeps all.
        daily_retention_days: Age limit for daily frames; None or 0 keeps all.

    Returns:
        ``(hourly_deleted, daily_deleted)``.
    """
    hourly_deleted = daily_deleted = 0
    if hourly_retention_days:
        cutoff = now - timedelta(days=hourly_retention_days)
        hourly_deleted = db[HOURLY_COLLECTION].delete_many(
            {"grid_id": grid_id, "timestamp": {"$lt": cutoff}}).deleted_count
    if daily_retention_days:
        cutoff = now - timedelta(days=daily_retention_days)
        daily_deleted = db[DAILY_COLLECTION].delete_many(
            {"grid_id": grid_id, "day_start": {"$lt": cutoff}}).deleted_count
    return hourly_deleted, daily_deleted


def latest_forecast_fetch(db, grid_id: str, variable: str, now: datetime) -> datetime | None:
    """When the frames of a variable for the hours from `now` on were last fetched.

    Those frames are what a pass over the grid brings (it reaches days
    ahead); a history backfill only ever writes past hours. So this is the
    time of the last pass that still covers the present, which is what the
    scheduler needs to tell whether a pass is due.

    Args:
        db: Database.
        grid_id: The grid.
        variable: One of the pass's variables.
        now: Current instant (aware).

    Returns:
        The newest ``fetched_at`` among those frames (aware UTC), or None
        when no frame for an hour at or after `now` is stored: a new
        database, or a collector that has been off for longer than its
        forecast reaches.
    """
    document = db[HOURLY_COLLECTION].find_one(
        {"grid_id": grid_id, "variable": variable, "timestamp": {"$gte": now}},
        {"fetched_at": 1, "_id": 0},
        sort=[("fetched_at", DESCENDING)],
    )
    if not document or document.get("fetched_at") is None:
        return None
    return _as_utc(document["fetched_at"])


def hourly_not_before(now: datetime, hourly_retention_days: int | None) -> datetime | None:
    """The oldest hour worth storing given the retention window.

    Args:
        now: Current instant.
        hourly_retention_days: The window; None or 0 means store everything.

    Returns:
        The cut-off instant, or None.
    """
    if not hourly_retention_days:
        return None
    return now - timedelta(days=hourly_retention_days)
