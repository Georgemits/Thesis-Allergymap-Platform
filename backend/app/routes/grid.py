"""
Routes (the Greece-wide heatmap):
  GET /api/env/grid            — the grid definition, the variables with their
                                  colour scales, and what is stored for each
  GET /api/env/grid/times      — the hours (or days) stored for one variable
                                  (?variable=olive_pollen&kind=hourly|daily)
  GET /api/env/grid/hourly     — one hourly frame: a value per cell
                                  (?variable=olive_pollen&at=2026-11-06T17:00:00Z)
  GET /api/env/grid/daily      — one daily frame, mean or max of the day
                                  (?variable=olive_pollen&date=2026-11-05&stat=mean)
  GET /api/env/grid/point      — every variable at one point, for the details
                                  panel, with the nearest measuring station
                                  (?lat=38.05&lon=23.83&at=...)
  GET /api/env/grid/region     — every variable over one prefecture (νομός):
                                  its mean and its highest cell, at one hour
                                  (?id=EL300&at=...) or on one day
                                  (?id=EL300&date=2026-11-05)

Every frame is served twice over: one value per cell (``values``) and one
per prefecture (``region_values``, see app/services/regions.py), so the page
can draw either without a second request.

The frames are written by the collector (data_collection/grid_store.py); the
logic that reads them is app/services/grid_frames.py. Frames do not change
once stored except when the next collector pass replaces a forecast hour
with an analysed one, so every answer here is cached per worker (five
minutes for a frame, one for the lists that grow with every pass) and sent
with a matching Cache-Control header. A miss (no grid yet, no frame for that
hour) is never remembered, so a pass that lands is seen by the next request.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import Blueprint, jsonify, request

from ..extensions import mongo
from ..services import grid_frames, regions
from ..utils.serialization import serialize_nested
from .stations import nearest_station_reading

bp = Blueprint("grid", __name__)

#: How long a worker keeps a served frame before asking MongoDB again.
CACHE_SECONDS = 300
#: The same for the lists that grow with every collector pass (the stored
#: times, the frames behind a point): a new pass shows within a minute.
LISTING_CACHE_SECONDS = 60
#: Frames kept per worker; the oldest go first.
CACHE_MAX_ENTRIES = 600

DEFAULT_DAILY_TIMEZONE = "Europe/Athens"

_cache: dict = {}


def clear_grid_cache() -> None:
    """Forget every cached answer and the prefecture index (used by the tests)."""
    _cache.clear()
    regions.clear_cache()


def _cached(key, now: datetime, build, seconds: int = CACHE_SECONDS):
    """Return the cached value for `key`, or build and cache it.

    Args:
        key: Hashable cache key.
        now: Current instant.
        build: Called, without arguments, when the key is missing or expired.
        seconds: How long the built value is kept; the same figure goes out
            as the response's ``max-age`` so browser and worker agree.

    Returns:
        The cached or freshly built value.
    """
    entry = _cache.get(key)
    if entry is not None and entry[0] > now:
        return entry[1]
    value = build()
    if len(_cache) >= CACHE_MAX_ENTRIES:
        for stale in list(_cache)[: CACHE_MAX_ENTRIES // 10]:
            _cache.pop(stale, None)
    _cache[key] = (now + timedelta(seconds=seconds), value)
    return value


def _respond(payload: dict, max_age: int, status: int = 200):
    """JSON with explicit-UTC timestamps and a public cache lifetime."""
    response = jsonify(serialize_nested(payload))
    response.headers["Cache-Control"] = f"public, max-age={max_age}"
    return response, status


# ---------------------------------------------------------------------------
# The grid and what is stored
# ---------------------------------------------------------------------------

def _load_grid():
    """The newest grid definition, or None before the first collector pass."""
    return mongo.db[grid_frames.GRIDS_COLLECTION].find_one({}, sort=[("updated_at", -1)])


def _availability(grid_id: str) -> dict:
    """First, last and count of the stored frames, per variable and kind."""
    result = {variable: {"hourly": None, "daily": None} for variable in grid_frames.VARIABLES}
    for kind, collection, field in (("hourly", grid_frames.HOURLY_COLLECTION, "timestamp"),
                                    ("daily", grid_frames.DAILY_COLLECTION, "date")):
        rows = mongo.db[collection].aggregate([
            {"$match": {"grid_id": grid_id}},
            {"$group": {"_id": "$variable", "first": {"$min": f"${field}"},
                        "last": {"$max": f"${field}"}, "frames": {"$sum": 1}}},
        ])
        for row in rows:
            if row["_id"] in result:
                result[row["_id"]][kind] = {
                    "first": row["first"], "last": row["last"], "frames": row["frames"]}
    return result


def _grid_and_lookup(now: datetime):
    """``(grid document, cell lookup)`` from the cache, or ``(None, None)``.

    A missing grid is not remembered: the first collector pass should be
    seen by the next request, not after the cache lifetime.
    """
    def build():
        grid = _load_grid()
        return (grid, grid_frames.cell_lookup(grid)) if grid else (None, None)
    grid, lookup = _cached(("grid",), now, build)
    if grid is None:
        _cache.pop(("grid",), None)
    return grid, lookup


def _no_grid():
    return jsonify({"error": "No grid data has been collected yet."}), 503


def _region_index(grid):
    """The grid's prefecture index, or None when it has no prefecture layer.

    Built once per grid by `regions.index_for_grid` and kept there; a grid
    the shipped prefecture file was not made for simply has none.
    """
    return regions.index_for_grid(grid)


def _variable_or_error():
    """The ``?variable=`` value, or a 400 response."""
    variable = (request.args.get("variable") or "").strip()
    if variable not in grid_frames.VARIABLES:
        return None, (jsonify({
            "error": "variable is required and must be one of: "
                     + ", ".join(grid_frames.VARIABLES),
        }), 400)
    return variable, None


@bp.get("")
def definition():
    """The grid, the variables with their published scales, and what is stored.

    Returns:
        200 with the grid cells, the variable catalogue and the range of
        hourly and daily frames per variable; 503 before the first pass.
    """
    now = datetime.now(timezone.utc)
    grid, _ = _grid_and_lookup(now)
    if grid is None:
        return _no_grid()
    availability = _cached(("availability", grid["_id"]), now,
                           lambda: _availability(grid["_id"]))
    sample = mongo.db[grid_frames.DAILY_COLLECTION].find_one(
        {"grid_id": grid["_id"]}, {"_id": 0, "timezone": 1})
    tz_name = (sample or {}).get("timezone") or DEFAULT_DAILY_TIMEZONE
    return _respond(grid_frames.definition_payload(grid, availability, tz_name,
                                                   _region_index(grid)), CACHE_SECONDS)


@bp.get("/times")
def times():
    """The hours or days stored for one variable, oldest first.

    Query params:
        variable (str): One of the grid variables.
        kind (str): ``hourly`` (default) or ``daily``.

    Returns:
        200 with ``{variable, kind, items: [{timestamp|date, is_forecast}]}``.
    """
    now = datetime.now(timezone.utc)
    grid, _ = _grid_and_lookup(now)
    if grid is None:
        return _no_grid()
    variable, error = _variable_or_error()
    if error:
        return error
    kind = (request.args.get("kind") or "hourly").strip()
    if kind not in ("hourly", "daily"):
        return jsonify({"error": "kind must be hourly or daily."}), 400

    def build():
        if kind == "hourly":
            docs = mongo.db[grid_frames.HOURLY_COLLECTION].find(
                {"grid_id": grid["_id"], "variable": variable},
                {"_id": 0, "timestamp": 1, "is_forecast": 1}).sort("timestamp", 1)
            items = [{"timestamp": grid_frames.as_utc(d["timestamp"]),
                      "is_forecast": grid_frames.as_utc(d["timestamp"]) > now} for d in docs]
        else:
            docs = mongo.db[grid_frames.DAILY_COLLECTION].find(
                {"grid_id": grid["_id"], "variable": variable},
                {"_id": 0, "date": 1, "is_forecast": 1, "hours": 1}).sort("date", 1)
            items = [{"date": d["date"], "is_forecast": bool(d.get("is_forecast")),
                      "hours": d.get("hours")} for d in docs]
        return {"grid_id": grid["_id"], "variable": variable, "kind": kind, "items": items}

    payload = _cached(("times", grid["_id"], variable, kind), now, build, LISTING_CACHE_SECONDS)
    return _respond(payload, LISTING_CACHE_SECONDS)


# ---------------------------------------------------------------------------
# Frames
# ---------------------------------------------------------------------------

def _hourly_doc(grid_id: str, variable: str, at: datetime):
    """The latest hourly frame at or before `at`, within the match window."""
    return mongo.db[grid_frames.HOURLY_COLLECTION].find_one(
        {"grid_id": grid_id, "variable": variable,
         "timestamp": {"$gt": grid_frames.window_start(at), "$lte": at}},
        sort=[("timestamp", -1)],
    )


@bp.get("/hourly")
def hourly():
    """One hourly frame: the variable's value in every cell at one hour.

    Query params:
        variable (str): One of the grid variables.
        at (str): ISO-8601 date-time; default now. The frame served is the
            latest stored at or before that hour, within 3 hours.

    Returns:
        200 with ``{timestamp, is_forecast, scale, values: [...],
        region_values: {mean: [...], max: [...]}}`` (values in cell order,
        null where the model had none; region_values in prefecture order,
        null when the grid has no prefecture layer); 400 for bad
        parameters; 404 when no frame is stored for that hour; 503 before
        the first pass.
    """
    now = datetime.now(timezone.utc)
    grid, _ = _grid_and_lookup(now)
    if grid is None:
        return _no_grid()
    variable, error = _variable_or_error()
    if error:
        return error
    try:
        at = grid_frames.parse_instant(request.args.get("at"), now)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    key = ("hourly", grid["_id"], variable, at)
    payload = _cached(key, now, lambda: _hourly_doc(grid["_id"], variable, at))
    if payload is None:
        _cache.pop(key, None)   # do not remember a miss: the pass may land any minute
        return jsonify({"error": f"No {variable} frame is stored within "
                                 f"{grid_frames.MATCH_WINDOW_HOURS} hours before "
                                 f"{at.isoformat()}."}), 404
    return _respond(grid_frames.hourly_payload(payload, variable, at, now, len(grid["cells"]),
                                               _region_index(grid)), CACHE_SECONDS)


@bp.get("/daily")
def daily():
    """One daily frame: the day's mean (default) or maximum in every cell.

    With `to`, a range of days reduced to one frame: the mean of the days'
    daily means, or the highest of their daily maxima
    (`app.services.grid_frames.DayRange`).

    Query params:
        variable (str): One of the grid variables.
        date (str): ``YYYY-MM-DD`` in the daily frames' time zone
            (Europe/Athens); default today. With `to`, the first day.
        to (str): ``YYYY-MM-DD``, the last day of a range (included); at
            most `grid_frames.MAX_RANGE_DAYS` days from `date`.
        stat (str): ``mean`` (default, the statistic the published pollen
            scales are defined on) or ``max``.

    Returns:
        200 with ``{date, stat, is_forecast, scale, values: [...],
        region_values: {...}}``, and for a range also ``to`` and ``days``
        (how many of the days asked for are stored); 400 for bad
        parameters; 404 when that day, or every day of the range, is not
        stored; 503 before the first pass.
    """
    now = datetime.now(timezone.utc)
    grid, _ = _grid_and_lookup(now)
    if grid is None:
        return _no_grid()
    variable, error = _variable_or_error()
    if error:
        return error
    stat = (request.args.get("stat") or "mean").strip()
    if stat not in grid_frames.DAILY_STATS:
        return jsonify({"error": "stat must be mean or max."}), 400
    raw_date = (request.args.get("date") or "").strip()
    if raw_date:
        try:
            day = date.fromisoformat(raw_date).isoformat()
        except ValueError:
            return jsonify({"error": "date must be YYYY-MM-DD."}), 400
    else:
        day = now.astimezone(ZoneInfo(DEFAULT_DAILY_TIMEZONE)).date().isoformat()

    try:
        last = _range_end(day)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if last is not None:
        combined = _day_range(grid, day, last, now, variable).get(variable)
        if combined is None:
            return jsonify({"error": f"No {variable} frame is stored from {day} to {last}."}), 404
        return _respond(grid_frames.range_payload(combined, variable, stat, grid["_id"], day, last,
                                                  _region_index(grid)), CACHE_SECONDS)

    key = ("daily", grid["_id"], variable, day)
    payload = _cached(key, now, lambda: mongo.db[grid_frames.DAILY_COLLECTION].find_one(
        {"grid_id": grid["_id"], "variable": variable, "date": day}))
    if payload is None:
        _cache.pop(key, None)
        return jsonify({"error": f"No {variable} frame is stored for {day}."}), 404
    return _respond(grid_frames.daily_payload(payload, variable, stat, now, len(grid["cells"]),
                                              _region_index(grid)), CACHE_SECONDS)


@bp.get("/point")
def point():
    """Every variable at one point, for the map's details panel.

    Query params:
        lat (float), lon (float): The point.
        at (str): ISO-8601 date-time; default now.

    Returns:
        200 with the cell the point falls in (null off the grid), the
        prefecture holding most of that cell (``region``, null at sea), the
        nearest collected city, ``readings[variable]`` with the value, its
        published level and the frame's timestamp, and ``nearest_station``:
        the measuring station within 30 km with its measurement standing for
        the hour (routes/stations.py; null when there is none); 400 for bad
        parameters; 503 before the first pass.
    """
    now = datetime.now(timezone.utc)
    grid, lookup = _grid_and_lookup(now)
    if grid is None:
        return _no_grid()
    try:
        lat = float(request.args.get("lat", ""))
        lon = float(request.args.get("lon", ""))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError
    except ValueError:
        return jsonify({"error": "lat and lon are required and must be coordinates."}), 400
    try:
        at = grid_frames.parse_instant(request.args.get("at"), now)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    cell = grid_frames.cell_at(grid, lookup, lat, lon)
    docs = _hour_docs(grid["_id"], at, now) if cell is not None else {}
    payload = grid_frames.point_payload(lat, lon, cell, docs, at, now, len(grid["cells"]),
                                        _region_index(grid))
    payload["nearest_station"] = nearest_station_reading(lat, lon, at, now)
    return _respond(payload, LISTING_CACHE_SECONDS)


def _range_end(first: str):
    """Read `to`, the last day of a range that starts on `first`.

    Returns:
        The last day as ``YYYY-MM-DD``, or None when the request asks for a
        single day (no `to`, or the same day).

    Raises:
        ValueError: With a message for the client, when `to` is not a date,
            is before `first`, or makes the range too long.
    """
    raw = (request.args.get("to") or "").strip()
    if not raw:
        return None
    try:
        last = date.fromisoformat(raw).isoformat()
    except ValueError:
        raise ValueError("to must be YYYY-MM-DD.")
    if last < first:
        raise ValueError("to must not be before date.")
    if grid_frames.days_in_range(first, last) > grid_frames.MAX_RANGE_DAYS:
        raise ValueError(f"A range may cover at most {grid_frames.MAX_RANGE_DAYS} days.")
    return None if last == first else last


def _day_range(grid: dict, first: str, last: str, now: datetime, variable: str = None) -> dict:
    """``{variable: DayRange}``: the stored days of a range, reduced.

    Args:
        grid: The grid definition.
        first: First day, ``YYYY-MM-DD``.
        last: Last day (included).
        now: Current instant, for the cache.
        variable: Only this variable (the map's frame); default every
            variable (the details of a prefecture).

    Returns:
        One `grid_frames.DayRange` per variable that has at least one stored
        day in the range. Only the reduced arrays are cached, never the
        days' documents. An empty answer is not remembered.
    """
    def build():
        query = {"grid_id": grid["_id"], "date": {"$gte": first, "$lte": last}}
        if variable is not None:
            query["variable"] = variable
        found = {}
        for doc in mongo.db[grid_frames.DAILY_COLLECTION].find(query):
            if doc["variable"] not in grid_frames.VARIABLES:
                continue
            found.setdefault(doc["variable"], grid_frames.DayRange(len(grid["cells"]))).add(doc)
        return found
    key = ("day-range", grid["_id"], variable, first, last)
    combined = _cached(key, now, build, LISTING_CACHE_SECONDS)
    if not combined:
        _cache.pop(key, None)
    return combined


def _hour_docs(grid_id: str, at: datetime, now: datetime) -> dict:
    """``{variable: frame}``: for every variable, its latest hourly frame at
    or before `at`, within the match window. A miss is not remembered."""
    def build():
        found = {}
        cursor = mongo.db[grid_frames.HOURLY_COLLECTION].find(
            {"grid_id": grid_id,
             "timestamp": {"$gt": grid_frames.window_start(at), "$lte": at}},
        ).sort("timestamp", -1)
        for doc in cursor:
            found.setdefault(doc["variable"], doc)
        return found
    key = ("point-docs", grid_id, at)
    docs = _cached(key, now, build, LISTING_CACHE_SECONDS)
    if not docs:
        _cache.pop(key, None)   # the pass may land any minute, as for /hourly
    return docs


def _day_docs(grid_id: str, day: str, now: datetime) -> dict:
    """``{variable: frame}``: the daily frame of every variable for one local day."""
    def build():
        return {doc["variable"]: doc for doc in mongo.db[grid_frames.DAILY_COLLECTION].find(
            {"grid_id": grid_id, "date": day})}
    key = ("region-day-docs", grid_id, day)
    docs = _cached(key, now, build, LISTING_CACHE_SECONDS)
    if not docs:
        _cache.pop(key, None)
    return docs


@bp.get("/region")
def region():
    """Every variable over one prefecture (νομός), for the map's details panel.

    Query params:
        id (str): The prefecture: its code (``EL300``) or its index in the
            definition's ``regions.items``.
        at (str): ISO-8601 date-time; default now. The hourly form.
        date (str): ``YYYY-MM-DD`` in the daily frames' time zone. When
            given, the daily form: every variable's daily mean over the
            prefecture, and the highest daily mean among its cells.
        to (str): With `date`, the last day of a range: every variable's
            mean over those days.

    Returns:
        200 with the prefecture and ``readings[variable]``: ``{mean, max,
        cells, unit, level, timestamp | date, is_forecast}``, `level` being
        the published level of the mean (null for the weather, which has
        none), every figure null when nothing is stored; 400 for bad
        parameters; 404 for an unknown prefecture, or when this grid has no
        prefecture layer; 503 before the first pass.
    """
    now = datetime.now(timezone.utc)
    grid, _ = _grid_and_lookup(now)
    if grid is None:
        return _no_grid()
    index = _region_index(grid)
    if index is None:
        return jsonify({"error": "This grid has no prefecture layer."}), 404
    raw_id = (request.args.get("id") or "").strip()
    if not raw_id:
        return jsonify({"error": "id is required: a prefecture code such as EL300."}), 400
    position = index.position(raw_id)
    if position is None:
        return jsonify({"error": f"Unknown prefecture {raw_id!r}."}), 404

    raw_date = (request.args.get("date") or "").strip()
    if raw_date:
        try:
            day = date.fromisoformat(raw_date).isoformat()
        except ValueError:
            return jsonify({"error": "date must be YYYY-MM-DD."}), 400
        try:
            last = _range_end(day)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        if last is not None:
            payload = grid_frames.region_range_payload(
                index, position, _day_range(grid, day, last, now), day, last)
            return _respond(payload, LISTING_CACHE_SECONDS)
        payload = grid_frames.region_payload(index, position, _day_docs(grid["_id"], day, now),
                                             len(grid["cells"]), now, day=day)
        return _respond(payload, LISTING_CACHE_SECONDS)

    try:
        at = grid_frames.parse_instant(request.args.get("at"), now)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    payload = grid_frames.region_payload(index, position, _hour_docs(grid["_id"], at, now),
                                         len(grid["cells"]), now, requested_at=at)
    return _respond(payload, LISTING_CACHE_SECONDS)
