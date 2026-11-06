"""Unit tests for the collection scheduler.

Every test is offline: no HTTP call, no MongoDB connection, no API key. The
network-facing pieces (`fetch_locations`, `import_dataframe`) are patched.
"""

import json
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd  # noqa: E402

import scheduler  # noqa: E402

ATHENS = ZoneInfo("Europe/Athens")


def _base_config(**overrides) -> dict:
    """Return a valid configuration, with `overrides` applied on top."""
    config = json.loads(json.dumps(scheduler.DEFAULT_CONFIG))
    config.update(overrides)
    return config


class DeepMergeTests(unittest.TestCase):
    def test_merges_nested_dicts_without_dropping_siblings(self):
        base = {"a": 1, "pass": {"enabled": True, "days": 3}}
        merged = scheduler._deep_merge(base, {"pass": {"days": 7}})
        self.assertEqual(merged["pass"], {"enabled": True, "days": 7})

    def test_does_not_mutate_inputs(self):
        base = {"pass": {"days": 3}}
        scheduler._deep_merge(base, {"pass": {"days": 7}})
        self.assertEqual(base["pass"]["days"], 3)


class ClockTimeTests(unittest.TestCase):
    def test_parses_valid_times(self):
        self.assertEqual(scheduler._parse_clock_time("06:00"), (6, 0))
        self.assertEqual(scheduler._parse_clock_time("23:59"), (23, 59))

    def test_rejects_malformed_and_out_of_range(self):
        for bad in ("6", "06-00", "24:00", "06:60", "", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    scheduler._parse_clock_time(bad)


class NextRunTimeTests(unittest.TestCase):
    def test_picks_the_next_time_later_today(self):
        now = datetime(2026, 8, 25, 7, 30, tzinfo=ATHENS)
        nxt = scheduler.next_run_time(now, ["06:00", "18:00"])
        self.assertEqual(nxt, datetime(2026, 8, 25, 18, 0, tzinfo=ATHENS))

    def test_rolls_over_to_tomorrow_once_all_times_have_passed(self):
        now = datetime(2026, 8, 25, 19, 0, tzinfo=ATHENS)
        nxt = scheduler.next_run_time(now, ["06:00", "18:00"])
        self.assertEqual(nxt, datetime(2026, 8, 26, 6, 0, tzinfo=ATHENS))

    def test_a_time_equal_to_now_is_scheduled_for_tomorrow_not_re_run(self):
        now = datetime(2026, 8, 25, 6, 0, tzinfo=ATHENS)
        nxt = scheduler.next_run_time(now, ["06:00"])
        self.assertEqual(nxt, datetime(2026, 8, 26, 6, 0, tzinfo=ATHENS))


class ValidateConfigTests(unittest.TestCase):
    def test_accepts_the_shipped_defaults(self):
        scheduler.validate_config(_base_config())

    def test_rejects_unknown_timezone(self):
        with self.assertRaises(ValueError):
            scheduler.validate_config(_base_config(timezone="Mars/Olympus"))

    def test_rejects_empty_schedule(self):
        with self.assertRaises(ValueError):
            scheduler.validate_config(_base_config(run_at=[]))

    def test_rejects_unknown_city(self):
        with self.assertRaises(ValueError) as ctx:
            scheduler.validate_config(_base_config(cities=["Athens", "Atlantis"]))
        self.assertIn("Atlantis", str(ctx.exception))

    def test_rejects_reanalysis_window_beyond_open_meteo_limit(self):
        config = _base_config()
        config["reanalysis_pass"]["days"] = 120
        with self.assertRaises(ValueError):
            scheduler.validate_config(config)

    def test_rejects_unknown_pollen_source(self):
        config = _base_config()
        config["forecast_pass"]["pollen_source"] = "guesswork"
        with self.assertRaises(ValueError):
            scheduler.validate_config(config)


class LoadConfigTests(unittest.TestCase):
    def test_missing_file_falls_back_to_defaults(self):
        config = scheduler.load_config(Path("/nonexistent/collector_config.json"))
        self.assertEqual(config["timezone"], scheduler.DEFAULT_CONFIG["timezone"])

    def test_partial_file_keeps_unspecified_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.json"
            path.write_text(json.dumps({"run_at": ["09:00"]}))
            config = scheduler.load_config(path)
        self.assertEqual(config["run_at"], ["09:00"])
        self.assertEqual(config["reanalysis_pass"]["days"],
                         scheduler.DEFAULT_CONFIG["reanalysis_pass"]["days"])

    def test_invalid_json_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.json"
            path.write_text("{nope}")
            with self.assertRaises(ValueError):
                scheduler.load_config(path)


class ResolveLocationsTests(unittest.TestCase):
    def test_null_cities_means_every_city(self):
        self.assertEqual(len(scheduler.resolve_locations(_base_config(cities=None))),
                         len(scheduler.GREEK_LOCATIONS))

    def test_explicit_subset_is_honoured(self):
        locations = scheduler.resolve_locations(_base_config(cities=["Athens", "Patras"]))
        self.assertEqual(sorted(locations), ["Athens", "Patras"])


class PruneOutputTests(unittest.TestCase):
    def test_removes_only_files_older_than_the_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            old, fresh = out / "old_combined_1.csv", out / "fresh_combined_2.csv"
            old.write_text("x")
            fresh.write_text("x")
            stale = time.time() - 30 * 86400
            import os
            os.utime(old, (stale, stale))

            removed = scheduler.prune_output(out, retention_days=14)

        self.assertEqual(removed, 1)

    def test_zero_retention_disables_pruning(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "a_combined_1.csv").write_text("x")
            self.assertEqual(scheduler.prune_output(out, retention_days=0), 0)
            self.assertEqual(len(list(out.glob("*.csv"))), 1)


class RedactUriTests(unittest.TestCase):
    def test_credentials_are_stripped(self):
        redacted = scheduler._redact_uri("mongodb://user:pw@cluster.example/allergymap")
        self.assertNotIn("pw", redacted)
        self.assertIn("cluster.example", redacted)

    def test_uri_without_credentials_is_unchanged(self):
        uri = "mongodb://mongo:27017/allergymap"
        self.assertEqual(scheduler._redact_uri(uri), uri)


class RunPassTests(unittest.TestCase):
    """`run_pass` is the seam between fetching and persistence — patch both."""

    def setUp(self):
        self.frame = pd.DataFrame({"city": ["Athens"], "datetime": ["2026-08-25T00:00"]})

    def test_dry_run_fetches_but_never_writes(self):
        with mock.patch.object(scheduler, "fetch_locations", return_value=self.frame), \
             mock.patch.object(scheduler, "import_dataframe") as importer:
            affected = scheduler.run_pass(
                label="t", locations={"Athens": {"latitude": 1.0, "longitude": 2.0}},
                mode="forecast", pollen_source="google", output_dir=Path("/tmp"),
                mongo_uri="mongodb://x/y", dry_run=True,
            )
        importer.assert_not_called()
        self.assertEqual(affected, 0)

    def test_empty_fetch_skips_the_import(self):
        with mock.patch.object(scheduler, "fetch_locations", return_value=pd.DataFrame()), \
             mock.patch.object(scheduler, "import_dataframe") as importer:
            affected = scheduler.run_pass(
                label="t", locations={}, mode="forecast", pollen_source="google",
                output_dir=Path("/tmp"), mongo_uri="mongodb://x/y",
            )
        importer.assert_not_called()
        self.assertEqual(affected, 0)

    def test_successful_pass_returns_the_importer_count(self):
        with mock.patch.object(scheduler, "fetch_locations", return_value=self.frame), \
             mock.patch.object(scheduler, "import_dataframe", return_value=42):
            affected = scheduler.run_pass(
                label="t", locations={"Athens": {"latitude": 1.0, "longitude": 2.0}},
                mode="forecast", pollen_source="google", output_dir=Path("/tmp"),
                mongo_uri="mongodb://x/y",
            )
        self.assertEqual(affected, 42)


class FetchLocationsTests(unittest.TestCase):
    def test_one_failing_city_does_not_abort_the_others(self):
        good = pd.DataFrame({"city": ["Patras"]})

        def fake(name, lat, lon, mode, days, output_dir, start_date=None, end_date=None):
            if name == "Athens":
                raise RuntimeError("API down")
            return good

        with mock.patch.object(scheduler, "run_for_location", side_effect=fake):
            frame = scheduler.fetch_locations(
                {"Athens": {"latitude": 1.0, "longitude": 2.0},
                 "Patras": {"latitude": 3.0, "longitude": 4.0}},
                mode="forecast", output_dir=Path("/tmp"),
            )

        self.assertEqual(len(frame), 1)
        self.assertEqual(frame.iloc[0]["city"], "Patras")


class RunCycleTests(unittest.TestCase):
    """The grid pass is patched out: it would otherwise reach Open-Meteo."""

    def test_all_three_passes_run_and_their_counts_are_summed(self):
        config = _base_config()
        with mock.patch.object(scheduler, "run_pass", side_effect=[10, 5]) as run_pass, \
             mock.patch.object(scheduler, "run_grid_pass", return_value=3) as grid_pass, \
             mock.patch.object(scheduler, "prune_output", return_value=0):
            total = scheduler.run_cycle(config, "mongodb://x/y")
        self.assertEqual(total, 18)
        self.assertEqual([c.kwargs["label"] for c in run_pass.call_args_list],
                         ["forecast", "reanalysis"])
        grid_pass.assert_called_once_with(config, "mongodb://x/y", dry_run=False)

    def test_disabled_reanalysis_pass_is_skipped(self):
        config = _base_config()
        config["reanalysis_pass"]["enabled"] = False
        with mock.patch.object(scheduler, "run_pass", return_value=7) as run_pass, \
             mock.patch.object(scheduler, "run_grid_pass", return_value=0), \
             mock.patch.object(scheduler, "prune_output", return_value=0):
            total = scheduler.run_cycle(config, "mongodb://x/y")
        self.assertEqual(total, 7)
        self.assertEqual(run_pass.call_count, 1)

    def test_disabled_or_skipped_grid_pass_does_not_run(self):
        config = _base_config()
        config["grid_pass"]["enabled"] = False
        with mock.patch.object(scheduler, "run_pass", return_value=1), \
             mock.patch.object(scheduler, "run_grid_pass") as grid_pass, \
             mock.patch.object(scheduler, "prune_output", return_value=0):
            scheduler.run_cycle(config, "mongodb://x/y")
            scheduler.run_cycle(_base_config(), "mongodb://x/y", skip_grid=True)
        grid_pass.assert_not_called()

    def test_the_grid_pass_runs_only_in_its_slots_unless_started_by_hand(self):
        config = _base_config()
        config["grid_pass"]["run_at"] = ["18:00"]
        with mock.patch.object(scheduler, "run_pass", return_value=1), \
             mock.patch.object(scheduler, "run_grid_pass", return_value=0) as grid_pass, \
             mock.patch.object(scheduler, "prune_output", return_value=0):
            scheduler.run_cycle(config, "mongodb://x/y", slot="06:00")
            self.assertEqual(grid_pass.call_count, 0)
            scheduler.run_cycle(config, "mongodb://x/y", slot="18:00")
            self.assertEqual(grid_pass.call_count, 1)
            scheduler.run_cycle(config, "mongodb://x/y")          # --once: by hand
            self.assertEqual(grid_pass.call_count, 2)

    def test_a_failing_grid_pass_keeps_the_city_counts(self):
        with mock.patch.object(scheduler, "run_pass", side_effect=[10, 5]), \
             mock.patch.object(scheduler, "run_grid_pass", side_effect=RuntimeError("boom")), \
             mock.patch.object(scheduler, "prune_output", return_value=0), \
             self.assertLogs(scheduler.LOGGER, level="ERROR") as logs:
            total = scheduler.run_cycle(_base_config(), "mongodb://x/y")
        self.assertEqual(total, 15)
        self.assertIn("Grid pass failed", logs.records[0].getMessage())


class WeatherFillTests(unittest.TestCase):
    """The archive-backed gap fill for weather-only history."""

    def test_it_requests_historical_mode_with_the_given_range(self):
        with mock.patch.object(scheduler, "run_pass", return_value=99) as run_pass:
            affected = scheduler.run_weather_fill(
                _base_config(), "2026-05-25", "2026-06-19", "mongodb://x/y")
        self.assertEqual(affected, 99)
        kwargs = run_pass.call_args.kwargs
        self.assertEqual(kwargs["mode"], "historical")
        self.assertEqual(kwargs["start_date"], "2026-05-25")
        self.assertEqual(kwargs["end_date"], "2026-06-19")

    def test_it_never_calls_google_for_archive_dates(self):
        with mock.patch.object(scheduler, "run_pass", return_value=0) as run_pass:
            scheduler.run_weather_fill(
                _base_config(), "2026-05-25", "2026-06-19", "mongodb://x/y")
        self.assertEqual(run_pass.call_args.kwargs["pollen_source"], "open_meteo")

    def test_the_range_reaches_the_fetcher(self):
        with mock.patch.object(scheduler, "run_for_location",
                               return_value=pd.DataFrame()) as fetch:
            scheduler.fetch_locations(
                {"Athens": {"latitude": 1.0, "longitude": 2.0}},
                mode="historical", output_dir=Path("/tmp"),
                start_date="2026-05-25", end_date="2026-06-19",
            )
        self.assertEqual(fetch.call_args.kwargs["start_date"], "2026-05-25")
        self.assertEqual(fetch.call_args.kwargs["end_date"], "2026-06-19")


class ParseIsoDateTests(unittest.TestCase):
    def test_valid_date_passes_through(self):
        self.assertEqual(scheduler.parse_iso_date("2026-05-25"), "2026-05-25")

    def test_malformed_dates_are_rejected(self):
        for bad in ("25-05-2026", "2026-13-01", "2026-05", "yesterday"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    scheduler.parse_iso_date(bad)


if __name__ == "__main__":
    unittest.main(verbosity=2)


# ---------------------------------------------------------------------------
# Grid pass
# ---------------------------------------------------------------------------

import numpy as np  # noqa: E402

import grid_fetcher  # noqa: E402
import grid_store  # noqa: E402

try:
    import mongomock
except ImportError:  # pragma: no cover - optional test dependency
    mongomock = None

UTC = ZoneInfo("UTC")


def _grid_result(start: datetime, hours: int, n_cells: int = 3, value: float = 1.0,
                 variables=("olive_pollen", "dust")) -> grid_fetcher.GridFetchResult:
    """A fetch result with constant values, as `fetch_grid` would build it."""
    times = [start + timedelta(hours=index) for index in range(hours)]
    values = {var: np.full((hours, n_cells), value, dtype=np.float32) for var in variables}
    return grid_fetcher.GridFetchResult(times=times, values=values, n_cells=n_cells,
                                        calls_used=float(n_cells))


class ValidateGridConfigTests(unittest.TestCase):
    def test_the_shipped_grid_settings_pass(self):
        scheduler.validate_grid_config(_base_config()["grid_pass"])

    def test_a_disabled_pass_is_not_checked(self):
        scheduler.validate_grid_config({"enabled": False, "past_days": 999})

    def test_missing_grid_file_is_rejected(self):
        settings = dict(_base_config()["grid_pass"], grid_file="/nowhere/grid.json")
        with self.assertRaises(ValueError):
            scheduler.validate_grid_config(settings)

    def test_out_of_range_values_are_rejected(self):
        for key, bad in (("past_days", 93), ("forecast_days", 8), ("batch_size", 0),
                         ("hourly_call_limit", 5001), ("hourly_call_limit", 0),
                         ("backfill_chunk_days", 14), ("hourly_retention_days", -1),
                         ("min_request_interval_s", -1), ("call_budget", 0),
                         ("variables", []), ("variables", "dust"), ("past_days", True)):
            with self.subTest(key=key, bad=bad):
                settings = dict(_base_config()["grid_pass"])
                settings[key] = bad
                with self.assertRaises(ValueError):
                    scheduler.validate_grid_config(settings)

    def test_validate_config_covers_the_grid_block(self):
        config = _base_config()
        config["grid_pass"]["forecast_days"] = 9
        with self.assertRaises(ValueError):
            scheduler.validate_config(config)

    def test_grid_run_at_must_be_cycle_times(self):
        config = _base_config()
        config["grid_pass"]["run_at"] = ["12:00"]
        with self.assertRaises(ValueError):
            scheduler.validate_config(config)
        config["grid_pass"]["run_at"] = ["18:00"]
        scheduler.validate_config(config)
        config["grid_pass"]["run_at"] = None     # every cycle
        scheduler.validate_config(config)
        config["grid_pass"]["run_at"] = "18:00"
        with self.assertRaises(ValueError):
            scheduler.validate_config(config)


class BackfillChunkTests(unittest.TestCase):
    def test_splits_into_consecutive_inclusive_chunks(self):
        self.assertEqual(scheduler.backfill_chunks("2026-05-01", "2026-05-20", 13),
                         [("2026-05-01", "2026-05-13"), ("2026-05-14", "2026-05-20")])

    def test_a_single_day(self):
        self.assertEqual(scheduler.backfill_chunks("2026-05-01", "2026-05-01", 13),
                         [("2026-05-01", "2026-05-01")])


@unittest.skipUnless(mongomock is not None, "mongomock is not installed (pip install mongomock)")
class RunGridPassTests(unittest.TestCase):
    def setUp(self):
        self.client = mongomock.MongoClient(tz_aware=True)
        self.db = self.client["allergymap_test"]
        for target, replacement in ((grid_store, "_apply"),):
            patcher = mock.patch.object(target, replacement, grid_store.apply_one_by_one)
            patcher.start()
            self.addCleanup(patcher.stop)
        connect = mock.patch.object(grid_store, "connect", return_value=(self.client, self.db))
        connect.start()
        self.addCleanup(connect.stop)
        self.now = datetime(2026, 11, 4, 16, tzinfo=UTC)
        self.config = _base_config()

    def test_a_pass_stores_the_definition_hourly_and_daily_frames(self):
        # 2 Nov 00:00 UTC + 7 days: local 3, 4, 5, 6, 7, 8 Nov are complete.
        result = _grid_result(datetime(2026, 11, 2, tzinfo=UTC), 7 * 24)
        with mock.patch.object(grid_fetcher, "fetch_grid", return_value=result) as fetch:
            affected = scheduler.run_grid_pass(self.config, "mongodb://x/y", now=self.now)
        self.assertGreater(affected, 0)
        kwargs = fetch.call_args.kwargs
        self.assertEqual((kwargs["past_days"], kwargs["forecast_days"]), (2, 5))
        self.assertEqual(kwargs["batch_size"], 100)
        self.assertEqual(kwargs["budget"].limit, 6000)
        self.assertEqual(self.db[grid_store.GRIDS_COLLECTION].count_documents({}), 1)
        self.assertEqual(self.db[grid_store.HOURLY_COLLECTION].count_documents({}), 2 * 7 * 24)
        self.assertEqual(self.db[grid_store.DAILY_COLLECTION].count_documents({}), 2 * 6)
        self.assertEqual(self.db[grid_store.GRIDS_COLLECTION].find_one()["_id"], "greece_0.1deg_v2")

    def test_dry_run_fetches_but_writes_nothing(self):
        result = _grid_result(datetime(2026, 11, 2, tzinfo=UTC), 24)
        with mock.patch.object(grid_fetcher, "fetch_grid", return_value=result):
            affected = scheduler.run_grid_pass(self.config, "mongodb://x/y", dry_run=True, now=self.now)
        self.assertEqual(affected, 0)
        self.assertEqual(self.db[grid_store.HOURLY_COLLECTION].count_documents({}), 0)

    def test_an_empty_fetch_writes_nothing(self):
        with mock.patch.object(grid_fetcher, "fetch_grid",
                               return_value=grid_fetcher.GridFetchResult(n_cells=3)):
            affected = scheduler.run_grid_pass(self.config, "mongodb://x/y", now=self.now)
        self.assertEqual(affected, 0)

    def test_old_hourly_frames_are_pruned_after_the_pass(self):
        stale = self.now - timedelta(days=31)
        self.db[grid_store.HOURLY_COLLECTION].insert_one(
            {"grid_id": "greece_0.1deg_v2", "variable": "dust", "timestamp": stale})
        result = _grid_result(datetime(2026, 11, 4, tzinfo=UTC), 24)
        with mock.patch.object(grid_fetcher, "fetch_grid", return_value=result):
            scheduler.run_grid_pass(self.config, "mongodb://x/y", now=self.now)
        self.assertEqual(self.db[grid_store.HOURLY_COLLECTION].count_documents({"timestamp": stale}), 0)


@unittest.skipUnless(mongomock is not None, "mongomock is not installed (pip install mongomock)")
class RunGridBackfillTests(unittest.TestCase):
    def setUp(self):
        self.client = mongomock.MongoClient(tz_aware=True)
        self.db = self.client["allergymap_test"]
        patcher = mock.patch.object(grid_store, "_apply", grid_store.apply_one_by_one)
        patcher.start()
        self.addCleanup(patcher.stop)
        connect = mock.patch.object(grid_store, "connect", return_value=(self.client, self.db))
        connect.start()
        self.addCleanup(connect.stop)
        self.now = datetime(2026, 11, 4, 16, tzinfo=UTC)
        self.config = _base_config()

    @staticmethod
    def fake_fetch(grid, variables, *, start_date, end_date, **kwargs):
        """Answer a fixed window with one value per hour of the GMT days asked."""
        first = datetime.fromisoformat(start_date).replace(tzinfo=UTC)
        last = datetime.fromisoformat(end_date).replace(tzinfo=UTC)
        hours = int((last - first).total_seconds() // 3600) + 24
        budget = kwargs.get("budget")
        if budget is not None:
            budget.reserve(len(grid["cells"]))
        return _grid_result(first, hours, n_cells=len(grid["cells"]), variables=variables)

    def test_chunks_are_requested_with_a_lead_in_day_and_only_their_days_stored(self):
        self.config["grid_pass"]["call_budget"] = None     # two chunks in one run
        with mock.patch.object(grid_fetcher, "fetch_grid", side_effect=self.fake_fetch) as fetch:
            scheduler.run_grid_backfill(self.config, "2026-05-01", "2026-05-20", "mongodb://x/y",
                                        now=self.now)
        windows = [(c.kwargs["start_date"], c.kwargs["end_date"]) for c in fetch.call_args_list]
        self.assertEqual(windows, [("2026-04-30", "2026-05-13"), ("2026-05-13", "2026-05-20")])
        # One hourly pacer and one budget are shared by every chunk.
        pacers = {id(c.kwargs["hourly"]) for c in fetch.call_args_list}
        budgets = {id(c.kwargs["budget"]) for c in fetch.call_args_list}
        self.assertEqual((len(pacers), len(budgets)), (1, 1))
        self.assertEqual(fetch.call_args_list[0].kwargs["hourly"].limit, 4800)
        dates = sorted(self.db[grid_store.DAILY_COLLECTION].distinct("date"))
        self.assertEqual(dates[0], "2026-05-01")
        self.assertEqual(dates[-1], "2026-05-20")
        self.assertEqual(len(dates), 20)
        # Months-old hours are outside the 30-day hourly retention: none stored.
        self.assertEqual(self.db[grid_store.HOURLY_COLLECTION].count_documents({}), 0)

    def test_the_budget_stops_the_run_and_names_the_resume_date(self):
        # The shipped budget: one 14-day chunk (2,955 cells x weight 2 = 5,910 calls) fits.
        self.assertEqual(self.config["grid_pass"]["call_budget"], 6000)
        with mock.patch.object(grid_fetcher, "fetch_grid", side_effect=self.fake_fetch):
            with self.assertRaises(grid_fetcher.CallBudgetExceeded) as caught:
                scheduler.run_grid_backfill(self.config, "2026-05-01", "2026-05-20", "mongodb://x/y",
                                            now=self.now)
        self.assertIn("--grid-backfill 2026-05-14 2026-05-20", str(caught.exception))
        # The second chunk (8 days with its lead-in, weight 8/7) does not fit the remainder.
        self.assertIn("3045 remain of 6000", str(caught.exception))
        dates = sorted(self.db[grid_store.DAILY_COLLECTION].distinct("date"))
        self.assertEqual((dates[0], dates[-1]), ("2026-05-01", "2026-05-13"))

    def test_dry_run_stores_nothing(self):
        with mock.patch.object(grid_fetcher, "fetch_grid", side_effect=self.fake_fetch):
            total = scheduler.run_grid_backfill(self.config, "2026-05-01", "2026-05-02",
                                                "mongodb://x/y", dry_run=True, now=self.now)
        self.assertEqual(total, 0)
        self.assertEqual(self.db[grid_store.DAILY_COLLECTION].count_documents({}), 0)


class GridCliTests(unittest.TestCase):
    def _args(self, *argv):
        with mock.patch.object(sys, "argv", ["scheduler.py", *argv]):
            return scheduler._parse_args()

    def test_grid_backfill_dates_are_validated(self):
        with self.assertRaises(ValueError):
            scheduler.validate_and_build(self._args("--grid-backfill", "2026-05-02", "2026-05-01"))
        with self.assertRaises(ValueError):
            scheduler.validate_and_build(self._args("--grid-backfill", "2026-05-01", "2999-01-01"))

    def test_grid_only_needs_the_pass_enabled(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump({"grid_pass": {"enabled": False}}, handle)
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        with self.assertRaises(ValueError):
            scheduler.validate_and_build(self._args("--config", handle.name, "--grid-only"))

    def test_main_exits_with_code_3_when_open_meteo_refuses_for_the_day(self):
        args = self._args("--grid-backfill", "2026-05-01", "2026-05-02", "--mongo-uri", "mongodb://x/y")
        with mock.patch.object(scheduler, "_parse_args", return_value=args), \
             mock.patch.object(scheduler, "run_grid_backfill",
                               side_effect=grid_fetcher.DailyLimitReached("daily")), \
             self.assertLogs(scheduler.LOGGER, level="INFO"):
            with self.assertRaises(SystemExit) as caught:
                scheduler.main()
        self.assertEqual(caught.exception.code, scheduler.EXIT_BUDGET_REACHED)

    def test_main_exits_with_code_3_when_the_backfill_budget_is_reached(self):
        args = self._args("--grid-backfill", "2026-05-01", "2026-05-02", "--mongo-uri", "mongodb://x/y")
        with mock.patch.object(scheduler, "_parse_args", return_value=args), \
             mock.patch.object(scheduler, "run_grid_backfill",
                               side_effect=grid_fetcher.CallBudgetExceeded("stop")), \
             self.assertLogs(scheduler.LOGGER, level="INFO"):
            with self.assertRaises(SystemExit) as caught:
                scheduler.main()
        self.assertEqual(caught.exception.code, scheduler.EXIT_BUDGET_REACHED)
