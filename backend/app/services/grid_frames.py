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

The variables come in three categories, which the page offers as three maps:
*allergens* (the six pollen species), *weather* (air temperature and relative
humidity, from the collector's weather grid pass) and *particles* (Saharan
dust, PM10, PM2.5).

Four decisions worth knowing:

* **The colour scales are the risk score's.** A cell is coloured on the same
  published thresholds that `app.services.risk` scores a day on (AAAAI
  National Allergy Bureau bands for pollen, European Air Quality Index
  concentration bands for particulates), so the map and a participant's risk
  score can never disagree about what "high" means. The map gets the band
  edges and names from here and paints one flat colour per band.
* **Weather has classes, not levels.** No published allergy threshold exists
  for air temperature or humidity, so those two variables are served with
  classes of equal width (`CLASS_SCALES`) and without level names: the map
  shows the numbers and never calls a temperature "high".
* **A frame is served as it was stored.** Values are rounded to one decimal
  (the providers' own precision) and NaN becomes null; nothing is
  interpolated server-side. Smoothing between cell centres is the page's
  doing and is labelled as such there.
* **The hour served is the hour asked for**, taken from the latest stored
  frame at or before it and never from more than `MATCH_WINDOW_HOURS`
  earlier, the same rule as the city map (`map_snapshot`).

Every frame is also served reduced to one value per prefecture (νομός), by
`app.services.regions`; the payload builders here take the prefecture index
as an optional argument and leave those fields out without it.
"""

from __future__ import annotations

import math
import re
import zlib
from datetime import datetime, timedelta, timezone

import numpy as np

from ..models.allergy_profile import ALLERGENS
from ..utils.geo import GREEK_CITIES, haversine_km
from . import regions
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
#: The longest range of days one request may ask to have reduced to a frame:
#: the six months the map's "Past days" reaches back.
MAX_RANGE_DAYS = 186

#: Variable -> display metadata. Labels come from the allergen catalogue
#: where the variable is an allergen of its own; PM10 and PM2.5 share the
#: "particulates" allergen, so they are named here. The weather variables
#: are no allergen's measurement (``allergen`` is None); their keys are
#: Open-Meteo's names, as the collector stores them.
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
    "temperature_2m": {"label": "Air temperature", "group": "weather",
                       "unit": "°C", "allergen": None},
    "relative_humidity_2m": {"label": "Relative humidity", "group": "weather",
                             "unit": "%", "allergen": None},
    "dust":           {"label": ALLERGENS["saharan_dust"]["label"], "group": "particles",
                       "unit": "μg/m³", "allergen": "saharan_dust"},
    "pm10":           {"label": "Particulates PM10", "group": "particles",
                       "unit": "μg/m³", "allergen": "particulates"},
    "pm2_5":          {"label": "Fine particulates PM2.5", "group": "particles",
                       "unit": "μg/m³", "allergen": "particulates"},
}

#: The three maps the page offers, in its order, each made of the variables
#: of one or more groups.
CATEGORIES = (
    {"key": "allergens", "label": "Allergens", "groups": ("pollen",),
     "description": "Pollen of the six species the model covers, in grains/m³."},
    {"key": "weather", "label": "Humidity and temperature", "groups": ("weather",),
     "description": "Air temperature and relative humidity two metres above the ground."},
    {"key": "particles", "label": "Dust and particles", "groups": ("particles",),
     "description": "Saharan dust and particulate matter (PM10, PM2.5), in μg/m³."},
)

#: Scales for the variables that have no health levels: lower edges of
#: classes of equal width. A value below the first edge is the first class.
CLASS_SCALES = {
    "temperature_2m": {
        "name": "temperature_5c",
        "source": "Classes of 5 °C. No allergy threshold is published for air "
                  "temperature, so no level is named.",
        "edges": (0, 5, 10, 15, 20, 25, 30, 35, 40),
    },
    "relative_humidity_2m": {
        "name": "humidity_10pct",
        "source": "Classes of 10 percentage points. No allergy threshold is published "
                  "for relative humidity, so no level is named.",
        "edges": (20, 30, 40, 50, 60, 70, 80, 90),
    },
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
    "Air temperature and relative humidity: weather forecast models via Open-Meteo, "
    "sampled at the centre of every cell and corrected to its elevation.",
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
    """The scale a variable is coloured on.

    Args:
        variable: A key of `VARIABLES`.

    Returns:
        ``{"name", "kind", "source", "edges", "levels"}``. For an allergen
        or a particulate, `kind` is "levels": `edges` are the lower bounds
        of the published low / moderate / high / very high bands and
        `levels` the five level names, "none" first. For a weather variable
        `kind` is "classes": `edges` are the lower bounds of classes of
        equal width and `levels` is None, because no level is published.

    Examples:
        >>> scale_for("grass_pollen")["edges"]
        [1, 5, 20, 200]
        >>> scale_for("temperature_2m")["kind"], scale_for("temperature_2m")["levels"]
        ('classes', None)
    """
    if variable in CLASS_SCALES:
        scale = CLASS_SCALES[variable]
        return {
            "name": scale["name"],
            "kind": "classes",
            "source": scale["source"],
            "edges": list(scale["edges"]),
            "levels": None,
        }
    name = VARIABLE_SCALES[variable]
    return {
        "name": name,
        "kind": "levels",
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
        ``{"index": 0-4, "name": ...}``, or None for a missing value and for
        a variable that has no published levels (the weather).

    Examples:
        >>> level_of("olive_pollen", 20)
        {'index': 2, 'name': 'moderate'}
        >>> level_of("temperature_2m", 31) is None
        True
    """
    if value is None or variable in CLASS_SCALES:
        return None
    number = float(value)   # a numpy float32 NaN is not a `float` instance
    if math.isnan(number):
        return None
    index = band_index(number, SCALES[VARIABLE_SCALES[variable]])
    return {"index": index, "name": LEVEL_NAMES[index]}


def category_of(variable: str) -> str:
    """The map category a variable belongs to.

    Examples:
        >>> category_of("olive_pollen"), category_of("relative_humidity_2m"), category_of("dust")
        ('allergens', 'weather', 'particles')
    """
    group = VARIABLES[variable]["group"]
    return next(category["key"] for category in CATEGORIES if group in category["groups"])


def variable_catalogue() -> list:
    """Every variable with its label, unit, group, category, allergen key and scale."""
    return [
        {"key": key, **meta, "category": category_of(key), "scale": scale_for(key)}
        for key, meta in VARIABLES.items()
    ]


def category_catalogue() -> list:
    """The three map categories, each with the keys of its variables."""
    return [
        {"key": category["key"], "label": category["label"],
         "description": category["description"],
         "variables": [key for key in VARIABLES if category_of(key) == category["key"]]}
        for category in CATEGORIES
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

def definition_payload(grid: dict, availability: dict, timezone_name: str,
                       region_index=None) -> dict:
    """What the page loads first: the grid, the variables, what is stored.

    Args:
        grid: An ``env_grids`` document.
        availability: ``{variable: {"hourly": {...}, "daily": {...}}}`` with
            each inner dict holding ``first``, ``last`` and ``frames``.
        timezone_name: The calendar of the daily frames.
        region_index: The grid's `regions.RegionIndex`, or None when the
            grid has no prefecture layer.

    Returns:
        A JSON-ready dict (datetimes still as datetime objects). `regions`
        lists the prefectures in the order every frame's ``region_values``
        follow, or is None.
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
        "categories": category_catalogue(),
        "regions": regions.definition_block(region_index),
        "availability": availability,
        "daily_timezone": timezone_name,
        "daily_stats": list(DAILY_STATS),
        "match_window_hours": MATCH_WINDOW_HOURS,
        "note": ESTIMATE_NOTE,
        "sources": list(SOURCES),
    }


def region_values(values, region_index) -> dict | None:
    """A frame reduced to one mean and one maximum per prefecture.

    Args:
        values: The decoded frame.
        region_index: The grid's `regions.RegionIndex`, or None.

    Returns:
        ``{"mean": [...], "max": [...]}`` in prefecture order, or None
        without an index.
    """
    return region_index.reduce(values) if region_index is not None else None


def hourly_payload(doc: dict, variable: str, requested_at: datetime, now: datetime,
                   n_cells: int, region_index=None) -> dict:
    """One hourly frame as the page draws it.

    Args:
        doc: An ``env_grid_hourly`` document.
        variable: Its variable.
        requested_at: The hour that was asked for.
        now: Current instant, to label forecasts.
        n_cells: The grid's cell count.
        region_index: The grid's `regions.RegionIndex`, or None.

    Returns:
        A JSON-ready dict (datetimes still as datetime objects):
        ``values`` per cell and ``region_values`` per prefecture.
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
        "region_values": region_values(values, region_index),
    }


def daily_payload(doc: dict, variable: str, stat: str, now: datetime, n_cells: int,
                  region_index=None) -> dict:
    """One daily frame (the mean or the maximum of the day's hours).

    Args:
        doc: An ``env_grid_daily`` document.
        variable: Its variable.
        stat: ``"mean"`` or ``"max"``.
        now: Current instant, to label forecasts.
        n_cells: The grid's cell count.
        region_index: The grid's `regions.RegionIndex`, or None.

    Returns:
        A JSON-ready dict (datetimes still as datetime objects):
        ``values`` per cell and ``region_values`` per prefecture, both of
        the chosen statistic.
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
        "region_values": region_values(values, region_index),
    }


def point_payload(lat: float, lon: float, cell: dict | None, docs: dict,
                  requested_at: datetime, now: datetime, n_cells: int,
                  region_index=None) -> dict:
    """Every variable at one point, for the map's details panel.

    Args:
        lat: Latitude clicked.
        lon: Longitude clicked.
        cell: From `cell_at`, or None when the point is off the grid.
        docs: ``{variable: env_grid_hourly document or None}`` for the hour.
        requested_at: The hour asked for.
        now: Current instant.
        n_cells: The grid's cell count.
        region_index: The grid's `regions.RegionIndex`, or None.

    Returns:
        A JSON-ready dict: ``readings[variable]`` is ``{value, unit, level,
        timestamp, is_forecast}`` with `value` None when nothing is stored,
        and ``region`` names the prefecture holding most of the cell (None
        at sea, or without a prefecture layer).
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
    region = None
    if region_index is not None and cell is not None:
        position = region_index.region_of_cell(cell["index"])
        if position is not None:
            region = region_index.summary(position)
    return {
        "lat": lat,
        "lon": lon,
        "requested_at": requested_at,
        "cell": cell,
        "region": region,
        "nearest_city": nearest_city(lat, lon),
        "readings": readings,
        "note": ESTIMATE_NOTE,
    }


class DayRange:
    """Several days of one variable reduced to one frame, a day at a time.

    The map's "Past days" can show a range of days (Monday to Wednesday, a
    whole month) as one picture. Per cell:

    * ``mean`` is the mean of the days' daily means, over the days on which
      the cell has a value;
    * ``max`` is the highest of the days' daily maxima, which is the cell's
      highest hour in the whole range.

    Frames are added one by one, so a long range never has to be held in
    memory at once.
    """

    def __init__(self, n_cells: int):
        self.n_cells = n_cells
        self._total = np.zeros(n_cells, dtype=np.float64)
        self._count = np.zeros(n_cells, dtype=np.int32)
        self._highest = np.full(n_cells, np.nan, dtype=np.float32)
        self.days: list = []
        self.is_forecast = False
        self.hours = 0
        self.fetched_at = None
        self.timezone = None

    def add(self, doc: dict) -> None:
        """Take in one ``env_grid_daily`` document."""
        encoding = doc.get("encoding", ENCODING)
        mean = decode_values(doc["mean"], self.n_cells, encoding)
        valid = ~np.isnan(mean)
        self._total[valid] += mean[valid]
        self._count[valid] += 1
        self._highest = np.fmax(self._highest, decode_values(doc["max"], self.n_cells, encoding))
        self.days.append(doc["date"])
        self.is_forecast = self.is_forecast or bool(doc.get("is_forecast"))
        self.hours += int(doc.get("hours") or 0)
        self.timezone = self.timezone or doc.get("timezone")
        fetched = doc.get("fetched_at")
        if fetched is not None and (self.fetched_at is None or fetched > self.fetched_at):
            self.fetched_at = fetched

    def values(self, stat: str) -> np.ndarray:
        """The reduced frame: ``"mean"`` or ``"max"``, NaN where no day had a value."""
        if stat == "max":
            return self._highest
        with np.errstate(invalid="ignore", divide="ignore"):
            mean = np.where(self._count > 0, self._total / np.maximum(self._count, 1), np.nan)
        return mean.astype(np.float32)


def days_in_range(first: str, last: str) -> int:
    """How many days a range of ``YYYY-MM-DD`` dates covers, both ends included."""
    return (datetime.fromisoformat(last) - datetime.fromisoformat(first)).days + 1


def _range_days(combined, first: str, last: str) -> dict:
    """How much of an asked-for range is stored."""
    asked = days_in_range(first, last)
    stored = sorted(combined.days) if combined is not None else []
    return {"asked": asked, "stored": len(stored), "missing": asked - len(stored),
            "first_stored": stored[0] if stored else None,
            "last_stored": stored[-1] if stored else None}


def range_payload(combined: DayRange, variable: str, stat: str, grid_id: str,
                  first: str, last: str, region_index=None) -> dict:
    """One frame for a range of days (the form `daily_payload` has for one day).

    Args:
        combined: The days of the range that are stored, reduced.
        variable: Their variable.
        stat: ``"mean"`` (the mean of the daily means) or ``"max"`` (the
            highest daily maximum).
        grid_id: The grid's id.
        first: First day asked for, ``YYYY-MM-DD``.
        last: Last day asked for.
        region_index: The grid's `regions.RegionIndex`, or None.

    Returns:
        A JSON-ready dict: as a daily frame, with ``date`` the first day,
        ``to`` the last, and ``days`` saying how many of the days asked for
        are stored (a day the collector missed is left out of the mean, and
        the page says so).
    """
    values = combined.values(stat)
    return {
        "grid_id": grid_id,
        "variable": variable,
        "unit": VARIABLES[variable]["unit"],
        "date": first,
        "to": last,
        "days": _range_days(combined, first, last),
        "timezone": combined.timezone,
        "day_start": None,
        "stat": stat,
        "hours": combined.hours,
        "is_forecast": combined.is_forecast,
        "fetched_at": combined.fetched_at,
        "coverage": round(float((~np.isnan(values)).mean()), 4) if values.size else None,
        "scale": scale_for(variable),
        "values": values_to_json(values),
        "region_values": region_values(values, region_index),
    }


def region_range_payload(region_index, position: int, combined: dict, first: str, last: str) -> dict:
    """Every variable over one prefecture, for a range of days.

    The range form of `region_payload`'s daily form: every variable's mean
    over the days of the range, reduced over the prefecture; its ``max`` is
    the highest such mean among the prefecture's cells.

    Args:
        region_index: The grid's `regions.RegionIndex`.
        position: The prefecture's index.
        combined: ``{variable: DayRange}`` for the variables with at least
            one stored day in the range.
        first: First day asked for, ``YYYY-MM-DD``.
        last: Last day asked for.

    Returns:
        A JSON-ready dict shaped like the daily form, with ``to`` and
        ``days`` added to the payload and to every reading.
    """
    readings = {}
    for variable in VARIABLES:
        days = combined.get(variable)
        reading = {"mean": None, "max": None, "cells": 0, "unit": VARIABLES[variable]["unit"],
                   "level": None, "is_forecast": None, "date": None, "to": None,
                   "days": _range_days(days, first, last)["stored"]}
        if days is not None:
            figures = region_index.reduce_one(days.values("mean"), position)
            reading.update(figures)
            if figures["mean"] is not None:
                reading["level"] = level_of(variable, figures["mean"])
                reading["date"], reading["to"] = first, last
                reading["is_forecast"] = days.is_forecast
        readings[variable] = reading
    return {
        "region": {**region_index.summary(position),
                   "label": region_index.regions[position].get("label"),
                   "area_km2": region_index.regions[position].get("area_km2"),
                   "cells": len(region_index.regions[position]["cells"])},
        "kind": "daily",
        "readings": readings,
        "note": regions.NOTE,
        "date": first,
        "to": last,
        "days": {"asked": days_in_range(first, last),
                 "stored": max((r["days"] for r in readings.values()), default=0)},
        "stat": "mean",
    }


def region_payload(region_index, position: int, docs: dict, n_cells: int, now: datetime,
                   requested_at: datetime | None = None, day: str | None = None) -> dict:
    """Every variable over one prefecture, for the map's details panel.

    The hourly form (``requested_at``) reads the hour's frames; the daily
    form (``day``) reads the day's frames and reduces the daily mean of every
    cell, so its ``max`` is the highest daily mean among the cells, not the
    day's peak hour.

    Args:
        region_index: The grid's `regions.RegionIndex`.
        position: The prefecture's index.
        docs: ``{variable: frame document}``: ``env_grid_hourly`` documents
            for the hourly form, ``env_grid_daily`` ones for the daily form.
        n_cells: The grid's cell count.
        now: Current instant, to label forecasts.
        requested_at: The hour asked for (hourly form).
        day: The local day asked for, ``YYYY-MM-DD`` (daily form).

    Returns:
        A JSON-ready dict: ``readings[variable]`` is ``{mean, max, cells,
        unit, level, timestamp | date, is_forecast}``; `level` is the level
        of the mean.
    """
    daily = day is not None
    readings = {}
    for variable in VARIABLES:
        doc = docs.get(variable)
        reading = {"mean": None, "max": None, "cells": 0, "unit": VARIABLES[variable]["unit"],
                   "level": None, "is_forecast": None}
        reading["date" if daily else "timestamp"] = None
        if doc is not None:
            blob = doc["mean"] if daily else doc["values"]
            values = decode_values(blob, n_cells, doc.get("encoding", ENCODING))
            figures = region_index.reduce_one(values, position)
            reading.update(figures)
            if figures["mean"] is not None:
                reading["level"] = level_of(variable, figures["mean"])
                if daily:
                    reading["date"] = doc["date"]
                    reading["is_forecast"] = bool(doc.get("is_forecast"))
                else:
                    stamp = as_utc(doc["timestamp"])
                    reading["timestamp"] = stamp
                    reading["is_forecast"] = stamp > now
        readings[variable] = reading
    payload = {
        "region": {**region_index.summary(position),
                   "label": region_index.regions[position].get("label"),
                   "area_km2": region_index.regions[position].get("area_km2"),
                   "cells": len(region_index.regions[position]["cells"])},
        "kind": "daily" if daily else "hourly",
        "readings": readings,
        "note": regions.NOTE,
    }
    if daily:
        payload["date"] = day
        payload["stat"] = "mean"
    else:
        payload["requested_at"] = requested_at
    return payload
