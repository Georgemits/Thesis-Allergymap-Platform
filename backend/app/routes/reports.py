"""
Routes:
  POST /api/reports             — submit a symptom report (signed in)
  GET  /api/reports             — list recent reports (public; optional ?city=&days=&limit=)
  GET  /api/reports/heatmap     — GeoJSON FeatureCollection of recent reports (public)
  GET  /api/reports/me/summary  — the signed-in participant's own reports, summarised
                                   for the health status page (?days=30)

A submitted report is attributed to the signed-in account (``g.user_id``, see
`app.utils.auth`), never to an identifier chosen in the request body.
Otherwise any client could submit reports "as" another participant, and the
per-participant correlation and alerting built on top of this collection
would be describing a person who never reported.

A report is placed either by the coordinates the browser measured or, when
the browser has none to give (location access refused, or not supported), by
one of the collected cities the participant picks. The second kind sits at
that city's reference point, which is all the analysis needs: it matches every
report with its nearest city anyway (`app.services.correlation.report_city`).
Which of the two it was is stored as `location_source`.

The two public routes return only what a public chart needs, and never the
demo account's simulated reports (`PUBLIC_REPORT_FILTER`). They never
include `user_id` (it would link one person's reports together), `notes`
(free text a participant may have written about themselves) or exact
coordinates (a report sent from home is a home address). The heatmap rounds
positions to two decimal places, roughly one kilometre.
"""
import math
from datetime import datetime, timedelta, timezone

from flask import Blueprint, g, jsonify, request

from ..extensions import mongo
from ..models.report import (
    LOCATION_FROM_CITY,
    LOCATION_FROM_DEVICE,
    PUBLIC_REPORT_FILTER,
    build_report,
)
from ..services import symptom_summary
from ..services.correlation import report_city
from ..utils.auth import login_required
from ..utils.geo import GREEK_CITIES, nearest_city
from ..utils.serialization import serialize_doc, serialize_nested
from ..utils.validation import parse_positive_int

bp = Blueprint("reports", __name__)

#: The parts of a report the participant's own summary reads.
SUMMARY_PROJECTION = {"_id": 0, "timestamp": 1, "symptoms": 1, "overall_severity": 1}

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
    return lat, lon, nearest_city(lat, lon), LOCATION_FROM_DEVICE


@bp.post("/")
@login_required
def submit_report():
    """Store one symptom report for the signed-in participant.

    Body:
        symptoms (dict of 0-10 scores), notes (str, optional), and a position:
        either lat (float) and lon (float), or city (str, one of the collected
        cities) when the browser could not give coordinates.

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
        )
    except (TypeError, ValueError):
        return jsonify({"error": "Symptom scores must be numbers."}), 400

    result = mongo.db.reports.insert_one(doc)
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

    For the health status page: how many reports, when the last one was, the
    average scores, the last week against the one before, and one figure per
    day (`app.services.symptom_summary`). Only this participant's reports
    are read; a demo account's simulated reports are its own and are
    included, as they are everywhere that account looks at itself.

    Query params:
        days (int): Length of the window in days, today included
            (default 30, max 365).

    Returns:
        200 with the summary; 400 on a bad `days`; 401 when not signed in.
    """
    try:
        days = parse_positive_int(request.args, "days", default=symptom_summary.DEFAULT_DAYS,
                                  maximum=symptom_summary.MAX_DAYS)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    now = datetime.now(timezone.utc)
    # One day more than the window: local days start before the UTC ones.
    since = now - timedelta(days=days + 1)
    reports = mongo.db.reports.find(
        {"user_id": g.user_id, "timestamp": {"$gte": since}}, SUMMARY_PROJECTION)
    response = jsonify(serialize_nested(symptom_summary.summarise(reports, now, days)))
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
