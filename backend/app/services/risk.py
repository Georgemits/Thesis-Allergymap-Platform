"""Risk score: how bad a day is likely to be *for one participant* (item #6).

The score needs only two things: the participant's declared allergy profile
and the daily environmental values from `app.services.timeseries`. It can be
given from someone's first visit, before they have reported a single symptom,
and it is the baseline the personal model later corrects with what the
participant's own reports show.

Level of an allergen on a day
-----------------------------
A day's mean concentration is placed on a **published** scale, not on
thresholds chosen for this thesis:

* Pollen: the scale of the National Allergy Bureau of the American Academy of
  Allergy, Asthma & Immunology (AAAAI/NAB), in grains/m³, with separate bands
  for trees (olive, birch, alder), grasses, and weeds (ragweed, mugwort).
* Particles: the concentration bands of the European Air Quality Index, as the
  Open-Meteo air-quality API that supplies the values documents them. Saharan
  dust is coarse particulate matter, so it is placed on the PM10 bands.

Each scale has four bands above "none". The bands become levels 0, 0.25, 0.5,
0.75 and 1; for the air quality index, "good" is "none" and "very poor" and
"extremely poor" are both the top level.

Score
-----
::

    score = 100 x max over declared allergens (severity / 3 x level)

A severe allergy (3) on a high day (0.75) scores 75; a mild one (1) on the same
day scores 25. The maximum rather than a sum, because a sum lets several mild
entries add up to an alarm the participant would not feel, and because the
allergen behind the maximum is the one an alert can name. How allergens
*combine* for a particular person is what the personal model learns from that
person's reports.

Bands: under 25 low, 25-49 moderate, 50-74 high, 75 and above very high. A day
of "high" or above is an alert (`ALERT_SCORE`).
"""

from __future__ import annotations

from datetime import date, timedelta

from ..models.allergy_profile import ALLERGENS, MAX_SEVERITY
from .correlation import ALLERGEN_VARIABLES, ENV_VARIABLES

#: Names of the five levels, lowest first.
LEVEL_NAMES = ("none", "low", "moderate", "high", "very high")

#: Lower edge of the low / moderate / high / very high band of each scale.
#: A value below the first edge is "none".
SCALES = {
    # AAAAI National Allergy Bureau, daily grains/m³.
    "nab_trees":   (1, 15, 90, 1500),
    "nab_grasses": (1, 5, 20, 200),
    "nab_weeds":   (1, 10, 50, 500),
    # European Air Quality Index bands, μg/m³ (fair / moderate / poor / very poor).
    "eaqi_pm10":   (15, 45, 120, 195),
    "eaqi_pm2_5":  (5, 15, 50, 90),
}

#: The scale each environmental variable is read on.
VARIABLE_SCALES = {
    "olive_pollen":   "nab_trees",
    "birch_pollen":   "nab_trees",
    "alder_pollen":   "nab_trees",
    "grass_pollen":   "nab_grasses",
    "ragweed_pollen": "nab_weeds",
    "mugwort_pollen": "nab_weeds",
    "dust":           "eaqi_pm10",
    "pm10":           "eaqi_pm10",
    "pm2_5":          "eaqi_pm2_5",
}

#: Score bands, highest first: (lowest score in the band, name).
RISK_BANDS = ((75, "very high"), (50, "high"), (25, "moderate"), (0, "low"))

#: A day scoring this much or more is an alert.
ALERT_SCORE = 50

#: Days after today a forecast covers. The providers forecast pollen four days
#: ahead (Open-Meteo/CAMS) and five (Google), so three is always covered.
FORECAST_DAYS = 3


def _check_scales() -> None:
    """Every allergen must be scored on some scale, or it could never alert."""
    for allergen, variables in ALLERGEN_VARIABLES.items():
        missing = [v for v in variables if v not in VARIABLE_SCALES]
        if missing:
            raise RuntimeError(f"Allergen '{allergen}' is measured by {missing}, "
                               "which have no scale in app.services.risk.")


_check_scales()


def band_index(value: float, edges) -> int:
    """Return 0 (none) to 4 (very high): how many band edges `value` reaches.

    Examples:
        >>> band_index(0.4, SCALES["nab_trees"]), band_index(15, SCALES["nab_trees"])
        (0, 2)
    """
    return sum(1 for edge in edges if value >= edge)


def variable_level(variable: str, value) -> int | None:
    """Return the level index (0-4) of a daily value, or None if unmeasured."""
    if value is None:
        return None
    return band_index(value, SCALES[VARIABLE_SCALES[variable]])


def allergen_level(allergen: str, values: dict) -> tuple:
    """Return the level of one allergen on one day.

    An allergen measured by several variables ("particulates": PM10 and PM2.5)
    takes the highest of their levels.

    Args:
        allergen: A key of `ALLERGENS`.
        values: ``{variable: daily value or None}`` for that day.

    Returns:
        ``(level index or None, variable, value)``; the index is None when none
        of the allergen's variables was measured that day.
    """
    best = (None, None, None)
    for variable in ALLERGEN_VARIABLES[allergen]:
        index = variable_level(variable, values.get(variable))
        if index is not None and (best[0] is None or index > best[0]):
            best = (index, variable, values[variable])
    return best


def risk_band(score) -> str | None:
    """Name the band a score falls in; None for no score."""
    if score is None:
        return None
    return next(name for floor, name in RISK_BANDS if score >= floor)


def score_day(allergens: dict, values: dict) -> dict:
    """Score one day for one participant.

    Args:
        allergens: The profile's ``{allergen: severity 1-3}`` map.
        values: ``{variable: daily value or None}`` for the day.

    Returns:
        ``{"score", "band", "driver", "coverage", "factors"}``. `factors` holds,
        per declared allergen, what it contributed and why; `driver` is the
        allergen behind the score. `coverage` is "complete", "partial" (some
        declared allergens were not measured that day) or "none" (no score).
    """
    factors = []
    for allergen, severity in sorted(allergens.items()):
        index, variable, value = allergen_level(allergen, values)
        contribution = (None if index is None
                        else round(100 * severity / MAX_SEVERITY * index / (len(LEVEL_NAMES) - 1)))
        factors.append({
            "allergen": allergen,
            "label": ALLERGENS[allergen]["label"],
            "severity": severity,
            "variable": variable,
            "value": None if value is None else round(value, 1),
            "unit": ENV_VARIABLES[variable]["unit"] if variable else None,
            "level": None if index is None else LEVEL_NAMES[index],
            "contribution": contribution,
        })

    scored = [f for f in factors if f["contribution"] is not None]
    if not allergens:
        coverage = "complete"
    elif not scored:
        coverage = "none"
    else:
        coverage = "complete" if len(scored) == len(factors) else "partial"

    top = max(scored, key=lambda f: (f["contribution"], f["severity"]), default=None)
    score = top["contribution"] if top else (0 if not allergens else None)
    return {
        "score": score,
        "band": risk_band(score),
        "driver": top["allergen"] if top and top["contribution"] > 0 else None,
        "coverage": coverage,
        "factors": factors,
    }


def forecast(allergens: dict, rows, today: date, days_ahead: int = FORECAST_DAYS) -> list:
    """Score today and the following days.

    Args:
        allergens: The profile's ``{allergen: severity}`` map.
        rows: Daily rows from `app.services.timeseries.daily_features`.
        today: The participant's local date.
        days_ahead: How many days after today to include.

    Returns:
        One entry per day, today first: the `score_day` result plus ``date``
        (ISO string) and ``days_ahead``. A day with no data at all has score
        None and coverage "none".
    """
    by_date = {row["date"]: row["value"] for row in rows}
    result = []
    for offset in range(days_ahead + 1):
        day = today + timedelta(days=offset)
        entry = score_day(allergens, by_date.get(day, {}))
        result.append({"date": day.isoformat(), "days_ahead": offset, **entry})
    return result


def first_alert(days) -> dict | None:
    """Return the first *future* day that reaches `ALERT_SCORE`, or None.

    Today is left out on purpose: the point of the forecast is warning early
    enough to prepare, and today's conditions are already on the dashboard.
    """
    for day in days:
        if day["days_ahead"] >= 1 and day["score"] is not None and day["score"] >= ALERT_SCORE:
            return day
    return None
