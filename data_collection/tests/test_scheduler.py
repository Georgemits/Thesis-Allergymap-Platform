"""Unit tests for the collection scheduler.

Every test is offline: no HTTP call, no MongoDB connection, no API key. The
network-facing pieces (`fetch_locations`, `import_dataframe`) are patched.
"""

import json
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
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
    """The grid pass is patched out: it would otherwise reach Open-Meteo.

    So are the weather grid pass (the same reason; its dispatch is tested in
    `WeatherGridInCycleTests`) and the stations gap fill (it would reach
    OpenAQ when a key is in the environment; `StationsInCycleTests`).
    """

    def setUp(self):
        for name in ("run_stations_pass", "run_weather_grid_pass"):
            patcher = mock.patch.object(scheduler, name, return_value=0)
            patcher.start()
            self.addCleanup(patcher.stop)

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

    def test_the_due_rule_reaches_both_grid_passes(self):
        config = _base_config()
        for flags, expected in (({"only_if_due": True}, {"only_if_due": True}),
                                ({"catching_up": True}, {"catching_up": True}),
                                ({"only_if_due": True, "catching_up": True}, {"catching_up": True})):
            with self.subTest(flags=flags), \
                 mock.patch.object(scheduler, "run_pass", return_value=1), \
                 mock.patch.object(scheduler, "run_grid_pass", return_value=0) as grid_pass, \
                 mock.patch.object(scheduler, "run_weather_grid_pass", return_value=0) as weather_pass, \
                 mock.patch.object(scheduler, "prune_output", return_value=0):
                scheduler.run_cycle(config, "mongodb://x/y", **flags)
                grid_pass.assert_called_once_with(config, "mongodb://x/y", dry_run=False, **expected)
                weather_pass.assert_called_once_with(config, "mongodb://x/y", dry_run=False, **expected)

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
                         ("variables", []), ("variables", "dust"), ("past_days", True),
                         ("min_interval_hours", -1), ("min_interval_hours", 169),
                         ("min_interval_hours", "16"), ("daily_call_limit", 0),
                         ("daily_call_limit", True), ("daily_call_reserve", -1)):
            with self.subTest(key=key, bad=bad):
                settings = dict(_base_config()["grid_pass"])
                settings[key] = bad
                with self.assertRaises(ValueError):
                    scheduler.validate_grid_config(settings)

    def test_the_interval_and_the_daily_limit_can_be_switched_off(self):
        settings = dict(_base_config()["grid_pass"], min_interval_hours=0, daily_call_limit=None,
                        daily_call_reserve=0)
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
        # Only the grid pass runs each day here, so a chunk is the whole 13
        # days; `BackfillAllowanceTests` covers the weather pass beside it.
        self.config["weather_grid_pass"]["enabled"] = False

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


class BackfillAllowanceTests(unittest.TestCase):
    """What a backfill may spend beside the daily grid passes, and its chunks."""

    def test_each_enabled_grid_pass_counts_once_a_day(self):
        config = _base_config()
        self.assertEqual(scheduler.daily_grid_pass_calls(config), 5910.0)     # 2 x 2,955 cells
        config["weather_grid_pass"]["enabled"] = False
        self.assertEqual(scheduler.daily_grid_pass_calls(config), 2955.0)
        config["grid_pass"]["enabled"] = False
        self.assertEqual(scheduler.daily_grid_pass_calls(config), 0.0)

    def test_the_allowance_is_the_limit_less_the_reserve_and_the_passes(self):
        config = _base_config()
        self.assertEqual(scheduler.backfill_allowance(config, config["grid_pass"]), 3590.0)
        config["weather_grid_pass"]["enabled"] = False
        self.assertEqual(scheduler.backfill_allowance(config, config["grid_pass"]), 6545.0)
        config["grid_pass"]["daily_call_limit"] = None
        self.assertIsNone(scheduler.backfill_allowance(config, config["grid_pass"]))

    def test_the_chunk_is_the_longest_the_allowance_covers(self):
        self.assertEqual(scheduler.affordable_chunk_days(13, None, 2955, 9), 13)
        self.assertEqual(scheduler.affordable_chunk_days(13, 6545, 2955, 9), 13)
        self.assertEqual(scheduler.affordable_chunk_days(13, 3590, 2955, 9), 7)
        self.assertEqual(scheduler.affordable_chunk_days(13, 2955, 2955, 9), 6)   # a 7-day request
        self.assertEqual(scheduler.affordable_chunk_days(4, 6545, 2955, 9), 4)    # never above the setting
        with self.assertRaises(ValueError) as caught:
            scheduler.affordable_chunk_days(13, 2954, 2955, 9)
        self.assertIn("daily_call_limit", str(caught.exception))

    def test_three_passes_a_day_stay_under_the_daily_limit(self):
        # The point of it all: grid pass + weather pass + one backfill chunk.
        config = _base_config()
        settings = config["grid_pass"]
        days = scheduler.affordable_chunk_days(settings["backfill_chunk_days"],
                                               scheduler.backfill_allowance(config, settings), 2955, 9)
        chunk = 2955 * grid_fetcher.request_weight(days + 1, 9)
        total = scheduler.daily_grid_pass_calls(config) + chunk
        self.assertLessEqual(total + settings["daily_call_reserve"], settings["daily_call_limit"])
        self.assertAlmostEqual(total, 9287, delta=1)


@unittest.skipUnless(mongomock is not None, "mongomock is not installed (pip install mongomock)")
class BackfillBesideTheWeatherPassTests(unittest.TestCase):
    """`run_grid_backfill` with both grid passes enabled (the shipped configuration)."""

    def setUp(self):
        self.client = mongomock.MongoClient(tz_aware=True)
        self.db = self.client["allergymap_test"]
        patcher = mock.patch.object(grid_store, "_apply", grid_store.apply_one_by_one)
        patcher.start()
        self.addCleanup(patcher.stop)
        connect = mock.patch.object(grid_store, "connect", return_value=(self.client, self.db))
        connect.start()
        self.addCleanup(connect.stop)
        self.now = datetime(2026, 11, 21, 17, tzinfo=UTC)
        self.config = _base_config()

    @staticmethod
    def fake_fetch(grid, variables, *, start_date, end_date, **kwargs):
        """Answer a fixed window, charging the budget what Open-Meteo would."""
        first = datetime.fromisoformat(start_date).replace(tzinfo=UTC)
        last = datetime.fromisoformat(end_date).replace(tzinfo=UTC)
        days = (last - first).days + 1
        kwargs["budget"].reserve(len(grid["cells"]) * grid_fetcher.request_weight(days, len(variables)))
        return _grid_result(first, days * 24, n_cells=len(grid["cells"]), variables=variables)

    def test_chunks_are_seven_days_and_one_fits_the_day(self):
        with mock.patch.object(grid_fetcher, "fetch_grid", side_effect=self.fake_fetch) as fetch, \
             self.assertLogs(scheduler.LOGGER, level="INFO") as logs:
            with self.assertRaises(grid_fetcher.CallBudgetExceeded) as caught:
                scheduler.run_grid_backfill(self.config, "2026-05-27", "2026-11-04", "mongodb://x/y",
                                            now=self.now)
        windows = [(c.kwargs["start_date"], c.kwargs["end_date"]) for c in fetch.call_args_list]
        self.assertEqual(windows, [("2026-05-26", "2026-06-02")])            # 27 May - 2 June, with its lead-in
        budget = fetch.call_args.kwargs["budget"]
        self.assertEqual(budget.limit, 3590.0)                               # not the 6,000 of call_budget
        self.assertAlmostEqual(budget.spent, 3377, delta=1)
        self.assertIn("rerun tomorrow with --grid-backfill 2026-06-03 2026-11-04", str(caught.exception))
        self.assertTrue(any("chunks of 7 day(s) instead of 13" in r.getMessage() for r in logs.records))
        dates = sorted(self.db[grid_store.DAILY_COLLECTION].distinct("date"))
        self.assertEqual((dates[0], dates[-1], len(dates)), ("2026-05-27", "2026-06-02", 7))

    def test_without_a_daily_limit_the_chunks_are_the_configured_ones(self):
        self.config["grid_pass"]["daily_call_limit"] = None
        self.config["grid_pass"]["call_budget"] = None
        with mock.patch.object(grid_fetcher, "fetch_grid", side_effect=self.fake_fetch) as fetch, \
             self.assertLogs(scheduler.LOGGER, level="INFO"):
            scheduler.run_grid_backfill(self.config, "2026-05-01", "2026-05-20", "mongodb://x/y",
                                        now=self.now)
        windows = [(c.kwargs["start_date"], c.kwargs["end_date"]) for c in fetch.call_args_list]
        self.assertEqual(windows, [("2026-04-30", "2026-05-13"), ("2026-05-13", "2026-05-20")])
        self.assertIsNone(fetch.call_args.kwargs["budget"].limit)

    def test_a_smaller_call_budget_still_rules(self):
        self.config["grid_pass"]["call_budget"] = 3000
        with mock.patch.object(grid_fetcher, "fetch_grid", side_effect=self.fake_fetch) as fetch, \
             self.assertLogs(scheduler.LOGGER, level="INFO"):
            with self.assertRaises(grid_fetcher.CallBudgetExceeded):
                scheduler.run_grid_backfill(self.config, "2026-05-27", "2026-06-10", "mongodb://x/y",
                                            now=self.now)
        fetch.assert_not_called()          # a 7-day chunk (3,377 calls) does not fit 3,000

    def test_no_room_at_all_is_a_configuration_error(self):
        self.config["grid_pass"]["daily_call_limit"] = 8000      # 8,000 - 500 - 5,910 < 2,955
        with mock.patch.object(grid_fetcher, "fetch_grid") as fetch:
            with self.assertRaises(ValueError):
                scheduler.run_grid_backfill(self.config, "2026-05-27", "2026-06-10", "mongodb://x/y",
                                            now=self.now)
        fetch.assert_not_called()


@unittest.skipUnless(mongomock is not None, "mongomock is not installed (pip install mongomock)")
class GridPassDueTests(unittest.TestCase):
    """When a grid pass runs by itself: in its cycle, and when it is caught up."""

    GRID_ID = "greece_0.1deg_v2"

    def setUp(self):
        self.client = mongomock.MongoClient(tz_aware=True)
        self.db = self.client["allergymap_test"]
        patcher = mock.patch.object(grid_store, "_apply", grid_store.apply_one_by_one)
        patcher.start()
        self.addCleanup(patcher.stop)
        connect = mock.patch.object(grid_store, "connect", return_value=(self.client, self.db))
        connect.start()
        self.addCleanup(connect.stop)
        self.config = _base_config()
        # Saturday 21 November 2026, 10:00 in Athens.
        self.now = datetime(2026, 11, 21, 10, tzinfo=ATHENS).astimezone(UTC)

    def stored_pass(self, at: datetime, variable: str = "alder_pollen", days_ahead: int = 4):
        """Frames as a pass at `at` leaves them: every hour up to some days ahead."""
        start = at.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        times = [start + timedelta(hours=index) for index in range(days_ahead * 24)]
        values = {variable: np.full((len(times), 3), 1.0, dtype=np.float32)}
        grid_store.upsert_hourly_frames(self.db, self.GRID_ID, times, values, at.astimezone(UTC))

    def run_pass(self, run=None, **flags) -> bool:
        """Whether the pass fetched."""
        run = run or scheduler.run_grid_pass
        result = _grid_result(self.now - timedelta(days=2), 24)
        with mock.patch.object(grid_fetcher, "fetch_grid", return_value=result) as fetch, \
             self.assertLogs(scheduler.LOGGER, level="INFO"):
            run(self.config, "mongodb://x/y", now=self.now, **flags)
        return fetch.called

    def at(self, day: int, hour: int, minute: int = 0) -> datetime:
        return datetime(2026, 11, day, hour, minute, tzinfo=ATHENS)

    def test_by_hand_it_always_runs(self):
        self.stored_pass(self.now - timedelta(minutes=5))
        self.assertTrue(self.run_pass())

    def test_a_cycle_leaves_out_a_pass_that_ran_within_the_interval(self):
        self.stored_pass(self.now - timedelta(hours=8))            # caught up this morning
        self.assertFalse(self.run_pass(only_if_due=True))

    def test_a_cycle_runs_a_pass_that_is_a_day_old(self):
        self.stored_pass(self.now - timedelta(hours=23, minutes=58))
        self.assertTrue(self.run_pass(only_if_due=True))

    def test_a_cycle_runs_it_on_an_empty_database(self):
        self.assertTrue(self.run_pass(only_if_due=True))

    def test_interval_zero_switches_the_rule_off(self):
        self.config["grid_pass"]["min_interval_hours"] = 0
        self.stored_pass(self.now - timedelta(minutes=5))
        self.assertTrue(self.run_pass(only_if_due=True))

    def test_catching_up_runs_the_pass_whose_slot_went_by(self):
        # The grid pass belongs to 18:00. Thursday's ran; Friday the laptop was closed.
        self.stored_pass(self.at(19, 18, 1))
        self.assertTrue(self.run_pass(catching_up=True))

    def test_catching_up_leaves_a_pass_alone_that_ran_at_its_slot(self):
        # Friday 18:01 is after Friday 18:00, the latest slot before Saturday 10:00:
        # nothing was missed, although the pass is 16 hours old.
        self.stored_pass(self.at(20, 18, 1))
        self.assertFalse(self.run_pass(catching_up=True))

    def test_catching_up_runs_it_on_an_empty_database(self):
        self.assertTrue(self.run_pass(catching_up=True))

    def test_frames_that_no_longer_reach_the_present_count_as_no_pass(self):
        # A pass of a week ago: its forecast ended days ago, the map is out of date.
        self.stored_pass(self.at(14, 18, 1), days_ahead=4)
        self.assertTrue(self.run_pass(catching_up=True))
        self.assertTrue(self.run_pass(only_if_due=True))

    def test_each_pass_is_judged_by_its_own_slot_and_frames(self):
        weather = scheduler.run_weather_grid_pass
        # The weather pass belongs to 06:00. Yesterday's ran at 10:05 (caught up),
        # today's 06:00 went by: it is due again, 23.9 hours later.
        self.stored_pass(self.at(20, 10, 5), variable="temperature_2m")
        self.stored_pass(self.at(20, 18, 1))                        # the grid pass is not behind
        self.assertTrue(self.run_pass(weather, catching_up=True))
        self.assertFalse(self.run_pass(catching_up=True))
        # After it ran this morning, tonight's catch-up finds nothing to do.
        self.stored_pass(self.at(21, 9, 30), variable="temperature_2m")
        self.assertFalse(self.run_pass(weather, catching_up=True))

    def test_a_late_pass_is_not_followed_by_the_regular_one_the_same_day(self):
        # Caught up at 10:00 for yesterday's 18:00; at 18:00 the cycle leaves it out
        # (8 h < 16 h), and tomorrow's 18:00 runs it again.
        self.stored_pass(self.at(21, 10, 0))
        self.now = self.at(21, 18, 0).astimezone(UTC)
        self.assertFalse(self.run_pass(only_if_due=True))
        self.now = self.at(22, 18, 0).astimezone(UTC)
        self.assertTrue(self.run_pass(only_if_due=True))

    def test_the_reason_is_logged(self):
        self.stored_pass(self.at(20, 18, 1))
        result = _grid_result(self.now - timedelta(days=2), 24)
        with mock.patch.object(grid_fetcher, "fetch_grid", return_value=result), \
             self.assertLogs(scheduler.LOGGER, level="INFO") as logs:
            scheduler.run_grid_pass(self.config, "mongodb://x/y", now=self.now, catching_up=True)
        self.assertIn("[grid] left out: its pass of 2026-11-20T18:00+02:00 is done",
                      logs.records[-1].getMessage())


class PreviousRunTimeTests(unittest.TestCase):
    def test_it_is_the_latest_slot_at_or_before_now(self):
        at = lambda day, hour, minute=0: datetime(2026, 11, day, hour, minute, tzinfo=ATHENS)  # noqa: E731
        slots = ["06:00", "18:00"]
        self.assertEqual(scheduler.previous_run_time(at(21, 10), slots), at(21, 6))
        self.assertEqual(scheduler.previous_run_time(at(21, 5, 59), slots), at(20, 18))
        self.assertEqual(scheduler.previous_run_time(at(21, 18), slots), at(21, 18))
        self.assertEqual(scheduler.previous_run_time(at(21, 10), ["18:00"]), at(20, 18))


class DispatchTests(unittest.TestCase):
    """What the loop runs when it wakes: on time, and after the machine slept."""

    def setUp(self):
        self.config = _base_config()
        self.calls = []
        cycle = mock.patch.object(scheduler, "run_cycle",
                                  side_effect=lambda *a, **k: self.calls.append(("cycle", k)) or 0)
        stations = mock.patch.object(scheduler, "run_stations_pass",
                                     side_effect=lambda *a, **k: self.calls.append(("stations", k)) or 0)
        self.cycle, self.stations = cycle.start(), stations.start()
        self.addCleanup(cycle.stop)
        self.addCleanup(stations.stop)

    @staticmethod
    def at(day: int, hour: int, minute: int = 0) -> datetime:
        return datetime(2026, 11, day, hour, minute, tzinfo=ATHENS)

    def kinds(self):
        return [kind for kind, _ in self.calls]

    def test_a_cycle_on_time_runs_in_its_slot_with_the_interval_rule(self):
        scheduler.dispatch(self.config, "mongodb://x/y", self.at(21, 18), ("cycle",), self.at(21, 18))
        self.assertEqual(self.kinds(), ["cycle"])
        kwargs = self.calls[0][1]
        self.assertEqual(kwargs["slot"], "18:00")
        self.assertTrue(kwargs["only_if_due"])
        self.assertNotIn("catching_up", kwargs)

    def test_a_stations_pass_on_time_is_only_that(self):
        scheduler.dispatch(self.config, "mongodb://x/y", self.at(21, 17, 20), ("stations",), self.at(21, 17, 20))
        self.assertEqual(self.kinds(), ["stations"])
        self.assertEqual(self.calls[0][1]["mode"], "latest")

    def test_waking_after_a_cycle_time_adds_a_catch_up_cycle(self):
        # The lid was closed at 01:10 (next event: stations at 01:20) and opened at 09:00.
        with self.assertLogs(scheduler.LOGGER, level="INFO") as logs:
            scheduler.dispatch(self.config, "mongodb://x/y", self.at(21, 1, 20), ("stations",), self.at(21, 9))
        self.assertEqual(self.kinds(), ["cycle", "stations"])
        kwargs = self.calls[0][1]
        self.assertIsNone(kwargs["slot"])                 # every pass gets its turn
        self.assertTrue(kwargs["catching_up"])            # the grid passes only if their slot was missed
        self.assertNotIn("only_if_due", kwargs)
        self.assertIn("catching up", logs.records[0].getMessage())

    def test_a_cycle_that_is_itself_late_past_another_becomes_one_catch_up(self):
        # Closed at 17:30 (next event: the 18:00 cycle), opened next morning at 10:00.
        with self.assertLogs(scheduler.LOGGER, level="INFO"):
            scheduler.dispatch(self.config, "mongodb://x/y", self.at(20, 18), ("cycle", "stations"), self.at(21, 10))
        self.assertEqual(self.kinds(), ["cycle", "stations"])
        self.assertIsNone(self.calls[0][1]["slot"])
        self.assertTrue(self.calls[0][1]["catching_up"])

    def test_a_cycle_that_is_only_a_little_late_keeps_its_slot(self):
        # Closed at 17:30, opened at 19:05: no other cycle time in between.
        scheduler.dispatch(self.config, "mongodb://x/y", self.at(21, 18), ("cycle",), self.at(21, 19, 5))
        self.assertEqual(self.calls[0][1]["slot"], "18:00")
        self.assertTrue(self.calls[0][1]["only_if_due"])

    def test_the_skip_flags_reach_the_cycle(self):
        scheduler.dispatch(self.config, "mongodb://x/y", self.at(21, 18), ("cycle",), self.at(21, 18),
                           dry_run=True, skip_grid=True, skip_stations=True, skip_weather_grid=True)
        kwargs = self.calls[0][1]
        self.assertTrue(kwargs["dry_run"] and kwargs["skip_grid"] and kwargs["skip_stations"]
                        and kwargs["skip_weather_grid"])

    def test_a_failing_cycle_does_not_stop_the_stations_pass(self):
        self.cycle.side_effect = RuntimeError("boom")
        with self.assertLogs(scheduler.LOGGER, level="ERROR") as logs:
            scheduler.dispatch(self.config, "mongodb://x/y", self.at(21, 18), ("cycle", "stations"), self.at(21, 18))
        self.assertEqual(self.kinds(), ["stations"])
        self.assertIn("Cycle failed", logs.records[0].getMessage())


class CatchUpAtStartTests(unittest.TestCase):
    def setUp(self):
        self.config = _base_config()

    def test_both_grid_passes_are_asked_whether_they_are_behind(self):
        with mock.patch.object(scheduler, "run_grid_pass", return_value=4) as grid, \
             mock.patch.object(scheduler, "run_weather_grid_pass", return_value=3) as weather:
            total = scheduler.catch_up_grid_passes(self.config, "mongodb://x/y")
        self.assertEqual(total, 7)
        grid.assert_called_once_with(self.config, "mongodb://x/y", dry_run=False, catching_up=True)
        weather.assert_called_once_with(self.config, "mongodb://x/y", dry_run=False, catching_up=True)

    def test_skipped_and_disabled_passes_are_left_alone(self):
        self.config["weather_grid_pass"]["enabled"] = False
        with mock.patch.object(scheduler, "run_grid_pass", return_value=0) as grid, \
             mock.patch.object(scheduler, "run_weather_grid_pass", return_value=0) as weather:
            scheduler.catch_up_grid_passes(self.config, "mongodb://x/y", skip_grid=True)
        grid.assert_not_called()
        weather.assert_not_called()

    def test_a_failure_does_not_stop_the_other_pass(self):
        with mock.patch.object(scheduler, "run_grid_pass", side_effect=RuntimeError("no network")), \
             mock.patch.object(scheduler, "run_weather_grid_pass", return_value=2) as weather, \
             self.assertLogs(scheduler.LOGGER, level="ERROR") as logs:
            total = scheduler.catch_up_grid_passes(self.config, "mongodb://x/y")
        self.assertEqual(total, 2)
        weather.assert_called_once()
        self.assertIn("Catching up the grid pass failed", logs.records[0].getMessage())

    def test_the_loop_catches_up_before_it_waits(self):
        with mock.patch.object(scheduler, "catch_up_grid_passes", return_value=0) as catch_up, \
             mock.patch.object(scheduler, "_STOP_REQUESTED", True), \
             self.assertLogs(scheduler.LOGGER, level="INFO"):
            scheduler.run_forever(self.config, "mongodb://x/y", skip_weather_grid=True)
        catch_up.assert_called_once_with(self.config, "mongodb://x/y", dry_run=False, skip_grid=False,
                                         skip_weather_grid=True)

    def _run_one_iteration(self, clock: list):
        """Run the loop through one sleep, with `_now` answering from `clock`; returns the dispatches."""
        def stop(*_args):
            scheduler._STOP_REQUESTED = True
        self.addCleanup(setattr, scheduler, "_STOP_REQUESTED", False)
        with mock.patch.object(scheduler, "catch_up_grid_passes", return_value=0), \
             mock.patch.object(scheduler, "_now", side_effect=clock), \
             mock.patch.object(scheduler, "_sleep_until", side_effect=stop), \
             mock.patch.object(scheduler, "run_cycle", return_value=0) as cycle, \
             mock.patch.object(scheduler, "run_stations_pass", return_value=0) as stations, \
             self.assertLogs(scheduler.LOGGER, level="INFO"):
            scheduler.run_forever(self.config, "mongodb://x/y")
        return cycle, stations

    def test_a_cycle_time_that_went_by_during_the_catch_up_is_made_up_for(self):
        at = lambda hour, minute: datetime(2026, 11, 21, hour, minute, tzinfo=ATHENS)  # noqa: E731
        # Started at 17:55; the two passes were done at 18:07 (the second had
        # to wait for the next clock hour): the 18:00 cycle went by meanwhile.
        cycle, stations = self._run_one_iteration([at(17, 55), at(18, 7), at(18, 8)])
        cycle.assert_called_once()
        self.assertIsNone(cycle.call_args.kwargs["slot"])
        self.assertTrue(cycle.call_args.kwargs["catching_up"])
        stations.assert_not_called()

    def test_a_quick_catch_up_adds_nothing(self):
        at = lambda hour, minute: datetime(2026, 11, 21, hour, minute, tzinfo=ATHENS)  # noqa: E731
        cycle, stations = self._run_one_iteration([at(10, 0), at(10, 6), at(10, 6)])
        cycle.assert_not_called()
        stations.assert_not_called()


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


# ---------------------------------------------------------------------------
# Stations pass
# ---------------------------------------------------------------------------

import logging  # noqa: E402

import station_fetcher  # noqa: E402
import station_store  # noqa: E402

HOUR = datetime(2026, 11, 9, 12, tzinfo=UTC)


def _station(station_id="openaq:2162", name="Αγ. Παρασκευή"):
    return {"_id": station_id, "provider": "openaq", "provider_id": int(station_id.split(":")[1]),
            "name": name, "network": "n", "country": "GR", "lat": 37.995, "lon": 23.819,
            "location": {"type": "Point", "coordinates": [23.819, 37.995]}, "elevation_m": None,
            "sensors": [{"sensor_id": 4431, "variable": "pm10", "units": "µg/m³"}],
            "variables": ["pm10"], "grid": {"grid_id": "g", "cell_index": 1}, "is_monitor": True,
            "first_seen": None, "last_seen": None}


class FakeProvider:
    """A station provider answering canned rows and counting its calls."""

    name = "openaq"

    def __init__(self, stations=None, fail=(), auth_fail=False):
        self.stations = stations if stations is not None else [_station(), _station("openaq:7", "Patras")]
        self.fail = set(fail)
        self.auth_fail = auth_fail
        self.list_calls = 0
        self.latest_calls = []
        self.hours_calls = []
        self.requests_made = 0

    def list_stations(self):
        self.list_calls += 1
        self.requests_made += 1
        return [dict(s) for s in self.stations]

    def fetch_latest(self, station):
        self.requests_made += 1
        self.latest_calls.append(station["_id"])
        if self.auth_fail:
            raise station_fetcher.OpenAQError(401, "Invalid API key")
        if station["_id"] in self.fail:
            raise station_fetcher.OpenAQError(500, "boom")
        return [(HOUR, "pm10", 31.0), (HOUR, "pm2_5", 17.5)]

    def fetch_hours(self, station, start, end):
        self.requests_made += 1
        self.hours_calls.append((station["_id"], start, end))
        stamp = station_fetcher.floor_hour(start)
        while stamp < end:
            yield stamp, "pm10", 1.0
            stamp += timedelta(hours=1)


class ValidateStationsConfigTests(unittest.TestCase):
    def test_the_shipped_settings_pass(self):
        scheduler.validate_stations_config(_base_config()["stations_pass"])
        scheduler.validate_config(_base_config())

    def test_the_committed_config_file_matches_the_defaults_and_validates(self):
        config = scheduler.load_config(scheduler.DEFAULT_CONFIG_PATH)
        scheduler.validate_config(config)
        shipped = {k: v for k, v in config["stations_pass"].items() if k != "_comment"}
        self.assertEqual(shipped, scheduler.DEFAULT_CONFIG["stations_pass"])

    def test_a_disabled_pass_is_not_checked(self):
        scheduler.validate_stations_config({"enabled": False, "provider": "carrier pigeon"})

    def test_bad_values_are_rejected(self):
        for key, bad in (("provider", "meteo_gr"), ("country", "GRC"), ("country", 30),
                         ("variables", []), ("variables", "pm10"), ("variables", ["ozone"]),
                         ("every_hour_at_minute", 60), ("every_hour_at_minute", -1),
                         ("every_hour_at_minute", True), ("gap_fill_hours", 0),
                         ("gap_fill_hours", 721), ("gap_fill_run_at", []), ("gap_fill_run_at", "18:00"),
                         ("gap_fill_run_at", ["25:00"]), ("max_requests_per_minute", 61),
                         ("max_requests_per_minute", 0), ("max_requests_per_hour", 2001),
                         ("retention_days", -1), ("station_list_refresh_hours", 0),
                         ("backfill_chunk_days", 42), ("grid_file", "/nowhere/grid.json")):
            with self.subTest(key=key, bad=bad):
                settings = dict(_base_config()["stations_pass"])
                settings[key] = bad
                with self.assertRaises(ValueError):
                    scheduler.validate_stations_config(settings)

    def test_the_noa_slot_is_a_valid_provider_name(self):
        settings = dict(_base_config()["stations_pass"], provider="noa",
                        variables=["temperature_2m", "relative_humidity_2m"])
        scheduler.validate_stations_config(settings)

    def test_gap_fill_times_must_be_cycle_times(self):
        config = _base_config()
        config["stations_pass"]["gap_fill_run_at"] = ["12:00"]
        with self.assertRaises(ValueError) as caught:
            scheduler.validate_config(config)
        self.assertIn("gap_fill_run_at", str(caught.exception))
        config["stations_pass"]["gap_fill_run_at"] = ["06:00", "18:00"]
        scheduler.validate_config(config)
        config["stations_pass"]["gap_fill_run_at"] = None
        scheduler.validate_config(config)

    def test_validate_config_covers_the_stations_block(self):
        config = _base_config()
        config["stations_pass"]["every_hour_at_minute"] = 99
        with self.assertRaises(ValueError):
            scheduler.validate_config(config)


class NextEventTests(unittest.TestCase):
    def test_next_stations_time_rolls_to_the_next_hour(self):
        now = datetime(2026, 11, 9, 14, 25, tzinfo=ATHENS)
        self.assertEqual(scheduler.next_stations_time(now, 20), datetime(2026, 11, 9, 15, 20, tzinfo=ATHENS))
        self.assertEqual(scheduler.next_stations_time(now, 30), datetime(2026, 11, 9, 14, 30, tzinfo=ATHENS))
        exact = datetime(2026, 11, 9, 14, 20, tzinfo=ATHENS)
        self.assertEqual(scheduler.next_stations_time(exact, 20),
                         datetime(2026, 11, 9, 15, 20, tzinfo=ATHENS))

    def test_next_stations_time_is_steady_across_the_autumn_dst_change(self):
        # Clocks go back at 04:00 -> 03:00 local on 2026-10-25; the hourly
        # cadence is kept in UTC, so 00:20Z -> 01:20Z -> 02:20Z, one hour apart.
        start = datetime(2026, 10, 25, 0, 20, tzinfo=UTC).astimezone(ATHENS)
        stamps = [start]
        for _ in range(3):
            stamps.append(scheduler.next_stations_time(stamps[-1], 20))
        gaps = {(b.astimezone(UTC) - a.astimezone(UTC)) for a, b in zip(stamps, stamps[1:])}
        self.assertEqual(gaps, {timedelta(hours=1)})

    def test_the_sooner_event_wins(self):
        now = datetime(2026, 11, 9, 17, 30, tzinfo=ATHENS)
        when, kinds = scheduler.next_event(now, ["06:00", "18:00"], 20)
        self.assertEqual((when, kinds), (datetime(2026, 11, 9, 18, 0, tzinfo=ATHENS), ("cycle",)))
        when, kinds = scheduler.next_event(now.replace(minute=5), ["06:00", "18:00"], 20)
        self.assertEqual((when, kinds), (datetime(2026, 11, 9, 17, 20, tzinfo=ATHENS), ("stations",)))

    def test_without_a_stations_minute_only_cycles_are_scheduled(self):
        now = datetime(2026, 11, 9, 17, 30, tzinfo=ATHENS)
        self.assertEqual(scheduler.next_event(now, ["06:00", "18:00"], None),
                         (datetime(2026, 11, 9, 18, 0, tzinfo=ATHENS), ("cycle",)))

    def test_a_tie_runs_the_cycle_then_the_stations_pass(self):
        now = datetime(2026, 11, 9, 17, 30, tzinfo=ATHENS)
        when, kinds = scheduler.next_event(now, ["18:00"], 0)
        self.assertEqual((when, kinds), (datetime(2026, 11, 9, 18, 0, tzinfo=ATHENS), ("cycle", "stations")))

    def test_stations_minute_from_the_configuration(self):
        self.assertEqual(scheduler.stations_minute(_base_config()), 20)
        self.assertIsNone(scheduler.stations_minute(_base_config(), skip_stations=True))
        config = _base_config()
        config["stations_pass"]["enabled"] = False
        self.assertIsNone(scheduler.stations_minute(config))

    def test_gap_fill_slot_rule(self):
        settings = {"gap_fill_run_at": ["18:00"]}
        self.assertFalse(scheduler.stations_gap_fill_in_slot(settings, "06:00"))
        self.assertTrue(scheduler.stations_gap_fill_in_slot(settings, "18:00"))
        self.assertTrue(scheduler.stations_gap_fill_in_slot(settings, None))
        self.assertTrue(scheduler.stations_gap_fill_in_slot({"gap_fill_run_at": None}, "06:00"))


class StationsInCycleTests(unittest.TestCase):
    """How `run_cycle` dispatches the stations gap fill (the pass itself is patched)."""

    def setUp(self):
        for name, value in (("run_pass", 1), ("run_grid_pass", 0), ("run_weather_grid_pass", 0),
                            ("prune_output", 0)):
            patcher = mock.patch.object(scheduler, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_gap_fill_runs_in_its_slot_and_by_hand(self):
        config = _base_config()
        with mock.patch.object(scheduler, "run_stations_pass", return_value=4) as stations:
            scheduler.run_cycle(config, "mongodb://x/y", slot="06:00")
            self.assertEqual(stations.call_count, 0)
            total = scheduler.run_cycle(config, "mongodb://x/y", slot="18:00")
            self.assertEqual(stations.call_count, 1)
            scheduler.run_cycle(config, "mongodb://x/y")
            self.assertEqual(stations.call_count, 2)
        self.assertEqual(total, 2 + 4)
        stations.assert_called_with(config, "mongodb://x/y", dry_run=False, mode="hours")

    def test_disabled_or_skipped_stations_do_not_run(self):
        config = _base_config()
        config["stations_pass"]["enabled"] = False
        with mock.patch.object(scheduler, "run_stations_pass") as stations:
            scheduler.run_cycle(config, "mongodb://x/y")
            scheduler.run_cycle(_base_config(), "mongodb://x/y", skip_stations=True)
        stations.assert_not_called()

    def test_a_failing_gap_fill_is_logged_and_the_cycle_completes(self):
        with mock.patch.object(scheduler, "run_stations_pass", side_effect=RuntimeError("boom")), \
             self.assertLogs(scheduler.LOGGER, level="ERROR") as logs:
            total = scheduler.run_cycle(_base_config(), "mongodb://x/y")
        self.assertEqual(total, 2)
        self.assertIn("Stations gap fill failed", logs.records[0].getMessage())


class StationsPassSkippedTests(unittest.TestCase):
    def setUp(self):
        scheduler._KEY_MISSING_LOGGED = False
        self.addCleanup(setattr, scheduler, "_KEY_MISSING_LOGGED", False)

    def test_without_a_key_the_pass_is_skipped_with_one_log_line(self):
        with mock.patch.object(station_fetcher, "load_api_key", return_value=""), \
             mock.patch.object(station_store, "connect") as connect, \
             self.assertLogs(scheduler.LOGGER, level="DEBUG") as logs:
            self.assertEqual(scheduler.run_stations_pass(_base_config(), "mongodb://x/y"), 0)
            self.assertEqual(scheduler.run_stations_pass(_base_config(), "mongodb://x/y", mode="hours"), 0)
            self.assertEqual(scheduler.run_stations_backfill(_base_config(), "2026-11-01", "2026-11-02",
                                                             "mongodb://x/y"), 0)
        connect.assert_not_called()
        warnings = [r for r in logs.records if r.levelno == logging.WARNING]
        self.assertEqual(len(warnings), 1)
        self.assertIn("stations pass skipped: OPENAQ_API_KEY not set", warnings[0].getMessage())

    def test_an_unknown_mode_is_refused(self):
        with self.assertRaises(ValueError):
            scheduler.run_stations_pass(_base_config(), "mongodb://x/y", mode="yearly")

    def test_the_noa_provider_is_reported_as_not_available(self):
        config = _base_config()
        config["stations_pass"]["provider"] = "noa"
        config["stations_pass"]["variables"] = ["temperature_2m"]
        with mock.patch.object(station_store, "connect") as connect, \
             mock.patch.object(scheduler, "run_pass", return_value=1), \
             mock.patch.object(scheduler, "run_grid_pass", return_value=0), \
             mock.patch.object(scheduler, "run_weather_grid_pass", return_value=0), \
             mock.patch.object(scheduler, "prune_output", return_value=0), \
             self.assertLogs(scheduler.LOGGER, level="ERROR") as logs:
            total = scheduler.run_cycle(config, "mongodb://x/y", dry_run=True)
        self.assertEqual(total, 2)
        connect.assert_not_called()
        self.assertIn("NOA station feed not available yet", logs.output[0])


@unittest.skipUnless(mongomock is not None, "mongomock is not installed (pip install mongomock)")
class RunStationsPassTests(unittest.TestCase):
    def setUp(self):
        scheduler._KEY_MISSING_LOGGED = False
        self.client = mongomock.MongoClient(tz_aware=True)
        self.db = self.client["allergymap_test"]
        self.provider = FakeProvider()
        for target, name, value in ((station_store, "_apply", station_store.apply_one_by_one),
                                    (station_store, "connect", lambda uri: (self.client, self.db)),
                                    (station_fetcher, "load_api_key", lambda: "test-key"),
                                    (station_fetcher, "make_provider", self._make_provider)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.now = datetime(2026, 11, 9, 12, 20, tzinfo=UTC)
        self.config = _base_config()

    def _make_provider(self, name, api_key, **kwargs):
        self.provider_kwargs = kwargs
        self.provider_name, self.provider_key = name, api_key
        return self.provider

    def obs(self, station_id="openaq:2162", stamp=HOUR):
        return self.db[station_store.OBS_COLLECTION].find_one({"station_id": station_id, "timestamp": stamp})

    def test_a_latest_pass_stores_the_stations_and_their_values(self):
        affected = scheduler.run_stations_pass(self.config, "mongodb://x/y", now=self.now)
        self.assertEqual(affected, 2)
        self.assertEqual((self.provider_name, self.provider_key), ("openaq", "test-key"))
        self.assertEqual(self.provider_kwargs["variables"], ("pm10", "pm2_5"))
        self.assertEqual(self.provider_kwargs["country"], "GR")
        self.assertAlmostEqual(self.provider_kwargs["min_interval_s"], 1.2)
        self.assertEqual(self.provider_kwargs["hourly_limit"], 1800)
        self.assertEqual(self.provider_kwargs["grid"]["grid_id"], "greece_0.1deg_v2")
        stations = list(self.db[station_store.STATIONS_COLLECTION].find())
        self.assertEqual(sorted(s["_id"] for s in stations), ["openaq:2162", "openaq:7"])
        self.assertEqual(stations[0]["updated_at"], self.now)
        self.assertEqual(self.obs()["values"], {"pm10": 31.0, "pm2_5": 17.5})
        self.assertEqual(self.obs()["fetched_at"], self.now)
        self.assertEqual(self.provider.latest_calls, ["openaq:2162", "openaq:7"])
        self.assertEqual(self.provider.hours_calls, [])

    def test_the_station_list_is_refreshed_at_most_once_a_day(self):
        scheduler.run_stations_pass(self.config, "mongodb://x/y", now=self.now)
        scheduler.run_stations_pass(self.config, "mongodb://x/y", now=self.now + timedelta(hours=1))
        self.assertEqual(self.provider.list_calls, 1)
        self.assertEqual(len(self.provider.latest_calls), 4)
        scheduler.run_stations_pass(self.config, "mongodb://x/y", now=self.now + timedelta(hours=25))
        self.assertEqual(self.provider.list_calls, 2)

    def test_an_hours_pass_asks_for_the_gap_fill_window(self):
        affected = scheduler.run_stations_pass(self.config, "mongodb://x/y", now=self.now, mode="hours")
        start = HOUR - timedelta(hours=48)
        self.assertEqual(self.provider.hours_calls,
                         [("openaq:2162", start, self.now), ("openaq:7", start, self.now)])
        self.assertEqual(self.provider.latest_calls, [])
        # 48 past hours plus the current one, for two stations.
        self.assertEqual(affected, 2 * 49)
        self.assertEqual(self.obs(stamp=start)["values"], {"pm10": 1.0})

    def test_a_dry_run_connects_to_nothing_and_writes_nothing(self):
        with mock.patch.object(station_store, "connect", side_effect=AssertionError("connected")):
            affected = scheduler.run_stations_pass(self.config, "mongodb://x/y", dry_run=True, now=self.now)
        self.assertEqual(affected, 0)
        self.assertEqual(self.provider.list_calls, 1)
        self.assertEqual(len(self.provider.latest_calls), 2)
        self.assertEqual(self.db[station_store.OBS_COLLECTION].count_documents({}), 0)

    def test_a_failing_station_is_skipped_and_the_others_stored(self):
        self.provider.fail = {"openaq:2162"}
        with self.assertLogs(scheduler.LOGGER, level="WARNING") as logs:
            affected = scheduler.run_stations_pass(self.config, "mongodb://x/y", now=self.now)
        self.assertEqual(affected, 1)
        self.assertIsNone(self.obs())
        self.assertIsNotNone(self.obs("openaq:7"))
        self.assertIn("openaq:2162", logs.records[0].getMessage())

    def test_a_refused_key_stops_the_pass(self):
        self.provider.auth_fail = True
        with self.assertRaises(station_fetcher.OpenAQError):
            scheduler.run_stations_pass(self.config, "mongodb://x/y", now=self.now)
        self.assertEqual(len(self.provider.latest_calls), 1)      # not one failure per station

    def test_old_observations_are_pruned_after_the_pass(self):
        stale = self.now - timedelta(days=401)
        self.db[station_store.OBS_COLLECTION].insert_one(
            {"station_id": "openaq:2162", "timestamp": stale, "values": {"pm10": 1.0}})
        scheduler.run_stations_pass(self.config, "mongodb://x/y", now=self.now)
        self.assertIsNone(self.obs(stamp=stale))

    def test_no_stations_means_nothing_fetched(self):
        self.provider.stations = []
        with self.assertLogs(scheduler.LOGGER, level="WARNING"):
            self.assertEqual(scheduler.run_stations_pass(self.config, "mongodb://x/y", now=self.now), 0)


class StationsBackfillWindowTests(unittest.TestCase):
    def test_windows_cover_the_days_in_chunks(self):
        windows = scheduler.stations_backfill_windows("2026-01-01", "2026-02-10", 30)
        self.assertEqual(windows, [
            (datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 31, tzinfo=UTC)),
            (datetime(2026, 1, 31, tzinfo=UTC), datetime(2026, 2, 11, tzinfo=UTC)),
        ])

    def test_a_single_day(self):
        self.assertEqual(scheduler.stations_backfill_windows("2026-05-01", "2026-05-01", 30),
                         [(datetime(2026, 5, 1, tzinfo=UTC), datetime(2026, 5, 2, tzinfo=UTC))])


@unittest.skipUnless(mongomock is not None, "mongomock is not installed (pip install mongomock)")
class RunStationsBackfillTests(unittest.TestCase):
    def setUp(self):
        scheduler._KEY_MISSING_LOGGED = False
        self.client = mongomock.MongoClient(tz_aware=True)
        self.db = self.client["allergymap_test"]
        self.provider = FakeProvider(stations=[_station()])
        for target, name, value in ((station_store, "_apply", station_store.apply_one_by_one),
                                    (station_store, "connect", lambda uri: (self.client, self.db)),
                                    (station_fetcher, "load_api_key", lambda: "test-key"),
                                    (station_fetcher, "make_provider", lambda *a, **k: self.provider)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.now = datetime(2026, 11, 9, 12, 20, tzinfo=UTC)
        self.config = _base_config()

    def test_windows_are_fetched_per_station_and_stored(self):
        self.config["stations_pass"]["backfill_chunk_days"] = 2
        total = scheduler.run_stations_backfill(self.config, "2026-11-01", "2026-11-04", "mongodb://x/y",
                                                now=self.now)
        self.assertEqual([(s, e) for _, s, e in self.provider.hours_calls], [
            (datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 11, 3, tzinfo=UTC)),
            (datetime(2026, 11, 3, tzinfo=UTC), datetime(2026, 11, 5, tzinfo=UTC)),
        ])
        self.assertEqual(total, 4 * 24)
        self.assertEqual(self.db[station_store.OBS_COLLECTION].count_documents({}), 4 * 24)
        self.assertEqual(self.db[station_store.STATIONS_COLLECTION].count_documents({}), 1)

    def test_the_last_window_is_clipped_to_now(self):
        scheduler.run_stations_backfill(self.config, "2026-11-09", "2026-11-09", "mongodb://x/y",
                                        now=self.now)
        self.assertEqual(self.provider.hours_calls[0][2], self.now)
        self.assertEqual(self.db[station_store.OBS_COLLECTION].count_documents({}), 13)   # 00:00-12:00

    def test_windows_before_the_retention_cut_off_are_skipped(self):
        self.config["stations_pass"]["retention_days"] = 10
        with self.assertLogs(scheduler.LOGGER, level="WARNING") as logs:
            scheduler.run_stations_backfill(self.config, "2026-09-01", "2026-11-02", "mongodb://x/y",
                                            now=self.now)
        # Three 30-day windows: September is skipped whole, October starts at the cut-off.
        self.assertEqual(len(self.provider.hours_calls), 2)
        start = self.provider.hours_calls[0][1]
        self.assertEqual(start, self.now - timedelta(days=10))
        self.assertIn("1 of 3 window(s) skipped", logs.records[0].getMessage())

    def test_dry_run_stores_nothing(self):
        total = scheduler.run_stations_backfill(self.config, "2026-11-01", "2026-11-02", "mongodb://x/y",
                                                dry_run=True, now=self.now)
        self.assertEqual(total, 0)
        self.assertEqual(len(self.provider.hours_calls), 1)
        self.assertEqual(self.db[station_store.OBS_COLLECTION].count_documents({}), 0)

    def test_a_refused_key_names_the_window_to_resume_from(self):
        self.provider.fetch_hours = mock.Mock(side_effect=station_fetcher.OpenAQError(401, "bad key"))
        with self.assertLogs(scheduler.LOGGER, level="ERROR") as logs, \
             self.assertRaises(station_fetcher.OpenAQError):
            scheduler.run_stations_backfill(self.config, "2026-11-01", "2026-11-02", "mongodb://x/y",
                                            now=self.now)
        self.assertIn("--stations-backfill 2026-11-01 2026-11-02", logs.records[0].getMessage())


class StationsCliTests(unittest.TestCase):
    def _args(self, *argv):
        with mock.patch.object(sys, "argv", ["scheduler.py", *argv]):
            return scheduler._parse_args()

    def test_backfill_dates_are_validated(self):
        with self.assertRaises(ValueError):
            scheduler.validate_and_build(self._args("--stations-backfill", "2026-05-02", "2026-05-01"))
        with self.assertRaises(ValueError):
            scheduler.validate_and_build(self._args("--stations-backfill", "2026-05-01", "2999-01-01"))
        today = datetime.now(UTC).date().isoformat()
        config = scheduler.validate_and_build(self._args("--stations-backfill", "2026-05-01", today))
        self.assertTrue(config["stations_pass"]["enabled"])

    def test_stations_flags_need_the_pass_enabled(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump({"stations_pass": {"enabled": False}}, handle)
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        with self.assertRaises(ValueError):
            scheduler.validate_and_build(self._args("--config", handle.name, "--stations-only"))
        with self.assertRaises(ValueError):
            scheduler.validate_and_build(self._args("--config", handle.name, "--stations-backfill",
                                                    "2026-05-01", "2026-05-02"))
        # A disabled pass is fine for everything else.
        scheduler.validate_and_build(self._args("--config", handle.name, "--once"))

    def test_main_dispatches_the_stations_flags(self):
        cases = (
            (("--stations-only",), "run_stations_pass",
             lambda m, cfg: m.assert_called_once_with(cfg, "mongodb://x/y", dry_run=False, mode="latest")),
            (("--stations-backfill", "2026-05-01", "2026-05-02"), "run_stations_backfill",
             lambda m, cfg: m.assert_called_once_with(cfg, "2026-05-01", "2026-05-02", "mongodb://x/y",
                                                      dry_run=False)),
            (("--once", "--no-stations"), "run_cycle",
             lambda m, cfg: m.assert_called_once_with(cfg, "mongodb://x/y", dry_run=False, skip_grid=False,
                                                      skip_stations=True, skip_weather_grid=False)),
        )
        for argv, target, check in cases:
            with self.subTest(argv=argv):
                args = self._args(*argv, "--mongo-uri", "mongodb://x/y")
                with mock.patch.object(scheduler, "_parse_args", return_value=args), \
                     mock.patch.object(scheduler, target, return_value=0) as run, \
                     self.assertLogs(scheduler.LOGGER, level="INFO"):
                    scheduler.main()
                check(run, scheduler.validate_and_build(args))

    def test_no_stations_reaches_the_loop(self):
        args = self._args("--no-stations", "--no-grid", "--mongo-uri", "mongodb://x/y")
        with mock.patch.object(scheduler, "_parse_args", return_value=args), \
             mock.patch.object(scheduler, "run_forever") as loop, \
             self.assertLogs(scheduler.LOGGER, level="INFO"):
            scheduler.main()
        self.assertEqual(loop.call_args.kwargs, {"dry_run": False, "skip_grid": True,
                                                 "skip_stations": True, "skip_weather_grid": False})


class ActiveStationsTests(unittest.TestCase):
    """Retired monitors and superseded ids are listed by the provider but not asked."""

    NOW = datetime(2026, 11, 9, 19, tzinfo=timezone.utc)

    def test_keeps_recent_and_unknown_drops_stale(self):
        stations = [
            {"_id": "openaq:1", "last_seen": self.NOW},
            {"_id": "openaq:2", "last_seen": datetime(2024, 1, 29, 19, tzinfo=timezone.utc)},
            {"_id": "openaq:3", "last_seen": None},
            {"_id": "openaq:4"},
        ]
        kept = scheduler.active_stations(stations, self.NOW - timedelta(days=30))
        self.assertEqual([s["_id"] for s in kept], ["openaq:1", "openaq:3", "openaq:4"])

    def test_boundary_is_inclusive_and_naive_times_are_utc(self):
        since = self.NOW - timedelta(days=30)
        stations = [{"_id": "edge", "last_seen": since},
                    {"_id": "naive", "last_seen": since.replace(tzinfo=None)},
                    {"_id": "old", "last_seen": since - timedelta(hours=1)}]
        self.assertEqual([s["_id"] for s in scheduler.active_stations(stations, since)], ["edge", "naive"])

    def test_config_validates_the_window(self):
        settings = dict(scheduler.DEFAULT_CONFIG["stations_pass"])
        self.assertEqual(settings["active_within_days"], 30)
        settings["active_within_days"] = 0
        with self.assertRaises(ValueError):
            scheduler.validate_stations_config(settings)


# ---------------------------------------------------------------------------
# Weather grid pass (temperature and humidity for the map's weather layer)
# ---------------------------------------------------------------------------

class ValidateWeatherGridConfigTests(unittest.TestCase):
    def test_the_shipped_settings_pass(self):
        scheduler.validate_grid_config(_base_config()["weather_grid_pass"], "weather_grid_pass")

    def test_the_committed_config_file_names_the_same_pass(self):
        committed = json.loads(scheduler.DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
        block = {key: value for key, value in committed["weather_grid_pass"].items()
                 if not key.startswith("_")}
        self.assertEqual(block, scheduler.DEFAULT_CONFIG["weather_grid_pass"])

    def test_it_needs_no_backfill_chunk(self):
        self.assertNotIn("backfill_chunk_days", scheduler.DEFAULT_CONFIG["weather_grid_pass"])

    def test_bad_values_are_rejected_and_named_after_the_block(self):
        for key, bad in (("past_days", 93), ("forecast_days", 8), ("variables", []),
                         ("api", "tides"), ("run_at", "06:00"), ("call_budget", 0)):
            with self.subTest(key=key, bad=bad):
                settings = dict(_base_config()["weather_grid_pass"])
                settings[key] = bad
                with self.assertRaises(ValueError) as caught:
                    scheduler.validate_grid_config(settings, "weather_grid_pass")
                self.assertIn("weather_grid_pass", str(caught.exception))

    def test_validate_config_covers_the_block_and_its_slots(self):
        config = _base_config()
        config["weather_grid_pass"]["run_at"] = ["12:00"]
        with self.assertRaises(ValueError):
            scheduler.validate_config(config)
        config["weather_grid_pass"]["run_at"] = ["06:00"]
        scheduler.validate_config(config)
        config["weather_grid_pass"] = {"enabled": False, "past_days": 999}
        scheduler.validate_config(config)

    def test_the_two_grid_passes_run_in_different_cycles_by_default(self):
        # Each costs about 3,000 calls; Open-Meteo allows 5,000 a clock hour.
        defaults = scheduler.DEFAULT_CONFIG
        self.assertFalse(set(defaults["grid_pass"]["run_at"]) & set(defaults["weather_grid_pass"]["run_at"]))
        self.assertEqual(defaults["grid_pass"]["hourly_retention_days"],
                         defaults["weather_grid_pass"]["hourly_retention_days"])
        self.assertEqual(defaults["grid_pass"]["daily_retention_days"],
                         defaults["weather_grid_pass"]["daily_retention_days"])


class WeatherGridInCycleTests(unittest.TestCase):
    """How `run_cycle` dispatches the weather grid pass (the pass itself is patched)."""

    def setUp(self):
        for name, value in (("run_pass", 1), ("run_grid_pass", 0), ("run_stations_pass", 0),
                            ("prune_output", 0)):
            patcher = mock.patch.object(scheduler, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_it_runs_in_its_slot_and_by_hand(self):
        config = _base_config()
        with mock.patch.object(scheduler, "run_weather_grid_pass", return_value=7) as weather:
            scheduler.run_cycle(config, "mongodb://x/y", slot="18:00")
            self.assertEqual(weather.call_count, 0)
            total = scheduler.run_cycle(config, "mongodb://x/y", slot="06:00")
            self.assertEqual(weather.call_count, 1)
            scheduler.run_cycle(config, "mongodb://x/y")          # --once: by hand
            self.assertEqual(weather.call_count, 2)
        self.assertEqual(total, 2 + 7)
        weather.assert_called_with(config, "mongodb://x/y", dry_run=False)

    def test_disabled_or_skipped_it_does_not_run(self):
        config = _base_config()
        config["weather_grid_pass"]["enabled"] = False
        with mock.patch.object(scheduler, "run_weather_grid_pass") as weather:
            scheduler.run_cycle(config, "mongodb://x/y")
            scheduler.run_cycle(_base_config(), "mongodb://x/y", skip_weather_grid=True)
        weather.assert_not_called()

    def test_a_failure_is_logged_and_the_cycle_completes(self):
        with mock.patch.object(scheduler, "run_weather_grid_pass", side_effect=RuntimeError("boom")), \
             self.assertLogs(scheduler.LOGGER, level="ERROR") as logs:
            total = scheduler.run_cycle(_base_config(), "mongodb://x/y")
        self.assertEqual(total, 2)
        self.assertIn("Weather grid pass failed", logs.records[0].getMessage())


@unittest.skipUnless(mongomock is not None, "mongomock is not installed (pip install mongomock)")
class RunWeatherGridPassTests(unittest.TestCase):
    def setUp(self):
        self.client = mongomock.MongoClient(tz_aware=True)
        self.db = self.client["allergymap_test"]
        patcher = mock.patch.object(grid_store, "_apply", grid_store.apply_one_by_one)
        patcher.start()
        self.addCleanup(patcher.stop)
        connect = mock.patch.object(grid_store, "connect", return_value=(self.client, self.db))
        connect.start()
        self.addCleanup(connect.stop)
        self.now = datetime(2026, 11, 21, 4, tzinfo=UTC)
        self.config = _base_config()

    def _weather(self, start, hours):
        return _grid_result(start, hours, value=18.5,
                            variables=("temperature_2m", "relative_humidity_2m"))

    def test_it_asks_the_weather_api_for_its_own_variables(self):
        with mock.patch.object(grid_fetcher, "fetch_grid",
                               return_value=self._weather(datetime(2026, 11, 19, tzinfo=UTC), 24)) as fetch:
            scheduler.run_weather_grid_pass(self.config, "mongodb://x/y", now=self.now)
        self.assertEqual(fetch.call_args.args[1], ["temperature_2m", "relative_humidity_2m"])
        kwargs = fetch.call_args.kwargs
        self.assertEqual(kwargs["api"], "weather")
        self.assertEqual((kwargs["past_days"], kwargs["forecast_days"]), (2, 5))
        self.assertEqual(kwargs["budget"].limit, 6000)

    def test_the_grid_pass_still_asks_the_air_quality_api(self):
        with mock.patch.object(grid_fetcher, "fetch_grid",
                               return_value=_grid_result(datetime(2026, 11, 19, tzinfo=UTC), 24)) as fetch:
            scheduler.run_grid_pass(self.config, "mongodb://x/y", now=self.now)
        self.assertEqual(fetch.call_args.kwargs["api"], "air_quality")

    def test_both_passes_count_their_calls_against_one_hourly_allowance(self):
        # The two APIs are treated as one allowance: a cycle run by hand runs
        # both passes in the same clock hour.
        pacers = []
        for run, result in ((scheduler.run_grid_pass, _grid_result(datetime(2026, 11, 19, tzinfo=UTC), 24)),
                            (scheduler.run_weather_grid_pass, self._weather(datetime(2026, 11, 19, tzinfo=UTC), 24))):
            with mock.patch.object(grid_fetcher, "fetch_grid", return_value=result) as fetch:
                run(self.config, "mongodb://x/y", now=self.now)
            pacers.append(fetch.call_args.kwargs["hourly"])
        self.assertIs(pacers[0], pacers[1])
        self.assertEqual(pacers[0].limit, 4800)

    def test_another_hourly_limit_gets_a_pacer_of_its_own(self):
        self.assertIs(scheduler.shared_hourly_pacer(4800), scheduler.shared_hourly_pacer(4800))
        self.assertIsNot(scheduler.shared_hourly_pacer(4800), scheduler.shared_hourly_pacer(1000))
        self.assertEqual(scheduler.shared_hourly_pacer(1000).limit, 1000)

    def test_frames_are_stored_beside_the_grid_passs_and_the_variable_lists_add_up(self):
        start = datetime(2026, 11, 19, tzinfo=UTC)
        with mock.patch.object(grid_fetcher, "fetch_grid", return_value=_grid_result(start, 7 * 24)):
            scheduler.run_grid_pass(self.config, "mongodb://x/y", now=self.now)
        with mock.patch.object(grid_fetcher, "fetch_grid", return_value=self._weather(start, 7 * 24)):
            affected = scheduler.run_weather_grid_pass(self.config, "mongodb://x/y", now=self.now)
        self.assertGreater(affected, 0)
        hourly = self.db[grid_store.HOURLY_COLLECTION]
        self.assertEqual(hourly.count_documents({"variable": "temperature_2m"}), 7 * 24)
        self.assertEqual(hourly.count_documents({"variable": "relative_humidity_2m"}), 7 * 24)
        self.assertEqual(hourly.count_documents({"variable": "olive_pollen"}), 7 * 24)
        daily = self.db[grid_store.DAILY_COLLECTION]
        self.assertEqual(daily.count_documents({"variable": "temperature_2m"}), 6)
        definitions = list(self.db[grid_store.GRIDS_COLLECTION].find())
        self.assertEqual(len(definitions), 1)
        self.assertEqual(set(definitions[0]["variables"]),
                         {"olive_pollen", "dust", "temperature_2m", "relative_humidity_2m"}
                         | set(self.config["grid_pass"]["variables"]))

    def test_dry_run_writes_nothing(self):
        with mock.patch.object(grid_fetcher, "fetch_grid",
                               return_value=self._weather(datetime(2026, 11, 19, tzinfo=UTC), 24)):
            affected = scheduler.run_weather_grid_pass(self.config, "mongodb://x/y", dry_run=True,
                                                       now=self.now)
        self.assertEqual(affected, 0)
        self.assertEqual(self.db[grid_store.HOURLY_COLLECTION].count_documents({}), 0)


class WeatherGridCliTests(unittest.TestCase):
    def _args(self, *argv):
        with mock.patch.object(sys, "argv", ["scheduler.py", *argv]):
            return scheduler._parse_args()

    def test_weather_grid_only_runs_one_pass(self):
        args = self._args("--weather-grid-only", "--mongo-uri", "mongodb://x/y")
        with mock.patch.object(scheduler, "_parse_args", return_value=args), \
             mock.patch.object(scheduler, "run_weather_grid_pass", return_value=0) as run, \
             self.assertLogs(scheduler.LOGGER, level="INFO"):
            scheduler.main()
        run.assert_called_once_with(scheduler.validate_and_build(args), "mongodb://x/y", dry_run=False)

    def test_weather_grid_only_needs_the_pass_enabled(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump({"weather_grid_pass": {"enabled": False}}, handle)
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        with self.assertRaises(ValueError):
            scheduler.validate_and_build(self._args("--config", handle.name, "--weather-grid-only"))
        scheduler.validate_and_build(self._args("--config", handle.name, "--once"))

    def test_no_weather_grid_reaches_the_cycle_and_the_loop(self):
        args = self._args("--once", "--no-weather-grid", "--mongo-uri", "mongodb://x/y")
        with mock.patch.object(scheduler, "_parse_args", return_value=args), \
             mock.patch.object(scheduler, "run_cycle", return_value=0) as cycle, \
             self.assertLogs(scheduler.LOGGER, level="INFO"):
            scheduler.main()
        self.assertTrue(cycle.call_args.kwargs["skip_weather_grid"])
        args = self._args("--no-weather-grid", "--mongo-uri", "mongodb://x/y")
        with mock.patch.object(scheduler, "_parse_args", return_value=args), \
             mock.patch.object(scheduler, "run_forever") as loop, \
             self.assertLogs(scheduler.LOGGER, level="INFO"):
            scheduler.main()
        self.assertTrue(loop.call_args.kwargs["skip_weather_grid"])
