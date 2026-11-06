"""
Daily collection scheduler for the AllergyMap crowdsensing platform.

Runs the environmental data pipeline on a repeating daily schedule so the
platform accumulates a continuous observational record instead of depending on
manual, ad-hoc fetches.

Each scheduled *cycle* executes up to three passes:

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

All passes are idempotent: running a cycle twice on the same day leaves the
database in the same state.

Configuration is read from a JSON file (`collector_config.json`, committed
with safe non-secret defaults) and may be overridden per run from the command
line. No schedule, location, or connection parameter is hard-coded. Secrets
(MONGO_URI, GOOGLE_POLLEN_API_KEY) come from the environment or .env only.

Usage (CLI):
    python scheduler.py                        # run forever on the configured schedule
    python scheduler.py --once                 # single cycle, then exit (cron / CI)
    python scheduler.py --backfill 92          # one-off historical load, then exit
    python scheduler.py --grid-only            # one grid pass, then exit
    python scheduler.py --grid-backfill 2026-05-01 2026-10-31
                                               # daily grid history, in chunks
    python scheduler.py --run-at 06:00,18:00   # override the schedule for this run
    python scheduler.py --once --dry-run       # fetch and report, write nothing

Exit codes:
    0: success.
    1: configuration error or fatal runtime failure.
    3: a grid backfill stopped at the daily call budget, or Open-Meteo
       refused with its daily limit; rerun it tomorrow from the date printed
       in the log.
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
        # Local days per backfill request; with the one-day lead-in that is
        # 14 days, the most Open-Meteo counts as a single call per location.
        "backfill_chunk_days": 13,
    },
}

VALID_POLLEN_SOURCES = ("google", "open_meteo")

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

    grid = config.get("grid_pass") or {}
    validate_grid_config(grid)
    if grid.get("enabled", True) and grid.get("run_at"):
        cycle_times = {_parse_clock_time(value) for value in run_at}
        missing = [value for value in grid["run_at"] if _parse_clock_time(value) not in cycle_times]
        if missing:
            raise ValueError(f"grid_pass.run_at {missing} are not cycle times in run_at {run_at}.")


def _check_int(settings: dict, key: str, low: int, high: int) -> None:
    """Raise ValueError unless ``settings[key]`` is an int in ``[low, high]``."""
    value = settings.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"grid_pass.{key} must be an integer between {low} and {high}, got {value!r}")


def validate_grid_config(settings: dict) -> None:
    """Fail fast on a grid pass configuration the collector cannot honour.

    Args:
        settings: The ``grid_pass`` block of the configuration.

    Raises:
        ValueError: If any value is malformed or out of range, or the grid
            file is missing while the pass is enabled.
    """
    if not settings.get("enabled", True):
        return
    if not resolve_grid_path(settings).exists():
        raise ValueError(f"grid_pass.grid_file not found: {resolve_grid_path(settings)}")

    run_at = settings.get("run_at")
    if run_at is not None:
        if not isinstance(run_at, list) or not run_at:
            raise ValueError("grid_pass.run_at must be a non-empty list of 'HH:MM' strings, or null.")
        for value in run_at:
            _parse_clock_time(value)

    variables = settings.get("variables")
    if not isinstance(variables, list) or not variables or \
            not all(isinstance(name, str) and name for name in variables):
        raise ValueError("grid_pass.variables must be a non-empty list of variable names.")

    _check_int(settings, "past_days", 0, 92)
    _check_int(settings, "forecast_days", 0, 7)
    _check_int(settings, "batch_size", 1, 500)
    _check_int(settings, "hourly_call_limit", 100, 5000)
    _check_int(settings, "hourly_retention_days", 0, 3660)
    _check_int(settings, "daily_retention_days", 0, 3660)
    _check_int(settings, "backfill_chunk_days", 1, 13)

    interval = settings.get("min_request_interval_s")
    if isinstance(interval, bool) or not isinstance(interval, (int, float)) or interval < 0:
        raise ValueError("grid_pass.min_request_interval_s must be a number >= 0.")

    budget = settings.get("call_budget")
    if budget is not None and (isinstance(budget, bool) or not isinstance(budget, (int, float))
                               or budget <= 0):
        raise ValueError("grid_pass.call_budget must be a positive number, or null for no limit.")


def resolve_grid_path(settings: dict) -> Path:
    """Absolute path of the grid file named in the ``grid_pass`` settings."""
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
              skip_grid: bool = False, slot: str | None = None) -> int:
    """Run one full collection cycle: forecast, reanalysis, then grid pass.

    Args:
        config: The effective configuration.
        mongo_uri: MongoDB connection string.
        dry_run: When true, write nothing to MongoDB.
        skip_grid: When true, leave the grid pass out of this cycle.
        slot: The scheduled time ('HH:MM') that triggered this cycle, or
            None for a cycle started by hand (`--once`). The grid pass runs
            only in the slots listed in ``grid_pass.run_at``; a cycle
            started by hand always runs it.

    Returns:
        The total number of documents inserted or modified.
    """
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
            total += run_grid_pass(config, mongo_uri, dry_run=dry_run)
        except Exception as exc:  # noqa: BLE001 - the city data is already stored
            LOGGER.exception("Grid pass failed: %s", exc)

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
    LOGGER.info("[%s] %d hour(s) x %d cell(s), %.0f call(s), %d failed batch(es), "
                "model grid point at most %.1f km from a cell centre",
                label, len(result.times), result.n_cells, result.calls_used,
                result.batches_failed, result.max_offset_km)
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
                  now: datetime | None = None) -> int:
    """Fetch the rolling window for every grid cell and store it.

    Args:
        config: The effective configuration.
        mongo_uri: MongoDB connection string.
        dry_run: When true, fetch and report but write nothing.
        now: Current instant, for tests.

    Returns:
        Documents inserted or modified (0 on a dry run).
    """
    settings = dict(DEFAULT_CONFIG["grid_pass"], **(config.get("grid_pass") or {}))
    settings.setdefault("timezone", config.get("timezone"))
    now = now or datetime.now(timezone.utc)
    grid = grid_fetcher.load_grid(resolve_grid_path(settings))
    label = "grid"
    LOGGER.info("[%s] fetching %d variable(s) for %d cell(s): past %d day(s), forecast %d day(s)",
                label, len(settings["variables"]), len(grid["cells"]),
                settings["past_days"], settings["forecast_days"])

    result = grid_fetcher.fetch_grid(
        grid, settings["variables"],
        past_days=settings["past_days"], forecast_days=settings["forecast_days"],
        batch_size=settings["batch_size"], min_interval_s=settings["min_request_interval_s"],
        budget=grid_fetcher.CallBudget(settings.get("call_budget")),
        hourly=grid_fetcher.HourlyPacer(settings["hourly_call_limit"]),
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
    """
    settings = dict(DEFAULT_CONFIG["grid_pass"], **(config.get("grid_pass") or {}))
    settings.setdefault("timezone", config.get("timezone"))
    now = now or datetime.now(timezone.utc)
    grid = grid_fetcher.load_grid(resolve_grid_path(settings))
    budget = grid_fetcher.CallBudget(settings.get("call_budget"))
    hourly = grid_fetcher.HourlyPacer(settings["hourly_call_limit"])
    chunks = backfill_chunks(start, end, settings["backfill_chunk_days"])
    LOGGER.info("[grid-backfill] %s..%s in %d chunk(s) of up to %d day(s), budget %s call(s)",
                start, end, len(chunks), settings["backfill_chunk_days"], settings.get("call_budget"))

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


def run_forever(config: dict, mongo_uri: str, dry_run: bool = False,
                skip_grid: bool = False) -> None:
    """Run collection cycles on the configured schedule until stopped.

    Args:
        config: The effective configuration.
        mongo_uri: MongoDB connection string.
        dry_run: When true, write nothing to MongoDB.
        skip_grid: When true, cycles leave out the grid pass.
    """
    tz = ZoneInfo(config["timezone"])
    LOGGER.info("Scheduler started — run_at=%s (%s)", config["run_at"], config["timezone"])

    while not _STOP_REQUESTED:
        upcoming = next_run_time(datetime.now(tz), config["run_at"])
        LOGGER.info("Next cycle at %s", upcoming.isoformat(timespec="minutes"))
        _sleep_until(upcoming, tz)
        if _STOP_REQUESTED:
            break
        try:
            run_cycle(config, mongo_uri, dry_run=dry_run, skip_grid=skip_grid,
                      slot=upcoming.strftime("%H:%M"))
        except Exception as exc:  # noqa: BLE001 - a bad cycle must not kill the collector
            LOGGER.exception("Cycle failed: %s", exc)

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
                             "range of local days, then exit. Spends up to "
                             "grid_pass.call_budget Open-Meteo calls and exits with code 3 "
                             "when the budget is reached; rerun from the date it prints")
    parser.add_argument("--no-grid", action="store_true",
                        help="Leave the grid pass out of the cycles of this run")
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
        elif args.grid_only:
            run_grid_pass(config, mongo_uri, dry_run=args.dry_run)
        elif args.once:
            run_cycle(config, mongo_uri, dry_run=args.dry_run, skip_grid=args.no_grid)
        else:
            run_forever(config, mongo_uri, dry_run=args.dry_run, skip_grid=args.no_grid)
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
