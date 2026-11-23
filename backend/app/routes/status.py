"""
Routes (the health status page):
  GET /api/status?city=Athens  — the environmental status of one collected
                                  city today: every factor's daily mean, the
                                  published level it falls in, yesterday's
                                  value, the latest hourly value and the
                                  outlook for the next days

The logic is app/services/health_status.py; this module reads the city's
snapshots for the days it needs and caches the answer per worker for five
minutes, like the map's frames (the collection changes twice a day).

The status describes a place, not a person, so the route is public. What a
day means for one participant is `GET /api/profiles/me/risk`, and their own
reports are summarised by `GET /api/reports/me/summary`; the page shows the
three side by side.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from flask import Blueprint, jsonify, request

from ..extensions import mongo
from ..services import health_status
from ..services.timeseries import local_date, local_day_bounds
from ..utils.geo import GREEK_CITIES
from ..utils.serialization import serialize_nested

bp = Blueprint("status", __name__)

#: How long a worker keeps a city's status before reading MongoDB again.
CACHE_SECONDS = 300

#: The parts of an env_snapshots document the status reads.
STATUS_SNAPSHOT_FIELDS = {
    "_id": 0, "timestamp": 1, "pollen": 1, "air_quality": 1,
    "weather.temperature_2m": 1, "weather.relative_humidity_2m": 1,
}

_cache: dict = {}


def clear_status_cache() -> None:
    """Forget every cached status (used by the tests)."""
    _cache.clear()


def _status_for(city: str, now: datetime) -> dict:
    """Read the city's snapshots from yesterday to the last outlook day and build the status."""
    today = local_date(now)
    start, _ = local_day_bounds(today - timedelta(days=1))
    _, end = local_day_bounds(today + timedelta(days=health_status.OUTLOOK_DAYS))
    snapshots = mongo.db.env_snapshots.find(
        {"city": city, "timestamp": {"$gte": start, "$lt": end}}, STATUS_SNAPSHOT_FIELDS)
    return health_status.build_status(city, snapshots, now)


@bp.get("")
@bp.get("/")
def city_status():
    """The environmental status of one city today.

    Query params:
        city (str): One of the collected cities (`GET /api/profiles/allergens`
            lists them).

    Returns:
        200 with ``{city, date, overall, readings, outlook, ...}`` (see
        `app.services.health_status.build_status`); `overall.coverage` is
        "none" when nothing has been collected for the city for today, which
        is not an error. 400 when the city is missing or not collected.
    """
    city = (request.args.get("city") or "").strip()
    if city not in GREEK_CITIES:
        return jsonify({
            "error": f"city is required and must be one of: {', '.join(GREEK_CITIES)}.",
            "cities": list(GREEK_CITIES),
        }), 400

    now = datetime.now(timezone.utc)
    entry = _cache.get(city)
    if entry is None or entry[0] <= now:
        entry = (now + timedelta(seconds=CACHE_SECONDS), serialize_nested(_status_for(city, now)))
        # A city with nothing collected yet is not remembered: the first
        # collector pass should show on the next request.
        if entry[1]["overall"]["coverage"] != "none":
            _cache[city] = entry
    response = jsonify(entry[1])
    response.headers["Cache-Control"] = f"public, max-age={CACHE_SECONDS}"
    return response, 200
