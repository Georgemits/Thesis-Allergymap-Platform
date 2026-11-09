"""What the measuring-stations layer reads: observations at the fixed
monitoring stations, matched to the grid frame of the same hour.

The collector (``data_collection/station_fetcher.py`` / ``station_store.py``)
keeps one document per station (``env_stations``: provider, name, position,
the cell of the Greece grid that contains it) and one per station and UTC hour
(``env_station_obs``: the hourly mean of every variable the station measured
that hour). This module turns those documents into what the map and the
evaluation need: a station as the API publishes it, the observation that
stands for a requested hour, the model value of the station's grid cell, and
the agreement statistics between measured and modelled values. It is pure (no
Flask, no MongoDB): the route fetches documents and passes them in.

Three decisions worth knowing:

* **An observation stands for an hour the way a frame does.** The value shown
  for a requested hour is the latest observation at or before it, and never
  from more than `MATCH_WINDOW_HOURS` earlier -- the rule of the grid and of
  the city map (`grid_frames`, `map_snapshot`). Stations publish an hour's
  mean one or two hours after it ends, so the newest measurement usually
  carries the previous hour's stamp; the stamp is reported with the value.
* **The model value is the cell containing the station**, read from the hourly
  frame nearest to the observation's hour within the same window (the earlier
  frame when two are equally near; frames and observations are both on the
  hour). The frame's own timestamp goes out next to the value, so a borrowed
  hour is visible rather than silent.
* **A correlation coefficient needs `MIN_PAIRS` pairs.** Means, bias, MAE and
  RMSE are descriptive and are reported from the first pair, always with `n`
  beside them; Pearson's *r* from a handful of points reads as a finding, so
  it is withheld below ten pairs, as `statistics.MIN_SAMPLES` withholds the
  symptom correlations.

The evaluation also runs on **daily means** (`station_daily_means`,
`daily_cell_values`, `daily_pairs`, `daily_series`): hourly frames are kept
for about a month, daily ones for more than a year, so a comparison over
months has to be made day by day. A day is a Europe/Athens calendar day, the
one the collector's daily frames are means of, and a station's day counts
only with `MIN_HOURS_PER_DAY` hourly values, the rule the collector applies
to a cell (``MIN_VALID_HOURS_PER_DAY`` in ``data_collection/grid_store.py``).
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np

from ..utils.geo import haversine_km
from . import grid_frames
from .grid_frames import as_utc
from .statistics import pearson

STATIONS_COLLECTION = "env_stations"
OBS_COLLECTION = "env_station_obs"

#: How far back from the requested hour the observation standing for it may
#: come from, and how far from an observation's hour the frame it is compared
#: with may be. The same figure as `grid_frames.MATCH_WINDOW_HOURS`.
MATCH_WINDOW_HOURS = 3

#: A station further than this from a point is not "its" station.
NEAREST_STATION_KM = 30

#: Below this many (observation, model) pairs no correlation coefficient is
#: reported: with a handful of points r is whatever the extreme point says.
MIN_PAIRS = 10

#: Bounds and default of ``?hours=`` on one station's series: a day to 30 days.
SERIES_HOURS_MIN, SERIES_HOURS_DEFAULT, SERIES_HOURS_MAX = 24, 168, 720

#: Bounds and default of ``?days=`` on the evaluation. 180 days of hourly
#: observations from every station is the most one request may ask for.
EVALUATION_DAYS_MIN, EVALUATION_DAYS_DEFAULT, EVALUATION_DAYS_MAX = 1, 30, 180

#: What ``?resolution=`` on the evaluation may be; the first is the default.
RESOLUTIONS = ("hourly", "daily")

#: The upper bound of ``?days=`` for the daily evaluation: the six months of
#: daily frames the thesis compares, with some room.
EVALUATION_DAILY_DAYS_MAX = 200

#: The calendar of a "day" in the daily evaluation: the zone whose days the
#: collector's daily frames are means of (``LOCAL_TIMEZONE`` in
#: ``data_collection/grid_store.py``).
LOCAL_TIMEZONE = "Europe/Athens"

#: Hourly values a station needs within one local day for a daily mean. The
#: mirror of the collector's ``MIN_VALID_HOURS_PER_DAY``, so a measured day
#: and the modelled day it is compared with are held to the same rule.
MIN_HOURS_PER_DAY = 18

#: Decimals kept: values as the grid serves them, statistics to two places,
#: a coefficient to three.
VALUE_DECIMALS = grid_frames.VALUE_DECIMALS
STAT_DECIMALS = 2
R_DECIMALS = 3

#: What a ``?variable=`` may look like. It becomes a key into ``values``, so
#: no dots and nothing exotic.
VARIABLE_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,39}$")

#: Where the measurements come from, per provider; a provider not listed here
#: is described by its stations' own ``network`` text.
PROVIDER_SOURCES = {
    "openaq": ("Measurements: Greek national air-quality monitoring network (ΕΔΠΑΡ, Ministry of "
               "Environment and Energy), reported to the European Environment Agency and "
               "redistributed by OpenAQ (CC BY 4.0); hourly means."),
    "noa": "Measurements: National Observatory of Athens station network; hourly means.",
}

FALLBACK_SOURCE = "Measurements at fixed monitoring stations; hourly means."

NOTE = (
    "Measured values are hourly means at fixed reference monitoring stations, not model "
    "estimates. The model value beside each is the CAMS grid cell containing the station, "
    "from the hourly frame nearest to the measurement (within 3 hours)."
)

DAILY_NOTE = (
    "Measured values are daily means of the hourly means at fixed reference monitoring "
    "stations, over Europe/Athens calendar days with at least 18 hourly values. The model "
    "value beside each is the daily mean of the CAMS grid cell containing the station, for "
    "the same day."
)


# ---------------------------------------------------------------------------
# Stations
# ---------------------------------------------------------------------------

def station_position(doc: dict) -> tuple:
    """``(lat, lon)`` of a station document, from ``lat``/``lon`` or its GeoJSON point.

    Examples:
        >>> station_position({"location": {"type": "Point", "coordinates": [23.8, 38.0]}})
        (38.0, 23.8)
    """
    lat, lon = doc.get("lat"), doc.get("lon")
    if lat is None or lon is None:
        coordinates = (doc.get("location") or {}).get("coordinates") or (None, None)
        lon, lat = coordinates[0], coordinates[1]
    return lat, lon


def station_cell(doc: dict, grid_id: str | None) -> int | None:
    """The station's cell index on the grid `grid_id`, or None.

    None when the station lies outside the grid, when its cell was computed
    on another grid, or when there is no grid at all.

    Examples:
        >>> station_cell({"grid": {"grid_id": "g", "cell_index": 12}}, "g")
        12
        >>> station_cell({"grid": {"grid_id": "old", "cell_index": 12}}, "g") is None
        True
    """
    grid = doc.get("grid") or {}
    if grid_id is None or grid.get("grid_id") != grid_id:
        return None
    return grid.get("cell_index")


def station_payload(doc: dict) -> dict:
    """A station's metadata as the API publishes it.

    Args:
        doc: An ``env_stations`` document.

    Returns:
        A JSON-ready dict (datetimes still as datetime objects): ``id``,
        ``provider``, ``name``, ``network``, ``lat``, ``lon``,
        ``elevation_m``, ``variables``, ``is_monitor``, ``grid_id`` and
        ``cell_index`` (both None outside the grid), ``first_seen``,
        ``last_seen``.
    """
    lat, lon = station_position(doc)
    grid = doc.get("grid") or {}
    return {
        "id": doc["_id"],
        "provider": doc.get("provider"),
        "name": doc.get("name"),
        "network": doc.get("network"),
        "lat": lat,
        "lon": lon,
        "elevation_m": doc.get("elevation_m"),
        "variables": list(doc.get("variables") or []),
        "is_monitor": doc.get("is_monitor"),
        "grid_id": grid.get("grid_id"),
        "cell_index": grid.get("cell_index"),
        "first_seen": doc.get("first_seen"),
        "last_seen": doc.get("last_seen"),
    }


def units_for(doc: dict, variable: str) -> str | None:
    """The units a station reports a variable in.

    The sensor's own units when the station lists a sensor for the variable,
    else the grid's unit for it, else None.

    Examples:
        >>> units_for({"sensors": [{"sensor_id": 1, "variable": "pm10", "units": "µg/m³"}]}, "pm10")
        'µg/m³'
        >>> units_for({}, "pm2_5")
        'μg/m³'
    """
    for sensor in doc.get("sensors") or []:
        if sensor.get("variable") == variable and sensor.get("units"):
            return sensor["units"]
    if variable in grid_frames.VARIABLES:
        return grid_frames.VARIABLES[variable]["unit"]
    return None


def variables_with_stations(stations) -> list:
    """The distinct variables any of the stations measures, sorted.

    Examples:
        >>> variables_with_stations([{"variables": ["pm10"]}, {"variables": ["pm2_5", "pm10"]}])
        ['pm10', 'pm2_5']
    """
    found = set()
    for doc in stations:
        found.update(doc.get("variables") or [])
    return sorted(found)


def stations_measuring(stations, variable: str) -> list:
    """The station documents that list `variable` among what they measure."""
    return [doc for doc in stations if variable in (doc.get("variables") or [])]


def source_for(stations) -> str:
    """One sentence on where the measurements come from, for the providers present.

    Examples:
        >>> source_for([{"provider": "openaq"}, {"provider": "openaq"}]).startswith("Measurements:")
        True
        >>> source_for([])
        'Measurements at fixed monitoring stations; hourly means.'
    """
    texts = []
    for doc in stations:
        text = PROVIDER_SOURCES.get(doc.get("provider")) or doc.get("network")
        if text and text not in texts:
            texts.append(text)
    return " ".join(texts) if texts else FALLBACK_SOURCE


# ---------------------------------------------------------------------------
# Observations
# ---------------------------------------------------------------------------

def observation_value(obs: dict, variable: str) -> float | None:
    """The stored value of one variable in an observation, or None.

    Examples:
        >>> observation_value({"values": {"pm10": 31.0}}, "pm10")
        31.0
        >>> observation_value({"values": {"pm10": 31.0}}, "pm2_5") is None
        True
    """
    value = (obs.get("values") or {}).get(variable)
    if value is None:
        return None
    number = float(value)
    return None if math.isnan(number) else number


def observation_at(observations, at: datetime, window_hours: int = MATCH_WINDOW_HOURS) -> dict | None:
    """The observation that stands for the hour `at`.

    Args:
        observations: Documents of one station (any order; a cursor works).
        at: The hour asked for, aware UTC.
        window_hours: How far back the observation may come from.

    Returns:
        The latest document with ``at - window <= timestamp <= at``, or None.
    """
    earliest = at - timedelta(hours=window_hours)
    best = None
    for doc in observations:
        stamp = as_utc(doc["timestamp"])
        if earliest <= stamp <= at and (best is None or stamp > as_utc(best["timestamp"])):
            best = doc
    return best


def latest_per_station(observations) -> dict:
    """``{station_id: newest document}`` over observations of many stations.

    Args:
        observations: Documents in any order (a cursor works).

    Returns:
        For each station, the document with the greatest timestamp.
    """
    latest = {}
    for doc in observations:
        current = latest.get(doc["station_id"])
        if current is None or as_utc(doc["timestamp"]) > as_utc(current["timestamp"]):
            latest[doc["station_id"]] = doc
    return latest


def round_value(value) -> float | None:
    """A value as the API serves it: one decimal, None for None or NaN.

    Examples:
        >>> round_value(np.float32(31.26)), round_value(float("nan")), round_value(None)
        (31.3, None, None)
    """
    if value is None:
        return None
    number = float(value)
    if math.isnan(number):
        return None
    return round(number, VALUE_DECIMALS)


def level_of(variable: str, value) -> dict | None:
    """The band of a value on the grid's scale for the variable, or None.

    None for a missing value and for a variable the grid has no scale for.

    Examples:
        >>> level_of("pm10", 31.0)
        {'index': 1, 'name': 'low'}
        >>> level_of("relative_humidity_2m", 60.0) is None
        True
    """
    if variable not in grid_frames.VARIABLES:
        return None
    return grid_frames.level_of(variable, value)


def scale_for(variable: str) -> dict | None:
    """The grid's colour scale for the variable, or None for a variable it has none for."""
    if variable not in grid_frames.VARIABLES:
        return None
    return grid_frames.scale_for(variable)


# ---------------------------------------------------------------------------
# Frames
# ---------------------------------------------------------------------------

def frame_values(doc: dict, n_cells: int) -> np.ndarray:
    """Decode one ``env_grid_hourly`` document (see `grid_frames.decode_values`)."""
    return grid_frames.decode_values(doc["values"], n_cells, doc.get("encoding", grid_frames.ENCODING))


def cell_value(values, cell_index) -> float | None:
    """The value of one cell in a decoded frame, or None.

    None for a missing cell index, an index outside the frame and a NaN cell.

    Examples:
        >>> cell_value(np.array([1.5, float("nan")], dtype="<f4"), 0)
        1.5
        >>> cell_value(np.array([1.5, float("nan")], dtype="<f4"), 1) is None
        True
        >>> cell_value(np.array([1.5], dtype="<f4"), 7) is None
        True
    """
    if cell_index is None or cell_index < 0 or cell_index >= len(values):
        return None
    number = float(values[cell_index])
    return None if math.isnan(number) else number


def frame_value(doc: dict, cell_index, n_cells: int) -> float | None:
    """The value of one cell in one frame document (decode and pick)."""
    return cell_value(frame_values(doc, n_cells), cell_index)


def cell_values_by_hour(frames, n_cells: int, cell_indices) -> dict:
    """The values of a few cells in every frame, decoding each frame once.

    Args:
        frames: ``env_grid_hourly`` documents (a cursor works).
        n_cells: The grid's cell count.
        cell_indices: The cells wanted (the stations' cells).

    Returns:
        ``{timestamp (aware UTC): {cell_index: value or None}}``.
    """
    wanted = [index for index in set(cell_indices) if index is not None]
    result = {}
    for doc in frames:
        values = frame_values(doc, n_cells)
        result[as_utc(doc["timestamp"])] = {index: cell_value(values, index) for index in wanted}
    return result


def nearest_frame_time(times, at: datetime, window_hours: int = MATCH_WINDOW_HOURS) -> datetime | None:
    """The frame hour nearest to `at` within the window, the earlier one on a tie.

    Frames and observations are on the hour, so the candidates are `at`'s
    hour and the hours around it, probed nearest first.

    Args:
        times: The frame timestamps available (aware UTC; a dict's keys work).
        at: The observation's hour, aware UTC.
        window_hours: The furthest hour that may stand in.

    Returns:
        One of `times`, or None when none lies within the window.

    Examples:
        >>> from datetime import timezone
        >>> noon = datetime(2026, 11, 9, 12, tzinfo=timezone.utc)
        >>> have = {noon - timedelta(hours=1), noon + timedelta(hours=1)}
        >>> nearest_frame_time(have, noon).hour
        11
        >>> nearest_frame_time(have, noon + timedelta(hours=5)) is None
        True
    """
    available = times if isinstance(times, (set, frozenset, dict)) else set(times)
    hour = at.replace(minute=0, second=0, microsecond=0)
    for offset in range(window_hours + 1):
        for candidate in (hour - timedelta(hours=offset), hour + timedelta(hours=offset)):
            if candidate in available:
                return candidate
    return None


# ---------------------------------------------------------------------------
# Days
# ---------------------------------------------------------------------------

def local_day(stamp: datetime, tz_name: str = LOCAL_TIMEZONE) -> str:
    """The local calendar day an instant falls in, as ``YYYY-MM-DD``.

    Args:
        stamp: An instant (naive values are read as UTC, as pymongo returns them).
        tz_name: IANA zone of the calendar.

    Examples:
        Greece is two hours ahead of UTC in winter and three in summer, so
        the local day starts at 22:00 or 21:00 UTC of the day before:

        >>> local_day(datetime(2026, 11, 8, 21, 30, tzinfo=timezone.utc))
        '2026-11-08'
        >>> local_day(datetime(2026, 11, 8, 22, 0, tzinfo=timezone.utc))
        '2026-11-09'
        >>> local_day(datetime(2026, 7, 14, 21, 30))
        '2026-07-15'
    """
    return as_utc(stamp).astimezone(ZoneInfo(tz_name)).date().isoformat()


def local_day_start(day: date, tz_name: str = LOCAL_TIMEZONE) -> datetime:
    """The instant a local calendar day starts, in UTC.

    Examples:
        >>> local_day_start(date(2026, 11, 9)).isoformat()
        '2026-11-08T22:00:00+00:00'
        >>> local_day_start(date(2026, 7, 15)).isoformat()
        '2026-07-14T21:00:00+00:00'
    """
    return datetime(day.year, day.month, day.day, tzinfo=ZoneInfo(tz_name)).astimezone(timezone.utc)


def daily_window(now: datetime, days: int, tz_name: str = LOCAL_TIMEZONE) -> tuple:
    """The last `days` complete local days: ``(first day, last day)``, both included.

    The last day is yesterday; today is still being measured.

    Args:
        now: Current instant (aware).
        days: How many days the window spans.
        tz_name: IANA zone of the calendar.

    Examples:
        At 23:30 UTC on 8 November it is already the 9th in Athens:

        >>> late = datetime(2026, 11, 8, 23, 30, tzinfo=timezone.utc)
        >>> [day.isoformat() for day in daily_window(late, 3)]
        ['2026-11-06', '2026-11-08']
        >>> [day.isoformat() for day in daily_window(late, 1)]
        ['2026-11-08', '2026-11-08']
    """
    last = as_utc(now).astimezone(ZoneInfo(tz_name)).date() - timedelta(days=1)
    return last - timedelta(days=days - 1), last


def daily_window_bounds(first_day: date, last_day: date, tz_name: str = LOCAL_TIMEZONE) -> tuple:
    """The UTC instants a window of local days spans: ``(start, end)``, end excluded.

    Examples:
        The 25th of October 2026 is the day the clocks go back, 25 hours long:

        >>> start, end = daily_window_bounds(date(2026, 10, 25), date(2026, 10, 25))
        >>> start.isoformat(), end.isoformat()
        ('2026-10-24T21:00:00+00:00', '2026-10-25T22:00:00+00:00')
    """
    return local_day_start(first_day, tz_name), local_day_start(last_day + timedelta(days=1), tz_name)


def station_daily_means(observations, variable: str, min_hours: int = MIN_HOURS_PER_DAY,
                        tz_name: str = LOCAL_TIMEZONE) -> dict:
    """Each station's daily mean of one variable, from its hourly observations.

    One pass over the documents, keeping a sum and a count per station and
    local day (there is one document per station and UTC hour, so the count
    is the number of hours measured). A missing or NaN value is not an hour.

    Args:
        observations: ``env_station_obs`` documents of any stations, in any
            order (a cursor works).
        variable: The variable averaged.
        min_hours: Hourly values a day needs to count.
        tz_name: IANA zone whose calendar days are used.

    Returns:
        ``{station_id: {"YYYY-MM-DD": mean}}``; a day with fewer than
        `min_hours` values is absent, and so is a station without any day.

    Examples:
        >>> start = local_day_start(date(2026, 11, 8))
        >>> hours = [{"station_id": "a", "timestamp": start + timedelta(hours=h),
        ...           "values": {"pm10": 10.0 + h}} for h in range(24)]
        >>> station_daily_means(hours, "pm10")
        {'a': {'2026-11-08': 21.5}}
        >>> station_daily_means(hours[:17], "pm10")
        {}
        >>> station_daily_means(hours[:17], "pm10", min_hours=17)
        {'a': {'2026-11-08': 18.0}}
    """
    zone = ZoneInfo(tz_name)
    day_of = {}       # the stations share their hours: convert each stamp once
    totals = {}
    for doc in observations:
        value = observation_value(doc, variable)
        if value is None:
            continue
        stamp = doc["timestamp"]
        day = day_of.get(stamp)
        if day is None:
            day = day_of[stamp] = as_utc(stamp).astimezone(zone).date().isoformat()
        entry = totals.setdefault((doc["station_id"], day), [0.0, 0])
        entry[0] += value
        entry[1] += 1
    means = {}
    for (station_id, day), (total, count) in totals.items():
        if count >= min_hours:
            means.setdefault(station_id, {})[day] = total / count
    return means


def daily_frame_values(doc: dict, n_cells: int, stat: str = "mean") -> np.ndarray:
    """Decode one statistic of an ``env_grid_daily`` document (see `grid_frames.decode_values`)."""
    return grid_frames.decode_values(doc[stat], n_cells, doc.get("encoding", grid_frames.ENCODING))


def daily_cell_values(frames, n_cells: int, cell_indices) -> dict:
    """The daily means of a few cells in every daily frame, decoding each frame once.

    Args:
        frames: ``env_grid_daily`` documents (a cursor works).
        n_cells: The grid's cell count.
        cell_indices: The cells wanted (the stations' cells).

    Returns:
        ``{"YYYY-MM-DD": {cell_index: value or None}}``.
    """
    wanted = [index for index in set(cell_indices) if index is not None]
    result = {}
    for doc in frames:
        values = daily_frame_values(doc, n_cells)
        result[doc["date"]] = {index: cell_value(values, index) for index in wanted}
    return result


def daily_pairs(means: dict, cells: dict, frames: dict) -> dict:
    """Pair every station-day that has a measured mean with its cell's modelled mean.

    Args:
        means: From `station_daily_means`.
        cells: ``{station_id: cell index or None}`` on the current grid.
        frames: From `daily_cell_values`.

    Returns:
        ``{station_id: [(day, observed, modelled)]}``, days in order; a
        station without a cell, a day without a frame and a cell without a
        value that day make no pair, and a station without any is absent.

    Examples:
        >>> means = {"a": {"2026-11-08": 25.0, "2026-11-07": 15.0}, "b": {"2026-11-08": 50.0}}
        >>> frames = {"2026-11-08": {0: 28.0}, "2026-11-07": {0: None}}
        >>> daily_pairs(means, {"a": 0, "b": None}, frames)
        {'a': [('2026-11-08', 25.0, 28.0)]}
    """
    pairs = {}
    for station_id, days in means.items():
        cell = cells.get(station_id)
        if cell is None:
            continue
        for day in sorted(days):
            model = (frames.get(day) or {}).get(cell)
            if model is not None:
                pairs.setdefault(station_id, []).append((day, days[day], model))
    return pairs


def daily_series(pairs: dict) -> list:
    """The across-stations mean of measured and modelled values, day by day.

    Args:
        pairs: From `daily_pairs`.

    Returns:
        ``[{"date", "n", "mean_obs", "mean_model"}]``, oldest first, one entry
        per day with at least one pair; `n` is the number of stations paired
        that day and the means are rounded to two decimals.

    Examples:
        >>> daily_series({"a": [("2026-11-07", 15.0, 12.0), ("2026-11-08", 25.0, 28.0)],
        ...               "b": [("2026-11-08", 50.0, 45.0)]})  # doctest: +NORMALIZE_WHITESPACE
        [{'date': '2026-11-07', 'n': 1, 'mean_obs': 15.0, 'mean_model': 12.0},
         {'date': '2026-11-08', 'n': 2, 'mean_obs': 37.5, 'mean_model': 36.5}]
    """
    by_day = {}
    for station_pairs in pairs.values():
        for day, observed, modelled in station_pairs:
            entry = by_day.setdefault(day, [0, 0.0, 0.0])
            entry[0] += 1
            entry[1] += float(observed)
            entry[2] += float(modelled)
    return [{"date": day, "n": n, "mean_obs": round(observed / n, STAT_DECIMALS),
             "mean_model": round(modelled / n, STAT_DECIMALS)}
            for day, (n, observed, modelled) in sorted(by_day.items())]


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------

def _empty_stats() -> dict:
    return {"n": 0, "mean_obs": None, "mean_model": None, "bias": None,
            "mae": None, "rmse": None, "r": None}


def evaluation_stats(pairs) -> dict:
    """How well the model's cell values agree with the measurements.

    Args:
        pairs: ``(observed, modelled)`` pairs for the same station and hour
            (or the same station and day, for the daily evaluation).

    Returns:
        ``{"n", "mean_obs", "mean_model", "bias", "mae", "rmse", "r"}``:
        `bias` is the mean of ``model - obs`` (positive when the model reads
        high), `mae` the mean absolute difference, `rmse` the root mean
        square difference, all rounded to two decimals; `r` is Pearson's
        coefficient to three decimals, None below `MIN_PAIRS` pairs or when
        either side has no variance. Everything is None for no pairs.

    Examples:
        >>> stats = evaluation_stats([(10, 12), (20, 18), (30, 33)])
        >>> stats["n"], stats["mean_obs"], stats["mean_model"], stats["bias"]
        (3, 20.0, 21.0, 1.0)
        >>> stats["mae"], stats["rmse"], stats["r"]
        (2.33, 2.38, None)
        >>> evaluation_stats([(x, 2 * x + 1) for x in range(10)])["r"]
        1.0
        >>> evaluation_stats([])["n"]
        0
    """
    observed, modelled = [], []
    for obs, model in pairs:
        observed.append(float(obs))
        modelled.append(float(model))
    n = len(observed)
    if n == 0:
        return _empty_stats()
    differences = [m - o for o, m in zip(observed, modelled)]
    r = pearson(observed, modelled) if n >= MIN_PAIRS else None
    return {
        "n": n,
        "mean_obs": round(sum(observed) / n, STAT_DECIMALS),
        "mean_model": round(sum(modelled) / n, STAT_DECIMALS),
        "bias": round(sum(differences) / n, STAT_DECIMALS),
        "mae": round(sum(abs(d) for d in differences) / n, STAT_DECIMALS),
        "rmse": round(math.sqrt(sum(d * d for d in differences) / n), STAT_DECIMALS),
        "r": None if r is None else round(r, R_DECIMALS),
    }


# ---------------------------------------------------------------------------
# Geography
# ---------------------------------------------------------------------------

def nearest_station(stations, lat: float, lon: float, max_km: float = NEAREST_STATION_KM):
    """The station nearest to a point, if one lies within `max_km`.

    Args:
        stations: ``env_stations`` documents.
        lat: Latitude of the point.
        lon: Longitude of the point.
        max_km: Beyond this distance no station counts as nearby.

    Returns:
        ``(document, distance_km)`` with the distance rounded to one decimal,
        or None.

    Examples:
        >>> athens = {"_id": "a", "lat": 37.98, "lon": 23.73}
        >>> patras = {"_id": "p", "lat": 38.25, "lon": 21.73}
        >>> nearest_station([athens, patras], 38.0, 23.8)[0]["_id"]
        'a'
        >>> nearest_station([athens, patras], 39.6, 22.4) is None
        True
    """
    best, best_km = None, None
    for doc in stations:
        slat, slon = station_position(doc)
        if slat is None or slon is None:
            continue
        km = haversine_km(lat, lon, slat, slon)
        if km <= max_km and (best_km is None or km < best_km):
            best, best_km = doc, km
    if best is None:
        return None
    return best, round(best_km, 1)


# ---------------------------------------------------------------------------
# Payloads
# ---------------------------------------------------------------------------

def model_reading(variable: str, value, frame_at: datetime | None) -> dict | None:
    """The model's value for a station: ``{"value", "level", "frame_at"}``, or None.

    None when there is no frame within the window or the station's cell holds
    no value in it.
    """
    rounded = round_value(value)
    if rounded is None or frame_at is None:
        return None
    return {"value": rounded, "level": level_of(variable, value), "frame_at": frame_at}


def measurement_entry(station: dict, variable: str, value, observed_at: datetime,
                      model: dict | None) -> dict:
    """One station in the listing: its measurement at the hour and the model's value.

    Args:
        station: An ``env_stations`` document.
        variable: The variable listed.
        value: The measured value.
        observed_at: The hour the measurement is the mean of (aware UTC).
        model: From `model_reading`, or None.

    Returns:
        A JSON-ready dict (datetimes still as datetime objects).
    """
    lat, lon = station_position(station)
    return {
        "id": station["_id"],
        "name": station.get("name"),
        "network": station.get("network"),
        "lat": lat,
        "lon": lon,
        "value": round_value(value),
        "units": units_for(station, variable),
        "observed_at": observed_at,
        "level": level_of(variable, value),
        "model": model,
        "cell_index": (station.get("grid") or {}).get("cell_index"),
    }


def listing_payload(variable: str, at: datetime, entries: list, stations) -> dict:
    """The stations layer for one hour.

    Args:
        variable: The variable asked for.
        at: The hour asked for.
        entries: From `measurement_entry`, one per station with a measurement.
        stations: The station documents that measure the variable (for the
            units and the source text).

    Returns:
        A JSON-ready dict (datetimes still as datetime objects).
    """
    measuring = list(stations)
    return {
        "variable": variable,
        "at": at,
        "window_hours": MATCH_WINDOW_HOURS,
        "units": units_for(measuring[0], variable) if measuring else None,
        "scale": scale_for(variable),
        "stations": entries,
        "count": len(entries),
        "source": source_for(measuring),
        "note": NOTE,
    }


def series_hours(end: datetime, hours: int) -> list:
    """The `hours` hourly instants ending at `end`, oldest first.

    Examples:
        >>> from datetime import timezone
        >>> end = datetime(2026, 11, 9, 12, tzinfo=timezone.utc)
        >>> [t.hour for t in series_hours(end, 3)]
        [10, 11, 12]
    """
    return [end - timedelta(hours=hours - 1 - index) for index in range(hours)]


def series_payload(station: dict, variable: str, hours: int, start: datetime, end: datetime,
                   series: list) -> dict:
    """One station's metadata with its hourly measured and modelled series.

    Args:
        station: An ``env_stations`` document.
        variable: The variable of the series.
        hours: How many hours the series spans.
        start: The first hour of the series.
        end: The last hour of the series.
        series: ``[{"t", "obs", "model"}]``, oldest first.

    Returns:
        A JSON-ready dict (datetimes still as datetime objects); `count` is
        the number of hours with a measurement.
    """
    return {
        **station_payload(station),
        "variable": variable,
        "units": units_for(station, variable),
        "scale": scale_for(variable),
        "hours": hours,
        "from": start,
        "to": end,
        "window_hours": MATCH_WINDOW_HOURS,
        "series": series,
        "count": sum(1 for point in series if point["obs"] is not None),
        "source": source_for([station]),
        "note": NOTE,
    }


def evaluation_payload(variable: str, days: int, start, end, rows: list, overall: dict,
                       pairs: int, stations, resolution: str = "hourly",
                       series: list | None = None) -> dict:
    """Measured against modelled over the last days, per station and overall.

    Args:
        variable: The variable evaluated.
        days: How many days the window spans.
        start: The first hour of the window; for the daily resolution its
            first local day (``YYYY-MM-DD``).
        end: The last hour of the window; for the daily resolution its last
            local day.
        rows: One ``{"id", "name", **stats}`` per station that measures the
            variable, the ones without a pair included.
        overall: `evaluation_stats` over every pair.
        pairs: How many (station, hour) -- or (station, day) -- pairs had
            both values.
        stations: The station documents that measure the variable.
        resolution: ``"hourly"`` or ``"daily"``.
        series: From `daily_series`, for the daily resolution.

    Returns:
        A JSON-ready dict (datetimes still as datetime objects).
        `stations_listed` counts the stations measuring the variable and
        `stations_with_pairs` those with at least one pair, so a caller that
        drops the empty rows (`without_empty_rows`) hides nothing. The hourly
        payload carries `window_hours`; the daily one `timezone`,
        `min_hours_per_day` and `series` instead.
    """
    daily = resolution == "daily"
    payload = {
        "variable": variable,
        "resolution": resolution,
        "days": days,
        "from": start,
        "to": end,
    }
    if daily:
        payload.update({"timezone": LOCAL_TIMEZONE, "min_hours_per_day": MIN_HOURS_PER_DAY})
    else:
        payload["window_hours"] = MATCH_WINDOW_HOURS
    payload.update({
        "min_pairs": MIN_PAIRS,
        "stations": rows,
        "stations_listed": len(rows),
        "stations_with_pairs": sum(1 for row in rows if row["n"] > 0),
        "overall": overall,
        "pairs": pairs,
    })
    if daily:
        payload["series"] = list(series or [])
    payload.update({"source": source_for(stations), "note": DAILY_NOTE if daily else NOTE})
    return payload


def without_empty_rows(payload: dict) -> dict:
    """An evaluation payload without the stations that have no pair.

    The provider lists stations that no longer report; their rows are all
    nulls. The counts (`stations_listed`, `stations_with_pairs`) stay as they
    were, so what was left out can be read from the answer.

    Args:
        payload: From `evaluation_payload`.

    Returns:
        A shallow copy with `stations` filtered; the original is untouched.

    Examples:
        >>> payload = {"stations": [{"id": "a", "n": 3}, {"id": "b", "n": 0}], "stations_listed": 2}
        >>> without_empty_rows(payload)
        {'stations': [{'id': 'a', 'n': 3}], 'stations_listed': 2}
        >>> len(payload["stations"])
        2
    """
    return {**payload, "stations": [row for row in payload["stations"] if row["n"] > 0]}


def nearest_station_payload(station: dict, distance_km: float, obs: dict | None) -> dict:
    """The nearest station for a point of the grid, with its latest measurement.

    Args:
        station: An ``env_stations`` document.
        distance_km: Its distance from the point.
        obs: Its observation standing for the hour asked for, or None.

    Returns:
        ``{"id", "name", "network", "distance_km", "observed_at", "values"}``;
        `values` maps each measured variable to its value (empty without an
        observation, when `observed_at` is None).
    """
    values = {}
    if obs is not None:
        for variable, value in (obs.get("values") or {}).items():
            rounded = round_value(value)
            if rounded is not None:
                values[variable] = rounded
    return {
        "id": station["_id"],
        "name": station.get("name"),
        "network": station.get("network"),
        "distance_km": distance_km,
        "observed_at": as_utc(obs["timestamp"]) if obs is not None else None,
        "values": values,
    }
