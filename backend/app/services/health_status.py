"""Environmental health status of a city: today, read against published scales.

The health status page shows, for one of the collected cities, what a lab
report shows for a patient: each measured quantity as a result, the reference
bands it is read against, and a flag saying where the result falls. Here the
"quantities" are the environmental factors the platform collects (six pollen
species, Saharan dust, PM10, PM2.5, air temperature and relative humidity),
the "result" is the day's mean in the city, and the reference bands are the
published scales the risk score already uses (`app.services.risk`): the AAAAI
National Allergy Bureau bands for pollen and the European Air Quality Index
bands for particulates. Temperature and humidity are reported without a
flag, because no published allergy scale exists for them.

What is computed, per factor:

``value``
    The mean of the day's hourly values, for the city's local day
    (`app.services.timeseries.daily_means`, which also refuses a day with
    fewer than 18 measured hours). The published pollen thresholds are
    defined on daily values, so this is the number the level is read from.
``level``
    The band the value falls in, on the factor's published scale.
``previous`` and ``change``
    Yesterday's value and today's minus yesterday's, so the page can say
    whether the factor is rising or falling without drawing a chart.
``current``
    The latest hourly value at or before now (at most `CURRENT_WINDOW_HOURS`
    old), shown next to the daily figure.
``outlook``
    The same value and level for each of the next `OUTLOOK_DAYS` days, from
    the providers' forecasts already stored.

The overall status of the day is the highest level any factor reaches, with
the factor behind it named, overall and separately for pollen and for
particles. It describes the environment, not a person: how a given day
affects one participant is the risk score's job, which needs their profile.

Like the rest of `app.services`, nothing here touches Flask or MongoDB.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from .correlation import ENV_VARIABLES, as_utc, get_path
from .grid_frames import SCALE_SOURCES
from .risk import FORECAST_DAYS, LEVEL_NAMES, SCALES, VARIABLE_SCALES, band_index
from .timeseries import LOCAL_TIMEZONE, _number, daily_means, local_date

#: Days after today the outlook covers: what the risk forecast covers.
OUTLOOK_DAYS = FORECAST_DAYS

#: How old the "current" hourly value may be, in hours.
CURRENT_WINDOW_HOURS = 3

#: Decimals of the served figures.
VALUE_DECIMALS = 1

#: The groups an overall status is given for, in the page's order.
STATUS_GROUPS = ("pollen", "particles")

NOTE = (
    "Daily means of hourly model estimates for the city's coordinates, not measurements "
    "at a station, read against published scales. The status describes the environment, "
    "not a person, and is not medical advice."
)

SOURCES = (
    "Pollen, Saharan dust and particulates: CAMS (Copernicus Atmosphere Monitoring "
    "Service) European air-quality model, via Open-Meteo.",
    "Temperature and humidity: Open-Meteo weather model.",
    "Pollen levels: AAAAI National Allergy Bureau scale. Particulate levels: European "
    "Air Quality Index concentration bands.",
)


def _rounded(value):
    """One decimal, or None."""
    return None if value is None else round(float(value), VALUE_DECIMALS)


def scale_of(variable: str) -> dict | None:
    """The published scale a factor is read against, or None for the weather.

    Args:
        variable: A key of `ENV_VARIABLES`.

    Returns:
        ``{"name", "source", "edges", "levels"}``: `edges` are the lower
        bounds of the low / moderate / high / very high bands.

    Examples:
        >>> scale_of("grass_pollen")["edges"]
        [1, 5, 20, 200]
        >>> scale_of("temperature") is None
        True
    """
    name = VARIABLE_SCALES.get(variable)
    if name is None:
        return None
    return {"name": name, "source": SCALE_SOURCES[name], "edges": list(SCALES[name]),
            "levels": list(LEVEL_NAMES)}


def level_of(variable: str, value) -> dict | None:
    """The band a daily value falls in, or None (no value, or no scale).

    Examples:
        >>> level_of("olive_pollen", 20.0)
        {'index': 2, 'name': 'moderate'}
        >>> level_of("humidity", 80.0) is None
        True
    """
    name = VARIABLE_SCALES.get(variable)
    if name is None or value is None:
        return None
    index = band_index(float(value), SCALES[name])
    return {"index": index, "name": LEVEL_NAMES[index]}


def _prominence(variable: str, value) -> float:
    """How far up its own scale a value is: the value over the scale's "high" edge.

    Used only to choose between two factors on the same level, so that the
    one nearer the next band is the one named.
    """
    high_edge = SCALES[VARIABLE_SCALES[variable]][2]
    return float(value) / high_edge


def current_values(snapshots, now: datetime) -> tuple:
    """The latest hourly value of every factor, at or before now.

    Args:
        snapshots: env_snapshots documents for one city.
        now: The current instant.

    Returns:
        ``(timestamp, {variable: value or None})`` from the newest snapshot
        within `CURRENT_WINDOW_HOURS` before now, or ``(None, {})``.
    """
    now = as_utc(now)
    earliest = now - timedelta(hours=CURRENT_WINDOW_HOURS)
    best = None
    for snapshot in snapshots:
        stamp = snapshot.get("timestamp")
        if stamp is None:
            continue
        stamp = as_utc(stamp)
        if earliest < stamp <= now and (best is None or stamp > best[0]):
            best = (stamp, snapshot)
    if best is None:
        return None, {}
    stamp, snapshot = best
    return stamp, {key: _number(get_path(snapshot, meta["path"]))
                   for key, meta in ENV_VARIABLES.items()}


def factor_reading(variable: str, daily: dict, today: date, current: dict) -> dict:
    """One factor's line of the status: today's result, its flag, its trend.

    Args:
        variable: A key of `ENV_VARIABLES`.
        daily: ``{date: {variable: mean or None}}`` from `daily_means`.
        today: The city's local date.
        current: ``{variable: latest hourly value}`` from `current_values`.

    Returns:
        ``{"key", "label", "group", "unit", "value", "level", "scale",
        "previous", "change", "current", "outlook"}``.
    """
    meta = ENV_VARIABLES[variable]
    value = (daily.get(today) or {}).get(variable)
    previous = (daily.get(today - timedelta(days=1)) or {}).get(variable)
    outlook = []
    for offset in range(1, OUTLOOK_DAYS + 1):
        day = today + timedelta(days=offset)
        future = (daily.get(day) or {}).get(variable)
        outlook.append({"date": day.isoformat(), "days_ahead": offset,
                        "value": _rounded(future), "level": level_of(variable, future)})
    return {
        "key": variable,
        "label": meta["label"],
        "group": meta["group"],
        "unit": meta["unit"],
        "value": _rounded(value),
        "level": level_of(variable, value),
        "scale": scale_of(variable),
        "previous": _rounded(previous),
        "change": (None if value is None or previous is None
                   else round(float(value) - float(previous), VALUE_DECIMALS)),
        "current": _rounded(current.get(variable)),
        "outlook": outlook,
    }


def _top(entries) -> dict | None:
    """The entry on the highest level; on a tie, the one further up its scale.

    Args:
        entries: ``[(variable, label, value, level)]`` with a level each.
    """
    if not entries:
        return None
    variable, label, value, level = max(
        entries, key=lambda entry: (entry[3]["index"], _prominence(entry[0], entry[2])))
    return {"level": level, "driver": variable, "label": label, "value": _rounded(value)}


def overall_status(readings: list) -> dict:
    """The day's status: the highest level reached, and by which factor.

    Args:
        readings: From `factor_reading`, one per factor.

    Returns:
        ``{"level", "driver", "label", "value", "groups", "coverage"}``.
        `groups` holds the same four fields for pollen and for particles
        (None for a group with no value). `coverage` is "complete" when
        every factor that has a scale has a value today, "partial" when some
        do, "none" when none does (then `level` is None).
    """
    scaled = [r for r in readings if r["scale"] is not None]
    valued = [(r["key"], r["label"], r["value"], r["level"]) for r in scaled if r["level"] is not None]
    top = _top(valued) or {"level": None, "driver": None, "label": None, "value": None}
    groups = {}
    for group in STATUS_GROUPS:
        keys = {r["key"] for r in scaled if r["group"] == group}
        groups[group] = _top([entry for entry in valued if entry[0] in keys])
    if not valued:
        coverage = "none"
    else:
        coverage = "complete" if len(valued) == len(scaled) else "partial"
    return {**top, "groups": groups, "coverage": coverage}


def outlook_days(readings: list) -> list:
    """The overall status of each of the coming days.

    Args:
        readings: From `factor_reading`.

    Returns:
        One entry per day: ``{"date", "days_ahead", "level", "driver",
        "label", "value"}``, the level None for a day without data.
    """
    days = []
    for position in range(OUTLOOK_DAYS):
        entries = []
        stamp = None
        for reading in readings:
            day = reading["outlook"][position]
            stamp = day
            if reading["scale"] is not None and day["level"] is not None:
                entries.append((reading["key"], reading["label"], day["value"], day["level"]))
        top = _top(entries) or {"level": None, "driver": None, "label": None, "value": None}
        days.append({"date": stamp["date"], "days_ahead": stamp["days_ahead"], **top})
    return days


def build_status(city: str, snapshots, now: datetime, tz=LOCAL_TIMEZONE) -> dict:
    """The whole status of one city.

    Args:
        city: The city's name.
        snapshots: Its env_snapshots documents from the start of yesterday
            to the end of the last outlook day (more is harmless).
        now: The current instant.
        tz: The time zone whose days are used.

    Returns:
        ``{"city", "date", "timezone", "generated_at", "overall",
        "readings", "outlook", "current_at", "levels", "note", "sources"}``,
        datetimes still as datetime objects.
    """
    snapshots = list(snapshots)
    today = local_date(now, tz)
    daily = daily_means(snapshots, tz=tz)
    current_at, current = current_values(snapshots, now)
    readings = [factor_reading(variable, daily, today, current) for variable in ENV_VARIABLES]
    return {
        "city": city,
        "date": today.isoformat(),
        "timezone": str(tz),
        "generated_at": as_utc(now),
        "current_at": current_at,
        "overall": overall_status(readings),
        "readings": readings,
        "outlook": outlook_days(readings),
        "levels": list(LEVEL_NAMES),
        "note": NOTE,
        "sources": list(SOURCES),
    }
