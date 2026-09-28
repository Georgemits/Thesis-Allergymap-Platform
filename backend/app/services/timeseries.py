"""Time-series processing of the environmental record (supervisor TODO #4).

The collector stores one snapshot per city per hour. People do not live their
allergy by the hour: they have a good or a bad *day*, and the published pollen
scales the risk score reads (`app.services.risk`) are defined on daily mean
concentrations. This module turns a city's hourly series into a daily one and
derives from it the features the risk score and the personal model are built on.

Features, per environmental variable and per day
------------------------------------------------
``value``
    Mean of the day's hourly values. The day is the *local* calendar day
    (Europe/Athens), because that is the day a participant means.
``lag1``
    The previous day's value. Symptoms follow exposure, often by a day; the
    correlation engine's lag scan measures exactly that delay.
``mean3``
    Mean of the day and the two before it: sustained exposure, which primes
    the allergic response, rather than one bad afternoon.
``change7``
    The day's value minus the mean of the seven days before it: how far the
    day stands out from the recent background, i.e. the onset of an episode.

A day's value is kept only if at least `MIN_HOURS_PER_DAY` of its hours were
measured. Pollen is low at night and peaks by day, so a mean over the few hours
at the edge of a forecast would describe part of a day as if it were all of it.
A missing day is never filled in from its neighbours either: a feature that
needs it is None, because interpolating would invent exposure nobody measured.

Like the rest of `app.services`, nothing here touches Flask or MongoDB. The same
functions process past days (what the personal model learns from) and forecast
days (what it predicts on), so the two can never be computed differently.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .correlation import ENV_VARIABLES, as_utc, get_path
from .statistics import mean

#: The calendar a participant lives in. All ten cities are in Greece.
LOCAL_TIMEZONE = ZoneInfo("Europe/Athens")

#: Hours of a local day that must be measured for its mean to be kept: three
#: quarters of the day, which always includes the daytime peak.
MIN_HOURS_PER_DAY = 18

#: `change7` compares a day against this many days before it, and needs at
#: least `MIN_BACKGROUND_DAYS` of them to exist.
BACKGROUND_DAYS = 7
MIN_BACKGROUND_DAYS = 5

#: The features computed for every variable, in a stable order.
FEATURES = ("value", "lag1", "mean3", "change7")


def local_date(timestamp: datetime, tz=LOCAL_TIMEZONE) -> date:
    """Return the local calendar date an instant falls on.

    Examples:
        >>> from datetime import timezone
        >>> local_date(datetime(2026, 8, 1, 21, 30, tzinfo=timezone.utc))
        datetime.date(2026, 8, 2)
    """
    return as_utc(timestamp).astimezone(tz).date()


def _number(value):
    """Return `value` as a float, or None if it is not a usable measurement."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return None if math.isnan(value) else value


def daily_means(snapshots, variables=None, tz=LOCAL_TIMEZONE,
                min_hours: int = MIN_HOURS_PER_DAY) -> dict:
    """Average one city's hourly snapshots over local calendar days.

    Args:
        snapshots: env_snapshots documents for **one** city, in any order.
            A timestamp seen twice is counted once.
        variables: `ENV_VARIABLES` keys to average; all of them by default.
        tz: The timezone whose midnight separates the days.
        min_hours: Measured hours a day needs for its mean to be kept.

    Returns:
        ``{date: {variable: mean or None}}``, oldest day first, for every day
        with at least one snapshot. A variable is None on a day with fewer than
        `min_hours` measured hours of it.
    """
    keys = list(variables) if variables is not None else list(ENV_VARIABLES)
    sums: dict = {}
    seen = set()
    for snapshot in snapshots:
        timestamp = snapshot.get("timestamp")
        if timestamp is None:
            continue
        instant = as_utc(timestamp)
        if instant in seen:
            continue
        seen.add(instant)

        totals = sums.setdefault(local_date(instant, tz), {key: [0.0, 0] for key in keys})
        for key in keys:
            value = _number(get_path(snapshot, ENV_VARIABLES[key]["path"]))
            if value is not None:
                totals[key][0] += value
                totals[key][1] += 1

    return {
        day: {key: (total / count if count >= min_hours else None)
              for key, (total, count) in totals.items()}
        for day, totals in sorted(sums.items())
    }


def _value_on(daily: dict, day: date, key: str):
    return (daily.get(day) or {}).get(key)


def daily_features(daily: dict) -> list:
    """Derive the lagged and windowed features from a daily series.

    Args:
        daily: ``{date: {variable: value or None}}``, as `daily_means` returns.

    Returns:
        One row per day, oldest first::

            {"date": date,
             "value":   {variable: float or None},
             "lag1":    {...}, "mean3": {...}, "change7": {...}}

        A feature is None whenever a day it needs is missing.
    """
    rows = []
    for day in sorted(daily):
        row = {"date": day, **{feature: {} for feature in FEATURES}}
        for key, value in daily[day].items():
            previous = [_value_on(daily, day - timedelta(days=back), key)
                        for back in range(1, BACKGROUND_DAYS + 1)]
            window = [value] + previous[:2]
            background = [v for v in previous if v is not None]

            row["value"][key] = value
            row["lag1"][key] = previous[0]
            row["mean3"][key] = mean(window) if None not in window else None
            row["change7"][key] = (
                value - mean(background)
                if value is not None and len(background) >= MIN_BACKGROUND_DAYS
                else None
            )
        rows.append(row)
    return rows


def city_daily_features(snapshots, variables=None, tz=LOCAL_TIMEZONE) -> list:
    """Hourly snapshots of one city -> daily feature rows, in one call.

    Args:
        snapshots: env_snapshots documents for one city.
        variables: `ENV_VARIABLES` keys to process; all of them by default.
        tz: The timezone that defines a day.

    Returns:
        The rows of `daily_features`.
    """
    return daily_features(daily_means(snapshots, variables=variables, tz=tz))


def local_day_bounds(day: date, tz=LOCAL_TIMEZONE) -> tuple:
    """Return the UTC instants at which a local day starts and ends.

    Used to query exactly the snapshots that make up a range of local days.
    The two instants are 23 or 25 hours apart on the days the clocks change.

    Returns:
        ``(start, end)``, aware UTC datetimes, `end` exclusive.
    """
    start = datetime(day.year, day.month, day.day, tzinfo=tz)
    following = day + timedelta(days=1)
    end = datetime(following.year, following.month, following.day, tzinfo=tz)
    return as_utc(start), as_utc(end)
