"""
Routes (the measuring stations on the heatmap):
  GET /api/env/stations             — every station measuring one variable, with
                                       its measurement standing for one hour and
                                       the model value of its grid cell
                                       (?variable=pm10&at=2026-11-09T12:00:00Z)
  GET /api/env/stations/evaluation  — measured against modelled over the last
                                       days, per station and overall, hour by
                                       hour or on daily means
                                       (?variable=pm10&days=30
                                        &resolution=hourly|daily&include_empty=1)
  GET /api/env/stations/<id>        — one station: its metadata and an hourly
                                       series of measured and modelled values
                                       (?variable=pm10&hours=168)

The documents are written by the collector (data_collection/station_store.py);
the logic that reads them is app/services/station_frames.py. The collector's
hourly pass lands at :20, so every answer here is cached per worker for a
minute (ten for the evaluation, which reads every observation of the window)
and sent with a matching Cache-Control header. A miss -- no station yet, no
measurement in the window, no pair to evaluate -- is never remembered, so a
pass that lands is seen by the next request.

The model values come from the grid frames (env_grid_hourly, and
env_grid_daily for the daily evaluation) through the station's cell index.
The grid is read here directly, not through
routes/grid.py, so that module can import this one (the nearest station in
/api/env/grid/point) without a cycle.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone

from flask import Blueprint, jsonify, request

from ..extensions import mongo
from ..services import grid_frames
from ..services import station_frames as sf
from ..utils.serialization import serialize_nested

bp = Blueprint("stations", __name__)

#: How long a worker keeps a listing or a series before asking MongoDB again.
CACHE_SECONDS = 60
#: The evaluation reads every observation of its window; it changes once an
#: hour at most, so it is kept longer.
EVALUATION_CACHE_SECONDS = 600
#: Entries kept per worker; the oldest go first.
CACHE_MAX_ENTRIES = 300

_cache: dict = {}


def clear_station_cache() -> None:
    """Forget every cached answer (used by the tests)."""
    _cache.clear()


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


def _window() -> timedelta:
    return timedelta(hours=sf.MATCH_WINDOW_HOURS)


# ---------------------------------------------------------------------------
# What is stored
# ---------------------------------------------------------------------------

def station_documents(now: datetime) -> list:
    """Every station document, from the cache; an empty collection is not remembered.

    Also used by routes/grid.py for the nearest station of a point.
    """
    key = ("stations",)
    docs = _cached(key, now, lambda: list(mongo.db[sf.STATIONS_COLLECTION].find({}).sort("_id", 1)))
    if not docs:
        _cache.pop(key, None)
    return docs


def _grid(now: datetime):
    """The newest grid definition for the model values, or None; a missing one is not remembered."""
    key = ("grid",)
    grid = _cached(key, now, lambda: mongo.db[grid_frames.GRIDS_COLLECTION].find_one(
        {}, sort=[("updated_at", -1)]))
    if grid is None:
        _cache.pop(key, None)
    return grid


def _frames(grid_id: str, variable: str, start: datetime, end: datetime):
    """The hourly frames of one variable between two instants, inclusive."""
    return mongo.db[grid_frames.HOURLY_COLLECTION].find(
        {"grid_id": grid_id, "variable": variable, "timestamp": {"$gte": start, "$lte": end}},
        {"_id": 0, "timestamp": 1, "values": 1, "encoding": 1},
    ).sort("timestamp", 1)


def _cell_values(grid, variable: str, start: datetime, end: datetime, cells) -> dict:
    """``{frame hour: {cell: value}}`` for the stations' cells, each frame decoded once.

    Frames up to one window before `start` and after `end` are read too, so
    the hours at the edges can be matched like the rest.
    """
    wanted = {cell for cell in cells if cell is not None}
    if grid is None or not wanted:
        return {}
    docs = _frames(grid["_id"], variable, start - _window(), end + _window())
    return sf.cell_values_by_hour(docs, len(grid["cells"]), wanted)


def _no_stations():
    return jsonify({"error": "No station data has been collected yet."}), 503


def _variable_or_error(stations):
    """The ``?variable=`` value, or a 400 response.

    The variable must be one that some station measures: the answer carries
    the variables that do (``variables``), so a page can tell "no stations
    measure this" from a typo.
    """
    variable = (request.args.get("variable") or "").strip()
    available = sf.variables_with_stations(stations)
    if not sf.VARIABLE_PATTERN.match(variable):
        return None, (jsonify({
            "error": "variable is required and must be one of: " + ", ".join(available),
            "variables": available,
        }), 400)
    if variable not in available:
        return None, (jsonify({
            "error": f"No station measures {variable}. Variables with stations: "
                     + ", ".join(available) + ".",
            "variables": available,
        }), 400)
    return variable, None


def _int_or_error(name: str, default: int, lowest: int, highest: int):
    """An integer query parameter within bounds, or a 400 response."""
    raw = (request.args.get(name) or "").strip()
    if not raw:
        return default, None
    try:
        value = int(raw)
    except ValueError:
        value = None
    if value is None or not lowest <= value <= highest:
        return None, (jsonify({
            "error": f"{name} must be a whole number between {lowest} and {highest}.",
        }), 400)
    return value, None


def _this_hour(now: datetime) -> datetime:
    return now.replace(minute=0, second=0, microsecond=0)


def _flag(name: str) -> bool:
    """A yes/no query parameter: true for ``1``, ``true`` or ``yes``, false otherwise."""
    return (request.args.get(name) or "").strip().lower() in ("1", "true", "yes")


# ---------------------------------------------------------------------------
# The stations at one hour
# ---------------------------------------------------------------------------

def _listing(stations, variable: str, at: datetime, now: datetime) -> dict:
    """Build the listing: the newest measurement per station within the window."""
    measuring = sf.stations_measuring(stations, variable)
    window_start = at - _window()
    cursor = mongo.db[sf.OBS_COLLECTION].find(
        {"timestamp": {"$gte": window_start, "$lte": at}, f"values.{variable}": {"$exists": True}},
        {"_id": 0, "station_id": 1, "timestamp": 1, f"values.{variable}": 1},
    )
    latest = sf.latest_per_station(cursor)
    grid = _grid(now) if latest else None
    cells = {doc["_id"]: sf.station_cell(doc, grid["_id"]) for doc in measuring} if grid else {}
    frames = _cell_values(grid, variable, window_start, at, cells.values())

    entries = []
    for station in measuring:
        obs = latest.get(station["_id"])
        value = sf.observation_value(obs, variable) if obs else None
        if value is None:
            continue
        observed_at = grid_frames.as_utc(obs["timestamp"])
        model = None
        cell = cells.get(station["_id"])
        if cell is not None and frames:
            frame_at = sf.nearest_frame_time(frames, observed_at)
            if frame_at is not None:
                model = sf.model_reading(variable, frames[frame_at].get(cell), frame_at)
        entries.append(sf.measurement_entry(station, variable, value, observed_at, model))
    entries.sort(key=lambda entry: (entry["name"] or "", entry["id"]))
    return sf.listing_payload(variable, at, entries, measuring)


@bp.get("")
def listing():
    """Every station measuring one variable, with its measurement at one hour.

    Query params:
        variable (str): A variable some station measures (``pm10``, ``pm2_5``).
        at (str): ISO-8601 date-time; default now. The measurement served is
            each station's latest at or before that hour, within 3 hours.

    Returns:
        200 with ``{variable, at, window_hours, units, scale, stations: [{id,
        name, network, lat, lon, value, units, observed_at, level, model:
        {value, level, frame_at} | null, cell_index}], count, source}`` --
        an empty ``stations`` when nothing was measured in the window; 400
        for bad parameters or a variable no station measures; 503 before the
        first station document exists.
    """
    now = datetime.now(timezone.utc)
    stations = station_documents(now)
    if not stations:
        return _no_stations()
    variable, error = _variable_or_error(stations)
    if error:
        return error
    try:
        at = grid_frames.parse_instant(request.args.get("at"), now)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    key = ("listing", variable, at)
    payload = _cached(key, now, lambda: _listing(stations, variable, at, now))
    if not payload["stations"]:
        _cache.pop(key, None)   # do not remember a miss: the pass may land any minute
    return _respond(payload, CACHE_SECONDS)


# ---------------------------------------------------------------------------
# Measured against modelled
# ---------------------------------------------------------------------------

def _evaluation(stations, variable: str, days: int, start: datetime, end: datetime,
                now: datetime) -> dict:
    """Build the hourly evaluation: pair every observation of the window with its frame value."""
    measuring = sf.stations_measuring(stations, variable)
    grid = _grid(now)
    cells = {doc["_id"]: sf.station_cell(doc, grid["_id"]) for doc in measuring} if grid else {}
    frames = _cell_values(grid, variable, start, end, cells.values())

    pairs_by_station = defaultdict(list)
    all_pairs = []
    if frames:
        cursor = mongo.db[sf.OBS_COLLECTION].find(
            {"timestamp": {"$gte": start, "$lte": end}, f"values.{variable}": {"$exists": True}},
            {"_id": 0, "station_id": 1, "timestamp": 1, f"values.{variable}": 1},
        )
        for obs in cursor:
            cell = cells.get(obs["station_id"])
            value = sf.observation_value(obs, variable)
            if cell is None or value is None:
                continue
            frame_at = sf.nearest_frame_time(frames, grid_frames.as_utc(obs["timestamp"]))
            model = frames[frame_at].get(cell) if frame_at is not None else None
            if model is None:
                continue
            pairs_by_station[obs["station_id"]].append((value, model))
            all_pairs.append((value, model))

    rows = [{"id": doc["_id"], "name": doc.get("name"),
             **sf.evaluation_stats(pairs_by_station.get(doc["_id"], []))} for doc in measuring]
    rows.sort(key=lambda row: (row["name"] or "", row["id"]))
    return sf.evaluation_payload(variable, days, start, end, rows, sf.evaluation_stats(all_pairs),
                                 len(all_pairs), measuring)


def _daily_frames(grid_id: str, variable: str, first_day: str, last_day: str):
    """The daily frames of one variable between two local days, inclusive (the mean only)."""
    return mongo.db[grid_frames.DAILY_COLLECTION].find(
        {"grid_id": grid_id, "variable": variable, "date": {"$gte": first_day, "$lte": last_day}},
        {"_id": 0, "date": 1, "mean": 1, "encoding": 1},
    )


def _daily_evaluation(stations, variable: str, days: int, first_day, last_day, now: datetime) -> dict:
    """Build the daily evaluation: pair every station-day with its cell's daily mean.

    The work is bounded: each daily frame of the window is decoded once and
    only the stations' cells are kept; the observations are read only when
    there is a frame to compare with, only for the stations that have a cell
    on the grid, with a projection of the one variable, and are reduced to a
    sum and a count per station and day as they stream.
    """
    measuring = sf.stations_measuring(stations, variable)
    grid = _grid(now)
    cells = {doc["_id"]: sf.station_cell(doc, grid["_id"]) for doc in measuring} if grid else {}
    on_grid = sorted(station_id for station_id, cell in cells.items() if cell is not None)
    frames = {}
    if on_grid:
        docs = _daily_frames(grid["_id"], variable, first_day.isoformat(), last_day.isoformat())
        frames = sf.daily_cell_values(docs, len(grid["cells"]), cells.values())

    pairs = {}
    if frames:
        start, end = sf.daily_window_bounds(first_day, last_day)
        cursor = mongo.db[sf.OBS_COLLECTION].find(
            {"station_id": {"$in": on_grid}, "timestamp": {"$gte": start, "$lt": end},
             f"values.{variable}": {"$exists": True}},
            {"_id": 0, "station_id": 1, "timestamp": 1, f"values.{variable}": 1},
        )
        pairs = sf.daily_pairs(sf.station_daily_means(cursor, variable), cells, frames)

    def values(station_id):
        return [(observed, modelled) for _, observed, modelled in pairs.get(station_id, [])]

    rows = [{"id": doc["_id"], "name": doc.get("name"), **sf.evaluation_stats(values(doc["_id"]))}
            for doc in measuring]
    rows.sort(key=lambda row: (row["name"] or "", row["id"]))
    all_pairs = [pair for station_id in pairs for pair in values(station_id)]
    return sf.evaluation_payload(variable, days, first_day.isoformat(), last_day.isoformat(), rows,
                                 sf.evaluation_stats(all_pairs), len(all_pairs), measuring,
                                 resolution="daily", series=sf.daily_series(pairs))


@bp.get("/evaluation")
def evaluation():
    """Measured against modelled values over the last days, per station and overall.

    Hourly (the default): a pair is a station and an hour where both the
    measurement and the value of the station's grid cell exist (the frame
    nearest to the hour, within 3 hours); the window is the last ``days`` x
    24 hours ending at the current hour. Every frame of the window is decoded
    once, for all stations.

    Daily: a pair is a station and a Europe/Athens calendar day where the
    station has a daily mean (the mean of its hourly values that day, at
    least 18 of them) and its cell has a value in the day's ``env_grid_daily``
    mean; the window is the last ``days`` complete local days, ending
    yesterday. Hourly frames are kept for about a month and daily ones for
    more than a year, so this is the comparison that reaches back months.

    Query params:
        variable (str): A variable some station measures.
        resolution (str): ``hourly`` (default) or ``daily``.
        days (int): 1 to 180 for hourly, 1 to 200 for daily; default 30.
        include_empty (str): ``1`` to list the stations without a pair too
            (all-null rows); by default they are left out.

    Returns:
        200 with ``{variable, resolution, days, from, to, min_pairs,
        stations: [{id, name, n, mean_obs, mean_model, bias, mae, rmse, r}],
        stations_listed, stations_with_pairs, overall: {...the same
        statistics...}, pairs, source, note}``. Hourly adds ``window_hours``
        and gives ``from``/``to`` as instants; daily adds ``timezone``,
        ``min_hours_per_day`` and ``series: [{date, n, mean_obs,
        mean_model}]`` (the across-stations mean per day with a pair, oldest
        first) and gives ``from``/``to`` as local dates. 400 for bad
        parameters; 503 before the first station document exists.
    """
    now = datetime.now(timezone.utc)
    stations = station_documents(now)
    if not stations:
        return _no_stations()
    variable, error = _variable_or_error(stations)
    if error:
        return error
    resolution = (request.args.get("resolution") or sf.RESOLUTIONS[0]).strip().lower()
    if resolution not in sf.RESOLUTIONS:
        return jsonify({"error": "resolution must be hourly or daily."}), 400
    daily = resolution == "daily"
    days, error = _int_or_error(
        "days", sf.EVALUATION_DAYS_DEFAULT, sf.EVALUATION_DAYS_MIN,
        sf.EVALUATION_DAILY_DAYS_MAX if daily else sf.EVALUATION_DAYS_MAX)
    if error:
        return error

    if daily:
        first_day, last_day = sf.daily_window(now, days)
        key = ("evaluation", "daily", variable, days, last_day)

        def build():
            return _daily_evaluation(stations, variable, days, first_day, last_day, now)
    else:
        end = _this_hour(now)
        start = end - timedelta(days=days)
        key = ("evaluation", "hourly", variable, days, end)

        def build():
            return _evaluation(stations, variable, days, start, end, now)

    # The whole answer is cached; the empty rows are dropped per request.
    payload = _cached(key, now, build, EVALUATION_CACHE_SECONDS)
    if payload["pairs"] == 0:
        _cache.pop(key, None)
    if not _flag("include_empty"):
        payload = sf.without_empty_rows(payload)
    return _respond(payload, EVALUATION_CACHE_SECONDS)


# ---------------------------------------------------------------------------
# One station
# ---------------------------------------------------------------------------

def _series(station: dict, variable: str, hours: int, start: datetime, end: datetime,
            now: datetime) -> dict:
    """Build one station's hourly series of measured and modelled values."""
    cursor = mongo.db[sf.OBS_COLLECTION].find(
        {"station_id": station["_id"], "timestamp": {"$gte": start, "$lte": end}},
        {"_id": 0, "timestamp": 1, f"values.{variable}": 1},
    )
    observed = {grid_frames.as_utc(doc["timestamp"]): sf.observation_value(doc, variable)
                for doc in cursor}
    grid = _grid(now)
    cell = sf.station_cell(station, grid["_id"]) if grid else None
    frames = _cell_values(grid, variable, start, end, [cell])

    series = []
    for hour in sf.series_hours(end, hours):
        model = None
        if frames:
            frame_at = sf.nearest_frame_time(frames, hour)
            if frame_at is not None:
                model = frames[frame_at].get(cell)
        series.append({"t": hour, "obs": sf.round_value(observed.get(hour)), "model": sf.round_value(model)})
    return sf.series_payload(station, variable, hours, start, end, series)


@bp.get("/<station_id>")
def station(station_id: str):
    """One station: its metadata and an hourly series of measured and modelled values.

    The series has exactly ``hours`` entries ending at the current hour,
    oldest first; ``obs`` is the hour's own measurement (null where none is
    stored) and ``model`` the value of the station's cell in the frame
    nearest to the hour, within 3 hours (null where none is stored).

    Query params:
        variable (str): A variable this station measures.
        hours (int): 24 to 720, default 168.

    Returns:
        200 with the station's metadata (``id``, ``provider``, ``name``,
        ``network``, ``lat``, ``lon``, ``elevation_m``, ``variables``,
        ``is_monitor``, ``grid_id``, ``cell_index``, ``first_seen``,
        ``last_seen``) plus ``{variable, units, scale, hours, from, to,
        window_hours, series: [{t, obs, model}], count, source}``; 400 for
        bad parameters; 404 for an unknown station; 503 before the first
        station document exists.
    """
    now = datetime.now(timezone.utc)
    stations = station_documents(now)
    if not stations:
        return _no_stations()
    doc = next((candidate for candidate in stations if candidate["_id"] == station_id), None)
    if doc is None:
        return jsonify({"error": f"No station {station_id!r} is known."}), 404
    variable, error = _variable_or_error([doc])
    if error:
        return error
    hours, error = _int_or_error("hours", sf.SERIES_HOURS_DEFAULT, sf.SERIES_HOURS_MIN, sf.SERIES_HOURS_MAX)
    if error:
        return error
    end = _this_hour(now)
    start = end - timedelta(hours=hours - 1)

    key = ("series", station_id, variable, hours, end)
    payload = _cached(key, now, lambda: _series(doc, variable, hours, start, end, now))
    if payload["count"] == 0:
        _cache.pop(key, None)
    return _respond(payload, CACHE_SECONDS)


# ---------------------------------------------------------------------------
# For routes/grid.py: the station nearest to a point
# ---------------------------------------------------------------------------

def nearest_station_reading(lat: float, lon: float, at: datetime, now: datetime) -> dict | None:
    """The nearest station within `NEAREST_STATION_KM`, with its measurement for the hour.

    Args:
        lat: Latitude of the point.
        lon: Longitude of the point.
        at: The hour asked for (aware UTC, on the hour).
        now: Current instant.

    Returns:
        `station_frames.nearest_station_payload` (``observed_at`` None and
        ``values`` empty when the station measured nothing in the window),
        or None when no station lies within reach or none is stored yet.
    """
    found = sf.nearest_station(station_documents(now), lat, lon)
    if found is None:
        return None
    station, distance_km = found
    key = ("nearest-obs", station["_id"], at)
    obs = _cached(key, now, lambda: mongo.db[sf.OBS_COLLECTION].find_one(
        {"station_id": station["_id"], "timestamp": {"$gte": at - _window(), "$lte": at}},
        {"_id": 0, "timestamp": 1, "values": 1}, sort=[("timestamp", -1)]))
    if obs is None:
        _cache.pop(key, None)
    return sf.nearest_station_payload(station, distance_km, obs)
