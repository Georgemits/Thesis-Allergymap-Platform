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

    Args:
        doc: A document from `row_to_document`, already pollen-enriched.

    Returns:
        An update document with `$set` and, when the row carries any nulls,
        `$setOnInsert`. The two never share a path.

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
    return update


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

    operations = [
        UpdateOne(
            filter={"city": doc["city"], "timestamp": doc["timestamp"]},
            update=build_upsert_update(doc),
            upsert=True,
        )
        for doc in docs
    ]

    try:
        result = collection.bulk_write(operations, ordered=False)
        affected = result.upserted_count + result.modified_count
        print(f"  [mongo] {result.upserted_count} inserted, {result.modified_count} updated "
              f"({len(docs)} rows processed)")
        return affected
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
