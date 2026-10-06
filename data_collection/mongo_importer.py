"""
mongo_importer.py — Import Open-Meteo combined CSV files into MongoDB.

Reads *_combined_*.csv files from data_collection/output/ and inserts
documents into the `env_snapshots` collection of the allergymap database.

Document shape (matches backend/app/models/env_snapshot.py):
{
    "city":      str,
    "timestamp": datetime (UTC),
    "location":  {"type": "Point", "coordinates": [lon, lat]},   # GeoJSON
    "weather":   { temperature_2m, relative_humidity_2m, ... },
    "pollen":    { grass_pollen, olive_pollen, ... },             # Open-Meteo, grains/m3
    "pollen_upi": { "overall": {...}, "plants": {...} } | None,   # Google UPI 0-5, or None
    "pollen_source": "google" | "open_meteo",
    "pollen_source_fallback_reason": str,   # present only when Google was tried and skipped
    "air_quality": { pm10, pm2_5, dust, european_aqi, ... },
}

Pollen fields are attached by pollen_source.py's enrich_docs_with_pollen_source()
-- see that module's docstring for the full google/open_meteo selection rule and
the grains/m3-vs-UPI scale-mapping rationale.

Duplicate handling: upsert on (city, timestamp) — safe to run repeatedly.
Partial sources merge: updates use dotted paths, and null readings are
written only on insert ($setOnInsert), so a weather-only import (e.g. the
archive API) fills its own fields without blanking pollen or air quality
already stored for the same hour. Passes are order-independent.

The same holds for `pollen_source`: it says whether the document holds a
Google index (`pollen_upi`), not which pass wrote last. A row that brings no
index names the source of a new document but never relabels a stored one that
has an index -- see `build_upsert_update`, `build_label_update` and `plan_writes`.

Usage (CLI):
    python mongo_importer.py                         # import all CSVs in output/ (Google primary)
    python mongo_importer.py --pollen-source open_meteo
    python mongo_importer.py --file output/Athens_combined_20260314_120000.csv
    python mongo_importer.py --uri mongodb://localhost:27017/allergymap

Programmatic:
    from mongo_importer import import_dataframe
    import_dataframe(combined_df, mongo_uri="mongodb://localhost:27017/allergymap")
"""

import argparse
import math
import sys
from datetime import timezone
from pathlib import Path

import pandas as pd
from pymongo import MongoClient, UpdateOne
from pymongo.errors import BulkWriteError

from pollen_source import VALID_SOURCES, enrich_docs_with_pollen_source
from redaction import mask_mongo_uri

# ---------------------------------------------------------------------------
# Column classification
# (must stay in sync with AQI_VARS / WEATHER_VARS in open_meteo_fetcher.py)
# ---------------------------------------------------------------------------

WEATHER_COLS = {
    "temperature_2m",
    "relative_humidity_2m",
    "apparent_temperature",
    "precipitation",
    "wind_speed_10m",
    "wind_direction_10m",
    "pressure_msl",
    "cloud_cover",
    "uv_index",
}

POLLEN_COLS = {
    "alder_pollen",
    "birch_pollen",
    "grass_pollen",
    "mugwort_pollen",
    "olive_pollen",
    "ragweed_pollen",
}

AIR_QUALITY_COLS = {
    "pm10",
    "pm2_5",
    "dust",
    "european_aqi",
    "european_aqi_pm10",
    "european_aqi_pm2_5",
    "european_aqi_ozone",
    "european_aqi_nitrogen_dioxide",
}

OUTPUT_DIR = Path(__file__).parent / "output"


# ---------------------------------------------------------------------------
# .env loader (no external dependency needed for a simple KEY=VALUE file)
# ---------------------------------------------------------------------------

def _load_dotenv(env_path: Path) -> None:
    """Parse a .env file and set variables in os.environ (if not already set)."""
    import os
    if not env_path.exists():
        return
    with open(env_path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            os.environ.setdefault(key, value)


def get_mongo_uri() -> str:
    """
    Return MONGO_URI from environment.
    Loads data_collection/.env (then backend/.env as fallback) if present.
    Defaults to mongodb://localhost:27017/allergymap.
    """
    import os
    _load_dotenv(Path(__file__).parent / ".env")
    _load_dotenv(Path(__file__).parent.parent / "backend" / ".env")
    return os.environ.get("MONGO_URI", "mongodb://localhost:27017/allergymap")


# ---------------------------------------------------------------------------
# Row → document conversion
# ---------------------------------------------------------------------------

def _nan_to_none(val):
    """Convert float NaN to None so pymongo stores null instead of crashing."""
    if isinstance(val, float) and math.isnan(val):
        return None
    return val


def _extract_nested(row: pd.Series, col_set: set) -> dict:
    """Return a dict of {col: value} for columns that exist in the row."""
    return {
        col: _nan_to_none(row[col])
        for col in col_set
        if col in row.index
    }


def row_to_document(row: pd.Series) -> dict:
    """Convert a single combined-CSV row to a MongoDB env_snapshot document."""
    ts = pd.to_datetime(row["datetime"])
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    else:
        ts = ts.astimezone(timezone.utc).replace(tzinfo=timezone.utc)

    lat = float(row["latitude"])
    lon = float(row["longitude"])

    return {
        "city":      str(row["location"]),
        "timestamp": ts.to_pydatetime(),
        "location":  {
            "type":        "Point",
            "coordinates": [lon, lat],   # GeoJSON: [longitude, latitude]
        },
        "latitude":  lat,
        "longitude": lon,
        "weather":      _extract_nested(row, WEATHER_COLS),
        "pollen":       _extract_nested(row, POLLEN_COLS),
        "air_quality":  _extract_nested(row, AIR_QUALITY_COLS),
    }


#: Measurement groups stored as sub-documents. Flattened into dotted-path
#: updates so a partial source can fill its own fields without erasing the
#: others.
MEASUREMENT_GROUPS = ("weather", "pollen", "air_quality")

#: Why a document has no Google index, when Google was asked for one.
FALLBACK_REASON_FIELD = "pollen_source_fallback_reason"

#: The fields that say where a document's pollen index came from. They
#: describe the stored document, not the pass that wrote last.
LABEL_FIELDS = ("pollen_source", FALLBACK_REASON_FIELD)


def flatten_for_set(doc: dict) -> dict:
    """Flatten a document into dotted-path keys suitable for a `$set` update.

    Different sources cover different fields: the air-quality endpoint serves
    92 past days while the weather forecast endpoint serves roughly 70, and the
    archive API serves weather only. Setting whole sub-documents would let a
    weather-only import replace an existing `pollen` sub-document with the
    empty dict `row_to_document` produces when no pollen column is present,
    silently destroying data already collected for those hours.

    Dotted paths update only the fields actually carried by this row, so
    sources merge into one another instead of overwriting.

    Args:
        doc: A document from `row_to_document`.

    Returns:
        A flat mapping of `$set` paths to values. Empty measurement groups
        contribute nothing.

    Examples:
        >>> flatten_for_set({"city": "Athens", "weather": {"t": 1}, "pollen": {}})
        {'city': 'Athens', 'weather.t': 1}
    """
    flat: dict = {}
    for key, value in doc.items():
        if key in MEASUREMENT_GROUPS and isinstance(value, dict):
            for field, field_value in value.items():
                flat[f"{key}.{field}"] = field_value
        else:
            flat[key] = value
    return flat


def build_upsert_update(doc: dict) -> dict:
    """Build the update operator for one document, so nulls can never destroy data.

    Dotted paths alone are not enough. `pollen_source.normalize_open_meteo`
    returns all six plant keys explicitly set to None when the incoming frame
    has no pollen columns, so a weather-only import still carries a full
    `pollen` sub-document -- of nulls -- and would overwrite real readings
    with them.

    The rule here is stronger and does not depend on the caller getting the
    source right: a null is written **only when the document is new**. Real
    values go in `$set`; nulls go in `$setOnInsert`, which MongoDB applies
    only on an actual insert. A new hour therefore still gets the full field
    shape, and no pass can ever blank a value another pass supplied.

    A useful consequence: passes become order-independent. Re-running the
    92-day backfill after an archive weather fill no longer re-nulls the
    weather it just filled.

    The source label needs the same care, although it is never null. Every
    cycle runs the forecast pass (which asks Google) and then the reanalysis
    pass (Open-Meteo only), and the reanalysis request also returns the coming
    days. Written with a plain `$set`, its "open_meteo" replaced the "google"
    the forecast pass had just stored on every document, while the index
    itself stayed: by 6 October 2026, 1458 documents held an index and none
    said so. So a row without an index writes its label on insert only, and a
    row with one clears any earlier fallback reason.

    Args:
        doc: A document from `row_to_document`, already pollen-enriched.

    Returns:
        An update document with `$set`, `$setOnInsert` when the row carries
        nulls or a label for new documents only, and `$unset` when it brings
        a Google index. No two operators share a path.

    Examples:
        >>> build_upsert_update({"city": "Athens", "weather": {"t": 1, "uv": None}})
        {'$set': {'city': 'Athens', 'weather.t': 1}, '$setOnInsert': {'weather.uv': None}}
    """
    flat = flatten_for_set(doc)
    present = {key: value for key, value in flat.items() if value is not None}
    missing = {key: value for key, value in flat.items() if value is None}

    update: dict = {"$set": present}
    if missing:
        update["$setOnInsert"] = missing

    if "pollen_source" in doc:
        if doc.get("pollen_upi") is not None:
            # The row brings a Google index: the label is "google" (already in
            # `$set`), and an earlier reason for having none no longer holds.
            present.pop(FALLBACK_REASON_FIELD, None)
            update["$unset"] = {FALLBACK_REASON_FIELD: ""}
        else:
            # The row brings none. That describes a new document, but says
            # nothing about a stored one, which may hold an index from an
            # earlier pass: the label is written on insert only.
            on_insert = update.setdefault("$setOnInsert", {})
            for field in LABEL_FIELDS:
                if field in present:
                    on_insert[field] = present.pop(field)
    return update


def build_label_update(doc: dict) -> dict | None:
    """Build the conditional second write of a row that brought no Google index.

    `build_upsert_update` writes such a row's label only when the document is
    new. One case still has to reach a stored document: Google was asked and
    gave nothing (an error, or a date outside its window), and the reason is
    worth recording -- it is how a failing key or a blocked address is
    noticed. The caller applies this update only where the stored document has
    no index (`{"pollen_upi": None}` added to the filter), so it can never
    relabel one that does.

    Args:
        doc: A document from `row_to_document`, already pollen-enriched.

    Returns:
        The update, or None when there is nothing to record: the row brings an
        index, or Google was not asked at all (reanalysis, backfill).

    Examples:
        >>> build_label_update({"pollen_upi": None, "pollen_source": "open_meteo"}) is None
        True
    """
    if doc.get("pollen_upi") is not None:
        return None
    reason = doc.get(FALLBACK_REASON_FIELD)
    if not reason:
        return None
    return {"$set": {"pollen_source": "open_meteo", FALLBACK_REASON_FIELD: reason}}


def plan_writes(docs: list[dict]) -> tuple[list, list]:
    """Work out every write a batch of documents needs, without a database.

    Args:
        docs: Documents from `row_to_document`, already pollen-enriched.

    Returns:
        ``(upserts, label_updates)``, each a list of ``(filter, update)``
        pairs. The upserts are keyed on (city, timestamp), one per document.
        The label updates are the conditional writes of `build_label_update`,
        whose filter also requires the stored document to hold no index.
    """
    upserts = []
    label_updates = []
    for doc in docs:
        key = {"city": doc["city"], "timestamp": doc["timestamp"]}
        upserts.append((key, build_upsert_update(doc)))
        label_update = build_label_update(doc)
        if label_update is not None:
            label_updates.append(({**key, "pollen_upi": None}, label_update))
    return upserts, label_updates


def write_documents(collection, docs: list[dict]) -> tuple[int, int]:
    """Upsert pollen-enriched documents into a collection.

    Sends what `plan_writes` returns in two steps, in this order: the upserts,
    then the label updates, so a label update always finds its document.

    Args:
        collection: The `env_snapshots` collection.
        docs: Documents from `row_to_document`, already pollen-enriched.

    Returns:
        ``(inserted, modified)`` of the upserts. The label updates are not
        counted: they touch documents the upserts already counted.
    """
    upserts, label_updates = plan_writes(docs)
    result = collection.bulk_write(
        [UpdateOne(filter=key, update=update, upsert=True) for key, update in upserts],
        ordered=False,
    )
    if label_updates:
        collection.bulk_write(
            [UpdateOne(filter=key, update=update) for key, update in label_updates],
            ordered=False,
        )
    return result.upserted_count, result.modified_count


def df_to_documents(df: pd.DataFrame) -> list[dict]:
    """Convert an entire combined DataFrame to a list of documents."""
    return [row_to_document(row) for _, row in df.iterrows()]


# ---------------------------------------------------------------------------
# MongoDB write
# ---------------------------------------------------------------------------

def import_dataframe(
    df: pd.DataFrame,
    mongo_uri: str | None = None,
    pollen_source: str = "google",
) -> int:
    """
    Upsert all rows of `df` into the env_snapshots collection.

    pollen_source : "google" (default, primary) or "open_meteo". See
        pollen_source.py for the full selection + fallback rule. "google"
        attaches Google's daily UPI to each row and falls back to
        Open-Meteo-only automatically for rows outside Google's forecast
        window (e.g. any --mode past/historical batch).

    Returns the number of documents inserted or modified.
    Uses bulk upserts keyed on (city, timestamp) to avoid duplicates.
    """
    if df.empty:
        print("  [mongo] DataFrame is empty — nothing to import.")
        return 0

    if pollen_source not in VALID_SOURCES:
        raise ValueError(f"Unknown pollen_source: {pollen_source!r} (expected one of {VALID_SOURCES})")

    if mongo_uri is None:
        mongo_uri = get_mongo_uri()

    docs = df_to_documents(df)
    docs = enrich_docs_with_pollen_source(docs, source=pollen_source)

    client = MongoClient(mongo_uri, serverSelectionTimeoutMS=5000)
    try:
        # Verify connection early with a clear error message
        client.admin.command("ping")
    except Exception as exc:
        print(f"  [mongo] Cannot connect to MongoDB ({mask_mongo_uri(mongo_uri)}): {exc}", file=sys.stderr)
        client.close()
        raise

    db_name = MongoClient(mongo_uri).get_default_database().name if "?" not in mongo_uri else "allergymap"
    # Extract db name from URI (e.g. mongodb://host:27017/allergymap)
    db_name = mongo_uri.rstrip("/").rsplit("/", 1)[-1].split("?")[0] or "allergymap"
    db = client[db_name]
    collection = db["env_snapshots"]

    try:
        inserted, modified = write_documents(collection, docs)
        print(f"  [mongo] {inserted} inserted, {modified} updated "
              f"({len(docs)} rows processed)")
        return inserted + modified
    except BulkWriteError as bwe:
        print(f"  [mongo] Bulk write error: {bwe.details}", file=sys.stderr)
        raise
    finally:
        client.close()


# ---------------------------------------------------------------------------
# CSV file helpers
# ---------------------------------------------------------------------------

def import_csv_file(
    csv_path: Path,
    mongo_uri: str | None = None,
    pollen_source: str = "google",
) -> int:
    """Load a single combined CSV file and import it into MongoDB."""
    print(f"\n{'='*60}")
    print(f"Importing: {csv_path.name}")
    df = pd.read_csv(csv_path, parse_dates=["datetime"])
    return import_dataframe(df, mongo_uri, pollen_source=pollen_source)


def import_all_from_output(
    output_dir: Path = OUTPUT_DIR,
    mongo_uri: str | None = None,
    pollen_source: str = "google",
) -> int:
    """
    Find all *_combined_*.csv files in output_dir and import them.
    Returns the total number of documents inserted/updated.
    """
    csv_files = sorted(output_dir.glob("*_combined_*.csv"))
    if not csv_files:
        print(f"No *_combined_*.csv files found in {output_dir}")
        return 0

    print(f"Found {len(csv_files)} combined CSV file(s) in {output_dir}")
    total = 0
    for csv_path in csv_files:
        try:
            total += import_csv_file(csv_path, mongo_uri, pollen_source=pollen_source)
        except Exception as exc:
            print(f"  [ERROR] {csv_path.name}: {exc}", file=sys.stderr)

    print(f"\nDone. Total documents inserted/updated: {total}")
    return total


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Import Open-Meteo combined CSV files into the allergymap MongoDB.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python mongo_importer.py
  python mongo_importer.py --file output/Athens_combined_20260314_120000.csv
  python mongo_importer.py --output-dir /custom/path --uri mongodb://localhost:27017/allergymap
        """,
    )
    parser.add_argument(
        "--file", type=Path, metavar="CSV_PATH",
        help="Import a single specific combined CSV file (default: all in output/)",
    )
    parser.add_argument(
        "--output-dir", type=Path, default=OUTPUT_DIR,
        help=f"Folder to scan for *_combined_*.csv files (default: {OUTPUT_DIR})",
    )
    parser.add_argument(
        "--uri", dest="mongo_uri", metavar="MONGO_URI",
        help="MongoDB connection string (overrides MONGO_URI env var and .env file)",
    )
    parser.add_argument(
        "--pollen-source", dest="pollen_source", choices=["google", "open_meteo"], default="google",
        help="Primary pollen source: 'google' (default, falls back to Open-Meteo "
             "automatically for out-of-window/historical dates) or 'open_meteo' "
             "(skip Google entirely).",
    )
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    mongo_uri = args.mongo_uri or get_mongo_uri()

    if args.file:
        if not args.file.exists():
            print(f"Error: file not found: {args.file}", file=sys.stderr)
            sys.exit(1)
        import_csv_file(args.file, mongo_uri, pollen_source=args.pollen_source)
    else:
        import_all_from_output(args.output_dir, mongo_uri, pollen_source=args.pollen_source)


if __name__ == "__main__":
    main()
