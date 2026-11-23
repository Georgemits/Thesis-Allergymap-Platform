"""
Open-Meteo fetcher for the Greece-wide sampling grid (the allergen heatmap).

Where ``open_meteo_fetcher.py`` asks for one city at a time and keeps every
weather and air-quality variable, this module asks for the ~3,000 cells of
``greece_grid.json`` (see ``make_grid.py``) in batches of 100 coordinates per
request and keeps only what the heatmap colours: the six CAMS pollen species,
Saharan dust, PM10 and PM2.5. The answer is not a DataFrame but one
``float32`` array per variable, shaped ``(hours, cells)``, which is what
``grid_store.py`` writes to MongoDB frame by frame.

Open-Meteo's free, non-commercial tier counts every coordinate in a request
as one API call (10,000 a day, 5,000 an hour, 600 a minute, in clock
windows) and weights a request above one when it asks for more than 10
variables or more than two weeks for one location. A pass over the whole
grid is therefore ~3,000 calls and is paced on all three limits: with 100
cells per request and ``MIN_REQUEST_INTERVAL_S`` between requests the pass
stays under 600 a minute and takes about six minutes; an ``HourlyPacer``
counts the calls of the current clock hour and sleeps until the next one
rather than exceed ``HOURLY_CALL_LIMIT``; and a ``CallBudget`` caps what one
run may spend, so a historical backfill stops cleanly instead of being
throttled half-way through a day. When Open-Meteo still answers 429 (a pass
run by hand in the same hour as the scheduled one, say), an "hourly" refusal
is waited out until the next clock hour and a "daily" one ends the run with
`DailyLimitReached`, so no batch is lost to a limit that will not lift for
minutes.

The same code fetches the map's weather layer: air temperature and relative
humidity for the same cells, from Open-Meteo's weather forecast API
(``WEATHER_API``, ``WEATHER_GRID_VARIABLES``). Only the address, the
variables and the cell selection differ: the air-quality request asks for
the nearest model point (each cell *is* a point of the CAMS grid), the
weather request for the nearest land point, which is how Open-Meteo corrects
the temperature to the elevation of the place asked for. Every coordinate
is one call there too, so a weather pass costs as much as an air-quality
one and is scheduled in a different cycle.

All timestamps are UTC: the requests leave ``timezone`` at Open-Meteo's
default (GMT), so no local-time offset is ever applied, unlike the city
fetcher which uses ``timezone=auto`` and normalises afterwards.

No API key is required.
"""

from __future__ import annotations

import json
import logging
import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import requests

LOGGER = logging.getLogger("allergymap.grid")

AIR_QUALITY_API = "https://air-quality-api.open-meteo.com/v1/air-quality"
WEATHER_API = "https://api.open-meteo.com/v1/forecast"

#: The Open-Meteo services a grid pass can read, by the name used in the
#: configuration (``api``), each with the cell selection that suits it:
#: "nearest" keeps an air-quality cell on its own CAMS grid point; "land"
#: lets the weather API pick a land point and correct the temperature to
#: the elevation of the cell centre.
GRID_APIS = {
    "air_quality": {"url": AIR_QUALITY_API, "cell_selection": "nearest"},
    "weather": {"url": WEATHER_API, "cell_selection": "land"},
}

#: What the heatmap can show, in the order the arrays are built. Each is an
#: Open-Meteo hourly variable name; the six pollen species are grains/m3 from
#: the CAMS European model, the particulates ug/m3.
GRID_VARIABLES = (
    "alder_pollen",
    "birch_pollen",
    "grass_pollen",
    "mugwort_pollen",
    "olive_pollen",
    "ragweed_pollen",
    "dust",
    "pm10",
    "pm2_5",
)

#: What the weather layer of the map shows: air temperature (°C) and
#: relative humidity (%) two metres above the ground, from the weather API.
WEATHER_GRID_VARIABLES = (
    "temperature_2m",
    "relative_humidity_2m",
)

#: Coordinates per request. Open-Meteo documents no maximum; 100 keeps the
#: URL short and one response under a few megabytes.
DEFAULT_BATCH_SIZE = 100

#: Free-tier ceiling per minute; the pacing below is derived from it.
FREE_TIER_CALLS_PER_MINUTE = 600

#: Seconds between the starts of two requests: 100 calls every 10 s is the
#: 600-a-minute limit with a small margin.
MIN_REQUEST_INTERVAL_S = 10.5

#: Calls one run allows itself in a clock hour: the free tier's 5,000 with a
#: margin for the city passes and the odd retry.
HOURLY_CALL_LIMIT = 4800

#: Seconds added when waiting for the next clock hour, so the request lands
#: after Open-Meteo has reset its counter.
NEXT_HOUR_MARGIN_S = 5.0

#: How many times a failed batch is retried, and how long to wait first.
MAX_ATTEMPTS = 3
RETRY_WAIT_RATE_LIMITED_S = 65.0
RETRY_WAIT_OTHER_S = 10.0
#: How many hour boundaries one batch may wait for before it is given up.
MAX_HOUR_WAITS = 2

REQUEST_TIMEOUT_S = 90

#: Open-Meteo weights a request as several calls past these sizes. The day
#: threshold is empirical: a 7-day request for 100 cells every 10.5 s passes
#: under the 600-a-minute limit, a 14-day one is refused at that rate as if
#: it cost twice as much.
WEIGHT_DAYS_PER_CALL = 7
WEIGHT_VARIABLES_PER_CALL = 10

#: After a 429 naming the minute limit, requests are spread this much
#: further apart for the rest of the run, up to the cap.
SLOW_DOWN_FACTOR = 1.5
MAX_REQUEST_INTERVAL_S = 120.0
#: How many minute-limit refusals one batch may wait out before it is given up.
MAX_MINUTE_WAITS = 3

DEFAULT_GRID_PATH = Path(__file__).resolve().parent / "greece_grid.json"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class OpenMeteoError(RuntimeError):
    """A request that Open-Meteo refused or that never got an answer.

    Attributes:
        status_code: HTTP status, or None when no response arrived.
        reason: Open-Meteo's ``reason`` text, when the body was its JSON error.
    """

    def __init__(self, status_code=None, reason=None):
        self.status_code = status_code
        self.reason = reason
        head = f"HTTP {status_code}" if status_code is not None else "request failed"
        super().__init__(f"{head}: {reason}" if reason else head)

    @property
    def rate_limited(self) -> bool:
        """True for HTTP 429 (minute, hour or day limit reached)."""
        return self.status_code == 429

    @property
    def limit_kind(self) -> str | None:
        """Which limit a 429 names: "minutely", "hourly", "daily", or None.

        Open-Meteo's reasons read "Minutely API request limit exceeded",
        "Hourly API request limit exceeded. Please try again in the next
        hour." and "Daily API request limit exceeded. ...".
        """
        if not self.rate_limited:
            return None
        text = (self.reason or "").lower()
        for kind in ("minutely", "hourly", "daily"):
            if kind in text:
                return kind
        return "minutely"   # a 429 without a reason is treated as the shortest wait


class CallBudgetExceeded(RuntimeError):
    """Raised when the next request would spend more calls than allowed."""


class DailyLimitReached(RuntimeError):
    """Raised when Open-Meteo refuses with its daily limit: nothing more today."""


# ---------------------------------------------------------------------------
# Grid definition
# ---------------------------------------------------------------------------

REQUIRED_GRID_KEYS = ("grid_id", "cell_size_deg", "lat_min", "lon_min", "n_lat", "n_lon", "cells")


def load_grid(path: Path = DEFAULT_GRID_PATH) -> dict:
    """Read and validate ``greece_grid.json``.

    Args:
        path: The grid file written by ``make_grid.py``.

    Returns:
        The grid dict, with ``cells`` as ``[[row, col, land], ...]``.

    Raises:
        ValueError: If the file is missing a key or a cell is out of range.
    """
    grid = json.loads(Path(path).read_text(encoding="utf-8"))
    missing = [key for key in REQUIRED_GRID_KEYS if key not in grid]
    if missing:
        raise ValueError(f"{path}: missing {missing}")
    if not grid["cells"]:
        raise ValueError(f"{path}: the grid has no cells")
    for cell in grid["cells"]:
        row, col = cell[0], cell[1]
        if not (0 <= row < grid["n_lat"] and 0 <= col < grid["n_lon"]):
            raise ValueError(
                f"{path}: cell {cell} is outside the {grid['n_lat']}x{grid['n_lon']} grid")
    return grid


def cell_centres(grid: dict) -> np.ndarray:
    """Centre coordinates of every cell, in cell order.

    Args:
        grid: A grid from `load_grid`.

    Returns:
        Array of shape ``(n_cells, 2)``: latitude, longitude.

    Examples:
        >>> grid = {"cell_size_deg": 0.1, "lat_min": 34.7, "lon_min": 19.3,
        ...         "n_lat": 71, "n_lon": 104, "cells": [[33, 45, 1]]}
        >>> cell_centres(grid).round(2).tolist()
        [[38.05, 23.85]]
    """
    size = grid["cell_size_deg"]
    cells = np.asarray(grid["cells"], dtype=float)
    lat = grid["lat_min"] + (cells[:, 0] + 0.5) * size
    lon = grid["lon_min"] + (cells[:, 1] + 0.5) * size
    return np.column_stack([lat, lon])


def cell_index(grid: dict, lat: float, lon: float) -> int | None:
    """Position in the cell list of the cell containing a point.

    Args:
        grid: A grid from `load_grid`.
        lat: Latitude of the point.
        lon: Longitude of the point.

    Returns:
        The index into ``grid["cells"]``, or None when the point falls in a
        cell the grid does not sample (open sea, outside Greece).
    """
    size = grid["cell_size_deg"]
    row = math.floor((lat - grid["lat_min"]) / size)
    col = math.floor((lon - grid["lon_min"]) / size)
    for index, cell in enumerate(grid["cells"]):
        if cell[0] == row and cell[1] == col:
            return index
    return None


# ---------------------------------------------------------------------------
# Call accounting
# ---------------------------------------------------------------------------

def request_weight(days: int, n_variables: int) -> float:
    """Calls Open-Meteo charges per coordinate for a request of this size.

    Open-Meteo publishes no formula, only that long ranges and many
    variables count as multiple calls. This linear estimate uses one call
    per 7 days and per 10 variables, which is what its rate limiter was
    observed to charge (see `WEIGHT_DAYS_PER_CALL`).

    Args:
        days: Days of hourly data requested (past + forecast).
        n_variables: Hourly variables requested.

    Returns:
        The weight, at least 1.0.

    Examples:
        >>> request_weight(7, 9)
        1.0
        >>> request_weight(14, 9)
        2.0
        >>> request_weight(7, 20)
        2.0
    """
    return max(1.0, days / WEIGHT_DAYS_PER_CALL) * max(1.0, n_variables / WEIGHT_VARIABLES_PER_CALL)


@dataclass
class CallBudget:
    """How many Open-Meteo calls a run may still spend.

    Attributes:
        limit: Calls allowed for the run, or None for no limit.
        spent: Calls charged so far.
    """

    limit: float | None = None
    spent: float = 0.0

    def reserve(self, calls: float) -> None:
        """Charge `calls` to the budget, refusing to go over the limit.

        Args:
            calls: Calls the next request will cost.

        Raises:
            CallBudgetExceeded: When the request would exceed the limit.
        """
        if not self.can_afford(calls):
            raise CallBudgetExceeded(
                f"{calls:.0f} more calls would exceed the budget of {self.limit:.0f} "
                f"({self.spent:.0f} spent)"
            )
        self.spent += calls

    def can_afford(self, calls: float) -> bool:
        """Whether `calls` more would still fit the budget.

        Args:
            calls: Calls a request would cost.

        Returns:
            True when there is no limit or the request stays within it.

        Examples:
            >>> CallBudget(limit=100, spent=60).can_afford(40)
            True
            >>> CallBudget(limit=100, spent=60).can_afford(41)
            False
        """
        return self.limit is None or self.spent + calls <= self.limit


def seconds_until_next_hour(now: float, margin: float = NEXT_HOUR_MARGIN_S) -> float:
    """Seconds from a wall-clock instant to just after the next clock hour.

    Args:
        now: Seconds since the epoch (``time.time()``).
        margin: Seconds added past the boundary.

    Returns:
        A positive number of seconds.

    Examples:
        >>> seconds_until_next_hour(3600 * 10 + 3000, margin=5)
        605.0
    """
    return float(3600 - (now % 3600) + margin)


class HourlyPacer:
    """Keeps a run under Open-Meteo's calls-per-clock-hour limit.

    The limit is applied per clock hour (the 429 message says "try again in
    the next hour"), so the pacer counts what the run has spent since the
    hour began and, when the next request would go over, sleeps until the
    next hour starts. Shared across the chunks of a backfill.

    Attributes:
        limit: Calls allowed per clock hour.
    """

    def __init__(self, limit: float = HOURLY_CALL_LIMIT, sleep=time.sleep, wall_clock=time.time):
        self.limit = limit
        self._sleep = sleep
        self._clock = wall_clock
        self._hour = None
        self._spent = 0.0

    def _roll(self, now: float) -> None:
        hour = int(now // 3600)
        if hour != self._hour:
            self._hour = hour
            self._spent = 0.0

    def reserve(self, calls: float) -> float:
        """Account for a request, waiting for the next hour if it would not fit.

        Args:
            calls: What the request will cost.

        Returns:
            Seconds slept (0 when the request fit in the current hour).
        """
        now = self._clock()
        self._roll(now)
        slept = 0.0
        if self._spent and self._spent + calls > self.limit:
            slept = seconds_until_next_hour(now)
            LOGGER.info("Hourly call limit (%.0f) would be exceeded: waiting %.0f s for the next hour.",
                        self.limit, slept)
            self._sleep(slept)
            self._roll(self._clock())
        self._spent += calls
        return slept

    def wait_for_next_hour(self) -> float:
        """Sleep until the next clock hour (after a 429 naming the hourly limit).

        Returns:
            Seconds slept.
        """
        slept = seconds_until_next_hour(self._clock())
        self._sleep(slept)
        self._roll(self._clock())
        return slept


# ---------------------------------------------------------------------------
# Fetch
# ---------------------------------------------------------------------------

@dataclass
class GridFetchResult:
    """Hourly values for every grid cell.

    Attributes:
        times: Hour timestamps, UTC, ascending.
        values: ``{variable: array (len(times), n_cells)}`` of float32, NaN
            where Open-Meteo returned null or the batch failed.
        n_cells: Cells in the grid.
        calls_used: What the fetch cost in Open-Meteo calls.
        batches_failed: Batches that failed for good: every retry, and the
            second request at the end of the fetch (their cells are NaN).
        batches_recovered: Batches that failed every retry at first and
            answered when asked again at the end of the fetch.
        max_offset_km: Largest distance between a requested cell centre and
            the model grid point Open-Meteo answered with.
    """

    times: list = field(default_factory=list)
    values: dict = field(default_factory=dict)
    n_cells: int = 0
    calls_used: float = 0.0
    batches_failed: int = 0
    batches_recovered: int = 0
    max_offset_km: float = 0.0

    @property
    def empty(self) -> bool:
        """True when nothing was fetched."""
        return not self.times or not self.values

    def coverage(self, variable: str) -> float:
        """Share of (hour, cell) values that are not NaN, 0..1."""
        array = self.values.get(variable)
        if array is None or array.size == 0:
            return 0.0
        return float(np.count_nonzero(~np.isnan(array))) / array.size


def _batches(n: int, size: int):
    """Yield ``(start, stop)`` index pairs covering ``range(n)``."""
    for start in range(0, n, size):
        yield start, min(start + size, n)


def _parse_error(resp) -> OpenMeteoError:
    """Build an `OpenMeteoError` from a non-2xx response."""
    reason = None
    try:
        body = resp.json()
        if isinstance(body, dict):
            reason = body.get("reason")
    except ValueError:
        reason = None
    return OpenMeteoError(resp.status_code, reason)


def fetch_batch(session, lats, lons, variables, params: dict,
                api_url: str = AIR_QUALITY_API) -> list:
    """One multi-location request.

    Args:
        session: A `requests.Session` (or anything with ``.get``).
        lats: Latitudes of the batch.
        lons: Longitudes of the batch, same length.
        variables: Hourly variable names.
        params: Window parameters (``past_days``/``forecast_days`` or
            ``start_date``/``end_date``), plus ``cell_selection``.
        api_url: The Open-Meteo endpoint to ask (air quality by default).

    Returns:
        One response dict per coordinate, in request order. A single
        coordinate answers with a dict rather than a list; it is wrapped.

    Raises:
        OpenMeteoError: For a non-2xx answer or a transport failure.
    """
    query = {
        "latitude": ",".join(f"{v:.4f}" for v in lats),
        "longitude": ",".join(f"{v:.4f}" for v in lons),
        "hourly": ",".join(variables),
        **params,
    }
    try:
        resp = session.get(api_url, params=query, timeout=REQUEST_TIMEOUT_S)
    except requests.RequestException as exc:
        raise OpenMeteoError(reason=f"{type(exc).__name__}: {exc}") from None
    if not resp.ok:
        raise _parse_error(resp)
    body = resp.json()
    if isinstance(body, dict):
        body = [body]
    if len(body) != len(lats):
        raise OpenMeteoError(resp.status_code, f"expected {len(lats)} locations, got {len(body)}")
    return body


def parse_time(value: str) -> datetime:
    """Turn an Open-Meteo ``hourly.time`` entry into an aware UTC datetime.

    Args:
        value: ``"2026-11-04T13:00"`` (GMT, no offset) or an ISO string with
            an offset.

    Returns:
        The instant, in UTC.

    Examples:
        >>> parse_time("2026-11-04T13:00").isoformat()
        '2026-11-04T13:00:00+00:00'
    """
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        return stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def _haversine_km(lat1, lon1, lat2, lon2) -> float:
    """Great-circle distance between two points, in kilometres."""
    radius = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(a))


class _Pacer:
    """Keeps requests at least `interval` seconds apart."""

    def __init__(self, interval: float, sleep=time.sleep, clock=time.monotonic):
        self.interval = interval
        self._sleep = sleep
        self._clock = clock
        self._last = None

    def slow_down(self) -> float:
        """Spread the remaining requests further apart; returns the new interval."""
        self.interval = min(MAX_REQUEST_INTERVAL_S, max(self.interval, 1.0) * SLOW_DOWN_FACTOR)
        return self.interval

    def wait(self) -> None:
        """Block until the next request may start, then note its start."""
        now = self._clock()
        if self._last is not None:
            remaining = self.interval - (now - self._last)
            if remaining > 0:
                self._sleep(remaining)
                now = self._clock()
        self._last = now


def request_interval(cost: float, floor: float = MIN_REQUEST_INTERVAL_S) -> float:
    """Seconds between request starts that keep `cost` calls per request under
    the per-minute limit, with a 5 % margin, never below `floor`.

    Examples:
        >>> request_interval(100)
        10.5
        >>> request_interval(200)
        21.0
    """
    return max(floor, round(cost / FREE_TIER_CALLS_PER_MINUTE * 60 * 1.05, 2))


def window_params(past_days: int | None = None, forecast_days: int | None = None,
                  start_date: str | None = None, end_date: str | None = None) -> tuple[dict, int]:
    """Query parameters for the requested window, and its length in days.

    Args:
        past_days: Days before today (0-92), for the rolling window.
        forecast_days: Days from today (0-7), for the rolling window.
        start_date: ``YYYY-MM-DD``, for a fixed historical range.
        end_date: ``YYYY-MM-DD``, inclusive, for a fixed historical range.

    Returns:
        ``(params, days)``.

    Raises:
        ValueError: If neither window or both windows are given.
    """
    rolling = past_days is not None or forecast_days is not None
    fixed = start_date is not None or end_date is not None
    if rolling == fixed:
        raise ValueError("Give past_days/forecast_days or start_date/end_date, not both.")
    if fixed:
        if not (start_date and end_date):
            raise ValueError("start_date and end_date are both required.")
        first = datetime.strptime(start_date, "%Y-%m-%d")
        last = datetime.strptime(end_date, "%Y-%m-%d")
        if last < first:
            raise ValueError("end_date is before start_date.")
        return {"start_date": start_date, "end_date": end_date}, (last - first).days + 1
    past = int(past_days or 0)
    forecast = int(forecast_days if forecast_days is not None else 5)
    if not 0 <= past <= 92 or not 0 <= forecast <= 7:
        raise ValueError("past_days must be 0-92 and forecast_days 0-7.")
    return {"past_days": past, "forecast_days": forecast}, past + forecast


def fetch_grid(
    grid: dict,
    variables=GRID_VARIABLES,
    *,
    past_days: int | None = None,
    forecast_days: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    min_interval_s: float = MIN_REQUEST_INTERVAL_S,
    budget: CallBudget | None = None,
    hourly: HourlyPacer | None = None,
    session=None,
    sleep=time.sleep,
    clock=time.monotonic,
    wall_clock=time.time,
    api: str = "air_quality",
) -> GridFetchResult:
    """Fetch the hourly variables for every cell of the grid.

    Args:
        grid: A grid from `load_grid`.
        variables: Hourly variables to request.
        past_days: Rolling window: days before today.
        forecast_days: Rolling window: days from today.
        start_date: Fixed window start, ``YYYY-MM-DD``.
        end_date: Fixed window end, inclusive.
        batch_size: Coordinates per request.
        min_interval_s: Seconds between request starts (rate pacing).
        budget: Calls this run may still spend; None for no limit.
        hourly: The run's `HourlyPacer`; one is created when None.
        session: A `requests.Session`; one is created when None.
        sleep: Injected for tests.
        clock: Injected for tests (monotonic seconds).
        wall_clock: Injected for tests (seconds since the epoch).
        api: Which Open-Meteo service to ask, a key of `GRID_APIS`:
            "air_quality" (pollen, dust, particulates) or "weather"
            (temperature, humidity).

    A batch that fails every retry is asked once more after all the others:
    what failed it (a network that was not back yet when the machine woke,
    a busy minute at Open-Meteo) has usually passed by then. The second
    request is charged like the first; it is left out when the budget has no
    room for it, and it never costs the fetch what it already holds.

    Returns:
        A `GridFetchResult`. Cells of a batch that failed for good are NaN.

    Raises:
        CallBudgetExceeded: Before the request that would exceed the budget;
            what was fetched so far is lost, so size the budget for a whole
            pass.
        DailyLimitReached: When Open-Meteo answers with its daily limit;
            likewise nothing of this fetch is kept (except in the second
            requests, which then simply stop).
        OpenMeteoError: When every batch failed.
        ValueError: For an `api` that `GRID_APIS` does not name.
    """
    if api not in GRID_APIS:
        raise ValueError(f"api must be one of {sorted(GRID_APIS)}, got {api!r}")
    api_url = GRID_APIS[api]["url"]
    params, days = window_params(past_days, forecast_days, start_date, end_date)
    params["cell_selection"] = GRID_APIS[api]["cell_selection"]
    variables = list(variables)
    weight = request_weight(days, len(variables))
    centres = cell_centres(grid)
    n_cells = len(centres)
    session = session or requests.Session()
    pacer = _Pacer(request_interval(batch_size * weight, min_interval_s), sleep=sleep, clock=clock)
    hourly = hourly or HourlyPacer(sleep=sleep, wall_clock=wall_clock)
    LOGGER.info("Grid fetch: %d cell(s), %d-day window weighing %.2f call(s) per cell, "
                "%d per request, one request every %.1f s",
                n_cells, days, weight, batch_size, pacer.interval)

    result = GridFetchResult(n_cells=n_cells)
    pieces = []   # (cell_start, times, {var: array (len(times), batch cells)})

    def ask(start: int, stop: int) -> bool:
        """Request one batch and keep its answer; False when it failed every retry."""
        lats = centres[start:stop, 0].tolist()
        lons = centres[start:stop, 1].tolist()
        answers = _fetch_with_retries(session, lats, lons, variables, params, start, stop,
                                      pacer, hourly, sleep, api_url)
        if answers is None:
            return False
        times, arrays = _parse_batch(answers, variables)
        for offset, answer in enumerate(answers):
            if answer.get("latitude") is not None and answer.get("longitude") is not None:
                distance = _haversine_km(lats[offset], lons[offset],
                                         float(answer["latitude"]), float(answer["longitude"]))
                result.max_offset_km = max(result.max_offset_km, distance)
        pieces.append((start, times, arrays))
        return True

    batches_total = 0
    failed = []   # (cell_start, cell_stop) of the batches to ask again
    for start, stop in _batches(n_cells, batch_size):
        batches_total += 1
        cost = (stop - start) * weight
        if budget is not None:
            budget.reserve(cost)
        hourly.reserve(cost)
        result.calls_used += cost
        if not ask(start, stop):
            failed.append((start, stop))

    if len(failed) == batches_total:
        raise OpenMeteoError(reason=f"all {batches_total} batches failed")

    # The second request for what failed, now that the rest is in.
    for position, (start, stop) in enumerate(failed):
        cost = (stop - start) * weight
        if budget is not None and not budget.can_afford(cost):
            LOGGER.warning("Grid batch %d-%d is not asked again: the call budget has no room "
                           "for it; its cells stay empty.", start, stop)
            result.batches_failed += 1
            continue
        if budget is not None:
            budget.reserve(cost)
        hourly.reserve(cost)
        result.calls_used += cost
        try:
            answered = ask(start, stop)
        except DailyLimitReached as exc:
            # What the fetch holds is worth more than these batches.
            left = len(failed) - position
            LOGGER.warning("%s: %d failed batch(es) are not asked again.", exc, left)
            result.batches_failed += left
            break
        if answered:
            result.batches_recovered += 1
            LOGGER.info("Grid batch %d-%d answered when asked again.", start, stop)
        else:
            result.batches_failed += 1

    # The batches of one pass normally share one time axis; a pass that
    # straddles midnight UTC does not, so the axis is the ordered union.
    all_times = sorted({instant for _, times, _ in pieces for instant in times})
    position = {instant: index for index, instant in enumerate(all_times)}
    result.times = all_times
    for var in variables:
        result.values[var] = np.full((len(all_times), n_cells), np.nan, dtype=np.float32)
    for start, times, arrays in pieces:
        rows = [position[instant] for instant in times]
        for var in variables:
            block = arrays[var]
            result.values[var][rows, start:start + block.shape[1]] = block
    return result


def _fetch_with_retries(session, lats, lons, variables, params, start, stop,
                        pacer, hourly, sleep, api_url: str = AIR_QUALITY_API):
    """One batch with the retry policy; None when it failed for good.

    A refusal naming the minute limit is waited out for a minute and the
    rest of the run is paced more slowly (at most `MAX_MINUTE_WAITS` times
    per batch); one naming the hourly limit is waited out until the next
    clock hour (at most `MAX_HOUR_WAITS` times); neither counts as an
    attempt. A refusal naming the daily limit ends the whole fetch. Anything
    else is retried `MAX_ATTEMPTS` times with a pause.

    Raises:
        DailyLimitReached: On a 429 that names the daily limit.
    """
    attempts = 0
    hour_waits = 0
    minute_waits = 0
    while True:
        pacer.wait()
        try:
            return fetch_batch(session, lats, lons, variables, params, api_url)
        except OpenMeteoError as exc:
            kind = exc.limit_kind
            if kind == "daily":
                raise DailyLimitReached(f"Open-Meteo's daily call limit is reached ({exc})") from None
            if kind == "hourly":
                hour_waits += 1
                if hour_waits > MAX_HOUR_WAITS:
                    LOGGER.warning("Grid batch %d-%d given up after %d hourly-limit waits.",
                                   start, stop, MAX_HOUR_WAITS)
                    return None
                slept = hourly.wait_for_next_hour()
                LOGGER.warning("Grid batch %d-%d: %s; waited %.0f s for the next hour.",
                               start, stop, exc, slept)
                continue
            if kind == "minutely":
                minute_waits += 1
                if minute_waits > MAX_MINUTE_WAITS:
                    LOGGER.warning("Grid batch %d-%d given up after %d minute-limit waits.",
                                   start, stop, MAX_MINUTE_WAITS)
                    return None
                interval = pacer.slow_down()
                LOGGER.warning("Grid batch %d-%d: %s; waiting %.0f s, then one request every %.1f s.",
                               start, stop, exc, RETRY_WAIT_RATE_LIMITED_S, interval)
                sleep(RETRY_WAIT_RATE_LIMITED_S)
                continue
            attempts += 1
            LOGGER.warning("Grid batch %d-%d attempt %d/%d failed: %s",
                           start, stop, attempts, MAX_ATTEMPTS, exc)
            if attempts >= MAX_ATTEMPTS:
                return None
            sleep(RETRY_WAIT_OTHER_S)


def _parse_batch(answers: list, variables: list) -> tuple[list, dict]:
    """Turn one batch's answers into a time axis and per-variable arrays.

    Args:
        answers: One response dict per coordinate, from `fetch_batch`.
        variables: The hourly variables that were requested.

    Returns:
        ``(times, {variable: array (len(times), len(answers))})``, NaN where
        a value was null or a series was missing. The time axis is the
        ordered union of the answers' ``hourly.time`` lists.
    """
    per_answer = []
    for answer in answers:
        hourly = answer.get("hourly") or {}
        stamps = [parse_time(value) for value in (hourly.get("time") or [])]
        per_answer.append((stamps, hourly))
    times = sorted({stamp for stamps, _ in per_answer for stamp in stamps})
    position = {stamp: index for index, stamp in enumerate(times)}
    arrays = {var: np.full((len(times), len(answers)), np.nan, dtype=np.float32)
              for var in variables}
    for column, (stamps, hourly) in enumerate(per_answer):
        if not stamps:
            continue
        rows = [position[stamp] for stamp in stamps]
        for var in variables:
            series = hourly.get(var)
            if series is None:
                continue
            # numpy turns None into NaN when the target dtype is float.
            values = np.array(series[:len(stamps)], dtype=float)
            arrays[var][rows[:len(values)], column] = values
    return times, arrays
