"""Unit tests for the grid frame store.

The pure parts (encoding, merging, daily aggregation) run everywhere; the
database parts run against mongomock, with the bulk writer swapped for single
writes because mongomock's bulk API lags behind pymongo's.
"""

import math
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

import grid_store as gs  # noqa: E402

try:
    import mongomock
except ImportError:  # pragma: no cover - optional test dependency
    mongomock = None

UTC = timezone.utc
NAN = float("nan")


def hours(start: datetime, count: int) -> list:
    return [start + timedelta(hours=index) for index in range(count)]


class EncodingTests(unittest.TestCase):
    def test_round_trip_keeps_values_and_nan(self):
        blob = gs.encode_values([1.5, NAN, -2.0])
        decoded = gs.decode_values(blob, 3)
        self.assertEqual(decoded.dtype, np.dtype("<f4"))
        self.assertEqual(decoded[0], 1.5)
        self.assertTrue(math.isnan(decoded[1]))
        self.assertEqual(decoded[2], -2.0)

    def test_length_mismatch_is_rejected(self):
        with self.assertRaises(ValueError):
            gs.decode_values(gs.encode_values([1.0, 2.0]), 3)

    def test_zeros_compress_well(self):
        blob = gs.encode_values(np.zeros(3000, dtype=np.float32))
        self.assertLess(len(blob), 200)

    def test_merge_keeps_old_values_where_new_is_nan(self):
        merged = gs.merge_values([NAN, 2.0, NAN], [9.0, 9.0, NAN])
        self.assertEqual(merged[0], 9.0)
        self.assertEqual(merged[1], 2.0)
        self.assertTrue(math.isnan(merged[2]))

    def test_coverage_counts_the_share_of_values(self):
        self.assertEqual(gs.coverage([1.0, NAN, 3.0, 4.0]), 0.75)
        self.assertEqual(gs.coverage([]), 0.0)


class DatabaseNameTests(unittest.TestCase):
    def test_plain_uri(self):
        self.assertEqual(gs.database_name("mongodb://mongo:27017/allergymap"), "allergymap")

    def test_srv_uri_without_a_database_falls_back(self):
        self.assertEqual(gs.database_name("mongodb+srv://u:p@cluster.example.net/?retryWrites=true"),
                         "allergymap")
        self.assertEqual(gs.database_name("mongodb://localhost:27017"), "allergymap")

    def test_srv_uri_with_a_database(self):
        self.assertEqual(gs.database_name("mongodb+srv://u:p@cluster.example.net/prod?w=majority"),
                         "prod")


class DailyAggregateTests(unittest.TestCase):
    """Athens local days: 2026-11-03 00:00 UTC is 02:00 local (UTC+2)."""

    def test_only_complete_local_days_are_aggregated(self):
        times = hours(datetime(2026, 11, 3, 0, tzinfo=UTC), 48)
        values = {"olive_pollen": np.ones((48, 2), dtype=np.float32)}
        frames = gs.daily_aggregates(times, values)
        # Local 3 Nov has only 22 hours (02:00-23:00), 4 Nov all 24, 5 Nov two.
        self.assertEqual([(f.date, f.hours) for f in frames], [("2026-11-04", 24)])
        frame = frames[0]
        self.assertEqual(frame.day_start, datetime(2026, 11, 3, 22, tzinfo=UTC))
        self.assertEqual(frame.day_end, datetime(2026, 11, 4, 22, tzinfo=UTC))

    def test_mean_and_max_per_cell_and_the_valid_hours_rule(self):
        times = hours(datetime(2026, 11, 3, 22, tzinfo=UTC), 24)   # exactly local 4 Nov
        block = np.zeros((24, 3), dtype=np.float32)
        block[:, 0] = np.arange(24)                # mean 11.5, max 23
        block[:, 1] = NAN                          # no data at all
        block[:, 2] = 4.0
        block[:7, 2] = NAN                         # 17 valid hours: below the minimum of 18
        frames = gs.daily_aggregates(times, {"olive_pollen": block})
        self.assertEqual(len(frames), 1)
        frame = frames[0]
        self.assertAlmostEqual(float(frame.mean[0]), 11.5)
        self.assertEqual(float(frame.maximum[0]), 23.0)
        self.assertTrue(math.isnan(frame.mean[1]))
        self.assertTrue(math.isnan(frame.mean[2]))
        self.assertTrue(math.isnan(frame.maximum[2]))

    def test_a_dst_change_day_with_25_hours_counts_as_complete(self):
        # Clocks go back on 2026-10-25 in Greece: the local day has 25 hours,
        # from 24 Oct 21:00 UTC to 25 Oct 22:00 UTC.
        times = hours(datetime(2026, 10, 24, 21, tzinfo=UTC), 25)
        frames = gs.daily_aggregates(times, {"dust": np.ones((25, 1), dtype=np.float32)})
        self.assertEqual([(f.date, f.hours) for f in frames], [("2026-10-25", 25)])

    def test_one_frame_per_variable_and_day(self):
        times = hours(datetime(2026, 11, 3, 22, tzinfo=UTC), 48)
        values = {"dust": np.ones((48, 1), dtype=np.float32),
                  "pm10": np.ones((48, 1), dtype=np.float32)}
        frames = gs.daily_aggregates(times, values)
        self.assertEqual(sorted((f.date, f.variable) for f in frames),
                         [("2026-11-04", "dust"), ("2026-11-04", "pm10"),
                          ("2026-11-05", "dust"), ("2026-11-05", "pm10")])


@unittest.skipUnless(mongomock is not None, "mongomock is not installed (pip install mongomock)")
class HourlyFrameTests(unittest.TestCase):
    def setUp(self):
        self.db = mongomock.MongoClient(tz_aware=True)["allergymap_test"]
        patcher = mock.patch.object(gs, "_apply", gs.apply_one_by_one)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.now = datetime(2026, 11, 4, 10, tzinfo=UTC)
        self.times = hours(datetime(2026, 11, 4, 8, tzinfo=UTC), 4)   # 08:00-11:00

    def frame(self, stamp, variable="olive_pollen"):
        doc = self.db[gs.HOURLY_COLLECTION].find_one({"variable": variable, "timestamp": stamp})
        return None if doc is None else gs.decode_values(doc["values"], doc["n_cells"])

    def test_frames_are_written_once_per_variable_and_hour(self):
        values = {"olive_pollen": np.full((4, 3), 2.0, dtype=np.float32),
                  "dust": np.full((4, 3), 5.0, dtype=np.float32)}
        inserted, modified = gs.upsert_hourly_frames(self.db, "g", self.times, values, self.now)
        self.assertEqual((inserted, modified), (8, 0))
        self.assertEqual(self.db[gs.HOURLY_COLLECTION].count_documents({}), 8)
        doc = self.db[gs.HOURLY_COLLECTION].find_one({"variable": "dust", "timestamp": self.times[0]})
        self.assertEqual(doc["grid_id"], "g")
        self.assertEqual(doc["encoding"], gs.ENCODING)
        self.assertEqual(doc["n_cells"], 3)
        self.assertEqual(doc["coverage"], 1.0)
        self.assertEqual(doc["source"], gs.SOURCE)
        self.assertEqual(doc["fetched_at"], self.now)

    def test_rerunning_the_same_pass_changes_nothing(self):
        values = {"olive_pollen": np.full((4, 3), 2.0, dtype=np.float32)}
        gs.upsert_hourly_frames(self.db, "g", self.times, values, self.now)
        gs.upsert_hourly_frames(self.db, "g", self.times, values, self.now)
        self.assertEqual(self.db[gs.HOURLY_COLLECTION].count_documents({}), 4)
        np.testing.assert_array_equal(self.frame(self.times[1]), [2.0, 2.0, 2.0])

    def test_nan_never_overwrites_a_stored_value(self):
        first = {"olive_pollen": np.array([[1.0, 2.0, 3.0]] * 4, dtype=np.float32)}
        gs.upsert_hourly_frames(self.db, "g", self.times, first, self.now)
        second = {"olive_pollen": np.array([[NAN, 20.0, NAN]] * 4, dtype=np.float32)}
        gs.upsert_hourly_frames(self.db, "g", self.times, second, self.now + timedelta(hours=1))
        np.testing.assert_array_equal(self.frame(self.times[0]), [1.0, 20.0, 3.0])

    def test_a_stored_gap_is_filled_by_a_later_value(self):
        first = {"olive_pollen": np.array([[1.0, NAN, 3.0]] * 4, dtype=np.float32)}
        gs.upsert_hourly_frames(self.db, "g", self.times, first, self.now)
        second = {"olive_pollen": np.array([[NAN, 2.0, NAN]] * 4, dtype=np.float32)}
        gs.upsert_hourly_frames(self.db, "g", self.times, second, self.now)
        np.testing.assert_array_equal(self.frame(self.times[0]), [1.0, 2.0, 3.0])

    def test_an_all_nan_frame_is_not_stored(self):
        values = {"olive_pollen": np.full((4, 3), NAN, dtype=np.float32)}
        inserted, _ = gs.upsert_hourly_frames(self.db, "g", self.times, values, self.now)
        self.assertEqual(inserted, 0)
        self.assertEqual(self.db[gs.HOURLY_COLLECTION].count_documents({}), 0)

    def test_hours_before_the_cut_off_are_skipped(self):
        values = {"olive_pollen": np.full((4, 3), 1.0, dtype=np.float32)}
        gs.upsert_hourly_frames(self.db, "g", self.times, values, self.now,
                                not_before=self.times[2])
        stored = sorted(d["timestamp"] for d in self.db[gs.HOURLY_COLLECTION].find())
        self.assertEqual(stored, self.times[2:])

    def test_hours_after_the_fetch_are_forecasts(self):
        values = {"olive_pollen": np.full((4, 3), 1.0, dtype=np.float32)}
        gs.upsert_hourly_frames(self.db, "g", self.times, values, self.now)
        flags = {d["timestamp"]: d["is_forecast"] for d in self.db[gs.HOURLY_COLLECTION].find()}
        # Fetched at 10:00: the 10:00 frame is the current hour, 11:00 is ahead
        # (the same `timestamp > now` rule as the backend's map snapshot).
        self.assertEqual([flags[t] for t in self.times], [False, False, False, True])

    def test_cut_off_helper(self):
        self.assertIsNone(gs.hourly_not_before(self.now, 0))
        self.assertEqual(gs.hourly_not_before(self.now, 30), self.now - timedelta(days=30))

    def test_the_last_fetch_of_the_coming_hours_is_found(self):
        values = {"olive_pollen": np.full((4, 3), 1.0, dtype=np.float32)}
        self.assertIsNone(gs.latest_forecast_fetch(self.db, "g", "olive_pollen", self.now))
        gs.upsert_hourly_frames(self.db, "g", self.times, values, self.now)       # 08:00-11:00, fetched 10:00
        # Asked at 10:30: the 11:00 frame is ahead, and it was fetched at 10:00.
        asked = self.now + timedelta(minutes=30)
        self.assertEqual(gs.latest_forecast_fetch(self.db, "g", "olive_pollen", asked), self.now)
        # Another variable, another grid: nothing.
        self.assertIsNone(gs.latest_forecast_fetch(self.db, "g", "dust", asked))
        self.assertIsNone(gs.latest_forecast_fetch(self.db, "other", "olive_pollen", asked))
        # Once every stored hour is behind, there is no forecast left to be fresh.
        self.assertIsNone(gs.latest_forecast_fetch(self.db, "g", "olive_pollen",
                                                   self.now + timedelta(hours=2)))

    def test_a_backfill_of_past_hours_does_not_count_as_a_fetch_of_the_coming_ones(self):
        values = {"olive_pollen": np.full((4, 3), 1.0, dtype=np.float32)}
        gs.upsert_hourly_frames(self.db, "g", self.times, values, self.now)
        # Next day a backfill rewrites the same (now past) hours and a pass
        # of two days ago still holds tomorrow's.
        later = self.now + timedelta(days=1)
        ahead = hours(later + timedelta(hours=1), 2)
        gs.upsert_hourly_frames(self.db, "g", ahead, {"olive_pollen": np.full((2, 3), 1.0, dtype=np.float32)},
                                self.now - timedelta(days=1))
        gs.upsert_hourly_frames(self.db, "g", self.times, values, later)
        self.assertEqual(gs.latest_forecast_fetch(self.db, "g", "olive_pollen", later),
                         self.now - timedelta(days=1))


@unittest.skipUnless(mongomock is not None, "mongomock is not installed (pip install mongomock)")
class DailyFrameTests(unittest.TestCase):
    def setUp(self):
        self.db = mongomock.MongoClient(tz_aware=True)["allergymap_test"]
        patcher = mock.patch.object(gs, "_apply", gs.apply_one_by_one)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.now = datetime(2026, 11, 4, 10, tzinfo=UTC)
        self.times = hours(datetime(2026, 11, 3, 22, tzinfo=UTC), 48)   # local 4 and 5 Nov

    def stored(self, date, variable="olive_pollen"):
        return self.db[gs.DAILY_COLLECTION].find_one({"variable": variable, "date": date})

    def test_complete_days_are_written_with_their_flags(self):
        block = np.ones((48, 2), dtype=np.float32)
        frames = gs.daily_aggregates(self.times, {"olive_pollen": block})
        inserted, modified = gs.upsert_daily_frames(self.db, "g", frames, self.now)
        self.assertEqual((inserted, modified), (2, 0))
        today = self.stored("2026-11-04")
        tomorrow = self.stored("2026-11-05")
        self.assertEqual(today["hours"], 24)
        self.assertEqual(today["timezone"], "Europe/Athens")
        self.assertTrue(today["is_forecast"])       # the day has not ended at 10:00 UTC
        self.assertTrue(tomorrow["is_forecast"])
        self.assertEqual(gs.decode_values(today["mean"], 2).tolist(), [1.0, 1.0])

    def test_a_day_that_has_ended_is_not_a_forecast(self):
        frames = gs.daily_aggregates(self.times, {"olive_pollen": np.ones((48, 1), dtype=np.float32)})
        gs.upsert_daily_frames(self.db, "g", frames, datetime(2026, 11, 6, tzinfo=UTC))
        self.assertFalse(self.stored("2026-11-04")["is_forecast"])

    def test_daily_values_merge_like_hourly_ones(self):
        first = gs.daily_aggregates(self.times, {"dust": np.array([[1.0, 2.0]] * 48, dtype=np.float32)})
        gs.upsert_daily_frames(self.db, "g", first, self.now)
        later = np.array([[NAN, 7.0]] * 48, dtype=np.float32)
        gs.upsert_daily_frames(self.db, "g", gs.daily_aggregates(self.times, {"dust": later}), self.now)
        doc = self.stored("2026-11-04", "dust")
        self.assertEqual(gs.decode_values(doc["mean"], 2).tolist(), [1.0, 7.0])
        self.assertEqual(gs.decode_values(doc["max"], 2).tolist(), [1.0, 7.0])

    def test_an_all_nan_day_is_not_stored(self):
        frames = gs.daily_aggregates(self.times, {"dust": np.full((48, 2), NAN, dtype=np.float32)})
        inserted, _ = gs.upsert_daily_frames(self.db, "g", frames, self.now)
        self.assertEqual(inserted, 0)


@unittest.skipUnless(mongomock is not None, "mongomock is not installed (pip install mongomock)")
class PruneAndDefinitionTests(unittest.TestCase):
    def setUp(self):
        self.db = mongomock.MongoClient(tz_aware=True)["allergymap_test"]
        self.now = datetime(2026, 11, 4, 10, tzinfo=UTC)

    def test_prune_deletes_only_frames_older_than_each_window(self):
        hourly = self.db[gs.HOURLY_COLLECTION]
        daily = self.db[gs.DAILY_COLLECTION]
        for age in (1, 29, 31):
            hourly.insert_one({"grid_id": "g", "variable": "dust",
                               "timestamp": self.now - timedelta(days=age)})
        for age in (10, 399, 401):
            daily.insert_one({"grid_id": "g", "variable": "dust",
                              "day_start": self.now - timedelta(days=age)})
        hourly.insert_one({"grid_id": "other", "variable": "dust",
                           "timestamp": self.now - timedelta(days=100)})
        self.assertEqual(gs.prune_frames(self.db, "g", self.now, 30, 400), (1, 1))
        self.assertEqual(hourly.count_documents({"grid_id": "g"}), 2)
        self.assertEqual(hourly.count_documents({"grid_id": "other"}), 1)
        self.assertEqual(daily.count_documents({}), 2)

    def test_zero_retention_keeps_everything(self):
        self.db[gs.HOURLY_COLLECTION].insert_one(
            {"grid_id": "g", "variable": "dust", "timestamp": self.now - timedelta(days=900)})
        self.assertEqual(gs.prune_frames(self.db, "g", self.now, 0, None), (0, 0))

    def test_grid_definition_is_stored_under_its_id_and_refreshed(self):
        grid = {"grid_id": "g", "cell_size_deg": 0.1, "lat_min": 34.7, "lon_min": 19.3,
                "n_lat": 2, "n_lon": 2, "cells": [[0, 0, 1]]}
        gs.upsert_grid_definition(self.db, grid, ["dust"], self.now)
        gs.upsert_grid_definition(self.db, grid, ["dust", "pm10"], self.now + timedelta(days=1))
        docs = list(self.db[gs.GRIDS_COLLECTION].find())
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0]["_id"], "g")
        self.assertEqual(docs[0]["variables"], ["dust", "pm10"])
        self.assertEqual(docs[0]["cells"], [[0, 0, 1]])
        self.assertNotIn("grid_id", docs[0])

    def test_a_second_pass_adds_its_variables_to_the_definition(self):
        # The grid pass and the weather grid pass write frames for one grid:
        # neither may wipe the other's variables from the definition.
        grid = {"grid_id": "g", "cell_size_deg": 0.1, "lat_min": 34.7, "lon_min": 19.3,
                "n_lat": 2, "n_lon": 2, "cells": [[0, 0, 1]]}
        gs.upsert_grid_definition(self.db, grid, ["dust", "pm10"], self.now)
        gs.upsert_grid_definition(self.db, grid, ["temperature_2m"], self.now + timedelta(hours=12))
        gs.upsert_grid_definition(self.db, grid, ["dust", "pm10"], self.now + timedelta(days=1))
        stored = self.db[gs.GRIDS_COLLECTION].find_one({"_id": "g"})
        self.assertEqual(sorted(stored["variables"]), ["dust", "pm10", "temperature_2m"])
        self.assertEqual(stored["updated_at"], self.now + timedelta(days=1))

    def test_indexes_are_created_and_unique_where_required(self):
        gs.ensure_indexes(self.db)
        hourly = self.db[gs.HOURLY_COLLECTION].index_information()
        unique = [info for info in hourly.values() if info.get("unique")]
        self.assertEqual(len(unique), 1)
        self.assertEqual([k for k, _ in unique[0]["key"]], ["grid_id", "variable", "timestamp"])


if __name__ == "__main__":
    unittest.main()
