"""
Station fetcher: measured PM10 and PM2.5 from the Greek monitoring network.

The heatmap (`grid_fetcher.py`) is a model field, CAMS sampled through
Open-Meteo. The stations are its measured counterpart, the "objective
inputs" of the 2018 Allergymap paper: fixed reference instruments whose
hourly means can be drawn on the map next to the model value of the same
cell and used to evaluate it. The first provider is **OpenAQ**, which
redistributes the hourly PM10/PM2.5 that Greece's national air-quality
network (ΕΔΠΑΡ, Ministry of Environment) reports to the European
Environment Agency; the data are CC BY 4.0 and credited as "ΕΔΠΑΡ / EEA via
OpenAQ". Pollen is measured hourly nowhere in Greece, so the stations cover
the particulates only.

The subsystem is generic: a `StationProvider` lists stations and answers
two questions about one of them (its latest values, its hourly history),
all in a normalised form that `station_store.py` writes without knowing
the provider. `OpenAQProvider` is the implementation; `NoaProvider` is the
documented slot for the National Observatory of Athens feed used in the
2018 paper, which has no public API yet.

OpenAQ v3 (``https://api.openaq.org/v3``, key in the ``X-API-Key``
header): the free tier allows 60 requests a minute and 2,000 an hour, so
requests are spaced `MIN_REQUEST_INTERVAL_S` apart (50 a minute) and a run
that reaches `HOURLY_REQUEST_LIMIT` in one clock hour waits for the next.
A 429 is waited out for a minute and retried, a 5xx or a transport failure
retried after ten seconds, three attempts in all; any other 4xx (a bad
key, an unknown id, a rejected parameter) is raised at once with the
response body kept on the error, so `probe_stations.py` can print it.

Timestamps are UTC throughout. An hourly value is stored under the start
of its hour: the ``/hours`` endpoint states both ends of the period and
``period.datetimeFrom`` is used; the ``/latest`` endpoint gives one
``datetime`` per sensor, which OpenAQ labels with the **end** of the
averaging period (`LATEST_IS_PERIOD_END`), so one hour is subtracted.
`probe_stations.py` prints both for the same sensor so the convention can
be checked against live data.
"""

from __future__ import annotations

import logging
import math
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Iterator, Protocol

import requests

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - python-dotenv is a pinned dependency
    load_dotenv = None

import grid_fetcher
from redaction import redact_secrets

LOGGER = logging.getLogger("allergymap.stations")

OPENAQ_BASE_URL = "https://api.openaq.org/v3"
#: OpenAQ reads the key from this header; it never appears in a URL.
API_KEY_HEADER = "X-API-Key"
#: Environment variable holding the key (docker/.env, data_collection/.env).
API_KEY_VAR = "OPENAQ_API_KEY"

#: The provider's name in station ids ("openaq:2162") and documents.
PROVIDER_OPENAQ = "openaq"
PROVIDER_NOA = "noa"
#: Shown on the map next to a station; the data policy asks for this credit.
NETWORK_OPENAQ = "ΕΔΠΑΡ (Ministry of Environment) via EEA / OpenAQ"

#: Our variable names (the grid's) and the OpenAQ parameter ids to ask for.
PARAMETER_IDS = {"pm10": 1, "pm2_5": 2}
#: OpenAQ parameter names -> our variable names.
OPENAQ_PARAMETER_NAMES = {"pm10": "pm10", "pm25": "pm2_5"}
#: Everything the OpenAQ provider can deliver, in storage order.
STATION_VARIABLES = ("pm10", "pm2_5")
#: Names reserved for a weather provider (NOA), matching ``env_snapshots.weather``.
WEATHER_VARIABLES = ("temperature_2m", "relative_humidity_2m", "wind_speed_10m",
                     "wind_direction_10m", "precipitation", "surface_pressure")

#: Seconds between request starts: 50 a minute under the free tier's 60.
MIN_REQUEST_INTERVAL_S = 1.2
#: Requests one run allows itself per clock hour (the free tier's 2,000 with a margin).
HOURLY_REQUEST_LIMIT = 1800
#: How many times a failed request is tried, and how long to wait first.
MAX_ATTEMPTS = 3
RETRY_WAIT_RATE_LIMITED_S = 60.0
RETRY_WAIT_OTHER_S = 10.0
REQUEST_TIMEOUT_S = 60

#: Rows per page of the list endpoints, and a guard against endless paging.
LOCATIONS_PAGE_LIMIT = 1000
HOURS_PAGE_LIMIT = 1000
MAX_PAGES = 50

#: Query parameters of ``/sensors/{id}/hours`` bounding the period. The v3
#: documentation names these two; ``date_from``/``date_to`` are the older
#: alternatives, and a 422 from the probe is the sign to switch.
DATETIME_FROM_PARAM = "datetime_from"
DATETIME_TO_PARAM = "datetime_to"

#: Values at or above this are sentinels or instrument faults, not µg/m³.
MAX_VALID_VALUE = 2000.0
#: An hourly mean built from fewer raw readings than this share is dropped
#: (only when the provider states the share).
MIN_COVERAGE_PERCENT = 50.0
#: OpenAQ labels a measurement with the end of its averaging period, so the
#: ``datetime`` of ``/latest`` is one hour after the hour it describes.
LATEST_IS_PERIOD_END = True

#: Characters of a response body kept on an error, for the probe.
MAX_ERROR_BODY_CHARS = 2000

NOA_NOT_AVAILABLE = ("NOA station feed not available yet: access is being requested through "
                     "the advisor; see NoaProvider for the data the adapter needs")


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class OpenAQError(RuntimeError):
    """A request that OpenAQ refused or that never got an answer.

    Attributes:
        status_code: HTTP status, or None when no response arrived.
        reason: A one-line explanation taken from the body when it was
            OpenAQ's JSON error, else from the transport exception.
        body: The response body verbatim (truncated), for diagnostics.
    """

    def __init__(self, status_code=None, reason=None, body=None):
        self.status_code = status_code
        self.reason = reason
        self.body = body
        head = f"HTTP {status_code}" if status_code is not None else "request failed"
        super().__init__(f"{head}: {reason}" if reason else head)

    @property
    def rate_limited(self) -> bool:
        """True for HTTP 429."""
        return self.status_code == 429

    @property
    def retryable(self) -> bool:
        """True when trying again may help: 429, 5xx, or no answer at all."""
        return self.status_code is None or self.status_code == 429 or self.status_code >= 500

    @property
    def auth_failed(self) -> bool:
        """True for HTTP 401/403: the key is missing, wrong or revoked."""
        return self.status_code in (401, 403)


def _parse_error(resp, secrets: tuple = ()) -> OpenAQError:
    """Build an `OpenAQError` from a non-2xx response.

    OpenAQ (FastAPI) answers a rejected parameter with ``{"detail": [{"loc":
    [...], "msg": ...}]}``, other failures with ``{"detail": "..."}`` or
    ``{"message": "..."}``; the reason is distilled from whichever is there.
    """
    text = getattr(resp, "text", "") or ""
    body = redact_secrets(text[:MAX_ERROR_BODY_CHARS], secrets) or ""
    reason = None
    try:
        parsed = resp.json()
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        detail = parsed.get("detail", parsed.get("message"))
        if isinstance(detail, list):
            reason = "; ".join(
                f"{'.'.join(str(part) for part in item.get('loc', []))}: {item.get('msg')}"
                if isinstance(item, dict) else str(item) for item in detail)
        elif detail is not None:
            reason = str(detail)
    if not reason:
        reason = body[:200] or None
    return OpenAQError(resp.status_code, redact_secrets(reason, secrets), body)


# ---------------------------------------------------------------------------
# Time and value helpers
# ---------------------------------------------------------------------------

def parse_time(value: str) -> datetime:
    """Turn an OpenAQ UTC string into an aware UTC datetime.

    Args:
        value: ``"2026-11-09T12:00:00Z"`` or an ISO string with an offset.

    Returns:
        The instant, in UTC.

    Examples:
        >>> parse_time("2026-11-09T12:00:00Z").isoformat()
        '2026-11-09T12:00:00+00:00'
        >>> parse_time("2026-11-09T14:00:00+02:00").isoformat()
        '2026-11-09T12:00:00+00:00'
    """
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    stamp = datetime.fromisoformat(text)
    if stamp.tzinfo is None:
        return stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def iso_utc(stamp: datetime) -> str:
    """Format an aware datetime as OpenAQ expects a query bound.

    Examples:
        >>> iso_utc(datetime(2026, 11, 9, 12, tzinfo=timezone.utc))
        '2026-11-09T12:00:00Z'
    """
    return stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def floor_hour(stamp: datetime) -> datetime:
    """The start of the hour containing `stamp`.

    Examples:
        >>> floor_hour(datetime(2026, 11, 9, 12, 40, 7, tzinfo=timezone.utc)).isoformat()
        '2026-11-09T12:00:00+00:00'
    """
    return stamp.replace(minute=0, second=0, microsecond=0)


def observation_hour(stamp: datetime, period_end: bool = LATEST_IS_PERIOD_END) -> datetime:
    """The hour an hourly mean describes, from the timestamp it is labelled with.

    Args:
        stamp: The provider's timestamp, aware.
        period_end: True when the label marks the end of the averaging
            period (OpenAQ's convention), False when it marks the start.

    Returns:
        The start of the hour, UTC.

    Examples:
        >>> observation_hour(datetime(2026, 11, 9, 13, tzinfo=timezone.utc), True).isoformat()
        '2026-11-09T12:00:00+00:00'
        >>> observation_hour(datetime(2026, 11, 9, 13, tzinfo=timezone.utc), False).isoformat()
        '2026-11-09T13:00:00+00:00'
    """
    stamp = stamp.astimezone(timezone.utc)
    if period_end:
        stamp = stamp - timedelta(hours=1)
    return floor_hour(stamp)


def valid_value(value) -> float | None:
    """A measurement as a float, or None when it must not be stored.

    Negative values and values at or above `MAX_VALID_VALUE` are sentinels
    or faults; anything that is not a finite number is dropped too.

    Examples:
        >>> valid_value(31)
        31.0
        >>> valid_value(-1.0) is None and valid_value(2000) is None and valid_value("31") is None
        True
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number < 0 or number >= MAX_VALID_VALUE:
        return None
    return number


def cell_for(lat, lon, grid: dict | None) -> int | None:
    """Position in ``grid["cells"]`` of the cell containing a point.

    The grid lists its sampled cells as ``[row, col, land]`` with row 0 at
    ``lat_min`` and col 0 at ``lon_min``; the containing row and column are
    the floor of the offset divided by ``cell_size_deg``, and the answer is
    the position of that pair in the list (`grid_fetcher.cell_index`).

    Args:
        lat: Latitude of the station.
        lon: Longitude of the station.
        grid: A grid from `grid_fetcher.load_grid`, or None.

    Returns:
        The index, or None without a grid, without coordinates, or for a
        point in a cell the grid does not sample (abroad, open sea).
    """
    if grid is None or lat is None or lon is None:
        return None
    return grid_fetcher.cell_index(grid, float(lat), float(lon))


def load_api_key() -> str:
    """Return `API_KEY_VAR` from the environment.

    Loads ``data_collection/.env`` first (if present), then ``backend/.env``
    as a fallback, like the Google key; ``load_dotenv`` never overrides a
    variable that is already set. Returns "" when unset: the stations pass
    is then skipped, never an error.
    """
    if load_dotenv is not None:
        load_dotenv(Path(__file__).parent / ".env")
        load_dotenv(Path(__file__).parent.parent / "backend" / ".env")
    return os.environ.get(API_KEY_VAR, "").strip()


# ---------------------------------------------------------------------------
# Normalisation (pure)
# ---------------------------------------------------------------------------

def normalise_location(raw: dict, grid: dict | None, variables=STATION_VARIABLES) -> dict | None:
    """Turn one OpenAQ ``/locations`` result into an ``env_stations`` document.

    Args:
        raw: One entry of ``results[]``: ``id``, ``name``, ``locality``,
            ``country{code}``, ``owner{name}``, ``isMonitor``,
            ``coordinates{latitude, longitude}``, ``sensors[]{id,
            parameter{name, units}}``, ``datetimeFirst{utc}``,
            ``datetimeLast{utc}``.
        grid: The grid whose cell the station falls in, or None.
        variables: Our variable names to keep sensors for.

    Returns:
        The document (without ``updated_at``, which the store sets), or None
        when the location has no coordinates or no sensor for a wanted
        variable.
    """
    coordinates = raw.get("coordinates") or {}
    lat, lon = coordinates.get("latitude"), coordinates.get("longitude")
    if lat is None or lon is None:
        return None
    sensors = []
    for sensor in raw.get("sensors") or []:
        parameter = sensor.get("parameter") or {}
        variable = OPENAQ_PARAMETER_NAMES.get(parameter.get("name"))
        if variable in variables and sensor.get("id") is not None:
            sensors.append({"sensor_id": sensor["id"], "variable": variable,
                            "units": parameter.get("units")})
    if not sensors:
        return None
    sensors.sort(key=lambda item: (item["variable"], item["sensor_id"]))
    provider_id = raw["id"]
    first = (raw.get("datetimeFirst") or {}).get("utc")
    last = (raw.get("datetimeLast") or {}).get("utc")
    index = cell_for(lat, lon, grid)
    return {
        "_id": f"{PROVIDER_OPENAQ}:{provider_id}",
        "provider": PROVIDER_OPENAQ,
        "provider_id": provider_id,
        "name": raw.get("name") or f"OpenAQ location {provider_id}",
        "locality": raw.get("locality"),
        "owner": (raw.get("owner") or {}).get("name"),
        "network": NETWORK_OPENAQ,
        "country": (raw.get("country") or {}).get("code") or "GR",
        "lat": float(lat),
        "lon": float(lon),
        "location": {"type": "Point", "coordinates": [float(lon), float(lat)]},
        "elevation_m": None,
        "sensors": sensors,
        "variables": sorted({item["variable"] for item in sensors}),
        "grid": {"grid_id": grid["grid_id"], "cell_index": index} if index is not None else None,
        "is_monitor": bool(raw.get("isMonitor")),
        "first_seen": parse_time(first) if first else None,
        "last_seen": parse_time(last) if last else None,
    }


def normalise_latest(results: Iterable[dict], station: dict) -> Iterator[tuple]:
    """Turn ``/locations/{id}/latest`` results into observation rows.

    Args:
        results: ``results[]`` entries: ``sensorsId``, ``value``,
            ``datetime{utc}``.
        station: The station document, whose ``sensors`` map a sensor id to
            a variable.

    Yields:
        ``(hour, variable, value)`` with ``hour`` the aware UTC start of the
        hour (see `observation_hour`); sensors the station does not list and
        invalid values are skipped.
    """
    by_sensor = {item["sensor_id"]: item["variable"] for item in station.get("sensors") or []}
    for item in results:
        variable = by_sensor.get(item.get("sensorsId"))
        stamp = (item.get("datetime") or {}).get("utc")
        value = valid_value(item.get("value"))
        if variable is None or not stamp or value is None:
            continue
        yield observation_hour(parse_time(stamp)), variable, value


def normalise_hours(results: Iterable[dict], variable: str) -> Iterator[tuple]:
    """Turn ``/sensors/{id}/hours`` results into observation rows.

    Args:
        results: ``results[]`` entries: ``value``, ``period{datetimeFrom{utc}}``,
            optionally ``coverage{percentComplete}``.
        variable: The sensor's variable.

    Yields:
        ``(hour, variable, value)`` with ``hour`` the period start floored
        to the hour; invalid values and hours with a stated coverage below
        `MIN_COVERAGE_PERCENT` are skipped.
    """
    for item in results:
        stamp = ((item.get("period") or {}).get("datetimeFrom") or {}).get("utc")
        value = valid_value(item.get("value"))
        if not stamp or value is None:
            continue
        percent = (item.get("coverage") or {}).get("percentComplete")
        if isinstance(percent, (int, float)) and percent < MIN_COVERAGE_PERCENT:
            continue
        yield floor_hour(parse_time(stamp)), variable, value


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------

class StationProvider(Protocol):
    """What the stations pass needs from a provider.

    Attributes:
        name: The provider's name, the prefix of its station ids.
    """

    name: str

    def list_stations(self) -> list:
        """Every station of the provider as an ``env_stations`` document."""

    def fetch_latest(self, station: dict) -> list:
        """The latest value of each of a station's sensors, as ``(hour, variable, value)``."""

    def fetch_hours(self, station: dict, start: datetime, end: datetime) -> Iterator[tuple]:
        """A station's hourly means between two instants, as ``(hour, variable, value)``."""


class _Pacer:
    """Keeps requests at least `interval` seconds apart."""

    def __init__(self, interval: float, sleep=time.sleep, clock=time.monotonic):
        self.interval = interval
        self._sleep = sleep
        self._clock = clock
        self._last = None

    def wait(self) -> None:
        """Block until the next request may start, then note its start."""
        now = self._clock()
        if self._last is not None:
            remaining = self.interval - (now - self._last)
            if remaining > 0:
                self._sleep(remaining)
                now = self._clock()
        self._last = now


class OpenAQProvider:
    """Stations and hourly PM10/PM2.5 from OpenAQ v3.

    Args:
        api_key: The OpenAQ key (free, from explore.openaq.org).
        grid: The grid stations are placed in (`grid_fetcher.load_grid`),
            or None to leave ``grid`` null on every station.
        variables: Our variable names to collect (subset of `STATION_VARIABLES`).
        country: ISO 3166-1 alpha-2 code of the stations wanted.
        min_interval_s: Seconds between request starts.
        hourly_limit: Requests per clock hour before the run waits.
        session: A `requests.Session`; one is created when None.
        sleep: Injected for tests.
        clock: Injected for tests (monotonic seconds).
        wall_clock: Injected for tests (seconds since the epoch).
        base_url: The API root.

    Attributes:
        requests_made: Requests sent so far, retries included.
    """

    name = PROVIDER_OPENAQ

    def __init__(self, api_key: str, *, grid: dict | None = None, variables=STATION_VARIABLES,
                 country: str = "GR", min_interval_s: float = MIN_REQUEST_INTERVAL_S,
                 hourly_limit: int = HOURLY_REQUEST_LIMIT, session=None, sleep=time.sleep,
                 clock=time.monotonic, wall_clock=time.time, base_url: str = OPENAQ_BASE_URL):
        if not api_key:
            raise ValueError(f"an OpenAQ API key is required ({API_KEY_VAR})")
        unknown = [name for name in variables if name not in PARAMETER_IDS]
        if unknown:
            raise ValueError(f"OpenAQ provider cannot deliver {unknown}; it knows {list(PARAMETER_IDS)}")
        self._api_key = api_key
        self.grid = grid
        self.variables = tuple(variables)
        self.country = country
        self.base_url = base_url.rstrip("/")
        self._session = session or requests.Session()
        self._sleep = sleep
        self._pacer = _Pacer(min_interval_s, sleep=sleep, clock=clock)
        self._hourly = grid_fetcher.HourlyPacer(hourly_limit, sleep=sleep, wall_clock=wall_clock)
        self.requests_made = 0

    # -- transport ---------------------------------------------------------

    def _request(self, path: str, params: dict | None) -> dict:
        """One GET; raises `OpenAQError` for anything but a JSON object."""
        try:
            resp = self._session.get(f"{self.base_url}{path}", params=params,
                                     headers={API_KEY_HEADER: self._api_key}, timeout=REQUEST_TIMEOUT_S)
        except requests.RequestException as exc:
            raise OpenAQError(reason=redact_secrets(f"{type(exc).__name__}: {exc}",
                                                    (self._api_key,))) from None
        self.requests_made += 1
        self._log_rate_limit(path, resp)
        if not resp.ok:
            raise _parse_error(resp, (self._api_key,))
        try:
            body = resp.json()
        except ValueError:
            raise OpenAQError(resp.status_code, "response is not JSON",
                              (getattr(resp, "text", "") or "")[:MAX_ERROR_BODY_CHARS]) from None
        if not isinstance(body, dict):
            raise OpenAQError(resp.status_code, f"expected a JSON object, got {type(body).__name__}")
        return body

    @staticmethod
    def _log_rate_limit(path: str, resp) -> None:
        """Log OpenAQ's ``x-ratelimit-*`` headers at DEBUG when present."""
        headers = getattr(resp, "headers", None) or {}
        remaining = headers.get("x-ratelimit-remaining")
        if remaining is not None:
            LOGGER.debug("OpenAQ %s: rate limit %s remaining of %s (used %s, reset in %s s)",
                         path, remaining, headers.get("x-ratelimit-limit"),
                         headers.get("x-ratelimit-used"), headers.get("x-ratelimit-reset"))

    def get(self, path: str, params: dict | None = None) -> dict:
        """One request with the pacing and retry policy; returns the JSON body.

        A 429 is waited out for `RETRY_WAIT_RATE_LIMITED_S`, a 5xx or a
        transport failure for `RETRY_WAIT_OTHER_S`, `MAX_ATTEMPTS` attempts
        in all; any other 4xx is raised at once. The provider methods are
        built on this; `probe_stations.py` uses it directly to show raw answers.

        Args:
            path: Endpoint path under the API root, e.g. ``"/locations/2162/latest"``.
            params: Query parameters.

        Returns:
            The decoded JSON object.

        Raises:
            OpenAQError: When the request failed for good.
        """
        attempts = 0
        while True:
            attempts += 1
            self._hourly.reserve(1)
            self._pacer.wait()
            try:
                return self._request(path, params)
            except OpenAQError as exc:
                if not exc.retryable or attempts >= MAX_ATTEMPTS:
                    raise
                wait = RETRY_WAIT_RATE_LIMITED_S if exc.rate_limited else RETRY_WAIT_OTHER_S
                LOGGER.warning("OpenAQ %s attempt %d/%d failed: %s; retrying in %.0f s",
                               path, attempts, MAX_ATTEMPTS, exc, wait)
                self._sleep(wait)

    def _pages(self, path: str, params: dict) -> Iterator[dict]:
        """Yield the ``results`` of every page of a list endpoint."""
        page = 1
        while True:
            body = self.get(path, {**params, "page": page})
            results = body.get("results") or []
            yield from results
            if len(results) < params["limit"] or page >= MAX_PAGES:
                return
            page += 1

    # -- the provider interface -------------------------------------------

    def list_stations(self) -> list:
        """Every reference-grade station of the country with a wanted sensor.

        ``GET /locations?iso=GR&parameters_id=1,2&monitor=true&limit=1000&page=N``.

        Returns:
            ``env_stations`` documents (`normalise_location`), in OpenAQ's order.
        """
        params = {
            "iso": self.country,
            "parameters_id": ",".join(str(PARAMETER_IDS[name]) for name in self.variables),
            "monitor": "true",
            "limit": LOCATIONS_PAGE_LIMIT,
        }
        stations = []
        for raw in self._pages("/locations", params):
            station = normalise_location(raw, self.grid, self.variables)
            if station is not None:
                stations.append(station)
        LOGGER.info("OpenAQ lists %d station(s) in %s with %s", len(stations), self.country,
                    "/".join(self.variables))
        return stations

    def fetch_latest(self, station: dict) -> list:
        """The latest value of each sensor: ``GET /locations/{id}/latest``.

        Args:
            station: An ``env_stations`` document of this provider.

        Returns:
            ``[(hour, variable, value), ...]``.
        """
        body = self.get(f"/locations/{station['provider_id']}/latest")
        return list(normalise_latest(body.get("results") or [], station))

    def fetch_hours(self, station: dict, start: datetime, end: datetime) -> Iterator[tuple]:
        """Hourly means of every sensor between two instants: ``GET /sensors/{id}/hours``.

        Args:
            station: An ``env_stations`` document of this provider.
            start: First instant wanted (aware).
            end: Last instant wanted (aware).

        Yields:
            ``(hour, variable, value)``, sensor by sensor, page by page.
        """
        params = {DATETIME_FROM_PARAM: iso_utc(start), DATETIME_TO_PARAM: iso_utc(end),
                  "limit": HOURS_PAGE_LIMIT}
        for sensor in station.get("sensors") or []:
            results = self._pages(f"/sensors/{sensor['sensor_id']}/hours", params)
            yield from normalise_hours(results, sensor["variable"])


class NoaProvider:
    """Adapter slot for the National Observatory of Athens stations (not available yet).

    The 2018 Allergymap paper combined the crowd's reports with humidity from
    NOA's meteo.gr network and dust from NOA's WRF-Chem forecasts. The feed
    has no public API; access is being requested through the advisor. Once
    granted, this class implements `StationProvider` for it. What the
    adapter needs from NOA:

    * a **station list** with an id that stays the same over time, a name,
      WGS84 coordinates (latitude, longitude) and, if known, the elevation;
    * **hourly values** per station of temperature, relative humidity, wind
      speed and direction, and precipitation (surface pressure if measured),
      with units stated and the hour given in UTC or with an explicit
      offset, and whether the label marks the start or the end of the hour;
    * delivered as **CSV or JSON over HTTPS** (we pull on the hour, as for
      OpenAQ) or pushed to us over SFTP, either is fine, plus a way to ask
      for a past range once, for the backfill.

    The variables are stored under the names already used in
    ``env_snapshots.weather`` (`WEATHER_VARIABLES`), so the correlation
    engine and the map need no new vocabulary. Every method raises
    `NotImplementedError` until then; the configuration can name the
    provider (``"provider": "noa"``) and the pass logs the reason and skips.
    """

    name = PROVIDER_NOA

    def __init__(self, api_key: str = "", **_unused):
        self.variables = WEATHER_VARIABLES

    def list_stations(self) -> list:
        """Not available yet; see the class docstring."""
        raise NotImplementedError(NOA_NOT_AVAILABLE)

    def fetch_latest(self, station: dict) -> list:
        """Not available yet; see the class docstring."""
        raise NotImplementedError(NOA_NOT_AVAILABLE)

    def fetch_hours(self, station: dict, start: datetime, end: datetime) -> Iterator[tuple]:
        """Not available yet; see the class docstring."""
        raise NotImplementedError(NOA_NOT_AVAILABLE)


PROVIDERS = {PROVIDER_OPENAQ: OpenAQProvider, PROVIDER_NOA: NoaProvider}


def make_provider(name: str, api_key: str, **kwargs) -> StationProvider:
    """Instantiate the provider a configuration names.

    Args:
        name: One of `PROVIDERS`.
        api_key: The provider's key.
        **kwargs: Passed to the provider (``grid``, ``variables``, ...).

    Returns:
        The provider.

    Raises:
        ValueError: For an unknown name.
    """
    try:
        factory = PROVIDERS[name]
    except KeyError:
        raise ValueError(f"unknown station provider {name!r}; known: {sorted(PROVIDERS)}") from None
    return factory(api_key, **kwargs)
