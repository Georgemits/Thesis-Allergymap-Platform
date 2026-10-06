"""
Routes:
  GET /api/env/latest          — latest snapshot per city
  GET /api/env/city/<city>     — time series for one city
                                  (?days=7, or ?start_date=&end_date=YYYY-MM-DD)
  GET /api/env/capabilities    — provider date-range limits, and the range the
                                  collection holds (for the date pickers)
  GET /api/env/map             — one reading per city and allergen for the
                                  landing map (?offset_hours=0..96)

Each returned document is the full env_snapshots document (see
backend/app/models/env_snapshot.py) -- pollen (grains/m3 + Google UPI) and
air_quality (including `dust`, CAMS-sourced via Open-Meteo) are exposed
together, unfiltered, alongside weather.
"""
from datetime import datetime, timedelta, timezone

from flask import Blueprint, jsonify, request
from ..extensions import mongo
from ..models.allergy_profile import ALLERGENS, catalogue
from ..services import map_snapshot
from ..services.correlation import as_utc, get_path
from ..utils.geo import GREEK_CITIES
from ..utils.serialization import iso_utc, serialize_doc, serialize_nested
from ..utils.validation import parse_date_range, parse_positive_int

bp = Blueprint("env_data", __name__)

# Provider date-range limits, surfaced via GET /api/env/capabilities so the
# frontend date-picker can clamp its calendar instead of hard-coding these
# numbers separately. Must stay in sync with:
#   - data_collection/google_pollen_fetcher.py: MAX_FORECAST_DAYS
#   - data_collection/open_meteo_fetcher.py: fetch_forecast/fetch_past_days/fetch_historical
PROVIDER_CAPABILITIES = {
    "google_pollen": {
        "max_forecast_days": 5,
        "supports_history": False,
        "note": "Forecast only (today .. today+4). No historical/archive endpoint.",
    },
    "open_meteo": {
        "forecast_days": 7,
        "max_past_days": 92,
        "archive_from": "1940-01-01",
        "note": "Archive API covers weather only -- no pollen/air-quality history.",
    },
}


def _serialize(doc: dict) -> dict:
    """Make an env_snapshot document JSON-safe, timestamps in explicit UTC."""
    return serialize_doc(doc)


@bp.get("/latest")
def latest_per_city():
    pipeline = [
        {"$sort": {"timestamp": -1}},
        {"$group": {"_id": "$city", "doc": {"$first": "$$ROOT"}}},
        {"$replaceRoot": {"newRoot": "$doc"}},
    ]
    docs = list(mongo.db.env_snapshots.aggregate(pipeline))
    return jsonify([_serialize(d) for d in docs]), 200


@bp.get("/city/<city>")
def city_timeseries(city: str):
    """
    Time series for one city.

    Either a relative window (?days=7, default) or an explicit, validated
    range (?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD) -- the explicit range
    wins when both are supplied. See GET /api/env/capabilities for what date
    range each provider can actually populate.
    """
    try:
        start_date, end_date = parse_date_range(request.args)
        days = parse_positive_int(request.args, "days", default=7, maximum=400)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if start_date and end_date:
        since = datetime.combine(start_date, datetime.min.time(), tzinfo=timezone.utc)
        until = datetime.combine(end_date, datetime.min.time(), tzinfo=timezone.utc) + timedelta(days=1)
        query = {"city": city, "timestamp": {"$gte": since, "$lt": until}}
    else:
        since = datetime.now(timezone.utc) - timedelta(days=days)
        query = {"city": city, "timestamp": {"$gte": since}}

    docs = list(mongo.db.env_snapshots.find(query).sort("timestamp", 1))
    return jsonify([_serialize(d) for d in docs]), 200


def _edge_timestamp(direction: int):
    """Return the first (1) or last (-1) hour stored in `env_snapshots`, or None."""
    doc = mongo.db.env_snapshots.find_one(
        {}, {"_id": 0, "timestamp": 1}, sort=[("timestamp", direction)]
    )
    return doc["timestamp"] if doc else None


@bp.get("/capabilities")
def capabilities():
    """Provider date-range limits, and the range the collection actually holds.

    The provider limits (`PROVIDER_CAPABILITIES`) say what one request to a
    provider can return. The dashboard does not ask the providers: it reads
    what the collector has stored, which by now reaches further back than any
    single request. `collected` is that range, and it is what the dashboard's
    date pickers offer.

    Returns:
        200 with `PROVIDER_CAPABILITIES` plus ``collected: {"from", "to"}``:
        the first and the last stored hour (the last one is a forecast hour),
        both null while the collection is empty.
    """
    return jsonify({
        **PROVIDER_CAPABILITIES,
        "collected": {
            "from": iso_utc(_edge_timestamp(1)),
            "to": iso_utc(_edge_timestamp(-1)),
        },
    }), 200


# ---------------------------------------------------------------------------
# Landing map
# ---------------------------------------------------------------------------

#: Only the parts of a snapshot the map shows.
MAP_PROJECTION = {
    "_id": 0,
    "city": 1,
    "timestamp": 1,
    "pollen": 1,
    "pollen_upi": 1,
    "pollen_source": 1,
    "air_quality": 1,
    "weather.temperature_2m": 1,
    "weather.relative_humidity_2m": 1,
}

#: The colour-scale references, forecast horizons and city locations change
#: slowly and need a pass over the whole collection, so each worker process
#: computes them at most once an hour.
SCALE_CACHE_SECONDS = 3600
_scale_cache = {"expires": None, "value": None}


def clear_map_cache() -> None:
    """Forget the cached scale information (used by the tests)."""
    _scale_cache.update({"expires": None, "value": None})


def _scale_info(now):
    """Per-allergen colour-scale tops, forecast horizons and city coordinates."""
    if _scale_cache["value"] is not None and _scale_cache["expires"] > now:
        return _scale_cache["value"]

    snapshots = mongo.db.env_snapshots
    references, horizons = {}, {}
    for key, meta in ALLERGENS.items():
        primary = meta["paths"][0]
        values = [
            get_path(doc, primary)
            for doc in snapshots.find({primary: {"$gt": 0}}, {"_id": 0, primary: 1})
        ]
        references[key] = map_snapshot.reference_value(values)
        latest = snapshots.find_one(
            {primary: {"$ne": None}}, {"_id": 0, "timestamp": 1},
            sort=[("timestamp", -1)],
        )
        horizons[key] = as_utc(latest["timestamp"]) if latest else None

    located = list(snapshots.aggregate([
        {"$group": {"_id": "$city", "location": {"$first": "$location"}}},
    ]))
    value = (references, horizons, map_snapshot.city_coordinates(GREEK_CITIES, located))
    _scale_cache.update({"expires": now + timedelta(seconds=SCALE_CACHE_SECONDS), "value": value})
    return value


def _parse_offset(args) -> int:
    """Validate ?offset_hours= (a whole number of hours from now)."""
    raw = args.get("offset_hours", "0")
    try:
        offset = int(str(raw).strip())
    except ValueError:
        raise ValueError("offset_hours must be a whole number.")
    return offset


@bp.get("/map")
def map_readings():
    """One reading per city and allergen, for the landing map.

    The reading for each city comes from the latest hour at or before the
    requested time -- never from the forecast hours stored further ahead
    unless the request asks for them. See app/services/map_snapshot.py.

    Query params:
        offset_hours (int): 0 (default) for now, up to 96 for a forecast.

    Returns:
        200 with ``{at, allergens: [...], cities: [...], note, sources}``;
        400 for an invalid offset.
    """
    now = datetime.now(timezone.utc)
    try:
        offset = _parse_offset(request.args)
        at = map_snapshot.resolve_time(now, offset)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    references, horizons, coordinates = _scale_info(now)
    window_docs = list(mongo.db.env_snapshots.find(
        {"timestamp": {"$gt": map_snapshot.window_start(at), "$lte": at}},
        MAP_PROJECTION,
    ))
    payload = map_snapshot.build_payload(
        at=at,
        now=now,
        offset_hours=offset,
        coordinates=coordinates,
        window_docs=window_docs,
        allergens=ALLERGENS,
        catalogue=catalogue(),
        references=references,
        horizons=horizons,
    )
    return jsonify(serialize_nested(payload)), 200
