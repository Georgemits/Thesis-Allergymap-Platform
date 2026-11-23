"""
Daily collection scheduler for the AllergyMap crowdsensing platform.

Runs the environmental data pipeline on a repeating daily schedule so the
platform accumulates a continuous observational record instead of depending on
manual, ad-hoc fetches.

Each scheduled *cycle* executes up to five passes:

  1. Forecast pass. Fetches the Open-Meteo forecast window and attaches
     Google's daily Universal Pollen Index (UPI) where available. Google's
     Pollen API is forecast-only and exposes no historical endpoint, so this
     pass captures values that cannot be recovered retroactively. This is the
     pass that must not be missed.

  2. Reanalysis pass. Re-fetches the last N days from Open-Meteo. Because
     `mongo_importer` upserts on (city, timestamp), hours that were first
     stored as forecasts are progressively overwritten by Open-Meteo's
     analysed values for the same hours. The collection therefore converges
     towards observed conditions with no manual correction step.

  3. Grid pass. Fetches the heatmap variables (six pollen species, dust,
     PM10, PM2.5) for every cell of the Greece-wide grid (`greece_grid.json`)
     over the last two days and the coming five, and stores them as hourly
     and daily frames (`grid_fetcher.py`, `grid_store.py`). The window
     overlaps the previous cycle's, so analysed hours replace forecast hours
     here too, and NaN never overwrites a stored value.

  4. Weather grid pass. The same grid and the same storage, for the map's
     weather layer: air temperature and relative humidity from Open-Meteo's
     weather forecast API. It costs as many calls as the grid pass (one per
     cell), so it runs in the other cycle of the day (`weather_grid_pass`).

     The two grid passes are once-a-day passes whatever the machine does.
     A pass whose scheduled time went by without it (the collector was not
     running, or the machine slept through the cycle) is caught up as soon
     as the collector starts or wakes; and a scheduled cycle leaves out a
     pass that ran less than `min_interval_hours` ago, so a late pass is not
     followed by the regular one the same day. A laptop that is closed at
     06:00 or 18:00 still gets each pass once a day, and restarting the
     collector costs no calls.

  5. Stations gap fill. Re-fetches the last `gap_fill_hours` of measured
     PM10/PM2.5 for every monitoring station (`station_fetcher.py`,
     `station_store.py`), so hours the hourly pass missed, or values the
     provider has since revised, are filled in.

Independently of the cycles, a *stations pass* runs every hour at minute
`stations_pass.every_hour_at_minute` and stores the latest measured value of
every station, so the map shows measurements next to the model field within
the hour. It needs `OPENAQ_API_KEY`; without it the pass is skipped with one
log line.

All passes are idempotent: running a cycle twice on the same day leaves the
database in the same state.

Configuration is read from a JSON file (`collector_config.json`, committed
with safe non-secret defaults) and may be overridden per run from the command
line. No schedule, location, or connection parameter is hard-coded. Secrets
(MONGO_URI, GOOGLE_POLLEN_API_KEY, OPENAQ_API_KEY) come from the environment
or .env only.

Usage (CLI):
    python scheduler.py                        # run forever on the configured schedule
    python scheduler.py --once                 # single cycle, then exit (cron / CI)
    python scheduler.py --backfill 92          # one-off historical load, then exit
    python scheduler.py --grid-only            # one grid pass, then exit
    python scheduler.py --grid-backfill 2026-05-01 2026-10-31
                                               # daily grid history, in chunks
    python scheduler.py --weather-grid-only    # one weather grid pass, then exit
    python scheduler.py --stations-only        # one stations pass (latest values), then exit
    python scheduler.py --stations-backfill 2026-01-01 2026-10-31
                                               # hourly station history, in chunks
    python scheduler.py --run-at 06:00,18:00   # override the schedule for this run
    python scheduler.py --once --dry-run       # fetch and report, write nothing

Exit codes:
    0: success.
    1: configuration error or fatal runtime failure.
    3: a grid backfill stopped at the daily call budget, or Open-Meteo
       refused with its daily limit; rerun it tomorrow from the date printed
       in the log. (A backfill takes what Open-Meteo's daily allowance
       leaves after the grid passes: its chunks get shorter when both
       passes are enabled.)
"""

import argparse
import json
import logging
import signal
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pandas as pd

import grid_fetcher
import grid_store
import station_fetcher
import station_store
from mongo_importer import get_mongo_uri, import_dataframe
from open_meteo_fetcher import GREEK_LOCATIONS, run_for_location

# ---------------------------------------------------------------------------
# Defaults and paths
# ---------------------------------------------------------------------------
MODULE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = MODULE_DIR / "collector_config.json"

#: Fallback configuration, used for any key the config file does not define.
DEFAULT_CONFIG: dict = {
    "timezone": "Europe/Athens",
    "run_at": ["06:00", "18:00"],
    "cities": None,
    "output_dir": "output",
    "retention_days": 14,
    "forecast_pass": {"enabled": True, "pollen_source": "google"},
    "reanalysis_pass": {"enabled": True, "days": 3, "pollen_source": "open_meteo"},
    "backfill": {"days": 92, "pollen_source": "open_meteo"},
    "grid_pass": {
        "enabled": True,
        "grid_file": "greece_grid.json",
        # The CAMS European forecast is issued once a day and reaches
        # Open-Meteo by mid-morning UTC, so the evening cycle sees a new
        # run and the morning cycle would only repeat the previous one.
        # Running the grid once a day halves what it costs in calls.
        "run_at": ["18:00"],
        "variables": list(grid_fetcher.GRID_VARIABLES),
        # Two past days so that yesterday is complete in Athens local time
        # (the window starts at 00:00 UTC), five forecast days: Open-Meteo's
        # default and the CAMS horizon (pollen stops after four).
        "past_days": 2,
        "forecast_days": 5,
        "batch_size": grid_fetcher.DEFAULT_BATCH_SIZE,
        "min_request_interval_s": grid_fetcher.MIN_REQUEST_INTERVAL_S,
        # Open-Meteo allows 5,000 calls per clock hour; a run that would go
        # over waits for the next hour instead.
        "hourly_call_limit": grid_fetcher.HOURLY_CALL_LIMIT,
        "hourly_retention_days": 30,
        "daily_retention_days": 400,
        # Open-Meteo calls one run may spend. A grid backfill of two chunks
        # (~5,900 calls) plus the daily grid pass (~3,000) stays under the
        # free tier's 10,000 a day.
        "call_budget": 6000,
        # Local days per backfill request, at most; with the one-day lead-in
        # that is 14 days, the most Open-Meteo counts as two calls per
        # location. A backfill shortens its chunks to what the daily
        # allowance leaves after the grid passes (daily_call_limit).
        "backfill_chunk_days": 13,
        # A scheduled cycle leaves the pass out when it ran less than this
        # many hours ago (a late, caught-up pass is then not followed by the
        # regular one in the same day of Open-Meteo's allowance); 0 runs it
        # in every one of its cycles.
        "min_interval_hours": 16,
        # Open-Meteo's free allowance per day, and what of it is kept back
        # for the city passes and for retries. A grid backfill may spend
        # what is left after the enabled grid passes (each once a day);
        # null for no check.
        "daily_call_limit": 10000,
        "daily_call_reserve": 500,
    },
    "weather_grid_pass": {
        "enabled": True,
        "grid_file": "greece_grid.json",
        # The Open-Meteo service asked (grid_fetcher.GRID_APIS).
        "api": "weather",
        # One call per cell, like the grid pass, so it gets the other cycle
        # of the day: each pass then has its clock hour (5,000 calls) to
        # itself, and the day's total stays near 6,000 of the 10,000 allowed.
        "run_at": ["06:00"],
        "variables": list(grid_fetcher.WEATHER_GRID_VARIABLES),
        "past_days": 2,
        "forecast_days": 5,
        "batch_size": grid_fetcher.DEFAULT_BATCH_SIZE,
        "min_request_interval_s": grid_fetcher.MIN_REQUEST_INTERVAL_S,
        "hourly_call_limit": grid_fetcher.HOURLY_CALL_LIMIT,
        # The frames share the grid pass's collections; keep the two
        # retention windows equal, since either pass prunes for both.
        "hourly_retention_days": 30,
        "daily_retention_days": 400,
        "call_budget": 6000,
        # As in grid_pass: a cycle leaves the pass out when it ran less
        # than this many hours ago.
        "min_interval_hours": 16,
    },
    "stations_pass": {
        "enabled": True,
        # The provider adapter (station_fetcher.PROVIDERS): "openaq" is
        # implemented, "noa" is the documented slot for the NOA feed.
        "provider": "openaq",
        "country": "GR",
        "variables": list(station_fetcher.STATION_VARIABLES),
        # The hourly "latest" pass: every hour at this minute, independent of
        # the cycles. EEA data reach OpenAQ some minutes after the hour.
        "every_hour_at_minute": 20,
        # The "hours" gap fill re-fetches this many hours in the cycles named
        # by gap_fill_run_at (null: every cycle).
        "gap_fill_hours": 48,
        "gap_fill_run_at": ["18:00"],
        # OpenAQ's free tier: 60 requests a minute, 2,000 an hour.
        "max_requests_per_minute": 50,
        "max_requests_per_hour": station_fetcher.HOURLY_REQUEST_LIMIT,
        "retention_days": 400,
        # The station list is fetched again when the stored one is older.
        "station_list_refresh_hours": 24,
        # Stations whose last value at the provider is older than this are
        # kept in the list but not asked for values: the feed lists retired
        # monitors and superseded ids of the same site (last value months or
        # years ago) next to the live ones.
        "active_within_days": 30,
        # UTC days per --stations-backfill request and sensor; 1,000 hours
        # (41 days) is one page of /hours.
        "backfill_chunk_days": 30,
        "grid_file": "greece_grid.json",
    },
}

VALID_POLLEN_SOURCES = ("google", "open_meteo")

#: The configuration blocks that describe a pass over the Greece-wide grid,
#: with the Open-Meteo service each reads unless its ``api`` says otherwise.
GRID_BLOCKS = {"grid_pass": "air_quality", "weather_grid_pass": "weather"}

#: Exit code of a grid backfill that stopped at the call budget.
EXIT_BUDGET_REACHED = 3

LOGGER = logging.getLogger("allergymap.scheduler")

#: Flipped by SIGINT/SIGTERM so the sleep loop can exit between cycles.
_STOP_REQUESTED = False


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def _deep_merge(base: dict, override: dict) -> dict:
    """Return `base` updated recursively with `override`.

    Nested dictionaries are merged key by key; every other value is replaced
    outright. Neither input is mutated.

    Args:
        base: Defaults.
        override: Values that take precedence.

    Returns:
        A new merged dictionary.
    """
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config(path: Path) -> dict:
    """Load the collector configuration, falling back to built-in defaults.

    Args:
        path: Path to a JSON configuration file. A missing file is not an
            error; the defaults are used and a warning is logged.

    Returns:
        The effective configuration dictionary.

    Raises:
        ValueError: If the file exists but is not valid JSON.
    """
    if not path.exists():
        LOGGER.warning("No config file at %s — using built-in defaults.", path)
        return dict(DEFAULT_CONFIG)

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not valid JSON: {exc}") from exc

    if not isinstance(raw, dict):
        raise ValueError(f"{path} must contain a JSON object at the top level.")

    LOGGER.info("Loaded configuration from %s", path)
    return _deep_merge(DEFAULT_CONFIG, raw)


def apply_overrides(config: dict, args: argparse.Namespace) -> dict:
    """Apply command-line overrides on top of the file configuration.

    Args:
        config: Configuration as loaded from disk.
        args: Parsed command-line arguments.

    Returns:
        A new configuration dictionary with the overrides applied.
    """
    overrides: dict = {}

    if args.run_at:
        overrides["run_at"] = [item.strip() for item in args.run_at.split(",") if item.strip()]
    if args.timezone:
        overrides["timezone"] = args.timezone
    if args.cities:
        overrides["cities"] = [item.strip() for item in args.cities.split(",") if item.strip()]
    if args.output_dir:
        overrides["output_dir"] = args.output_dir
    if args.retention_days is not None:
        overrides["retention_days"] = args.retention_days
    if args.pollen_source:
        overrides["forecast_pass"] = {"pollen_source": args.pollen_source}
        overrides["backfill"] = {"pollen_source": args.pollen_source}

    return _deep_merge(config, overrides) if overrides else config


def validate_config(config: dict) -> None:
    """Fail fast on a configuration the scheduler cannot honour.

    Args:
        config: The effective configuration.

    Raises:
        ValueError: If any value is missing, malformed, or out of range.
    """
    try:
        ZoneInfo(config["timezone"])
    except (ZoneInfoNotFoundError, KeyError, TypeError) as exc:
        raise ValueError(f"Invalid timezone {config.get('timezone')!r}: {exc}") from exc

    run_at = config.get("run_at")
    if not isinstance(run_at, list) or not run_at:
        raise ValueError("'run_at' must be a non-empty list of 'HH:MM' strings.")
    for value in run_at:
        _parse_clock_time(value)

    for pass_name in ("forecast_pass", "reanalysis_pass", "backfill"):
        source = config.get(pass_name, {}).get("pollen_source", "open_meteo")
        if source not in VALID_POLLEN_SOURCES:
            raise ValueError(
                f"{pass_name}.pollen_source must be one of {VALID_POLLEN_SOURCES}, got {source!r}"
            )

    days = config.get("reanalysis_pass", {}).get("days", 0)
    if not isinstance(days, int) or not 0 <= days <= 92:
        raise ValueError("reanalysis_pass.days must be an integer between 0 and 92.")

    backfill_days = config.get("backfill", {}).get("days", 0)
    if not isinstance(backfill_days, int) or not 0 < backfill_days <= 92:
        raise ValueError(
            "backfill.days must be an integer between 1 and 92 "
            "(Open-Meteo's air-quality archive limit)."
        )

    unknown = set(config.get("cities") or []) - set(GREEK_LOCATIONS)
    if unknown:
        raise ValueError(
            f"Unknown cities in configuration: {sorted(unknown)}. "
            f"Available: {sorted(GREEK_LOCATIONS)}"
        )

    cycle_times = {_parse_clock_time(value) for value in run_at}
    for block in GRID_BLOCKS:
        grid = config.get(block) or {}
        validate_grid_config(grid, block)
        if grid.get("enabled", True) and grid.get("run_at"):
            missing = [value for value in grid["run_at"]
                       if _parse_clock_time(value) not in cycle_times]
            if missing:
                raise ValueError(f"{block}.run_at {missing} are not cycle times in run_at {run_at}.")

    stations = config.get("stations_pass") or {}
    validate_stations_config(stations)
    if stations.get("enabled", True) and stations.get("gap_fill_run_at"):
        missing = [value for value in stations["gap_fill_run_at"]
                   if _parse_clock_time(value) not in cycle_times]
        if missing:
            raise ValueError(f"stations_pass.gap_fill_run_at {missing} are not cycle times in "
                             f"run_at {run_at}.")


def _check_int(settings: dict, key: str, low: int, high: int, block: str = "grid_pass") -> None:
    """Raise ValueError unless ``settings[key]`` is an int in ``[low, high]``."""
    value = settings.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{block}.{key} must be an integer between {low} and {high}, got {value!r}")


def validate_grid_config(settings: dict, block: str = "grid_pass") -> None:
    """Fail fast on a grid pass configuration the collector cannot honour.

    Args:
        settings: A grid block of the configuration (``grid_pass`` or
            ``weather_grid_pass``).
        block: Its name, for the error messages.

    Raises:
        ValueError: If any value is malformed or out of range, or the grid
            file is missing while the pass is enabled.
    """
    if not settings.get("enabled", True):
        return
    if not resolve_grid_path(settings).exists():
        raise ValueError(f"{block}.grid_file not found: {resolve_grid_path(settings)}")

    api = settings.get("api", GRID_BLOCKS.get(block, "air_quality"))
    if api not in grid_fetcher.GRID_APIS:
        raise ValueError(f"{block}.api must be one of {sorted(grid_fetcher.GRID_APIS)}, got {api!r}")

    run_at = settings.get("run_at")
    if run_at is not None:
        if not isinstance(run_at, list) or not run_at:
            raise ValueError(f"{block}.run_at must be a non-empty list of 'HH:MM' strings, or null.")
        for value in run_at:
            _parse_clock_time(value)

    variables = settings.get("variables")
    if not isinstance(variables, list) or not variables or \
            not all(isinstance(name, str) and name for name in variables):
        raise ValueError(f"{block}.variables must be a non-empty list of variable names.")

    _check_int(settings, "past_days", 0, 92, block)
    _check_int(settings, "forecast_days", 0, 7, block)
    _check_int(settings, "batch_size", 1, 500, block)
    _check_int(settings, "hourly_call_limit", 100, 5000, block)
    _check_int(settings, "hourly_retention_days", 0, 3660, block)
    _check_int(settings, "daily_retention_days", 0, 3660, block)
    if block == "grid_pass" or "backfill_chunk_days" in settings:
        _check_int(settings, "backfill_chunk_days", 1, 13, block)

    interval = settings.get("min_request_interval_s")
    if isinstance(interval, bool) or not isinstance(interval, (int, float)) or interval < 0:
        raise ValueError(f"{block}.min_request_interval_s must be a number >= 0.")

    budget = settings.get("call_budget")
    if budget is not None and (isinstance(budget, bool) or not isinstance(budget, (int, float))
                               or budget <= 0):
        raise ValueError(f"{block}.call_budget must be a positive number, or null for no limit.")

    hours = settings.get("min_interval_hours", 0)
    if isinstance(hours, bool) or not isinstance(hours, (int, float)) or not 0 <= hours <= 168:
        raise ValueError(f"{block}.min_interval_hours must be a number between 0 and 168.")

    daily_limit = settings.get("daily_call_limit")
    if daily_limit is not None and (isinstance(daily_limit, bool)
                                    or not isinstance(daily_limit, (int, float)) or daily_limit <= 0):
        raise ValueError(f"{block}.daily_call_limit must be a positive number, or null for no check.")
    reserve = settings.get("daily_call_reserve", 0)
    if isinstance(reserve, bool) or not isinstance(reserve, (int, float)) or reserve < 0:
        raise ValueError(f"{block}.daily_call_reserve must be a number >= 0.")


def validate_stations_config(settings: dict) -> None:
    """Fail fast on a stations pass configuration the collector cannot honour.

    Args:
        settings: The ``stations_pass`` block of the configuration.

    Raises:
        ValueError: If any value is malformed or out of range, the provider
            is unknown, a variable is one the provider cannot deliver, or the
            grid file is missing while the pass is enabled.
    """
    if not settings.get("enabled", True):
        return
    provider = settings.get("provider")
    if provider not in station_fetcher.PROVIDERS:
        raise ValueError(f"stations_pass.provider must be one of {sorted(station_fetcher.PROVIDERS)}, "
                         f"got {provider!r}")

    country = settings.get("country")
    if not isinstance(country, str) or len(country) != 2 or not country.isalpha():
        raise ValueError(f"stations_pass.country must be a two-letter ISO code, got {country!r}")

    variables = settings.get("variables")
    if not isinstance(variables, list) or not variables or \
            not all(isinstance(name, str) and name for name in variables):
        raise ValueError("stations_pass.variables must be a non-empty list of variable names.")
    if provider == station_fetcher.PROVIDER_OPENAQ:
        unknown = [name for name in variables if name not in station_fetcher.PARAMETER_IDS]
        if unknown:
            raise ValueError(f"stations_pass.variables {unknown} are not measured by the OpenAQ "
                             f"provider; it knows {sorted(station_fetcher.PARAMETER_IDS)}.")

    run_at = settings.get("gap_fill_run_at")
    if run_at is not None:
        if not isinstance(run_at, list) or not run_at:
            raise ValueError("stations_pass.gap_fill_run_at must be a non-empty list of 'HH:MM' "
                             "strings, or null.")
        for value in run_at:
            _parse_clock_time(value)

    block = "stations_pass"
    _check_int(settings, "every_hour_at_minute", 0, 59, block)
    _check_int(settings, "gap_fill_hours", 1, 720, block)
    _check_int(settings, "max_requests_per_minute", 1, 60, block)
    _check_int(settings, "max_requests_per_hour", 1, 2000, block)
    _check_int(settings, "retention_days", 0, 3660, block)
    _check_int(settings, "station_list_refresh_hours", 1, 720, block)
    _check_int(settings, "active_within_days", 1, 3650, block)
    _check_int(settings, "backfill_chunk_days", 1, 41, block)

    if not resolve_grid_path(settings).exists():
        raise ValueError(f"stations_pass.grid_file not found: {resolve_grid_path(settings)}")


def resolve_grid_path(settings: dict) -> Path:
    """Absolute path of the grid file named in a pass's settings (``grid_file``)."""
    configured = Path(settings.get("grid_file") or "greece_grid.json")
    return configured if configured.is_absolute() else MODULE_DIR / configured


def resolve_locations(config: dict) -> dict:
    """Return the {city: coordinates} mapping this run should cover.

    Args:
        config: The effective configuration. A null or empty `cities` entry
            means every city in `GREEK_LOCATIONS`.

    Returns:
        A mapping of city name to its latitude/longitude dictionary.
    """
    selected = config.get("cities")
    if not selected:
        return dict(GREEK_LOCATIONS)
    return {city: GREEK_LOCATIONS[city] for city in selected}


def resolve_output_dir(config: dict) -> Path:
    """Return the output directory as an absolute path.

    Args:
        config: The effective configuration.

    Returns:
        The configured directory, resolved relative to this module when the
        configured value is not already absolute.
    """
    configured = Path(config.get("output_dir") or "output")
    return configured if configured.is_absolute() else MODULE_DIR / configured


# ---------------------------------------------------------------------------
# Pipeline passes
# ---------------------------------------------------------------------------

def fetch_locations(
    locations: dict,
    mode: str,
    output_dir: Path,
    days: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> pd.DataFrame:
    """Fetch one mode for every location and concatenate the results.

    A failure for one city is logged and skipped rather than aborting the
    cycle, so a single unreachable location cannot cost a whole day of data.

    Args:
        locations: Mapping of city name to coordinates.
        mode: One of 'forecast', 'past', or 'historical', as understood by
            `open_meteo_fetcher.run_for_location`.
        output_dir: Directory for the intermediate CSV/JSON artefacts.
        days: Number of past days, for mode='past'.
        start_date: Range start 'YYYY-MM-DD', for mode='historical'.
        end_date: Range end 'YYYY-MM-DD', for mode='historical'.

    Returns:
        The concatenated hourly DataFrame, empty if every city failed.
    """
    frames: list[pd.DataFrame] = []
    for city, coords in locations.items():
        try:
            frame = run_for_location(
                name=city,
                lat=coords["latitude"],
                lon=coords["longitude"],
                mode=mode,
                days=days,
                start_date=start_date,
                end_date=end_date,
                output_dir=output_dir,
            )
            if not frame.empty:
                frames.append(frame)
        except Exception as exc:  # noqa: BLE001 - one city must not kill the cycle
            LOGGER.error("Fetch failed for %s (mode=%s): %s", city, mode, exc)

    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


def run_pass(
    label: str,
    locations: dict,
    mode: str,
    pollen_source: str,
    output_dir: Path,
    mongo_uri: str,
    days: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    dry_run: bool = False,
) -> int:
    """Run a single fetch-and-upsert pass.

    Args:
        label: Human-readable pass name, used in log lines.
        locations: Mapping of city name to coordinates.
        mode: 'forecast', 'past', or 'historical'.
        pollen_source: 'google' or 'open_meteo'.
        output_dir: Directory for the intermediate artefacts.
        mongo_uri: MongoDB connection string.
        days: Number of past days, for mode='past'.
        start_date: Range start 'YYYY-MM-DD', for mode='historical'.
        end_date: Range end 'YYYY-MM-DD', for mode='historical'.
        dry_run: When true, fetch and report but write nothing to MongoDB.

    Returns:
        The number of documents inserted or modified (0 on a dry run).
    """
    LOGGER.info("[%s] fetching %d location(s), mode=%s, days=%s", label, len(locations), mode, days)
    frame = fetch_locations(
        locations, mode=mode, output_dir=output_dir, days=days,
        start_date=start_date, end_date=end_date,
    )

    if frame.empty:
        LOGGER.warning("[%s] no rows fetched — skipping import.", label)
        return 0

    LOGGER.info("[%s] fetched %d hourly rows", label, len(frame))

    if dry_run:
        LOGGER.info("[%s] dry run — not writing to MongoDB.", label)
        return 0

    affected = import_dataframe(frame, mongo_uri, pollen_source=pollen_source)
    LOGGER.info("[%s] %d document(s) inserted or updated (pollen_source=%s)",
                label, affected, pollen_source)
    return affected


def run_cycle(config: dict, mongo_uri: str, dry_run: bool = False,
              skip_grid: bool = False, slot: str | None = None,
              skip_stations: bool = False, skip_weather_grid: bool = False,
              only_if_due: bool = False, catching_up: bool = False) -> int:
    """Run one full collection cycle: forecast, reanalysis, the two grid
    passes, stations gap fill.

    Args:
        config: The effective configuration.
        mongo_uri: MongoDB connection string.
        dry_run: When true, write nothing to MongoDB.
        skip_grid: When true, leave the grid pass out of this cycle.
        slot: The scheduled time ('HH:MM') that triggered this cycle, or
            None for a cycle started by hand (`--once`). Each grid pass runs
            only in the slots listed in its ``run_at`` and the stations gap
            fill in those of ``stations_pass.gap_fill_run_at``; a cycle
            started by hand always runs all of them.
        skip_stations: When true, leave the stations gap fill out of this cycle.
        skip_weather_grid: When true, leave the weather grid pass out of
            this cycle.
        only_if_due: When true, a grid pass that ran less than its
            ``min_interval_hours`` ago is left out (the scheduler's own
            cycles; a cycle started by hand runs it).
        catching_up: When true, this cycle stands in for cycle times the
            machine slept through: a grid pass runs only if its own
            scheduled time went by without it (`grid_pass_not_due`).

    Returns:
        The total number of documents inserted or modified.
    """
    due = {"catching_up": True} if catching_up else {"only_if_due": True} if only_if_due else {}
    locations = resolve_locations(config)
    output_dir = resolve_output_dir(config)
    total = 0

    forecast = config.get("forecast_pass", {})
    if forecast.get("enabled", True):
        total += run_pass(
            label="forecast",
            locations=locations,
            mode="forecast",
            pollen_source=forecast.get("pollen_source", "google"),
            output_dir=output_dir,
            mongo_uri=mongo_uri,
            dry_run=dry_run,
        )

    reanalysis = config.get("reanalysis_pass", {})
    if reanalysis.get("enabled", True) and reanalysis.get("days", 0) > 0:
        total += run_pass(
            label="reanalysis",
            locations=locations,
            mode="past",
            pollen_source=reanalysis.get("pollen_source", "open_meteo"),
            output_dir=output_dir,
            mongo_uri=mongo_uri,
            days=reanalysis["days"],
            dry_run=dry_run,
        )

    pruned = prune_output(output_dir, config.get("retention_days"))
    if pruned:
        LOGGER.info("Pruned %d intermediate file(s) older than %s day(s).",
                    pruned, config.get("retention_days"))

    grid = config.get("grid_pass", {})
    if grid.get("enabled", True) and not skip_grid and grid_runs_in_slot(grid, slot):
        try:
            total += run_grid_pass(config, mongo_uri, dry_run=dry_run, **due)
        except Exception as exc:  # noqa: BLE001 - the city data is already stored
            LOGGER.exception("Grid pass failed: %s", exc)

    weather = config.get("weather_grid_pass", {})
    if weather.get("enabled", True) and not skip_weather_grid and grid_runs_in_slot(weather, slot):
        try:
            total += run_weather_grid_pass(config, mongo_uri, dry_run=dry_run, **due)
        except Exception as exc:  # noqa: BLE001 - never fatal to the cycle
            LOGGER.exception("Weather grid pass failed: %s", exc)

    stations = _stations_settings(config)
    if stations.get("enabled", True) and not skip_stations and stations_gap_fill_in_slot(stations, slot):
        try:
            total += run_stations_pass(config, mongo_uri, dry_run=dry_run, mode="hours")
        except Exception as exc:  # noqa: BLE001 - never fatal to the cycle
            LOGGER.exception("Stations gap fill failed: %s", exc)

    LOGGER.info("Cycle complete — %d document(s) affected in total.", total)
    return total


# ---------------------------------------------------------------------------
# Grid pass (Greece-wide heatmap)
# ---------------------------------------------------------------------------

def grid_runs_in_slot(settings: dict, slot: str | None) -> bool:
    """Whether the grid pass belongs to a cycle.

    Args:
        settings: The ``grid_pass`` configuration block.
        slot: The cycle's scheduled time, or None for a cycle run by hand.

    Returns:
        True for a cycle run by hand, for a configuration without
        ``run_at``, and for a slot that ``run_at`` lists.

    Examples:
        >>> grid_runs_in_slot({"run_at": ["18:00"]}, "06:00")
        False
        >>> grid_runs_in_slot({"run_at": ["18:00"]}, None)
        True
    """
    wanted = settings.get("run_at")
    if slot is None or not wanted:
        return True
    return _parse_clock_time(slot) in {_parse_clock_time(value) for value in wanted}


def _log_grid_fetch(label: str, result) -> None:
    """Log what a grid fetch brought back, variable by variable."""
    LOGGER.info("[%s] %d hour(s) x %d cell(s), %.0f call(s), %d failed batch(es) "
                "(%d more answered when asked again), "
                "model grid point at most %.1f km from a cell centre",
                label, len(result.times), result.n_cells, result.calls_used,
                result.batches_failed, getattr(result, "batches_recovered", 0), result.max_offset_km)
    for variable in result.values:
        LOGGER.info("[%s] %-15s coverage %5.1f%%", label, variable,
                    100 * result.coverage(variable))


def store_grid_result(db, grid: dict, result, settings: dict, now: datetime, label: str,
                      daily_dates: tuple | None = None) -> int:
    """Write a fetch result as hourly and daily frames.

    Args:
        db: Database.
        grid: The grid definition.
        result: A `grid_fetcher.GridFetchResult`.
        settings: The ``grid_pass`` configuration block.
        now: Current instant (aware UTC).
        label: Pass name for the log.
        daily_dates: ``(first, last)`` ``YYYY-MM-DD`` bounds for the daily
            frames, or None to store every complete day in the result.

    Returns:
        Documents inserted or modified.
    """
    grid_store.upsert_grid_definition(db, grid, settings["variables"], now)
    inserted, modified = grid_store.upsert_hourly_frames(
        db, grid["grid_id"], result.times, result.values, now,
        not_before=grid_store.hourly_not_before(now, settings.get("hourly_retention_days")),
    )
    LOGGER.info("[%s] hourly frames: %d inserted, %d updated", label, inserted, modified)

    frames = grid_store.daily_aggregates(result.times, result.values, settings.get("timezone")
                                         or grid_store.LOCAL_TIMEZONE)
    if daily_dates is not None:
        first, last = daily_dates
        frames = [frame for frame in frames if first <= frame.date <= last]
    added, changed = grid_store.upsert_daily_frames(db, grid["grid_id"], frames, now)
    LOGGER.info("[%s] daily frames: %d inserted, %d updated (%d day(s))",
                label, added, changed, len({frame.date for frame in frames}))
    return inserted + modified + added + changed


def run_grid_pass(config: dict, mongo_uri: str, dry_run: bool = False,
                  now: datetime | None = None, only_if_due: bool = False,
                  catching_up: bool = False) -> int:
    """Fetch the rolling window for every grid cell and store it.

    Args:
        config: The effective configuration.
        mongo_uri: MongoDB connection string.
        dry_run: When true, fetch and report but write nothing.
        now: Current instant, for tests.
        only_if_due: When true, do nothing if the pass ran less than
            ``grid_pass.min_interval_hours`` ago (a scheduled cycle).
        catching_up: When true, do nothing unless the pass's scheduled time
            went by without it (see `grid_pass_not_due`).

    Returns:
        Documents inserted or modified (0 on a dry run, or when not due).
    """
    return _run_grid_block("grid_pass", "grid", config, mongo_uri, dry_run=dry_run, now=now,
                           only_if_due=only_if_due, catching_up=catching_up)


def run_weather_grid_pass(config: dict, mongo_uri: str, dry_run: bool = False,
                          now: datetime | None = None, only_if_due: bool = False,
                          catching_up: bool = False) -> int:
    """Fetch temperature and humidity for every grid cell and store them.

    The map's weather layer: the same grid, window, pacing and storage as
    `run_grid_pass`, read from Open-Meteo's weather forecast API and
    configured by ``weather_grid_pass``. The frames land in the same
    collections under their own variable names, so everything that reads a
    frame (the backend, the map) treats them like any other variable.

    Args:
        config: The effective configuration.
        mongo_uri: MongoDB connection string.
        dry_run: When true, fetch and report but write nothing.
        now: Current instant, for tests.
        only_if_due: When true, do nothing if the pass ran less than
            ``weather_grid_pass.min_interval_hours`` ago.
        catching_up: When true, do nothing unless the pass's scheduled time
            went by without it.

    Returns:
        Documents inserted or modified (0 on a dry run, or when not due).
    """
    return _run_grid_block("weather_grid_pass", "weather-grid", config, mongo_uri,
                           dry_run=dry_run, now=now, only_if_due=only_if_due,
                           catching_up=catching_up)


#: The hourly pacers of this process, by limit. Open-Meteo states its
#: free-tier limits for its API as a whole and does not say that the
#: air-quality and the weather service are counted apart, so the grid pass
#: and the weather grid pass count together when they fall in the same clock
#: hour (a cycle run by hand runs both).
_hourly_pacers: dict = {}


def shared_hourly_pacer(limit: float):
    """The process-wide `grid_fetcher.HourlyPacer` for a calls-per-hour limit.

    Args:
        limit: Calls the process allows itself per clock hour.

    Returns:
        The pacer for that limit, created on first use. It rolls over by
        itself at every clock hour, so passes in different hours do not
        affect each other.
    """
    pacer = _hourly_pacers.get(limit)
    if pacer is None:
        pacer = _hourly_pacers[limit] = grid_fetcher.HourlyPacer(limit)
    return pacer


def last_grid_pass(settings: dict, grid: dict, mongo_uri: str, now: datetime) -> datetime | None:
    """When a grid block's pass last ran, read from what it stored.

    The stored frames are the record: `grid_store.latest_forecast_fetch`
    gives when the frames of the block's first variable for the coming hours
    were fetched, which only a pass does (a history backfill writes past
    hours). A pass by another process, or one from before the collector was
    restarted, counts too.

    Args:
        settings: The block's settings (``variables``).
        grid: The grid definition (``grid_id``).
        mongo_uri: MongoDB connection string.
        now: Current instant (aware).

    Returns:
        The time of that pass (aware UTC), or None when no frame for the
        coming hours is stored: a new database, or a collector that was off
        for longer than its forecast reaches.
    """
    client, db = grid_store.connect(mongo_uri)
    try:
        return grid_store.latest_forecast_fetch(db, grid["grid_id"], settings["variables"][0], now)
    finally:
        client.close()


def previous_run_time(now: datetime, run_at: list[str]) -> datetime:
    """Return the latest scheduled moment at or before `now`.

    Args:
        now: The current time, timezone-aware.
        run_at: Daily run times as 'HH:MM' strings.

    Returns:
        The most recent run time, rolling back to yesterday when none of
        the configured times has come yet today.

    Examples:
        >>> from zoneinfo import ZoneInfo
        >>> tz = ZoneInfo("Europe/Athens")
        >>> previous_run_time(datetime(2026, 11, 21, 10, 0, tzinfo=tz), ["18:00"]).isoformat()
        '2026-11-20T18:00:00+02:00'
        >>> previous_run_time(datetime(2026, 11, 21, 18, 0, tzinfo=tz), ["06:00", "18:00"]).isoformat()
        '2026-11-21T18:00:00+02:00'
    """
    candidates = []
    for value in run_at:
        hour, minute = _parse_clock_time(value)
        today = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        candidates.append(today if today <= now else today - timedelta(days=1))
    return max(candidates)


def grid_pass_not_due(settings: dict, config: dict, grid: dict, mongo_uri: str, now: datetime,
                      catching_up: bool = False) -> str | None:
    """Why a pass over the grid should not run now, or None when it should.

    Two rules keep a grid pass to one run a day whatever the machine does:

    * In a scheduled cycle the pass is left out when it ran less than
      ``min_interval_hours`` ago (it was caught up earlier in the day).
    * When catching up (the collector has just started, or woke after the
      machine slept through a cycle time) the pass runs only if its own
      latest scheduled time went by without it.

    Args:
        settings: The block's settings (``run_at``, ``min_interval_hours``,
            ``variables``).
        config: The effective configuration (``run_at``, ``timezone``).
        grid: The grid definition.
        mongo_uri: MongoDB connection string.
        now: Current instant (aware).
        catching_up: Which of the two rules applies.

    Returns:
        A sentence for the log, or None when the pass is due.
    """
    interval = settings.get("min_interval_hours") or 0
    if not catching_up and not interval:
        return None
    last = last_grid_pass(settings, grid, mongo_uri, now)
    if last is None:
        return None
    tz = ZoneInfo(config.get("timezone") or DEFAULT_CONFIG["timezone"])
    if catching_up:
        slots = settings.get("run_at") or config.get("run_at") or DEFAULT_CONFIG["run_at"]
        scheduled = previous_run_time(now.astimezone(tz), slots)
        if last >= scheduled:
            return (f"its pass of {scheduled.isoformat(timespec='minutes')} is done "
                    f"(it ran at {last.astimezone(tz).isoformat(timespec='minutes')})")
        return None
    age = (now - last).total_seconds() / 3600
    if age < interval:
        return f"it ran {age:.1f} h ago (min_interval_hours: {interval:g})"
    return None


def _run_grid_block(block: str, label: str, config: dict, mongo_uri: str,
                    dry_run: bool = False, now: datetime | None = None,
                    only_if_due: bool = False, catching_up: bool = False) -> int:
    """One pass over the grid as a configuration block describes it.

    Args:
        block: ``grid_pass`` or ``weather_grid_pass``.
        label: Pass name for the log.
        config: The effective configuration.
        mongo_uri: MongoDB connection string.
        dry_run: When true, fetch and report but write nothing.
        now: Current instant, for tests.
        only_if_due: When true (a scheduled cycle), leave the pass out if it
            ran less than the block's ``min_interval_hours`` ago.
        catching_up: When true, leave the pass out unless its scheduled
            time went by without it (see `grid_pass_not_due`).

    Returns:
        Documents inserted or modified (0 on a dry run, or when not due).
    """
    settings = dict(DEFAULT_CONFIG[block], **(config.get(block) or {}))
    settings.setdefault("timezone", config.get("timezone"))
    now = now or datetime.now(timezone.utc)
    grid = grid_fetcher.load_grid(resolve_grid_path(settings))
    if only_if_due or catching_up:
        reason = grid_pass_not_due(settings, config, grid, mongo_uri, now, catching_up=catching_up)
        if reason:
            LOGGER.info("[%s] left out: %s.", label, reason)
            return 0
    api = settings.get("api", GRID_BLOCKS[block])
    LOGGER.info("[%s] fetching %d variable(s) for %d cell(s): past %d day(s), forecast %d day(s)",
                label, len(settings["variables"]), len(grid["cells"]),
                settings["past_days"], settings["forecast_days"])

    result = grid_fetcher.fetch_grid(
        grid, settings["variables"],
        past_days=settings["past_days"], forecast_days=settings["forecast_days"],
        batch_size=settings["batch_size"], min_interval_s=settings["min_request_interval_s"],
        budget=grid_fetcher.CallBudget(settings.get("call_budget")),
        hourly=shared_hourly_pacer(settings["hourly_call_limit"]),
        api=api,
    )
    _log_grid_fetch(label, result)
    if result.empty:
        LOGGER.warning("[%s] nothing fetched — skipping import.", label)
        return 0
    if dry_run:
        LOGGER.info("[%s] dry run — not writing to MongoDB.", label)
        return 0

    client, db = grid_store.connect(mongo_uri)
    try:
        grid_store.ensure_indexes(db)
        affected = store_grid_result(db, grid, result, settings, now, label)
        hourly_gone, daily_gone = grid_store.prune_frames(
            db, grid["grid_id"], now,
            settings.get("hourly_retention_days"), settings.get("daily_retention_days"))
        if hourly_gone or daily_gone:
            LOGGER.info("[%s] pruned %d hourly and %d daily frame(s).", label, hourly_gone, daily_gone)
    finally:
        client.close()
    return affected


def backfill_chunks(start: str, end: str, chunk_days: int) -> list:
    """Split a date range into consecutive chunks of local days.

    Args:
        start: First day, ``YYYY-MM-DD``.
        end: Last day, inclusive.
        chunk_days: Days per chunk.

    Returns:
        ``[(first, last), ...]`` as ``YYYY-MM-DD`` strings.

    Examples:
        >>> backfill_chunks("2026-05-01", "2026-05-20", 13)
        [('2026-05-01', '2026-05-13'), ('2026-05-14', '2026-05-20')]
    """
    first = date.fromisoformat(start)
    last = date.fromisoformat(end)
    chunks = []
    while first <= last:
        stop = min(first + timedelta(days=chunk_days - 1), last)
        chunks.append((first.isoformat(), stop.isoformat()))
        first = stop + timedelta(days=1)
    return chunks


def daily_grid_pass_calls(config: dict) -> float:
    """Open-Meteo calls the enabled grid passes spend in a day.

    Each enabled block (``grid_pass``, ``weather_grid_pass``) counts once:
    ``min_interval_hours`` keeps a pass to one run a day.

    Args:
        config: The effective configuration.

    Returns:
        The calls, 0.0 when both passes are disabled.
    """
    total = 0.0
    for block in GRID_BLOCKS:
        settings = dict(DEFAULT_CONFIG[block], **(config.get(block) or {}))
        if not settings.get("enabled", True):
            continue
        cells = len(grid_fetcher.load_grid(resolve_grid_path(settings))["cells"])
        days = settings["past_days"] + settings["forecast_days"]
        total += cells * grid_fetcher.request_weight(days, len(settings["variables"]))
    return total


def backfill_allowance(config: dict, settings: dict) -> float | None:
    """Calls a grid backfill may spend in a day beside the grid passes.

    Args:
        config: The effective configuration.
        settings: The ``grid_pass`` settings (``daily_call_limit``,
            ``daily_call_reserve``).

    Returns:
        The daily limit less the reserve and less what the enabled grid
        passes spend, or None when no daily limit is configured.
    """
    limit = settings.get("daily_call_limit")
    if not limit:
        return None
    return limit - (settings.get("daily_call_reserve") or 0) - daily_grid_pass_calls(config)


def affordable_chunk_days(configured: int, allowance: float | None, n_cells: int,
                          n_variables: int) -> int:
    """The longest backfill chunk the day's allowance covers.

    Args:
        configured: ``backfill_chunk_days``, the most days a chunk may have.
        allowance: Calls the backfill may spend today (`backfill_allowance`),
            or None for no limit.
        n_cells: Cells of the grid.
        n_variables: Variables per request.

    Returns:
        Days per chunk, between 1 and `configured`.

    Raises:
        ValueError: When not even a one-day chunk fits the allowance.

    Examples:
        >>> affordable_chunk_days(13, None, 2955, 9)
        13
        >>> affordable_chunk_days(13, 6545, 2955, 9)      # only the grid pass runs daily
        13
        >>> affordable_chunk_days(13, 3590, 2955, 9)      # the weather pass too
        7
    """
    if allowance is None:
        return configured
    for days in range(configured, 0, -1):
        # A chunk is requested with one lead-in day.
        if n_cells * grid_fetcher.request_weight(days + 1, n_variables) <= allowance:
            return days
    raise ValueError(
        f"The grid passes leave {allowance:.0f} Open-Meteo calls of the day's allowance, less than "
        f"the {n_cells} a one-day backfill chunk needs. Disable a grid pass for the days of the "
        f"backfill, or raise grid_pass.daily_call_limit if the account allows more."
    )


def run_grid_backfill(config: dict, start: str, end: str, mongo_uri: str,
                      dry_run: bool = False, now: datetime | None = None) -> int:
    """Load the daily grid history for a date range, chunk by chunk.

    Each chunk is requested from the day before its first local day, so every
    local day is complete, and only its own days are stored. Hourly frames
    are stored only inside the hourly retention window; the daily frames are
    what the map's history view reads. The run shares one call budget and one
    hourly pacer across chunks (so a second chunk waits for the next clock
    hour rather than exceed 5,000 calls in one) and stops cleanly when the
    budget, or Open-Meteo's daily limit, is reached: everything already
    written stays, and the log names the date to resume from.

    The run spends what Open-Meteo's daily allowance leaves after the grid
    passes (`backfill_allowance`): with only the grid pass enabled a chunk
    is the configured 13 days; with the weather grid pass too it is 7, so
    the three together stay under 10,000 calls a day.

    Args:
        config: The effective configuration.
        start: First local day, ``YYYY-MM-DD``.
        end: Last local day, inclusive.
        mongo_uri: MongoDB connection string.
        dry_run: When true, fetch and report but write nothing.
        now: Current instant, for tests.

    Returns:
        Documents inserted or modified.

    Raises:
        grid_fetcher.CallBudgetExceeded: When the budget ran out before the
            range was finished (the message names the resume date).
        grid_fetcher.DailyLimitReached: When Open-Meteo refused with its
            daily limit (likewise).
        ValueError: When the grid passes leave no room for a chunk.
    """
    settings = dict(DEFAULT_CONFIG["grid_pass"], **(config.get("grid_pass") or {}))
    settings.setdefault("timezone", config.get("timezone"))
    now = now or datetime.now(timezone.utc)
    grid = grid_fetcher.load_grid(resolve_grid_path(settings))
    allowance = backfill_allowance(config, settings)
    chunk_days = affordable_chunk_days(settings["backfill_chunk_days"], allowance,
                                       len(grid["cells"]), len(settings["variables"]))
    limits = [value for value in (settings.get("call_budget"), allowance) if value is not None]
    budget = grid_fetcher.CallBudget(min(limits) if limits else None)
    hourly = grid_fetcher.HourlyPacer(settings["hourly_call_limit"])
    chunks = backfill_chunks(start, end, chunk_days)
    LOGGER.info("[grid-backfill] %s..%s in %d chunk(s) of up to %d day(s), budget %s call(s)",
                start, end, len(chunks), chunk_days,
                "unlimited" if budget.limit is None else f"{budget.limit:.0f}")
    if chunk_days < settings["backfill_chunk_days"]:
        LOGGER.info("[grid-backfill] chunks of %d day(s) instead of %d: the grid passes take %.0f "
                    "of Open-Meteo's %.0f calls a day (%.0f kept in reserve).",
                    chunk_days, settings["backfill_chunk_days"], daily_grid_pass_calls(config),
                    settings["daily_call_limit"], settings.get("daily_call_reserve") or 0)

    total = 0
    client = db = None
    try:
        for first, last in chunks:
            label = f"grid-backfill {first}..{last}"
            lead_in = (date.fromisoformat(first) - timedelta(days=1)).isoformat()
            resume = (f"Stored up to {lead_in}; rerun tomorrow with "
                      f"--grid-backfill {first} {end}")
            # Stop before a chunk the budget cannot cover whole: a chunk that
            # is cut off half-way is fetched for nothing.
            _, days = grid_fetcher.window_params(start_date=lead_in, end_date=last)
            cost = len(grid["cells"]) * grid_fetcher.request_weight(days, len(settings["variables"]))
            if budget.limit is not None and budget.spent + cost > budget.limit:
                raise grid_fetcher.CallBudgetExceeded(
                    f"the next chunk needs {cost:.0f} calls, {budget.limit - budget.spent:.0f} "
                    f"remain of {budget.limit:.0f}. {resume}")
            try:
                result = grid_fetcher.fetch_grid(
                    grid, settings["variables"], start_date=lead_in, end_date=last,
                    batch_size=settings["batch_size"],
                    min_interval_s=settings["min_request_interval_s"], budget=budget,
                    hourly=hourly,
                )
            except grid_fetcher.CallBudgetExceeded as exc:
                raise grid_fetcher.CallBudgetExceeded(f"{exc}. {resume}") from None
            except grid_fetcher.DailyLimitReached as exc:
                raise grid_fetcher.DailyLimitReached(f"{exc}. {resume}") from None
            _log_grid_fetch(label, result)
            if result.empty or dry_run:
                continue
            if db is None:
                client, db = grid_store.connect(mongo_uri)
                grid_store.ensure_indexes(db)
            total += store_grid_result(db, grid, result, settings, now, label,
                                       daily_dates=(first, last))
    finally:
        if client is not None:
            client.close()
    LOGGER.info("[grid-backfill] done — %d document(s) affected, %.0f call(s) spent.",
                total, budget.spent)
    return total


# ---------------------------------------------------------------------------
# Stations pass (measured PM10/PM2.5 at the monitoring stations)
# ---------------------------------------------------------------------------

#: Set once the missing key has been reported, so the hourly loop says it once.
_KEY_MISSING_LOGGED = False

STATION_MODES = ("latest", "hours")


def _stations_settings(config: dict) -> dict:
    """The ``stations_pass`` block with the built-in defaults filled in."""
    return dict(DEFAULT_CONFIG["stations_pass"], **(config.get("stations_pass") or {}))


def stations_gap_fill_in_slot(settings: dict, slot: str | None) -> bool:
    """Whether the stations gap fill (mode "hours") belongs to a cycle.

    Args:
        settings: The ``stations_pass`` configuration block.
        slot: The cycle's scheduled time, or None for a cycle run by hand.

    Returns:
        True for a cycle run by hand, for a configuration without
        ``gap_fill_run_at``, and for a slot that ``gap_fill_run_at`` lists.

    Examples:
        >>> stations_gap_fill_in_slot({"gap_fill_run_at": ["18:00"]}, "06:00")
        False
        >>> stations_gap_fill_in_slot({"gap_fill_run_at": ["18:00"]}, None)
        True
    """
    wanted = settings.get("gap_fill_run_at")
    if slot is None or not wanted:
        return True
    return _parse_clock_time(slot) in {_parse_clock_time(value) for value in wanted}


def _openaq_key_or_none(label: str) -> str | None:
    """The OpenAQ key, or None after logging (once per process) that the pass is skipped."""
    global _KEY_MISSING_LOGGED
    key = station_fetcher.load_api_key()
    if key:
        return key
    message = f"stations pass skipped: {station_fetcher.API_KEY_VAR} not set"
    if _KEY_MISSING_LOGGED:
        LOGGER.debug("[%s] %s", label, message)
    else:
        LOGGER.warning("[%s] %s (free key from explore.openaq.org; see docker/.env.example)",
                       label, message)
        _KEY_MISSING_LOGGED = True
    return None


def _station_provider(settings: dict, label: str):
    """The configured provider, or None when it cannot run (no key).

    Raises:
        NotImplementedError: For a provider whose feed is not available yet (NOA).
    """
    api_key = ""
    if settings["provider"] == station_fetcher.PROVIDER_OPENAQ:
        api_key = _openaq_key_or_none(label)
        if not api_key:
            return None
    grid = grid_fetcher.load_grid(resolve_grid_path(settings))
    return station_fetcher.make_provider(
        settings["provider"], api_key, grid=grid, variables=tuple(settings["variables"]),
        country=settings["country"], min_interval_s=60.0 / settings["max_requests_per_minute"],
        hourly_limit=settings["max_requests_per_hour"],
    )


def _current_stations(provider, settings: dict, db, now: datetime, label: str) -> list:
    """The provider's stations, from the database when the stored list is fresh.

    The list is fetched from the provider when nothing is stored, when the
    stored list is older than ``station_list_refresh_hours``, or on a dry
    run (which opens no connection), and stored again with ``updated_at``.
    """
    if db is not None:
        updated = station_store.stations_updated_at(db, provider.name)
        if updated is not None and now - updated < timedelta(hours=settings["station_list_refresh_hours"]):
            stations = station_store.load_stations(db, provider.name)
            if stations:
                LOGGER.debug("[%s] station list from the database (%d, refreshed %s)",
                             label, len(stations), updated.isoformat(timespec="minutes"))
                return stations
    stations = provider.list_stations()
    if db is not None and stations:
        inserted, modified = station_store.upsert_stations(db, stations, now)
        LOGGER.info("[%s] station list refreshed: %d station(s), %d new, %d updated",
                    label, len(stations), inserted, modified)
    placed = sum(1 for station in stations if station.get("grid"))
    LOGGER.info("[%s] %d station(s), %d inside the grid", label, len(stations), placed)
    return stations


def _collect(stations: list, fetch, label: str) -> tuple[list, int]:
    """Fetch every station with `fetch`, skipping the ones that fail.

    Args:
        stations: Station documents.
        fetch: ``station -> iterable of (hour, variable, value)``.
        label: Pass name for the log.

    Returns:
        ``(rows, failed)`` with rows as ``(station_id, hour, variable, value)``.

    Raises:
        station_fetcher.OpenAQError: On an authentication failure, since
            every station would fail the same way.
    """
    rows = []
    failed = 0
    for station in stations:
        try:
            for hour, variable, value in fetch(station):
                rows.append((station["_id"], hour, variable, value))
        except station_fetcher.OpenAQError as exc:
            if exc.auth_failed:
                raise
            failed += 1
            LOGGER.warning("[%s] %s (%s) skipped: %s", label, station["_id"], station.get("name"), exc)
        except Exception as exc:  # noqa: BLE001 - one station must not kill the pass
            failed += 1
            LOGGER.warning("[%s] %s (%s) skipped: %s", label, station["_id"], station.get("name"), exc)
    return rows, failed


def _store_observations(db, rows: list, settings: dict, now: datetime, label: str) -> int:
    """Write observation rows and prune the old ones; returns documents affected."""
    inserted, modified = station_store.upsert_observations(db, rows, now)
    LOGGER.info("[%s] observations: %d inserted, %d updated", label, inserted, modified)
    pruned = station_store.prune_observations(db, now, settings.get("retention_days"))
    if pruned:
        LOGGER.info("[%s] pruned %d observation(s) older than %d day(s).",
                    label, pruned, settings["retention_days"])
    return inserted + modified


def active_stations(stations: list, since: datetime) -> list:
    """Keep the stations that reported a value at or after ``since``.

    The provider lists every monitor it has ever seen: retired ones and
    superseded ids of a site that now reports under a new id come back with a
    last value months or years old. Asking them every hour costs requests and
    stores nothing new. A station without a known last value is kept (it may
    be new).

    Args:
        stations: Normalised station documents (``last_seen`` from the provider).
        since: Oldest acceptable last value, timezone-aware.

    Returns:
        The stations to ask for values, in their original order.

    Example:
        >>> from datetime import datetime, timezone
        >>> day = lambda d: datetime(2026, 11, d, tzinfo=timezone.utc)
        >>> stations = [{"_id": "a", "last_seen": day(9)}, {"_id": "b", "last_seen": day(1)},
        ...             {"_id": "c", "last_seen": None}]
        >>> [s["_id"] for s in active_stations(stations, day(5))]
        ['a', 'c']
    """
    kept = []
    for station in stations:
        last = station.get("last_seen")
        if last is not None and last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        if last is None or last >= since:
            kept.append(station)
    return kept


def run_stations_pass(config: dict, mongo_uri: str, dry_run: bool = False,
                      now: datetime | None = None, mode: str = "latest") -> int:
    """Fetch the stations' measured values and store them.

    Mode ``"latest"`` (the hourly pass) asks the provider for the latest
    value of every sensor of every station; mode ``"hours"`` (the gap fill
    run inside the cycles) asks for the hourly means of the last
    ``gap_fill_hours``. Both refresh the station list first when the stored
    one is older than ``station_list_refresh_hours``. Without
    ``OPENAQ_API_KEY`` the pass logs one line and returns 0.

    Args:
        config: The effective configuration.
        mongo_uri: MongoDB connection string.
        dry_run: When true, fetch and report but write nothing.
        now: Current instant, for tests.
        mode: ``"latest"`` or ``"hours"``.

    Returns:
        Documents inserted or modified (0 on a dry run or when skipped).

    Raises:
        ValueError: For an unknown mode.
        NotImplementedError: When the configured provider is not available yet.
        station_fetcher.OpenAQError: When the key is refused (401/403).
    """
    if mode not in STATION_MODES:
        raise ValueError(f"mode must be one of {STATION_MODES}, got {mode!r}")
    settings = _stations_settings(config)
    label = "stations" if mode == "latest" else "stations-hours"
    now = now or datetime.now(timezone.utc)
    provider = _station_provider(settings, label)
    if provider is None:
        return 0

    client = db = None
    try:
        if not dry_run:
            client, db = station_store.connect(mongo_uri)
            station_store.ensure_indexes(db)
        stations = _current_stations(provider, settings, db, now, label)
        if not stations:
            LOGGER.warning("[%s] no stations — nothing to fetch.", label)
            return 0
        listed = len(stations)
        stations = active_stations(stations, now - timedelta(days=settings["active_within_days"]))
        if len(stations) < listed:
            LOGGER.info("[%s] %d of %d listed station(s) reported within %d days; the rest are not asked.",
                        label, len(stations), listed, settings["active_within_days"])
        if not stations:
            LOGGER.warning("[%s] no station has reported recently — nothing to fetch.", label)
            return 0
        if mode == "latest":
            rows, failed = _collect(stations, provider.fetch_latest, label)
        else:
            start = station_fetcher.floor_hour(now) - timedelta(hours=settings["gap_fill_hours"])
            LOGGER.info("[%s] hourly means from %s to %s", label,
                        start.isoformat(timespec="minutes"), now.isoformat(timespec="minutes"))
            rows, failed = _collect(
                stations, lambda station: list(provider.fetch_hours(station, start, now)), label)
        LOGGER.info("[%s] %d value(s) from %d station(s), %d failed, %d request(s)",
                    label, len(rows), len(stations) - failed, failed,
                    getattr(provider, "requests_made", 0))
        if not rows:
            LOGGER.warning("[%s] nothing fetched — skipping import.", label)
            return 0
        if dry_run:
            LOGGER.info("[%s] dry run — not writing to MongoDB.", label)
            return 0
        return _store_observations(db, rows, settings, now, label)
    finally:
        if client is not None:
            client.close()


def stations_backfill_windows(start: str, end: str, chunk_days: int) -> list:
    """Split a range of UTC days into consecutive request windows.

    Args:
        start: First day, ``YYYY-MM-DD``.
        end: Last day, inclusive.
        chunk_days: Days per window.

    Returns:
        ``[(first, last), ...]`` as aware UTC datetimes, each window running
        from 00:00 of its first day to 00:00 of the day after its last.

    Examples:
        >>> [(a.isoformat(), b.isoformat()) for a, b in stations_backfill_windows(
        ...     "2026-01-01", "2026-01-31", 30)]  # doctest: +NORMALIZE_WHITESPACE
        [('2026-01-01T00:00:00+00:00', '2026-01-31T00:00:00+00:00'),
         ('2026-01-31T00:00:00+00:00', '2026-02-01T00:00:00+00:00')]
    """
    windows = []
    for first, last in backfill_chunks(start, end, chunk_days):
        begin = datetime.fromisoformat(first).replace(tzinfo=timezone.utc)
        stop = datetime.fromisoformat(last).replace(tzinfo=timezone.utc) + timedelta(days=1)
        windows.append((begin, stop))
    return windows


def run_stations_backfill(config: dict, start: str, end: str, mongo_uri: str,
                          dry_run: bool = False, now: datetime | None = None) -> int:
    """Load the hourly station history for a range of UTC days, window by window.

    Every station's sensors are asked for their hourly means over each
    window (`station_fetcher.OpenAQProvider.fetch_hours`, paginated), and
    the window is written before the next one starts, so a run that stops
    keeps what it stored and the log names the day to resume from. Windows
    before the retention cut-off are skipped (the next pass would prune
    them) and the last window is clipped to `now`. The provider paces
    itself under OpenAQ's per-minute and per-hour limits, so a long range
    simply takes longer: one request per sensor and 30-day window, so a
    year for ~40 stations (~80 sensors) is ~1,000 requests and twenty
    minutes, three years ~3,000 requests and about an hour and a half,
    including one pause at the hourly ceiling.

    Args:
        config: The effective configuration.
        start: First UTC day, ``YYYY-MM-DD``.
        end: Last UTC day, inclusive.
        mongo_uri: MongoDB connection string.
        dry_run: When true, fetch and report but write nothing.
        now: Current instant, for tests.

    Returns:
        Documents inserted or modified.

    Raises:
        station_fetcher.OpenAQError: When the key is refused (401/403).
        NotImplementedError: When the configured provider is not available yet.
    """
    settings = _stations_settings(config)
    label = "stations-backfill"
    now = now or datetime.now(timezone.utc)
    provider = _station_provider(settings, label)
    if provider is None:
        return 0

    windows = stations_backfill_windows(start, end, settings["backfill_chunk_days"])
    cutoff = now - timedelta(days=settings["retention_days"]) if settings.get("retention_days") else None
    kept = []
    for first, last in windows:
        if cutoff is not None and last <= cutoff:
            continue
        if first >= now:
            continue
        kept.append((max(first, cutoff) if cutoff is not None else first, min(last, now)))
    if len(kept) < len(windows):
        LOGGER.warning("[%s] %d of %d window(s) skipped: before the %d-day retention cut-off "
                       "or in the future.", label, len(windows) - len(kept), len(windows),
                       settings.get("retention_days") or 0)
    LOGGER.info("[%s] %s..%s in %d window(s) of up to %d day(s)", label, start, end, len(kept),
                settings["backfill_chunk_days"])

    total = 0
    client = db = None
    try:
        if not dry_run:
            client, db = station_store.connect(mongo_uri)
            station_store.ensure_indexes(db)
        stations = _current_stations(provider, settings, db, now, label)
        if not stations:
            LOGGER.warning("[%s] no stations — nothing to fetch.", label)
            return 0
        for first, last in kept:
            chunk = f"{label} {first:%Y-%m-%d}..{(last - timedelta(seconds=1)):%Y-%m-%d}"
            # A station whose last value predates the window has nothing in it.
            asked = active_stations(stations, first)
            try:
                rows, failed = _collect(
                    asked, lambda station: list(provider.fetch_hours(station, first, last)), chunk)
            except Exception:
                LOGGER.error("[%s] stopped; what was stored stays. Rerun with "
                             "--stations-backfill %s %s", chunk, first.strftime("%Y-%m-%d"), end)
                raise
            LOGGER.info("[%s] %d value(s) from %d station(s), %d failed, %d request(s) so far",
                        chunk, len(rows), len(asked) - failed, failed,
                        getattr(provider, "requests_made", 0))
            if dry_run or not rows:
                continue
            inserted, modified = station_store.upsert_observations(db, rows, now)
            LOGGER.info("[%s] observations: %d inserted, %d updated", chunk, inserted, modified)
            total += inserted + modified
    finally:
        if client is not None:
            client.close()
    LOGGER.info("[%s] done — %d document(s) affected, %d request(s).", label, total,
                getattr(provider, "requests_made", 0))
    return total


def run_backfill(config: dict, days: int, mongo_uri: str, dry_run: bool = False) -> int:
    """Run a one-off historical load of the last `days` days.

    Open-Meteo serves at most 92 past days of air-quality data (pollen and
    dust), so this is the widest retroactive window available.

    Args:
        config: The effective configuration.
        days: Number of past days to load (1-92).
        mongo_uri: MongoDB connection string.
        dry_run: When true, write nothing to MongoDB.

    Returns:
        The number of documents inserted or modified.
    """
    return run_pass(
        label=f"backfill-{days}d",
        locations=resolve_locations(config),
        mode="past",
        pollen_source=config.get("backfill", {}).get("pollen_source", "open_meteo"),
        output_dir=resolve_output_dir(config),
        mongo_uri=mongo_uri,
        days=days,
        dry_run=dry_run,
    )


def run_weather_fill(
    config: dict,
    start_date: str,
    end_date: str,
    mongo_uri: str,
    dry_run: bool = False,
) -> int:
    """Fill weather-only gaps from Open-Meteo's archive API.

    The two past-data endpoints do not reach equally far back. The
    air-quality endpoint honours the full `past_days=92`, but the weather
    forecast endpoint retains roughly 70 days, so a 92-day backfill lands
    pollen and dust for the whole window and temperature and humidity for
    only part of it. The archive API covers weather from 1940 and closes that
    gap.

    Safe to overlay on existing documents: `mongo_importer` writes dotted
    paths, so this fills `weather.*` without touching the pollen or air
    quality already stored for the same hours. `uv_index` is absent from the
    archive and stays null for the filled range.

    Args:
        config: The effective configuration.
        start_date: Range start, 'YYYY-MM-DD'.
        end_date: Range end, 'YYYY-MM-DD'. The archive lags reality by a few
            days; ask for a date too recent and the tail comes back empty.
        mongo_uri: MongoDB connection string.
        dry_run: When true, write nothing to MongoDB.

    Returns:
        The number of documents inserted or modified.
    """
    return run_pass(
        label=f"weather-fill {start_date}..{end_date}",
        locations=resolve_locations(config),
        mode="historical",
        pollen_source="open_meteo",
        output_dir=resolve_output_dir(config),
        mongo_uri=mongo_uri,
        start_date=start_date,
        end_date=end_date,
        dry_run=dry_run,
    )


def parse_iso_date(value: str) -> str:
    """Validate a 'YYYY-MM-DD' string and return it unchanged.

    Args:
        value: The candidate date string.

    Returns:
        The same string, once confirmed parseable.

    Raises:
        ValueError: If the string is not an ISO calendar date.
    """
    datetime.strptime(value, "%Y-%m-%d")
    return value


def prune_output(output_dir: Path, retention_days: int | None) -> int:
    """Delete intermediate CSV/JSON artefacts older than the retention window.

    The database is the system of record; these files are regenerable, and
    without pruning a long-running collector fills the volume.

    Args:
        output_dir: Directory holding the artefacts.
        retention_days: Age limit in days. None or 0 disables pruning.

    Returns:
        The number of files removed.
    """
    if not retention_days or not output_dir.exists():
        return 0

    cutoff = time.time() - retention_days * 86400
    removed = 0
    for pattern in ("*.csv", "*.json"):
        for path in output_dir.glob(pattern):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed += 1
            except OSError as exc:
                LOGGER.warning("Could not prune %s: %s", path.name, exc)
    return removed


# ---------------------------------------------------------------------------
# Scheduling
# ---------------------------------------------------------------------------

def _parse_clock_time(value: str) -> tuple[int, int]:
    """Parse an 'HH:MM' string into an (hour, minute) pair.

    Args:
        value: A 24-hour clock time such as '06:00'.

    Returns:
        The hour and minute as integers.

    Raises:
        ValueError: If the string is not a valid 'HH:MM' time.
    """
    try:
        hour_str, minute_str = str(value).split(":")
        hour, minute = int(hour_str), int(minute_str)
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"Invalid time {value!r}: expected 'HH:MM'.") from exc

    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Invalid time {value!r}: outside 00:00-23:59.")
    return hour, minute


def next_run_time(now: datetime, run_at: list[str]) -> datetime:
    """Return the next scheduled moment strictly after `now`.

    Args:
        now: The current time, timezone-aware.
        run_at: Daily run times as 'HH:MM' strings.

    Returns:
        The soonest future run time, rolling over to tomorrow when every
        configured time has already passed today.
    """
    candidates = []
    for value in run_at:
        hour, minute = _parse_clock_time(value)
        today = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        candidates.append(today if today > now else today + timedelta(days=1))
    return min(candidates)


def next_stations_time(now: datetime, minute: int) -> datetime:
    """Return the next hourly stations run strictly after `now`.

    The minute mark is found in UTC (Greece's offset is a whole number of
    hours, so the minute is the same on both clocks) and converted back to
    the zone of `now`, which keeps the hourly cadence steady across a DST
    change.

    Args:
        now: The current time, timezone-aware.
        minute: The minute of every hour the pass runs at (0-59).

    Returns:
        The soonest future run time, in the zone of `now`.

    Examples:
        >>> from zoneinfo import ZoneInfo
        >>> now = datetime(2026, 11, 9, 14, 25, tzinfo=ZoneInfo("Europe/Athens"))
        >>> next_stations_time(now, 20).isoformat()
        '2026-11-09T15:20:00+02:00'
    """
    utc_now = now.astimezone(timezone.utc)
    candidate = utc_now.replace(minute=minute, second=0, microsecond=0)
    if candidate <= utc_now:
        candidate += timedelta(hours=1)
    return candidate.astimezone(now.tzinfo)


def next_event(now: datetime, run_at: list[str], stations_minute: int | None) -> tuple:
    """Return the next scheduled moment strictly after `now` and what runs then.

    Args:
        now: The current time, timezone-aware.
        run_at: Daily cycle times as 'HH:MM' strings.
        stations_minute: Minute of every hour the stations pass runs at, or
            None when the stations pass is disabled or skipped.

    Returns:
        ``(when, kinds)``: the moment, and a tuple naming the events due
        then, ``"cycle"`` and/or ``"stations"``. When both fall on the same
        minute the cycle is listed first and the stations pass runs after it.

    Examples:
        >>> from zoneinfo import ZoneInfo
        >>> tz = ZoneInfo("Europe/Athens")
        >>> next_event(datetime(2026, 11, 9, 17, 30, tzinfo=tz), ["18:00"], 20)[1]
        ('cycle',)
        >>> next_event(datetime(2026, 11, 9, 17, 30, tzinfo=tz), ["18:00"], None)[1]
        ('cycle',)
        >>> next_event(datetime(2026, 11, 9, 18, 5, tzinfo=tz), ["18:00"], 20)[1]
        ('stations',)
        >>> next_event(datetime(2026, 11, 9, 17, 30, tzinfo=tz), ["18:00"], 0)[1]
        ('cycle', 'stations')
    """
    cycle_at = next_run_time(now, run_at)
    if stations_minute is None:
        return cycle_at, ("cycle",)
    stations_at = next_stations_time(now, stations_minute)
    if stations_at < cycle_at:
        return stations_at, ("stations",)
    if cycle_at < stations_at:
        return cycle_at, ("cycle",)
    return cycle_at, ("cycle", "stations")


def _now(tz: ZoneInfo) -> datetime:
    """The current time in a zone (a function so that tests can set the clock)."""
    return datetime.now(tz)


def _sleep_until(target: datetime, tz: ZoneInfo) -> None:
    """Sleep until `target`, waking often enough to honour a stop signal.

    Args:
        target: The moment to wake up, timezone-aware.
        tz: Timezone used to read the current time.
    """
    while not _STOP_REQUESTED:
        remaining = (target - datetime.now(tz)).total_seconds()
        if remaining <= 0:
            return
        time.sleep(min(remaining, 30.0))


def _handle_stop(signum, _frame) -> None:
    """Record a termination signal so the main loop can exit cleanly."""
    global _STOP_REQUESTED
    _STOP_REQUESTED = True
    LOGGER.info("Received signal %s — finishing up and exiting.", signum)


def stations_minute(config: dict, skip_stations: bool = False) -> int | None:
    """The minute of every hour the stations pass runs at, or None when it does not run.

    Examples:
        >>> stations_minute({"stations_pass": {"enabled": True, "every_hour_at_minute": 20}})
        20
        >>> stations_minute({"stations_pass": {"enabled": False}}) is None
        True
    """
    settings = _stations_settings(config)
    if skip_stations or not settings.get("enabled", True):
        return None
    return int(settings["every_hour_at_minute"])


def slept_through_a_cycle(scheduled: datetime, woke: datetime, run_at: list[str]) -> bool:
    """Whether a cycle time went by between an event's time and the waking for it.

    The loop sleeps until its next event. On a machine that was suspended
    meanwhile (a laptop with its lid closed) it wakes long after, and the
    cycle times in between were never dispatched.

    Args:
        scheduled: The time of the event the loop was waiting for.
        woke: When it actually woke.
        run_at: The cycle times, 'HH:MM'.

    Returns:
        True when a cycle time lies after `scheduled` and at or before `woke`.

    Examples:
        >>> from zoneinfo import ZoneInfo
        >>> tz = ZoneInfo("Europe/Athens")
        >>> at = lambda day, hour, minute=0: datetime(2026, 11, day, hour, minute, tzinfo=tz)
        >>> slept_through_a_cycle(at(21, 1, 20), at(21, 9), ["06:00", "18:00"])      # asleep over 06:00
        True
        >>> slept_through_a_cycle(at(21, 17, 20), at(21, 17, 20), ["06:00", "18:00"])  # on time
        False
        >>> slept_through_a_cycle(at(21, 18), at(21, 18), ["06:00", "18:00"])        # the cycle itself
        False
        >>> slept_through_a_cycle(at(21, 18), at(22, 10), ["06:00", "18:00"])        # 18:00, a day late
        True
    """
    return next_run_time(scheduled, run_at) <= woke


def catch_up_grid_passes(config: dict, mongo_uri: str, dry_run: bool = False,
                         skip_grid: bool = False, skip_weather_grid: bool = False) -> int:
    """Run the grid passes whose scheduled time went by without them.

    Called when the scheduler starts. A collector that was not running at a
    cycle time (a laptop that was off, a stopped container) refreshes the
    map's frames at once instead of at the next cycle, and a new database
    gets its first frames without waiting for 18:00. A pass that is not
    overdue is left alone, so restarting the collector costs no calls.

    Args:
        config: The effective configuration.
        mongo_uri: MongoDB connection string.
        dry_run: When true, fetch and report but write nothing.
        skip_grid: When true, leave the grid pass alone.
        skip_weather_grid: When true, leave the weather grid pass alone.

    Returns:
        Documents inserted or modified.
    """
    total = 0
    for block, run, skipped in (("grid_pass", run_grid_pass, skip_grid),
                                ("weather_grid_pass", run_weather_grid_pass, skip_weather_grid)):
        if skipped or not (config.get(block) or {}).get("enabled", True):
            continue
        try:
            total += run(config, mongo_uri, dry_run=dry_run, catching_up=True)
        except Exception as exc:  # noqa: BLE001 - the loop must start whatever happens here
            LOGGER.exception("Catching up the %s failed: %s", block.replace("_", " "), exc)
    return total


def dispatch(config: dict, mongo_uri: str, scheduled: datetime, kinds: tuple, woke: datetime,
             dry_run: bool = False, skip_grid: bool = False, skip_stations: bool = False,
             skip_weather_grid: bool = False) -> None:
    """Run what the loop woke up for, and what it slept through.

    Normally that is the cycle of the scheduled time, the hourly stations
    pass, or both. When a cycle time went by while the machine was asleep,
    one cycle is run in its place: without a slot, so every pass gets its
    turn whichever cycle it belongs to, and with the grid passes limited to
    those whose own scheduled time was missed. A failure is logged and the
    rest goes on.

    Args:
        config: The effective configuration.
        mongo_uri: MongoDB connection string.
        scheduled: The time of the event the loop was waiting for.
        kinds: What that event was: ``("cycle",)``, ``("stations",)`` or both.
        woke: When the loop woke, in the zone of `scheduled`.
        dry_run: When true, write nothing to MongoDB.
        skip_grid: When true, cycles leave out the grid pass.
        skip_stations: When true, no stations pass or gap fill runs.
        skip_weather_grid: When true, cycles leave out the weather grid pass.
    """
    catching_up = slept_through_a_cycle(scheduled, woke, config["run_at"])
    wanted = list(kinds)
    if catching_up:
        LOGGER.info("Woke at %s for the event of %s: a cycle time went by in between, catching up.",
                    woke.isoformat(timespec="minutes"), scheduled.isoformat(timespec="minutes"))
        if "cycle" not in wanted:
            wanted.insert(0, "cycle")
    for kind in wanted:
        try:
            if kind == "cycle" and catching_up:
                run_cycle(config, mongo_uri, dry_run=dry_run, skip_grid=skip_grid, slot=None,
                          skip_stations=skip_stations, skip_weather_grid=skip_weather_grid,
                          catching_up=True)
            elif kind == "cycle":
                run_cycle(config, mongo_uri, dry_run=dry_run, skip_grid=skip_grid,
                          slot=scheduled.strftime("%H:%M"), skip_stations=skip_stations,
                          skip_weather_grid=skip_weather_grid, only_if_due=True)
            else:
                run_stations_pass(config, mongo_uri, dry_run=dry_run, mode="latest")
        except Exception as exc:  # noqa: BLE001 - a bad run must not kill the collector
            LOGGER.exception("%s failed: %s", "Cycle" if kind == "cycle" else "Stations pass", exc)


def run_forever(config: dict, mongo_uri: str, dry_run: bool = False,
                skip_grid: bool = False, skip_stations: bool = False,
                skip_weather_grid: bool = False) -> None:
    """Run collection cycles, and the hourly stations pass, until stopped.

    First the grid passes that are overdue are caught up
    (`catch_up_grid_passes`). Then the loop wakes for whichever comes first,
    the next cycle time of ``run_at`` or the next hourly stations time
    (`next_event`), and dispatches it (`dispatch`, which also makes up for a
    cycle time the machine slept through); a failure in either is logged
    and the loop goes on. A cycle time that goes by while the collector is
    busy (the catch-up at the start can wait for Open-Meteo's next clock
    hour) is made up for before the loop sleeps again.

    Args:
        config: The effective configuration.
        mongo_uri: MongoDB connection string.
        dry_run: When true, write nothing to MongoDB.
        skip_grid: When true, cycles leave out the grid pass.
        skip_stations: When true, neither the hourly stations pass nor the
            gap fill inside the cycles runs.
        skip_weather_grid: When true, cycles leave out the weather grid pass.
    """
    tz = ZoneInfo(config["timezone"])
    minute = stations_minute(config, skip_stations)
    LOGGER.info("Scheduler started — run_at=%s (%s), stations %s", config["run_at"], config["timezone"],
                f"every hour at :{minute:02d}" if minute is not None else "off")
    flags = {"dry_run": dry_run, "skip_grid": skip_grid, "skip_stations": skip_stations,
             "skip_weather_grid": skip_weather_grid}
    handled = _now(tz)      # cycle times up to this moment are accounted for
    catch_up_grid_passes(config, mongo_uri, dry_run=dry_run, skip_grid=skip_grid,
                         skip_weather_grid=skip_weather_grid)

    while not _STOP_REQUESTED:
        # Nothing to do unless a cycle time went by since `handled`, that is,
        # while the catch-up above or the previous event was running.
        dispatch(config, mongo_uri, handled, (), _now(tz), **flags)
        upcoming, kinds = next_event(_now(tz), config["run_at"], minute)
        LOGGER.info("Next %s at %s", " and ".join(kinds), upcoming.isoformat(timespec="minutes"))
        _sleep_until(upcoming, tz)
        if _STOP_REQUESTED:
            break
        handled = _now(tz)
        dispatch(config, mongo_uri, upcoming, kinds, handled, **flags)

    LOGGER.info("Scheduler stopped.")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _parse_args() -> argparse.Namespace:
    """Build and parse the command-line interface."""
    parser = argparse.ArgumentParser(
        description="Scheduled environmental data collector for the AllergyMap platform.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python scheduler.py                        run forever on the configured schedule
  python scheduler.py --once                 single cycle, then exit (cron / CI)
  python scheduler.py --backfill 92          one-off 92-day historical load
  python scheduler.py --fill-weather 2026-05-25 2026-06-19
                                             close the weather-only gap the
                                             92-day backfill leaves behind
  python scheduler.py --grid-only            one pass over the Greece-wide grid, then exit
  python scheduler.py --grid-backfill 2026-05-01 2026-10-31
                                             daily grid history for a date range,
                                             in chunks, stopping at the call budget
  python scheduler.py --no-grid              cycles without the grid pass
  python scheduler.py --weather-grid-only    one pass over the grid for the weather layer
                                             (temperature, humidity), then exit
  python scheduler.py --no-weather-grid      cycles without the weather grid pass
  python scheduler.py --stations-only        one stations pass (latest measured PM10/PM2.5
                                             at the monitoring stations), then exit
  python scheduler.py --stations-backfill 2026-01-01 2026-10-31
                                             hourly station history for a date range
  python scheduler.py --no-stations          run without the stations passes
  python scheduler.py --run-at 06:00,18:00   override the schedule for this run
  python scheduler.py --once --dry-run       fetch and report, write nothing
        """,
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH,
                        help=f"Path to the JSON config file (default: {DEFAULT_CONFIG_PATH.name})")
    parser.add_argument("--once", action="store_true",
                        help="Run a single cycle immediately and exit")
    parser.add_argument("--backfill", type=int, metavar="DAYS",
                        help="Run a one-off historical load of DAYS past days (1-92), then exit")
    parser.add_argument("--fill-weather", nargs=2, metavar=("START", "END"),
                        help="Fill weather-only gaps from the archive API over the "
                             "'YYYY-MM-DD YYYY-MM-DD' range, then exit. Use this after "
                             "--backfill: the weather endpoint reaches back ~70 days "
                             "while air quality reaches 92")
    parser.add_argument("--grid-only", action="store_true",
                        help="Run one grid pass (the Greece-wide heatmap frames) and exit")
    parser.add_argument("--grid-backfill", nargs=2, metavar=("START", "END"),
                        help="Load the daily grid history over the 'YYYY-MM-DD YYYY-MM-DD' "
                             "range of local days, then exit. Spends what Open-Meteo's daily "
                             "allowance leaves after the grid passes (at most "
                             "grid_pass.call_budget), one chunk of days per run, and exits "
                             "with code 3 when that is reached; rerun from the date it prints")
    parser.add_argument("--no-grid", action="store_true",
                        help="Leave the grid pass out of the cycles of this run")
    parser.add_argument("--weather-grid-only", action="store_true",
                        help="Run one weather grid pass (temperature and humidity for every "
                             "grid cell, the map's weather layer) and exit. About 3,000 "
                             "Open-Meteo calls, like a grid pass")
    parser.add_argument("--no-weather-grid", action="store_true",
                        help="Leave the weather grid pass out of the cycles of this run")
    parser.add_argument("--stations-only", action="store_true",
                        help="Run one stations pass (the latest measured PM10/PM2.5 of every "
                             "monitoring station, from OpenAQ) and exit")
    parser.add_argument("--stations-backfill", nargs=2, metavar=("START", "END"),
                        help="Load the hourly station observations over the 'YYYY-MM-DD YYYY-MM-DD' "
                             "range of UTC days, then exit. Paced under OpenAQ's limits; a long "
                             "range simply takes longer")
    parser.add_argument("--no-stations", action="store_true",
                        help="Leave the stations passes (hourly and gap fill) out of this run")
    parser.add_argument("--run-at", metavar="HH:MM[,HH:MM...]",
                        help="Override the daily run times")
    parser.add_argument("--timezone", metavar="TZ",
                        help="Override the schedule timezone (IANA name, e.g. Europe/Athens)")
    parser.add_argument("--cities", metavar="CITY[,CITY...]",
                        help="Restrict collection to these cities")
    parser.add_argument("--pollen-source", choices=VALID_POLLEN_SOURCES,
                        help="Override the pollen source for the forecast and backfill passes")
    parser.add_argument("--output-dir", metavar="PATH",
                        help="Override the directory for intermediate CSV/JSON artefacts")
    parser.add_argument("--retention-days", type=int, metavar="N",
                        help="Override how long intermediate artefacts are kept (0 disables pruning)")
    parser.add_argument("--mongo-uri", metavar="URI",
                        help="Override MONGO_URI for this run")
    parser.add_argument("--dry-run", action="store_true",
                        help="Fetch and report without writing to MongoDB")
    parser.add_argument("--log-level", default="INFO",
                        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
                        help="Logging verbosity (default: INFO)")
    return parser.parse_args()


def main() -> None:
    """Entry point: resolve configuration, then run once, backfill, or loop."""
    args = _parse_args()

    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )

    try:
        config = validate_and_build(args)
    except ValueError as exc:
        LOGGER.error("Configuration error: %s", exc)
        sys.exit(1)

    mongo_uri = args.mongo_uri or get_mongo_uri()
    LOGGER.info("MongoDB target: %s", _redact_uri(mongo_uri))

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    try:
        if args.fill_weather:
            run_weather_fill(config, *args.fill_weather, mongo_uri, dry_run=args.dry_run)
        elif args.backfill:
            run_backfill(config, args.backfill, mongo_uri, dry_run=args.dry_run)
        elif args.grid_backfill:
            run_grid_backfill(config, *args.grid_backfill, mongo_uri, dry_run=args.dry_run)
        elif args.stations_backfill:
            run_stations_backfill(config, *args.stations_backfill, mongo_uri, dry_run=args.dry_run)
        elif args.grid_only:
            run_grid_pass(config, mongo_uri, dry_run=args.dry_run)
        elif args.weather_grid_only:
            run_weather_grid_pass(config, mongo_uri, dry_run=args.dry_run)
        elif args.stations_only:
            run_stations_pass(config, mongo_uri, dry_run=args.dry_run, mode="latest")
        elif args.once:
            run_cycle(config, mongo_uri, dry_run=args.dry_run, skip_grid=args.no_grid,
                      skip_stations=args.no_stations, skip_weather_grid=args.no_weather_grid)
        else:
            run_forever(config, mongo_uri, dry_run=args.dry_run, skip_grid=args.no_grid,
                        skip_stations=args.no_stations, skip_weather_grid=args.no_weather_grid)
    except (grid_fetcher.CallBudgetExceeded, grid_fetcher.DailyLimitReached) as exc:
        LOGGER.warning("Stopping for today: %s", exc)
        sys.exit(EXIT_BUDGET_REACHED)
    except Exception as exc:  # noqa: BLE001 - report and exit non-zero for the supervisor
        LOGGER.exception("Fatal error: %s", exc)
        sys.exit(1)


def validate_and_build(args: argparse.Namespace) -> dict:
    """Load, override, and validate the configuration for this run.

    Args:
        args: Parsed command-line arguments.

    Returns:
        The validated effective configuration.

    Raises:
        ValueError: If the resulting configuration is unusable.
    """
    config = apply_overrides(load_config(args.config), args)
    if args.backfill is not None and not 0 < args.backfill <= 92:
        raise ValueError("--backfill must be between 1 and 92 days.")
    if args.fill_weather:
        start, end = (parse_iso_date(value) for value in args.fill_weather)
        if start > end:
            raise ValueError("--fill-weather START must not be after END.")
    if args.grid_backfill:
        start, end = (parse_iso_date(value) for value in args.grid_backfill)
        if start > end:
            raise ValueError("--grid-backfill START must not be after END.")
        if end >= datetime.now(timezone.utc).date().isoformat():
            raise ValueError("--grid-backfill END must be before today; the regular grid "
                             "pass covers the current days.")
    if (args.grid_only or args.grid_backfill) and not config.get("grid_pass", {}).get("enabled", True):
        raise ValueError("grid_pass.enabled is false in the configuration.")
    if args.weather_grid_only and not config.get("weather_grid_pass", {}).get("enabled", True):
        raise ValueError("weather_grid_pass.enabled is false in the configuration.")
    if args.stations_backfill:
        start, end = (parse_iso_date(value) for value in args.stations_backfill)
        if start > end:
            raise ValueError("--stations-backfill START must not be after END.")
        if end > datetime.now(timezone.utc).date().isoformat():
            raise ValueError("--stations-backfill END must not be after today (UTC).")
    if (args.stations_only or args.stations_backfill) and \
            not config.get("stations_pass", {}).get("enabled", True):
        raise ValueError("stations_pass.enabled is false in the configuration.")
    validate_config(config)
    return config


def _redact_uri(uri: str) -> str:
    """Return `uri` with any embedded credentials replaced by '***'.

    Args:
        uri: A MongoDB connection string.

    Returns:
        The connection string, safe to write to a log.
    """
    if "@" not in uri:
        return uri
    scheme, _, rest = uri.partition("://")
    _, _, host = rest.partition("@")
    return f"{scheme}://***@{host}"


if __name__ == "__main__":
    main()
