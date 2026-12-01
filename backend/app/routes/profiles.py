"""Allergy profile routes.

Routes:
  GET    /api/profiles/allergens  -- the allergen catalogue and cities (public)
  GET    /api/profiles/me         -- read this participant's allergy profile
  PUT    /api/profiles/me         -- create or replace it
  DELETE /api/profiles/me         -- delete it, keeping the account
  GET    /api/profiles/me/risk    -- risk for today and the next days (items #6, #8)

The `/me` routes need a signed-in participant (`@login_required`) and store the
profile under the account's `user_id`.

The catalogue endpoint exists so the profile page never hard-codes the
allergen list. Adding an allergen to `app.models.allergy_profile.ALLERGENS`
then makes it appear in the UI, in validation and in the correlation engine at
once, instead of in three places that can disagree.

`PUT` rather than `POST`: the page submits the participant's complete answer
and the stored map is replaced by it, which is what makes un-ticking an
allergen possible. Sending the same body twice leaves the same state.
"""

from datetime import datetime, timedelta, timezone

from flask import Blueprint, g, jsonify, request

from ..extensions import mongo
from ..models.allergy_profile import (
    COLLECTION_NAME,
    SEVERITY_LEVELS,
    build_profile_upsert,
    catalogue,
    validate_allergens,
    validate_city,
)
from ..services.personal_model import (
    TRAINING_WINDOW_DAYS,
    fit_for_participant,
    personalise,
    report_days,
)
from ..services.risk import FORECAST_DAYS, first_alert, forecast
from ..services.timeseries import (
    BACKGROUND_DAYS,
    city_daily_features,
    local_date,
    local_day_bounds,
)
from ..utils.auth import login_required
from ..utils.geo import GREEK_CITIES
from ..utils.serialization import serialize_doc

bp = Blueprint("profiles", __name__)

#: Datetime fields on an allergy_profiles document.
PROFILE_DATETIME_FIELDS = ("created_at", "updated_at")

#: The parts of an env_snapshots document the risk forecast reads.
RISK_SNAPSHOT_FIELDS = {
    "_id": 0, "timestamp": 1, "pollen": 1, "air_quality": 1,
    "weather.temperature_2m": 1, "weather.relative_humidity_2m": 1,
}

#: The parts of a report the personal model learns from.
MODEL_REPORT_FIELDS = {"_id": 0, "timestamp": 1, "location": 1, "city": 1, "symptoms": 1,
                       "vas": 1, "overall_severity": 1}


def _serialize(doc: dict) -> dict:
    """Make an allergy profile JSON-safe, timestamps in explicit UTC."""
    return serialize_doc(doc, datetime_fields=PROFILE_DATETIME_FIELDS)


@bp.get("/allergens")
def list_allergens():
    """Return the allergens a participant can declare, and the severity scale.

    Public: it describes what the platform measures, not anything about a
    participant, so the map and the sign-up flow can use it too.

    Returns:
        200 with ``{"allergens": [...], "severity_levels": {...},
        "cities": [...]}``; the cities are the ones a profile can name.
    """
    return jsonify({
        "allergens": catalogue(),
        "severity_levels": {str(k): v for k, v in SEVERITY_LEVELS.items()},
        "cities": list(GREEK_CITIES),
    }), 200


@bp.get("/me")
@login_required
def read_profile():
    """Return this participant's allergy profile.

    Returns:
        200 with ``{"profile": {...}}``, or ``{"profile": null}`` when none has
        been saved yet. That is the normal state for a new account, so it is
        not answered with an error status (which browsers would log on every
        visit to the map).
    """
    doc = mongo.db[COLLECTION_NAME].find_one({"user_id": g.user_id})
    return jsonify({"profile": _serialize(doc) if doc else None}), 200


@bp.put("/me")
@login_required
def save_profile():
    """Create or replace this participant's allergy profile.

    Body:
        allergens (dict): allergen key -> severity 0-3. Severity 0 is dropped;
            an empty object is accepted and means "reacts to nothing declared".
        city (str, optional): the participant's city, one of the cities in
            ``GET /api/profiles/allergens``. Left out, it is cleared.

    Returns:
        200 with ``{"profile": {...}, "created": bool}``, or 400 with an
        explanatory message when an allergen, severity or city is invalid.
    """
    data = request.get_json(silent=True) or {}
    try:
        allergens = validate_allergens(data.get("allergens"))
        city = validate_city(data.get("city"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    result = mongo.db[COLLECTION_NAME].update_one(
        {"user_id": g.user_id},
        build_profile_upsert(g.user_id, allergens, city=city),
        upsert=True,
    )

    doc = mongo.db[COLLECTION_NAME].find_one({"user_id": g.user_id})
    return jsonify({
        "profile": _serialize(doc),
        "created": result.upserted_id is not None,
    }), 200


@bp.delete("/me")
@login_required
def delete_profile():
    """Delete this participant's allergy profile, keeping the account.

    Narrower than ``DELETE /api/users/me``: the account and the symptom
    reports are left alone, so someone can clear a profile they filled in
    wrongly without erasing their contribution to the dataset.

    Returns:
        200 with ``{"deleted": n}``.
    """
    result = mongo.db[COLLECTION_NAME].delete_one({"user_id": g.user_id})
    return jsonify({"deleted": result.deleted_count}), 200


def _fit_participant_model(allergens: dict, today):
    """Fit this participant's personal model from their recent reports.

    Each report day is paired with the conditions of the city it was sent
    from, so the snapshots are read per city, for the days that city needs
    (and the day before each, for the lagged feature).

    Returns:
        ``(model or None, summary)``, as `fit_for_participant` returns.
    """
    since, _ = local_day_bounds(today - timedelta(days=TRAINING_WINDOW_DAYS))
    reports = mongo.db.reports.find(
        {"user_id": g.user_id, "timestamp": {"$gte": since}}, MODEL_REPORT_FIELDS)
    days = report_days(reports)

    rows_by_city = {}
    for city in sorted({entry["city"] for entry in days.values() if entry.get("city")}):
        city_days = [day for day, entry in days.items() if entry.get("city") == city]
        start, _ = local_day_bounds(min(city_days) - timedelta(days=1))
        _, end = local_day_bounds(max(city_days))
        snapshots = mongo.db.env_snapshots.find(
            {"city": city, "timestamp": {"$gte": start, "$lt": end}}, RISK_SNAPSHOT_FIELDS)
        rows_by_city[city] = {row["date"]: row for row in city_daily_features(snapshots)}

    return fit_for_participant(days, rows_by_city, allergens)


@bp.get("/me/risk")
@login_required
def my_risk():
    """Return this participant's risk for today and the next days (items #6, #8).

    The score starts from the participant's declared allergens and the
    providers' forecast (`app.services.risk`). Once they have reported enough
    days, a personal model learned from those reports is blended in
    (`app.services.personal_model`). Nothing is stored: both are recomputed on
    every request, so the answer follows the latest snapshot and report.

    Query params:
        city (str): Optional; one of the platform's cities. Defaults to the
            city saved in the profile.

    Returns:
        200 with ``{"status", "city", "allergens", "method", "model", "days",
        "alert"}``. `status` is "ok", or names what is missing: "no_profile",
        "no_city", or "no_data" (nothing collected for that city in the
        window). `method` is "profile" or "personal"; `model` says how many
        report days there are and, once fitted, the model's weight and what it
        learned. `days` holds today and the next `FORECAST_DAYS` days; `alert`
        is the first future day that reaches the alert threshold, or None.
        400 on an unknown city.
    """
    profile = mongo.db[COLLECTION_NAME].find_one({"user_id": g.user_id})
    try:
        city = validate_city(request.args.get("city")) or (profile or {}).get("city")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    allergens = (profile or {}).get("allergens", {})
    body = {"status": "ok", "city": city, "allergens": allergens,
            "method": "profile", "model": None, "days": [], "alert": None}
    if profile is None:
        body["status"] = "no_profile"
    elif not city:
        body["status"] = "no_city"
    else:
        today = local_date(datetime.now(timezone.utc))
        # Seven days of history before today, so the daily features are
        # complete for every day the forecast covers.
        start, _ = local_day_bounds(today - timedelta(days=BACKGROUND_DAYS))
        _, end = local_day_bounds(today + timedelta(days=FORECAST_DAYS))
        snapshots = mongo.db.env_snapshots.find(
            {"city": city, "timestamp": {"$gte": start, "$lt": end}},
            RISK_SNAPSHOT_FIELDS,
        )
        rows = city_daily_features(snapshots)
        days = forecast(allergens, rows, today)

        model, body["model"] = _fit_participant_model(allergens, today)
        if model is not None:
            days = personalise(days, model, {row["date"]: row for row in rows}, allergens)
            body["method"] = "personal"
            body["model"].update(weight=round(model.weight, 2), effects=model.effects())
        body["days"] = days
        body["alert"] = first_alert(days)
        if all(day["coverage"] == "none" for day in days):
            body["status"] = "no_data"

    response = jsonify(body)
    # Personal data: the app-wide rule only covers paths that end in /me.
    response.headers["Cache-Control"] = "no-store"
    return response, 200
