"""
Routes:
  POST /api/reports          — submit a symptom report (signed in)
  GET  /api/reports          — list recent reports (public; optional ?city=&limit=)
  GET  /api/reports/heatmap  — GeoJSON FeatureCollection of recent reports (public)

A submitted report is attributed to the signed-in account (``g.user_id``, see
`app.utils.auth`), never to an identifier chosen in the request body.
Otherwise any client could submit reports "as" another participant, and the
per-participant correlation and alerting built on top of this collection
would be describing a person who never reported.

The two public routes return only what a public chart needs, and never the
demo account's simulated reports (`PUBLIC_REPORT_FILTER`). They never
include `user_id` (it would link one person's reports together), `notes`
(free text a participant may have written about themselves) or exact
coordinates (a report sent from home is a home address). The heatmap rounds
positions to two decimal places, roughly one kilometre.
"""
from datetime import datetime, timedelta, timezone

from flask import Blueprint, g, jsonify, request

from ..extensions import mongo
from ..models.report import PUBLIC_REPORT_FILTER, build_report
from ..utils.auth import login_required
from ..utils.serialization import serialize_doc
from ..utils.validation import parse_positive_int

bp = Blueprint("reports", __name__)

#: Fields a public listing may show.
PUBLIC_REPORT_PROJECTION = {
    "_id": 0,
    "timestamp": 1,
    "city": 1,
    "overall_severity": 1,
    "symptoms": 1,
}

#: Decimal places kept in public report coordinates (0.01° ≈ 1.1 km).
PUBLIC_COORDINATE_DECIMALS = 2


def _serialize(doc: dict) -> dict:
    """Make a report document JSON-safe, timestamps in explicit UTC."""
    return serialize_doc(doc)


@bp.post("/")
@login_required
def submit_report():
    """Store one symptom report for the signed-in participant.

    Body:
        lat (float), lon (float), symptoms (dict of 0-10 scores),
        city (str, optional), notes (str, optional).

    Returns:
        201 ``{"inserted_id": "..."}``; 400 when a required field is missing
        or not a number; 401 when not signed in.
    """
    data = request.get_json(silent=True) or {}
    required = ["lon", "lat", "symptoms"]
    missing = [f for f in required if f not in data]
    if missing:
        return jsonify({"error": f"Missing fields: {missing}"}), 400
    if not isinstance(data.get("symptoms"), dict):
        return jsonify({"error": "symptoms must be an object of symptom -> score."}), 400

    try:
        doc = build_report(
            user_id=g.user_id,
            lon=data["lon"],
            lat=data["lat"],
            symptoms=data["symptoms"],
            city=data.get("city", ""),
            notes=data.get("notes", ""),
        )
    except (TypeError, ValueError):
        return jsonify({"error": "lat, lon and symptom scores must be numbers."}), 400

    result = mongo.db.reports.insert_one(doc)
    return jsonify({"inserted_id": str(result.inserted_id)}), 201


@bp.get("/")
@bp.get("")   # /api/reports?city=... without the slash, and without a redirect
def list_reports():
    """List recent reports, newest first, without anything identifying.

    Query params:
        city (str): Only reports from this city.
        limit (int): At most this many (default 100, max 500).

    Returns:
        200 with a list of ``{timestamp, city, overall_severity, symptoms}``.
    """
    city = request.args.get("city")
    try:
        limit = parse_positive_int(request.args, "limit", default=100, maximum=500)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    query = dict(PUBLIC_REPORT_FILTER)
    if city:
        query["city"] = city
    docs = list(
        mongo.db.reports.find(query, PUBLIC_REPORT_PROJECTION)
        .sort("timestamp", -1)
        .limit(limit)
    )
    return jsonify([_serialize(d) for d in docs]), 200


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
