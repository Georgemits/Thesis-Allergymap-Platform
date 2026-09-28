"""Unit tests for app.services.timeseries (pure, no Mongo).

The snapshots here are fixtures shaped like env_snapshots documents. They exist
to prove the day boundaries, the coverage rule and the features, never to
produce a finding.
"""

import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.timeseries import (  # noqa: E402
    MIN_HOURS_PER_DAY,
    city_daily_features,
    daily_features,
    daily_means,
    local_date,
    local_day_bounds,
)

# 1 August 2026, 00:00 in Athens (UTC+3 in summer).
LOCAL_MIDNIGHT = datetime(2026, 7, 31, 21, 0, tzinfo=timezone.utc)


def snapshot(hour, olive=10.0, temp=25.0):
    """An env_snapshots-shaped fixture `hour` hours after LOCAL_MIDNIGHT."""
    return {
        "city": "Athens",
        "timestamp": LOCAL_MIDNIGHT + timedelta(hours=hour),
        "pollen": {"olive_pollen": olive},
        "weather": {"temperature_2m": temp},
    }


def day_of(values):
    """A daily series from a list of values, one per day from 1 August."""
    return {date(2026, 8, 1) + timedelta(days=i): {"olive_pollen": v}
            for i, v in enumerate(values)}


class LocalDayTests(unittest.TestCase):

    def test_summer_evening_in_utc_is_the_next_local_day(self):
        self.assertEqual(local_date(datetime(2026, 8, 1, 21, 0, tzinfo=timezone.utc)),
                         date(2026, 8, 2))
        self.assertEqual(local_date(datetime(2026, 8, 1, 20, 59, tzinfo=timezone.utc)),
                         date(2026, 8, 1))

    def test_winter_offset_is_two_hours(self):
        self.assertEqual(local_date(datetime(2026, 1, 1, 22, 0, tzinfo=timezone.utc)),
                         date(2026, 1, 2))

    def test_naive_datetimes_from_pymongo_are_read_as_utc(self):
        self.assertEqual(local_date(datetime(2026, 8, 1, 21, 0)), date(2026, 8, 2))

    def test_day_bounds_follow_the_clock_change(self):
        start, end = local_day_bounds(date(2026, 8, 1))
        self.assertEqual(start, LOCAL_MIDNIGHT)
        self.assertEqual(end - start, timedelta(hours=24))
        # Clocks go back on 25 October 2026: that local day lasts 25 hours.
        start, end = local_day_bounds(date(2026, 10, 25))
        self.assertEqual(end - start, timedelta(hours=25))


class DailyMeansTests(unittest.TestCase):

    def test_mean_over_the_local_day(self):
        snaps = [snapshot(h, olive=float(h)) for h in range(24)]
        daily = daily_means(snaps, variables=["olive_pollen"])
        self.assertEqual(list(daily), [date(2026, 8, 1)])
        self.assertAlmostEqual(daily[date(2026, 8, 1)]["olive_pollen"], 11.5)

    def test_a_partly_measured_day_is_dropped_not_averaged(self):
        snaps = [snapshot(h) for h in range(MIN_HOURS_PER_DAY - 1)]
        self.assertIsNone(daily_means(snaps)[date(2026, 8, 1)]["olive_pollen"])
        snaps.append(snapshot(MIN_HOURS_PER_DAY - 1))
        self.assertEqual(daily_means(snaps)[date(2026, 8, 1)]["olive_pollen"], 10.0)

    def test_nulls_count_as_missing_not_as_zero(self):
        snaps = [snapshot(h, olive=None if h % 2 else 8.0) for h in range(24)]
        # Only 12 measured hours: below the coverage floor.
        self.assertIsNone(daily_means(snaps)[date(2026, 8, 1)]["olive_pollen"])
        # Temperature was measured every hour and is unaffected.
        self.assertEqual(daily_means(snaps)[date(2026, 8, 1)]["temperature"], 25.0)

    def test_a_repeated_hour_is_counted_once(self):
        snaps = [snapshot(h, olive=10.0) for h in range(24)] + [snapshot(0, olive=1000.0)]
        self.assertEqual(daily_means(snaps)[date(2026, 8, 1)]["olive_pollen"], 10.0)

    def test_hours_are_split_at_local_not_utc_midnight(self):
        snaps = [snapshot(h, olive=1.0 if h < 24 else 3.0) for h in range(48)]
        daily = daily_means(snaps, variables=["olive_pollen"])
        self.assertEqual(daily, {date(2026, 8, 1): {"olive_pollen": 1.0},
                                 date(2026, 8, 2): {"olive_pollen": 3.0}})

    def test_non_numeric_values_are_ignored(self):
        snaps = [snapshot(h, olive="high" if h == 0 else 10.0) for h in range(24)]
        self.assertEqual(daily_means(snaps)[date(2026, 8, 1)]["olive_pollen"], 10.0)


class DailyFeatureTests(unittest.TestCase):

    def test_lag_window_and_change(self):
        rows = daily_features(day_of([10, 10, 10, 10, 10, 10, 10, 40]))
        last = rows[-1]
        self.assertEqual(last["date"], date(2026, 8, 8))
        self.assertEqual(last["value"]["olive_pollen"], 40)
        self.assertEqual(last["lag1"]["olive_pollen"], 10)
        self.assertEqual(last["mean3"]["olive_pollen"], 20)
        self.assertEqual(last["change7"]["olive_pollen"], 30)

    def test_first_days_have_no_history(self):
        first = daily_features(day_of([5, 6]))[0]
        self.assertEqual(first["value"]["olive_pollen"], 5)
        self.assertIsNone(first["lag1"]["olive_pollen"])
        self.assertIsNone(first["mean3"]["olive_pollen"])
        self.assertIsNone(first["change7"]["olive_pollen"])

    def test_a_missing_day_is_not_interpolated(self):
        daily = day_of([10, 20, 30])
        daily[date(2026, 8, 2)]["olive_pollen"] = None
        last = daily_features(daily)[-1]
        self.assertIsNone(last["lag1"]["olive_pollen"])
        self.assertIsNone(last["mean3"]["olive_pollen"])

    def test_change_needs_enough_background(self):
        def last_change(values):
            return daily_features(day_of(values))[-1]["change7"]["olive_pollen"]

        # Four earlier days: below MIN_BACKGROUND_DAYS. Five: enough.
        self.assertIsNone(last_change([1, 1, 1, 1, 9]))
        self.assertEqual(last_change([1, 1, 1, 1, 1, 9]), 8)

    def test_hourly_to_features_in_one_call(self):
        snaps = [snapshot(h, olive=float(h // 24)) for h in range(24 * 3)]
        rows = city_daily_features(snaps, variables=["olive_pollen"])
        self.assertEqual([r["value"]["olive_pollen"] for r in rows], [0.0, 1.0, 2.0])
        self.assertEqual(rows[-1]["mean3"]["olive_pollen"], 1.0)


if __name__ == "__main__":
    unittest.main()
