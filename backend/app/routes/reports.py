"""
Routes:
  POST /api/reports             — submit a symptom report (signed in)
  GET  /api/reports             — list recent reports (public; optional ?city=&days=&limit=)
  GET  /api/reports/heatmap     — GeoJSON FeatureCollection of recent reports (public)
  GET  /api/reports/crowd       — the crowdsensing map: reports per cell, with how many
                                   and how strong (public; ?hours= or ?from=&to=, and
                                   &measure=&zoom=&bbox=&simulated=)
  GET  /api/reports/crowd/cell  — every measure for the cell of one position (public)
  GET  /api/reports/me/summary  — the signed-in participant's own reports over a period,
                                   summarised for myHealth, with every report's own
                                   scores and their episodes (?days=30, or ?from=&to=)
  GET  /api/reports/me/map      — where the signed-in participant had their symptoms:
                                   their own reports of the same period per area, with
                                   how many and how strong (&measure=&zoom=)

A submitted report is attributed to the signed-in account (``g.user_id``, see
`app.utils.auth`), never to an identifier chosen in the request body.
Otherwise any client could submit reports "as" another participant, and the
per-participant correlation and alerting built on top of this collection
would be describing a person who never reported.

A report is placed by exact coordinates: the ones the browser measured, or
the ones of a pin the participant put on the form's map (to correct a wrong
fix, or when the browser has no position to give). A client may still send
one of the collected cities instead of coordinates; such a report sits at
that city's reference point and is stored as `location_source: "city"`. The
analysis matches every report with its nearest city either way
(`app.services.correlation.report_city`); the crowdsensing map uses the
coordinates themselves.

The two public routes return only what a public chart needs, and never the
demo account's simulated reports (`PUBLIC_REPORT_FILTER`). They never
include `user_id` (it would link one person's reports together), `notes`
(free text a participant may have written about themselves) or exact
coordinates (a report sent from home is a home address). The heatmap rounds
positions to two decimal places, roughly one kilometre, and the crowdsensing
map gives cells of at least 440 m with a count and a mean, never a report
(`app.services.crowd_map`).

A participant's own map (`/me/map`) is the one place where smaller areas are
given, down to about 56 m: it holds only that participant's reports and is
served only to them (`app.services.own_map`).

The crowdsensing map can also draw the simulated crowd
(scripts/seed_crowd_reports.py), but only when the request asks for it
(`simulated=1`), and its answer says how many of the reports behind it are
simulated so that the page can label them.
"""
import math
import time
from datetime import date, datetime, timedelta, timezone

from flask import Blueprint, g, jsonify, request

from ..extensions import mongo
from ..models.report import (
    LOCATION_FROM_CITY,
    LOCATION_FROM_DEVICE,
    LOCATION_FROM_PIN,
    PUBLIC_REPORT_FILTER,
    SIMULATED_CROWD_FIELD,
    build_report,
)
from ..services import crowd_map, own_map, symptom_summary
from ..services.correlation import report_city
from ..utils.auth import login_required
from ..utils.geo import GREEK_CITIES, nearest_city
from ..utils.serialization import serialize_doc, serialize_nested
from ..utils.validation import parse_positive_int

bp = Blueprint("reports", __name__)

#: The parts of a report the participant's own summary reads.
SUMMARY_PROJECTION = {"_id": 0, "timestamp": 1, "symptoms": 1, "vas": 1, "overall_severity": 1}
#: The parts of a report the participant's own map reads.
OWN_MAP_PROJECTION = {"_id": 0, "timestamp": 1, "location": 1, "location_source": 1,
                      "overall_severity": 1, "vas": 1}

#: Fields a public listing may show.
PUBLIC_REPORT_PROJECTION = {
    "_id": 0,
    "timestamp": 1,
    "city": 1,
    "overall_severity": 1,
    "symptoms": 1,
}

#: What the listing reads: the public fields, plus the position it needs to
#: tell which city a report belongs to. The position is never sent out.
LISTING_PROJECTION = {**PUBLIC_REPORT_PROJECTION, "location": 1}

#: How far back the listing looks by default, and at most, in days.
DEFAULT_LISTING_DAYS = 30
MAX_LISTING_DAYS = 400

#: Decimal places kept in public report coordinates (0.01° ≈ 1.1 km).
PUBLIC_COORDINATE_DECIMALS = 2

#: What the crowdsensing map reads of a report.
CROWD_PROJECTION = {"_id": 0, "location": 1, "overall_severity": 1, "vas": 1,
                    "timestamp": 1, SIMULATED_CROWD_FIELD: 1}
#: Real reports plus the simulated crowd's (never the demo account's).
WITH_SIMULATED_CROWD = {"$or": [PUBLIC_REPORT_FILTER, {SIMULATED_CROWD_FIELD: True}]}
#: The reports of a window are kept this long at most (the window itself
#: moves with the clock). Within that time they are read again only when the
#: collection changed: see `_reports_fingerprint`.
CROWD_CACHE_SECONDS = 120
CROWD_CACHE_MAX_ENTRIES = 12
_crowd_cache: dict = {}


def clear_crowd_cache() -> None:
    """Forget the cached reports of the crowdsensing map (tests, new reports)."""
    _crowd_cache.clear()


def _reports_fingerprint() -> tuple:
    """Two cheap numbers that change whenever a report is added or removed.

    The number of reports (from the collection's metadata) and the id of the
    newest one (from the `_id` index). Every gunicorn worker keeps its own
    cache; comparing this on each request is what lets a report sent through
    one worker, or a crowd written by the seeding script, appear on the map
    served by another at the next request, without reading the whole window
    again each time.
    """
    newest = mongo.db.reports.find_one({}, {"_id": 1}, sort=[("_id", -1)])
    return mongo.db.reports.estimated_document_count(), newest["_id"] if newest else None


def crowd_window(period: dict, with_simulated: bool) -> dict:
    """The reports of a period, reduced for the map, from the cache.

    Args:
        period: `app.services.crowd_map.parse_period` result: the last so
            many hours, or a range of days.
        with_simulated: Whether to include the simulated crowd.

    Returns:
        The cache entry: ``{"points", "since", "now", "cells"}``. `points`
        are `app.services.crowd_map.point_of` results; `cells` holds the
        aggregations already made of them, by measure and zoom level
        (`crowd_cells`).
    """
    key = (period["key"], with_simulated)
    fingerprint = _reports_fingerprint()
    cached = _crowd_cache.get(key)
    if cached and cached["expires"] > time.monotonic() and cached["fingerprint"] == fingerprint:
        return cached

    now = datetime.now(timezone.utc)
    # A window of hours ends now and starts that long before it; a range of
    # days has both ends fixed.
    since = now - timedelta(hours=period["hours"]) if period["kind"] == "hours" else period["since"]
    when = {"$gte": since}
    if period["until"] is not None:
        when["$lt"] = period["until"]
    visible = WITH_SIMULATED_CROWD if with_simulated else PUBLIC_REPORT_FILTER
    points = []
    for doc in mongo.db.reports.find({"timestamp": when, **visible}, CROWD_PROJECTION):
        point = crowd_map.point_of(doc)
        if point is not None:
            points.append(point)

    if len(_crowd_cache) >= CROWD_CACHE_MAX_ENTRIES:
        _crowd_cache.clear()
    until = min(period["until"], now) if period["until"] is not None else now
    entry = {"expires": time.monotonic() + CROWD_CACHE_SECONDS, "fingerprint": fingerprint,
             "points": points, "since": since, "now": until, "when": when, "cells": {}}
    _crowd_cache[key] = entry
    return entry


def crowd_cells(window: dict, zoom, measure: str) -> dict:
    """The cells of a cached window for one measure and zoom, made once.

    Panning the map asks for the same cells again with another box; only the
    first request of a (measure, zoom level) walks the reports.
    """
    key = (measure, crowd_map.cell_zoom(zoom))
    if key not in window["cells"]:
        window["cells"][key] = crowd_map.aggregate(window["points"], zoom, measure)
    return window["cells"][key]


def _crowd_arguments() -> tuple:
    """Read the parameters the two crowd routes share.

    Returns:
        ``(period, zoom, with_simulated)``: `period` as
        `app.services.crowd_map.parse_period` gives it.

    Raises:
        ValueError: With a message for the client.
    """
    period = crowd_map.parse_period(request.args.get("hours"), request.args.get("from"),
                                    request.args.get("to"), datetime.now(timezone.utc))
    with_simulated = request.args.get("simulated") in ("1", "true", "yes")
    return period, _zoom_argument(), with_simulated


def _zoom_argument() -> float:
    """Read ``zoom``, the map's zoom, which decides how large an area is.

    Returns:
        The zoom; the lowest level the cells follow when none is sent.

    Raises:
        ValueError: With a message for the client.
    """
    raw_zoom = request.args.get("zoom")
    try:
        zoom = float(raw_zoom) if raw_zoom not in (None, "") else float(crowd_map.MIN_ZOOM)
    except ValueError:
        raise ValueError("zoom must be a number.")
    if not math.isfinite(zoom):
        raise ValueError("zoom must be a number.")
    return zoom


def _own_period(now: datetime) -> tuple:
    """Read the period of the routes about a participant's own reports.

    ``days`` back from today, today included, or ``from`` and ``to``: a
    range of whole days in Athens time. The summary and the map read it
    here, so that the chart and the map of "My symptoms" are about the same
    reports.

    Args:
        now: Current instant (aware, UTC).

    Returns:
        ``(days, first_day, last_day, when)``. For a range `days` is None
        and the two days are set; otherwise the reverse. `when` is the
        condition on the reports' timestamps: for `days` it reaches one day
        further back than the period, because local days start before the
        UTC ones, and the services keep only the period's own days.

    Raises:
        ValueError: With a message for the client.
    """
    if request.args.get("from") or request.args.get("to"):
        period = crowd_map.parse_period(None, request.args.get("from"), request.args.get("to"), now)
        return (None, date.fromisoformat(period["from_date"]), date.fromisoformat(period["to_date"]),
                {"$gte": period["since"], "$lt": period["until"]})
    days = parse_positive_int(request.args, "days", default=symptom_summary.DEFAULT_DAYS,
                              maximum=symptom_summary.MAX_DAYS)
    return days, None, None, {"$gte": now - timedelta(days=days + 1)}


def _period_fields(period: dict, window: dict, with_simulated: bool) -> dict:
    """What every crowd answer says about its period."""
    return {
        "window_hours": period["hours"],
        "period": {"kind": period["kind"], "from_date": period["from_date"],
                   "to_date": period["to_date"]},
        "from": window["since"],
        "to": window["now"],
        "simulated_included": with_simulated,
    }


def _serialize(doc: dict) -> dict:
    """Make a report document JSON-safe, timestamps in explicit UTC."""
    return serialize_doc(doc)


def resolve_location(data: dict) -> tuple:
    """Work out where a report was made, from its request body.

    Args:
        data: The request body. Either `lat` and `lon`, or a `city`.

    Returns:
        ``(lat, lon, city, location_source)``. With coordinates, the city is
        the collected city nearest to them and whatever the body says in
        `city` is ignored, so the stored city always agrees with the one the
        analysis matches the report against. Without coordinates, `city` must
        be one of `GREEK_CITIES` and the report takes that city's reference
        point.

    Raises:
        ValueError: With a message for the client, when the body gives no
            usable position.
    """
    lat, lon = data.get("lat"), data.get("lon")

    if lat is None and lon is None:
        city = str(data.get("city") or "").strip()
        if city not in GREEK_CITIES:
            raise ValueError(
                "Send lat and lon, or a city that is one of: "
                f"{', '.join(GREEK_CITIES)}."
            )
        city_lat, city_lon = GREEK_CITIES[city]
        return city_lat, city_lon, city, LOCATION_FROM_CITY

    if lat is None or lon is None:
        raise ValueError("lat and lon must be sent together.")
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        raise ValueError("lat and lon must be numbers.")
    # NaN and infinity pass float(); they would store a position that matches
    # no city and breaks the map.
    if not (math.isfinite(lat) and math.isfinite(lon)
            and -90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("lat must be between -90 and 90, and lon between -180 and 180.")
    # A pin the participant placed is as exact as a measured position, but it
    # is their statement, not the device's: the two are told apart.
    source = LOCATION_FROM_PIN if data.get("location_source") == LOCATION_FROM_PIN else LOCATION_FROM_DEVICE
    return lat, lon, nearest_city(lat, lon), source


@bp.post("/")
@login_required
def submit_report():
    """Store one symptom report for the signed-in participant.

    Body:
        symptoms (dict of 0-12 scores for the six symptoms); vas (dict,
        optional): the answers to the daily questions of the VAS tool, 0-12
        each (overall, rhinitis, asthma, conjunctivitis, work_impact);
        at_work (bool, optional): "Work/School today?"; notes (str,
        optional); and a position: lat (float) and lon (float), or city
        (str, one of the collected cities).

    Returns:
        201 ``{"inserted_id": "...", "city": "...", "location_source": "..."}``;
        400 when the symptoms or the position are missing or not usable; 401
        when not signed in.
    """
    data = request.get_json(silent=True) or {}
    if "symptoms" not in data:
        return jsonify({"error": "Missing fields: ['symptoms']"}), 400
    if not isinstance(data.get("symptoms"), dict):
        return jsonify({"error": "symptoms must be an object of symptom -> score."}), 400
    if data.get("vas") is not None and not isinstance(data["vas"], dict):
        return jsonify({"error": "vas must be an object of question -> score."}), 400
    if data.get("at_work") is not None and not isinstance(data["at_work"], bool):
        return jsonify({"error": "at_work must be true or false."}), 400

    try:
        lat, lon, city, location_source = resolve_location(data)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    try:
        doc = build_report(
            user_id=g.user_id,
            lon=lon,
            lat=lat,
            symptoms=data["symptoms"],
            city=city,
            notes=data.get("notes", ""),
            location_source=location_source,
            vas=data.get("vas"),
            at_work=data.get("at_work"),
        )
    except (TypeError, ValueError, OverflowError):
        return jsonify({"error": "Symptom scores must be numbers."}), 400

    result = mongo.db.reports.insert_one(doc)
    clear_crowd_cache()   # the new report is on the map at the next request
    return jsonify({
        "inserted_id": str(result.inserted_id),
        "city": city,
        "location_source": location_source,
    }), 201


@bp.get("/")
@bp.get("")   # /api/reports?city=... without the slash, and without a redirect
def list_reports():
    """List recent reports, newest first, without anything identifying.

    A report belongs to the collected city nearest to its coordinates, the
    way the correlation analysis matches it (`report_city`). The stored `city`
    field is not used: on reports made before October 2026 it holds whatever a
    participant typed in the form, often nothing, and filtering on it left
    those reports out of the dashboard's chart.

    Query params:
        city (str): Only reports made in this city (one of `GREEK_CITIES`).
        days (int): Only reports of the last N days (default 30, max 400).
        limit (int): At most this many (default 100, max 500).

    Returns:
        200 with a list of ``{timestamp, city, overall_severity, symptoms}``,
        where `city` is the collected city the report belongs to; 400 on a
        bad parameter, including a city that is not collected.
    """
    city = (request.args.get("city") or "").strip() or None
    try:
        limit = parse_positive_int(request.args, "limit", default=100, maximum=500)
        days = parse_positive_int(request.args, "days", default=DEFAULT_LISTING_DAYS,
                                  maximum=MAX_LISTING_DAYS)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if city is not None and city not in GREEK_CITIES:
        return jsonify({"error": f"city must be one of: {', '.join(GREEK_CITIES)}."}), 400

    since = datetime.now(timezone.utc) - timedelta(days=days)
    cursor = mongo.db.reports.find(
        {"timestamp": {"$gte": since}, **PUBLIC_REPORT_FILTER}, LISTING_PROJECTION
    ).sort("timestamp", -1)

    listed = []
    for doc in cursor:
        belongs = report_city(doc)
        if city is not None and belongs != city:
            continue
        doc.pop("location", None)
        doc["city"] = belongs
        listed.append(_serialize(doc))
        if len(listed) >= limit:
            break
    return jsonify(listed), 200


@bp.get("/me/summary")
@login_required
def my_summary():
    """Summarise the signed-in participant's own symptom reports.

    For myHealth ("My symptoms"): how many reports, when the last one was,
    every report with the score it gave each question, each symptom's mean
    and highest score, and when the symptoms started, peaked and dropped
    (`app.services.symptom_summary`). Only this participant's reports are
    read; a demo account's simulated reports are its own and are included,
    as they are everywhere that account looks at itself.

    Query params:
        days (int): Length of the period in days, today included
            (default 30, max 365).
        from, to (str): Instead of `days`, a range of whole days,
            ``YYYY-MM-DD``, both included, in Athens time; at most 366
            days, not after today. One of the two alone is that single day.

    Returns:
        200 with the summary; 400 on a bad `days` or range; 401 when not
        signed in.
    """
    now = datetime.now(timezone.utc)
    try:
        days, first_day, last_day, when = _own_period(now)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    reports = mongo.db.reports.find({"user_id": g.user_id, "timestamp": when}, SUMMARY_PROJECTION)
    summary = symptom_summary.summarise(reports, now, days, first_day=first_day, last_day=last_day)
    response = jsonify(serialize_nested(summary))
    # Personal data: the app-wide rule only covers paths that end in /me.
    response.headers["Cache-Control"] = "no-store"
    return response, 200


@bp.get("/me/map")
@login_required
def my_map():
    """Where the signed-in participant had their symptoms: their own map.

    For myHealth ("My symptoms"), under the chart: the participant's own
    reports of the chart's period put into areas, each with how many
    reports it has and how strong they were, the way the public map is
    built but of one person's reports only and down to smaller areas
    (`app.services.own_map`). Only this participant's reports are read; a
    demo account's simulated reports are its own and are included.

    Query params:
        days, from, to: The period, as for `/me/summary`.
        measure (str): What the mean is taken of: ``overall`` (default),
            ``rhinitis``, ``asthma`` or ``conjunctivitis``.
        zoom (number): The map's zoom; decides how large an area is
            (default 6).

    Returns:
        200 with `app.services.own_map.map_payload`; 400 on a bad
        parameter; 401 when not signed in.
    """
    now = datetime.now(timezone.utc)
    try:
        days, first_day, last_day, when = _own_period(now)
        zoom = _zoom_argument()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    measure = request.args.get("measure") or "overall"
    if measure not in crowd_map.MEASURES:
        return jsonify({"error": f"measure must be one of: {', '.join(crowd_map.MEASURES)}."}), 400

    reports = mongo.db.reports.find({"user_id": g.user_id, "timestamp": when}, OWN_MAP_PROJECTION)
    body = own_map.map_payload(reports, now, days, zoom, measure, first_day=first_day, last_day=last_day)
    response = jsonify(serialize_nested(body))
    # Personal data: the app-wide rule only covers paths that end in /me.
    response.headers["Cache-Control"] = "no-store"
    return response, 200


@bp.get("/heatmap")
def heatmap_geojson():
    """Return a GeoJSON FeatureCollection of recent reports (last 30 days by default).

    Positions are rounded to `PUBLIC_COORDINATE_DECIMALS` places.
    """
    try:
        days = parse_positive_int(request.args, "days", default=30, maximum=400)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    since = datetime.now(timezone.utc) - timedelta(days=days)
    docs = list(mongo.db.reports.find(
        {"timestamp": {"$gte": since}, **PUBLIC_REPORT_FILTER},
        {"location": 1, "overall_severity": 1, "_id": 0}
    ))
    features = []
    for d in docs:
        coordinates = (d.get("location") or {}).get("coordinates") or []
        if len(coordinates) != 2:
            continue
        lon, lat = coordinates
        features.append({
            "type": "Feature",
            "geometry": {
                "type": "Point",
                "coordinates": [
                    round(float(lon), PUBLIC_COORDINATE_DECIMALS),
                    round(float(lat), PUBLIC_COORDINATE_DECIMALS),
                ],
            },
            "properties": {"severity": d.get("overall_severity", 0)},
        })
    return jsonify({"type": "FeatureCollection", "features": features}), 200


@bp.get("/crowd")
def crowd():
    """The crowdsensing map: reports per cell, with their number and mean score.

    Query params:
        hours (int): Length of the window, counted back from now (default
            168, a week; max 8784).
        from, to (str): Instead of `hours`, a range of whole days,
            ``YYYY-MM-DD``, both included, in Athens time ("Monday to
            Wednesday"); at most 366 days.
        measure (str): What the mean is taken of: ``overall`` (default),
            ``rhinitis``, ``asthma`` or ``conjunctivitis``.
        zoom (number): The map's zoom; decides the cell size (default 6).
        bbox (str): ``west,south,east,north``: only the cells touching it.
        simulated (str): ``1`` to include the simulated crowd.

    Returns:
        200 with `app.services.crowd_map.map_payload` plus the period
        (`window_hours` or `period.from_date`/`to_date`, and `from`, `to`
        as instants), whether simulated reports were included and whether
        the period holds any; 400 on a bad parameter.
    """
    try:
        period, zoom, with_simulated = _crowd_arguments()
        bbox = crowd_map.parse_bbox(request.args.get("bbox"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    measure = request.args.get("measure") or "overall"
    if measure not in crowd_map.MEASURES:
        return jsonify({"error": f"measure must be one of: {', '.join(crowd_map.MEASURES)}."}), 400

    window = crowd_window(period, with_simulated)
    body = crowd_map.map_payload(window["points"], zoom, measure, bbox,
                                 cells=crowd_cells(window, zoom, measure))
    body.update(_period_fields(period, window, with_simulated))
    body.update({
        "measures": [{"key": key, "label": crowd_map.MEASURE_LABELS[key]}
                     for key in crowd_map.MEASURES],
        # Whether there is a simulated crowd to offer at all, so that the page
        # shows its switch only where it does something.
        "simulated_available": (
            body["reports"]["simulated"] if with_simulated
            else mongo.db.reports.count_documents(
                {"timestamp": window["when"], SIMULATED_CROWD_FIELD: True}, limit=1)) > 0,
    })
    response = jsonify(serialize_nested(body))
    # Not kept by the browser: someone who has just sent a report opens the
    # map to see it there.
    response.headers["Cache-Control"] = "no-cache"
    return response, 200


@bp.get("/crowd/cell")
def crowd_cell():
    """Every measure for the cell one position falls in.

    Query params:
        lat, lon (float): The position (a click on the map).
        hours or from/to, zoom, simulated: As for `/crowd`.

    Returns:
        200 with `app.services.crowd_map.cell_details` and the window; the
        time of the last report is given to the hour. 400 on a bad parameter.
    """
    try:
        period, zoom, with_simulated = _crowd_arguments()
        lat, lon = float(request.args.get("lat", "")), float(request.args.get("lon", ""))
        if not (math.isfinite(lat) and math.isfinite(lon)
                and -90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError
    except ValueError as exc:
        return jsonify({"error": str(exc) or "lat and lon must be numbers within range."}), 400

    window = crowd_window(period, with_simulated)
    body = crowd_map.cell_details(window["points"], zoom, lat, lon)
    if body["last_report_at"] is not None:
        body["last_report_at"] = body["last_report_at"].replace(minute=0, second=0, microsecond=0)
    body.update(_period_fields(period, window, with_simulated))
    return jsonify(serialize_nested(body)), 200
