"""What the Greece-wide heatmap reads: the grid frames the collector stores.

The collector (``data_collection/grid_store.py``) keeps, for every cell of a
0.1-degree grid over Greece, one *frame* per variable and hour
(``env_grid_hourly``) and one per variable and Europe/Athens day
(``env_grid_daily``), each a zlib-compressed little-endian float32 array in
the order of the grid's ``cells`` (``env_grids``). This module turns those
documents into what the map needs: the grid definition with the colour
scales, one frame as a list of numbers, and the values of every variable at
one point. It is pure (no Flask, no MongoDB): the route fetches documents and
passes them in.

Three decisions worth knowing:

* **The colour scales are the risk score's.** A cell is coloured on the same
  published thresholds that `app.services.risk` scores a day on (AAAAI
  National Allergy Bureau bands for pollen, European Air Quality Index
  concentration bands for particulates), so the map and a participant's risk
  score can never disagree about what "high" means. The map gets the band
  edges and names from here and paints the gradient between them.
* **A frame is served as it was stored.** Values are rounded to one decimal
  (the providers' own precision) and NaN becomes null; nothing is
  interpolated server-side. Smoothing between cell centres is the page's
  doing and is labelled as such there.
* **The hour served is the hour asked for**, taken from the latest stored
  frame at or before it and never from more than `MATCH_WINDOW_HOURS`
  earlier, the same rule as the city map (`map_snapshot`).
"""

from __future__ import annotations

import math
import re
import zlib
from datetime import datetime, timedelta, timezone

import numpy as np

from ..models.allergy_profile import ALLERGENS
from ..utils.geo import GREEK_CITIES, haversine_km
from .risk import LEVEL_NAMES, SCALES, VARIABLE_SCALES, band_index

GRIDS_COLLECTION = "env_grids"
HOURLY_COLLECTION = "env_grid_hourly"
DAILY_COLLECTION = "env_grid_daily"

#: The only encoding the collector writes (data_collection/grid_store.py).
ENCODING = "float32le+zlib"

#: How far back from the requested hour a frame may come from.
MATCH_WINDOW_HOURS = 3

#: Decimals kept in a served frame: the providers report pollen in whole or
#: tenths of grains/m³ and particulates in tenths of µg/m³.
VALUE_DECIMALS = 1

#: Daily statistics the collector stores.
DAILY_STATS = ("mean", "max")

#: Variable -> display metadata. Labels come from the allergen catalogue
#: where the variable is an allergen of its own; PM10 and PM2.5 share the
#: "particulates" allergen, so they are named here.
VARIABLES = {
    "olive_pollen":   {"label": ALLERGENS["olive_pollen"]["label"], "group": "pollen",
                       "unit": "grains/m³", "allergen": "olive_pollen"},
    "grass_pollen":   {"label": ALLERGENS["grass_pollen"]["label"], "group": "pollen",
                       "unit": "grains/m³", "allergen": "grass_pollen"},
    "birch_pollen":   {"label": ALLERGENS["birch_pollen"]["label"], "group": "pollen",
                       "unit": "grains/m³", "allergen": "birch_pollen"},
    "alder_pollen":   {"label": ALLERGENS["alder_pollen"]["label"], "group": "pollen",
                       "unit": "grains/m³", "allergen": "alder_pollen"},
    "ragweed_pollen": {"label": ALLERGENS["ragweed_pollen"]["label"], "group": "pollen",
                       "unit": "grains/m³", "allergen": "ragweed_pollen"},
    "mugwort_pollen": {"label": ALLERGENS["mugwort_pollen"]["label"], "group": "pollen",
                       "unit": "grains/m³", "allergen": "mugwort_pollen"},
    "dust":           {"label": ALLERGENS["saharan_dust"]["label"], "group": "particles",
                       "unit": "μg/m³", "allergen": "saharan_dust"},
    "pm10":           {"label": "Particulates PM10", "group": "particles",
                       "unit": "μg/m³", "allergen": "particulates"},
    "pm2_5":          {"label": "Fine particulates PM2.5", "group": "particles",
                       "unit": "μg/m³", "allergen": "particulates"},
}

#: Where each scale's thresholds are published.
SCALE_SOURCES = {
    "nab_trees": "AAAAI National Allergy Bureau, tree pollen (daily grains/m³)",
    "nab_grasses": "AAAAI National Allergy Bureau, grass pollen (daily grains/m³)",
    "nab_weeds": "AAAAI National Allergy Bureau, weed pollen (daily grains/m³)",
    "eaqi_pm10": "European Air Quality Index, PM10 bands (µg/m³), as documented by Open-Meteo",
    "eaqi_pm2_5": "European Air Quality Index, PM2.5 bands (µg/m³), as documented by Open-Meteo",
}

SOURCES = (
    "Pollen, Saharan dust and particulates: CAMS (Copernicus Atmosphere Monitoring "
    "Service) European air-quality model at 0.1° (about 11 km × 9 km over Greece), "
    "via Open-Meteo, sampled at every cell of the grid.",
)

ESTIMATE_NOTE = (
    "Values are model estimates for each grid cell, not station measurements. "
    "The model's resolution is 0.1° (about 10 km); colour between cell centres "
    "is visual interpolation, not finer data."
)


# ---------------------------------------------------------------------------
# Decoding
# ---------------------------------------------------------------------------

def decode_values(blob, n_cells: int, encoding: str = ENCODING) -> np.ndarray:
    """Turn a stored frame back into a float32 array.

    Args:
        blob: The ``values`` (or ``mean``/``max``) bytes of a frame document.
        n_cells: The grid's cell count, checked against the decoded length.
        encoding: The document's ``encoding`` tag.

    Returns:
        A float32 array of length ``n_cells`` (NaN where the model had no
        value).

    Raises:
        ValueError: For an unknown encoding or a length mismatch.
    """
    if encoding != ENCODING:
        raise ValueError(f"unknown frame encoding {encoding!r}")
    array = np.frombuffer(zlib.decompress(bytes(blob)), dtype="<f4")
    if array.shape[0] != n_cells:
        raise ValueError(f"frame holds {array.shape[0]} values, grid has {n_cells} cells")
    return array


def values_to_json(array) -> list:
    """Round a frame for the response: one decimal, NaN as null.

    Examples:
        >>> values_to_json(np.array([1.26, float("nan"), 0.0], dtype="<f4"))
        [1.3, None, 0.0]
    """
    rounded = np.round(np.asarray(array, dtype=float), VALUE_DECIMALS)
    return [None if math.isnan(v) else float(v) for v in rounded.tolist()]


# ---------------------------------------------------------------------------
# Scales
# ---------------------------------------------------------------------------

def scale_for(variable: str) -> dict:
    """The published scale a variable is coloured on.

    Args:
        variable: A key of `VARIABLES`.

    Returns:
        ``{"name", "source", "edges", "levels"}``: `edges` are the lower
        bounds of the low / moderate / high / very high bands and `levels`
        the five level names, "none" first.

    Examples:
        >>> scale_for("grass_pollen")["edges"]
        [1, 5, 20, 200]
    """
    name = VARIABLE_SCALES[variable]
    return {
        "name": name,
        "source": SCALE_SOURCES[name],
        "edges": list(SCALES[name]),
        "levels": list(LEVEL_NAMES),
    }


def level_of(variable: str, value) -> dict | None:
    """Name the band a value falls in.

    Args:
        variable: A key of `VARIABLES`.
        value: The value, or None.

    Returns:
        ``{"index": 0-4, "name": ...}``, or None for a missing value.

    Examples:
        >>> level_of("olive_pollen", 20)
        {'index': 2, 'name': 'moderate'}
    """
    if value is None:
        return None
    number = float(value)   # a numpy float32 NaN is not a `float` instance
    if math.isnan(number):
        return None
    index = band_index(number, SCALES[VARIABLE_SCALES[variable]])
    return {"index": index, "name": LEVEL_NAMES[index]}


def variable_catalogue() -> list:
    """Every variable with its label, unit, group, allergen key and scale."""
    return [
        {"key": key, **meta, "scale": scale_for(key)}
        for key, meta in VARIABLES.items()
    ]


# ---------------------------------------------------------------------------
# Grid geometry
# ---------------------------------------------------------------------------

def cell_lookup(grid: dict) -> dict:
    """``{(row, col): index}`` for a grid definition."""
    return {(cell[0], cell[1]): index for index, cell in enumerate(grid["cells"])}


def cell_at(grid: dict, lookup: dict, lat: float, lon: float) -> dict | None:
    """The sampled cell containing a point.

    Args:
        grid: An ``env_grids`` document.
        lookup: `cell_lookup(grid)`.
        lat: Latitude of the point.
        lon: Longitude of the point.

    Returns:
        ``{"index", "row", "col", "land", "centre": {"lat", "lon"}}``, or
        None when the point is outside the sampled cells (open sea, abroad).
    """
    size = grid["cell_size_deg"]
    row = math.floor((lat - grid["lat_min"]) / size + 1e-9)
    col = math.floor((lon - grid["lon_min"]) / size + 1e-9)
    index = lookup.get((row, col))
    if index is None:
        return None
    cell = grid["cells"][index]
    return {
        "index": index,
        "row": row,
        "col": col,
        "land": bool(cell[2]) if len(cell) > 2 else True,
        "centre": {
            "lat": round(grid["lat_min"] + (row + 0.5) * size, 4),
            "lon": round(grid["lon_min"] + (col + 0.5) * size, 4),
        },
    }


def nearest_city(lat: float, lon: float) -> dict:
    """The nearest of the ten collected cities, with its distance.

    Examples:
        >>> nearest_city(38.05, 23.83)["name"]
        'Athens'
    """
    best = min(GREEK_CITIES.items(), key=lambda item: haversine_km(lat, lon, *item[1]))
    name, (clat, clon) = best
    return {"name": name, "distance_km": round(haversine_km(lat, lon, clat, clon), 1)}


# ---------------------------------------------------------------------------
# Time
# ---------------------------------------------------------------------------

def as_utc(value: datetime) -> datetime:
    """Aware UTC datetime for a stored timestamp (pymongo may return naive UTC)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _from_iso(text: str) -> datetime:
    """`datetime.fromisoformat`, also taking a ``+HH:MM`` offset whose plus
    arrived as a space (not percent-encoded in the query string).

    Args:
        text: The date-time text, already stripped.

    Returns:
        The parsed datetime (naive when the text carries no offset).

    Raises:
        ValueError: When neither the text nor its repaired form parses.

    Examples:
        >>> _from_iso("2026-11-06T19:37:00 02:00").isoformat()
        '2026-11-06T19:37:00+02:00'
    """
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        repaired = re.sub(r" (\d{2}:\d{2})$", r"+\1", text)
        if repaired == text:
            raise
        return datetime.fromisoformat(repaired)


def parse_instant(raw: str | None, now: datetime) -> datetime:
    """Parse an ``at=`` query value, on the hour, in UTC.

    Args:
        raw: An ISO-8601 date-time (``2026-11-06T17:00:00Z``,
            ``...+02:00``, or without an offset, read as UTC), or None.
        now: Used when `raw` is None.

    Returns:
        The instant rounded down to the full hour.

    Raises:
        ValueError: When the value is not a date-time.

    Examples:
        >>> parse_instant("2026-11-06T19:37:00+02:00", None).isoformat()
        '2026-11-06T17:00:00+00:00'
    """
    if raw is None or not str(raw).strip():
        instant = now
    else:
        text = str(raw).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            instant = _from_iso(text)
        except ValueError:
            raise ValueError("at must be an ISO-8601 date-time, e.g. 2026-11-06T17:00:00Z.")
    return as_utc(instant).replace(minute=0, second=0, microsecond=0)


def window_start(at: datetime) -> datetime:
    """Earliest timestamp a frame served for `at` may carry."""
    return at - timedelta(hours=MATCH_WINDOW_HOURS)


# ---------------------------------------------------------------------------
# Payloads
# ---------------------------------------------------------------------------

def definition_payload(grid: dict, availability: dict, timezone_name: str) -> dict:
    """What the page loads first: the grid, the variables, what is stored.

    Args:
        grid: An ``env_grids`` document.
        availability: ``{variable: {"hourly": {...}, "daily": {...}}}`` with
            each inner dict holding ``first``, ``last`` and ``frames``.
        timezone_name: The calendar of the daily frames.

    Returns:
        A JSON-ready dict (datetimes still as datetime objects).
    """
    return {
        "grid_id": grid["_id"],
        "cell_size_deg": grid["cell_size_deg"],
        "lat_min": grid["lat_min"],
        "lon_min": grid["lon_min"],
        "n_lat": grid["n_lat"],
        "n_lon": grid["n_lon"],
        "n_cells": len(grid["cells"]),
        "cells": grid["cells"],
        "cells_format": grid.get("cells_format"),
        "source": grid.get("source"),
        "updated_at": grid.get("updated_at"),
        "variables": variable_catalogue(),
        "availability": availability,
        "daily_timezone": timezone_name,
        "daily_stats": list(DAILY_STATS),
        "match_window_hours": MATCH_WINDOW_HOURS,
        "note": ESTIMATE_NOTE,
        "sources": list(SOURCES),
    }


def hourly_payload(doc: dict, variable: str, requested_at: datetime, now: datetime,
                   n_cells: int) -> dict:
    """One hourly frame as the page draws it.

    Args:
        doc: An ``env_grid_hourly`` document.
        variable: Its variable.
        requested_at: The hour that was asked for.
        now: Current instant, to label forecasts.
        n_cells: The grid's cell count.

    Returns:
        A JSON-ready dict (datetimes still as datetime objects).
    """
    stamp = as_utc(doc["timestamp"])
    values = decode_values(doc["values"], n_cells, doc.get("encoding", ENCODING))
    return {
        "grid_id": doc["grid_id"],
        "variable": variable,
        "unit": VARIABLES[variable]["unit"],
        "timestamp": stamp,
        "requested_at": requested_at,
        "is_forecast": stamp > now,
        "fetched_at": doc.get("fetched_at"),
        "coverage": doc.get("coverage"),
        "scale": scale_for(variable),
        "values": values_to_json(values),
    }


def daily_payload(doc: dict, variable: str, stat: str, now: datetime, n_cells: int) -> dict:
    """One daily frame (the mean or the maximum of the day's hours).

    Args:
        doc: An ``env_grid_daily`` document.
        variable: Its variable.
        stat: ``"mean"`` or ``"max"``.
        now: Current instant, to label forecasts.
        n_cells: The grid's cell count.

    Returns:
        A JSON-ready dict (datetimes still as datetime objects).
    """
    values = decode_values(doc[stat], n_cells, doc.get("encoding", ENCODING))
    day_start = as_utc(doc["day_start"]) if doc.get("day_start") else None
    return {
        "grid_id": doc["grid_id"],
        "variable": variable,
        "unit": VARIABLES[variable]["unit"],
        "date": doc["date"],
        "timezone": doc.get("timezone"),
        "day_start": day_start,
        "stat": stat,
        "hours": doc.get("hours"),
        "is_forecast": bool(doc.get("is_forecast")),
        "fetched_at": doc.get("fetched_at"),
        "coverage": doc.get("coverage"),
        "scale": scale_for(variable),
        "values": values_to_json(values),
    }


def point_payload(lat: float, lon: float, cell: dict | None, docs: dict,
                  requested_at: datetime, now: datetime, n_cells: int) -> dict:
    """Every variable at one point, for the map's details panel.

    Args:
        lat: Latitude clicked.
        lon: Longitude clicked.
        cell: From `cell_at`, or None when the point is off the grid.
        docs: ``{variable: env_grid_hourly document or None}`` for the hour.
        requested_at: The hour asked for.
        now: Current instant.
        n_cells: The grid's cell count.

    Returns:
        A JSON-ready dict: ``readings[variable]`` is ``{value, unit, level,
        timestamp, is_forecast}`` with `value` None when nothing is stored.
    """
    readings = {}
    for variable in VARIABLES:
        doc = docs.get(variable) if cell is not None else None
        reading = {"value": None, "unit": VARIABLES[variable]["unit"], "level": None,
                   "timestamp": None, "is_forecast": None}
        if doc is not None:
            values = decode_values(doc["values"], n_cells, doc.get("encoding", ENCODING))
            raw = float(values[cell["index"]])
            if not math.isnan(raw):
                stamp = as_utc(doc["timestamp"])
                reading.update({
                    "value": round(raw, VALUE_DECIMALS),
                    "level": level_of(variable, raw),
                    "timestamp": stamp,
                    "is_forecast": stamp > now,
                })
        readings[variable] = reading
    return {
        "lat": lat,
        "lon": lon,
        "requested_at": requested_at,
        "cell": cell,
        "nearest_city": nearest_city(lat, lon),
        "readings": readings,
        "note": ESTIMATE_NOTE,
    }
