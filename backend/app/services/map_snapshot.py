"""What the landing map shows: one allergen reading per city, for one hour.

The map colours ten Greek cities by how much of an allergen is in the air, and
a click shows the numbers behind the colour. This module decides which
numbers those are. It is pure (no Flask, no MongoDB); routes/env_data.py
fetches the documents and passes them in.

Three decisions worth knowing, because each fixes a way the earlier map was
wrong:

* **The hour shown is the hour asked for.** `env_snapshots` also holds the
  forecast for the coming days. The old map took each city's *latest*
  document, which is days in the future, and labelled it "most recent". Here
  a reading is taken from the latest hour at or before the requested time
  (now, by default), and never from more than `MATCH_WINDOW_HOURS` earlier.
* **Colour intensity has a fixed scale per allergen.** Scaling to the highest
  value currently on the map makes a trivial reading look as strong as a
  severe one. The scale's top is the `REFERENCE_PERCENTILE`th percentile of
  every non-zero value stored for that allergen, so the same colour means the
  same amount on every day.
* **No invented thresholds.** Words like "High" come only from published
  scales: Google's Universal Pollen Index categories and the European Air
  Quality Index bands. Everything else is shown as a number with its unit.

Every value is a model estimate for the city's coordinates (CAMS via
Open-Meteo, and Google's Pollen API), not a measurement at a station; the
payload says so.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta

from .correlation import as_utc, get_path

#: How far back from the requested hour a reading may come from.
MATCH_WINDOW_HOURS = 3

#: The map can look this far ahead (the providers forecast 4-5 days).
MAX_OFFSET_HOURS = 96

#: The colour scale tops out at this percentile of stored non-zero values.
REFERENCE_PERCENTILE = 95

#: Allergen -> plant keys under ``pollen_upi.plants`` (Google Pollen API),
#: as mapped by PLANT_CODE_MAP in data_collection/google_pollen_fetcher.py.
#: "graminales" is Google's own code for grasses, kept for documents stored
#: before that mapping existed.
UPI_PLANT_KEYS = {
    "olive_pollen": ("olive",),
    "grass_pollen": ("grass", "graminales"),
    "birch_pollen": ("birch",),
    "alder_pollen": ("alder",),
    "ragweed_pollen": ("ragweed",),
    "mugwort_pollen": ("mugwort",),
}

#: European Air Quality Index bands, upper bound inclusive, as documented for
#: Open-Meteo's air-quality API (https://open-meteo.com/en/docs/air-quality-api).
EUROPEAN_AQI_BANDS = (
    (20, "Good"),
    (40, "Fair"),
    (60, "Moderate"),
    (80, "Poor"),
    (100, "Very poor"),
    (math.inf, "Extremely poor"),
)

SOURCES = (
    "Pollen, dust and particulates: CAMS (Copernicus Atmosphere Monitoring "
    "Service) European air-quality model, via Open-Meteo.",
    "Pollen index categories: Google Maps Platform Pollen API, where available.",
    "Temperature and humidity: Open-Meteo weather model.",
)

ESTIMATE_NOTE = (
    "Values are model estimates for each city's coordinates, not station "
    "measurements. The colour between cities is visual smoothing."
)


def _number(value):
    """Return a finite float, or None for missing / NaN / non-numeric values."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def european_aqi_band(value) -> str | None:
    """Name the European AQI band a value falls in.

    Args:
        value: The index value.

    Returns:
        The band label, or None when there is no usable value.

    Examples:
        >>> european_aqi_band(35)
        'Fair'
    """
    number = _number(value)
    if number is None or number < 0:
        return None
    for upper, label in EUROPEAN_AQI_BANDS:
        if number <= upper:
            return label
    return None


def percentile(values, q: float) -> float | None:
    """Linear-interpolated percentile (the same definition as numpy's default).

    Args:
        values: Numbers, in any order.
        q: Percentile in 0..100.

    Returns:
        The percentile, or None for an empty input.

    Examples:
        >>> percentile([1, 2, 3, 4], 50)
        2.5
    """
    ordered = sorted(values)
    if not ordered:
        return None
    if len(ordered) == 1:
        return float(ordered[0])
    rank = (len(ordered) - 1) * (q / 100.0)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return float(ordered[low])
    return float(ordered[low] + (ordered[high] - ordered[low]) * (rank - low))


def reference_value(values) -> float | None:
    """Top of the colour scale for one allergen.

    Zeros are left out: most hours of the year have no olive pollen at all,
    and including them would put the scale's top near zero.

    Args:
        values: Every stored value of the allergen's primary path.

    Returns:
        The `REFERENCE_PERCENTILE`th percentile of the positive values, or
        None when there are none.
    """
    positive = [n for n in (_number(v) for v in values) if n is not None and n > 0]
    result = percentile(positive, REFERENCE_PERCENTILE)
    return round(result, 2) if result is not None else None


def resolve_time(now: datetime, offset_hours: int) -> datetime:
    """The hour the map describes: now plus an offset, on the hour.

    The data is hourly, so the result is rounded down to the full hour; the
    page can then say "estimates for 14:00" rather than "for 14:37".

    Args:
        now: Current instant (aware UTC).
        offset_hours: 0 for now, 24 for tomorrow at this time, ...

    Returns:
        The requested hour.

    Raises:
        ValueError: When the offset is outside 0..`MAX_OFFSET_HOURS`.

    Examples:
        >>> from datetime import timezone
        >>> resolve_time(datetime(2026, 9, 17, 14, 37, tzinfo=timezone.utc), 24).isoformat()
        '2026-09-18T14:00:00+00:00'
    """
    if not isinstance(offset_hours, int) or isinstance(offset_hours, bool):
        raise ValueError("offset_hours must be a whole number.")
    if offset_hours < 0 or offset_hours > MAX_OFFSET_HOURS:
        raise ValueError(f"offset_hours must be between 0 and {MAX_OFFSET_HOURS}.")
    hour = now.replace(minute=0, second=0, microsecond=0)
    return hour + timedelta(hours=offset_hours)


def window_start(at: datetime) -> datetime:
    """Earliest timestamp a reading for `at` may carry."""
    return at - timedelta(hours=MATCH_WINDOW_HOURS)


def _upi(doc: dict, allergen_key: str):
    plants = (doc.get("pollen_upi") or {}).get("plants") or {}
    for plant in UPI_PLANT_KEYS.get(allergen_key, ()):
        info = plants.get(plant)
        if isinstance(info, dict) and info.get("value") is not None:
            return {
                "value": info.get("value"),
                "category": info.get("category"),
                "in_season": info.get("in_season"),
            }
    return None


def allergen_reading(docs_desc, allergen_key: str, meta: dict, now: datetime) -> dict:
    """The value of one allergen for one city.

    Args:
        docs_desc: That city's documents inside the time window, newest
            first.
        allergen_key: Key of `ALLERGENS`.
        meta: Its `ALLERGENS` entry (paths, unit, ...).
        now: Current instant, to label forecasts.

    Returns:
        ``{"value", "unit", "measured_at", "is_forecast", "path", "upi"}``;
        `value` is None (with a `reason`) when no document in the window has
        one.
    """
    for doc in docs_desc:
        for path in meta["paths"]:
            value = _number(get_path(doc, path))
            if value is None:
                continue
            stamp = as_utc(doc.get("timestamp"))
            return {
                "value": round(value, 2),
                "unit": meta["unit"],
                "measured_at": stamp,
                "is_forecast": bool(stamp and stamp > now),
                "path": path,
                "upi": _upi(doc, allergen_key),
            }
    return {"value": None, "unit": meta["unit"], "reason": "no_data"}


def city_entry(city: str, coordinates, docs_desc, allergens: dict, now: datetime) -> dict:
    """Everything the map needs about one city.

    Args:
        city: City name.
        coordinates: ``(lat, lon)``.
        docs_desc: The city's documents inside the time window, newest first
            (possibly empty).
        allergens: The `ALLERGENS` catalogue.
        now: Current instant.

    Returns:
        A JSON-ready dict (datetimes still as datetime objects).
    """
    lat, lon = coordinates
    latest = docs_desc[0] if docs_desc else {}
    aqi = _number(get_path(latest, "air_quality.european_aqi"))
    return {
        "city": city,
        "lat": lat,
        "lon": lon,
        "has_data": bool(docs_desc),
        "readings": {
            key: allergen_reading(docs_desc, key, meta, now)
            for key, meta in allergens.items()
        },
        "air_quality": {
            "european_aqi": round(aqi) if aqi is not None else None,
            "band": european_aqi_band(aqi),
        },
        "weather": {
            "temperature_2m": _number(get_path(latest, "weather.temperature_2m")),
            "relative_humidity_2m": _number(get_path(latest, "weather.relative_humidity_2m")),
        },
        "snapshot_time": as_utc(latest.get("timestamp")) if latest else None,
        "pollen_source": latest.get("pollen_source") if latest else None,
    }


def group_by_city(docs) -> dict:
    """Group window documents by city, newest first within each city.

    Args:
        docs: env_snapshots documents.

    Returns:
        ``{city: [doc, ...]}``.
    """
    grouped = {}
    for doc in docs:
        city = doc.get("city")
        if city:
            grouped.setdefault(city, []).append(doc)
    for city_docs in grouped.values():
        city_docs.sort(key=lambda d: as_utc(d.get("timestamp")) or datetime.min, reverse=True)
    return grouped


def city_coordinates(known: dict, located_docs) -> dict:
    """Coordinates for every city: the stored location wins over the built-in list.

    Args:
        known: ``{city: (lat, lon)}`` (app/utils/geo.py).
        located_docs: ``[{"_id": city, "location": GeoJSON point}, ...]``.

    Returns:
        ``{city: (lat, lon)}``.
    """
    coordinates = dict(known)
    for entry in located_docs:
        point = (entry.get("location") or {}).get("coordinates")
        if entry.get("_id") and isinstance(point, (list, tuple)) and len(point) == 2:
            lon, lat = point
            if _number(lat) is not None and _number(lon) is not None:
                coordinates[entry["_id"]] = (float(lat), float(lon))
    return coordinates


def build_payload(at: datetime, now: datetime, offset_hours: int, coordinates: dict,
                  window_docs, allergens: dict, catalogue: list,
                  references: dict, horizons: dict) -> dict:
    """Assemble the /api/env/map response.

    Args:
        at: The hour described.
        now: Current instant.
        offset_hours: The offset that produced `at`.
        coordinates: ``{city: (lat, lon)}``.
        window_docs: Documents with timestamps in (at - window, at].
        allergens: The `ALLERGENS` catalogue (with paths).
        catalogue: The public catalogue (key, label, group, unit, season).
        references: ``{allergen_key: reference value or None}``.
        horizons: ``{allergen_key: latest timestamp with a value, or None}``.

    Returns:
        A JSON-ready dict (datetimes still as datetime objects).
    """
    grouped = group_by_city(window_docs)
    cities = [
        city_entry(city, coordinates[city], grouped.get(city, []), allergens, now)
        for city in sorted(coordinates)
    ]
    return {
        "at": at,
        "now": now,
        "offset_hours": offset_hours,
        "window_hours": MATCH_WINDOW_HOURS,
        "allergens": [
            {
                **entry,
                "reference": references.get(entry["key"]),
                "available_until": horizons.get(entry["key"]),
            }
            for entry in catalogue
        ],
        "reference_method": (
            f"Top of the colour scale: the {REFERENCE_PERCENTILE}th percentile of all "
            "non-zero values stored for that allergen, across all cities."
        ),
        "cities": cities,
        "note": ESTIMATE_NOTE,
        "sources": list(SOURCES),
    }
