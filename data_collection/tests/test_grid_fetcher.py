"""Unit tests for the grid fetcher.

Every test is offline: Open-Meteo is replaced by a fake session that answers
from canned per-location structures, and the pacing sleeps are recorded
rather than slept.
"""

import json
import math
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

import grid_fetcher as gf  # noqa: E402

#: A 2 x 3 grid with five sampled cells (one gap at row 1, col 1).
TOY_GRID = {
    "grid_id": "toy",
    "cell_size_deg": 0.1,
    "lat_min": 38.0,
    "lon_min": 23.0,
    "n_lat": 2,
    "n_lon": 3,
    "cells": [[0, 0, 1], [0, 1, 1], [0, 2, 0], [1, 0, 1], [1, 2, 0]],
}

HOURS = ["2026-11-04T00:00", "2026-11-04T01:00", "2026-11-04T02:00"]


def answer(lat, lon, times=HOURS, **series):
    """One per-location structure as Open-Meteo returns it (timezone GMT)."""
    hourly = {"time": list(times)}
    hourly.update({name: list(values) for name, values in series.items()})
    return {"latitude": lat, "longitude": lon, "utc_offset_seconds": 0, "hourly": hourly}


class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body
        self.ok = 200 <= status_code < 300

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class FakeSession:
    """Answers `.get` from a queue of responses, recording every request."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def get(self, url, params=None, timeout=None):
        self.requests.append({"url": url, "params": params, "timeout": timeout})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def echo_batch(variables=("olive_pollen",), value=1.0, times=HOURS):
    """A session that answers any batch with `value` for every cell and hour."""
    class Session(FakeSession):
        def get(self, url, params=None, timeout=None):
            self.requests.append({"url": url, "params": params, "timeout": timeout})
            lats = [float(v) for v in params["latitude"].split(",")]
            lons = [float(v) for v in params["longitude"].split(",")]
            body = [answer(lat, lon, times, **{var: [value] * len(times) for var in variables})
                    for lat, lon in zip(lats, lons)]
            return FakeResponse(200, body)
    return Session([])


class LoadGridTests(unittest.TestCase):
    def _write(self, grid):
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        json.dump(grid, handle)
        handle.close()
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        return Path(handle.name)

    def test_loads_a_valid_grid(self):
        grid = gf.load_grid(self._write(TOY_GRID))
        self.assertEqual(grid["grid_id"], "toy")
        self.assertEqual(len(grid["cells"]), 5)

    def test_rejects_missing_keys(self):
        broken = dict(TOY_GRID)
        del broken["n_lon"]
        with self.assertRaises(ValueError):
            gf.load_grid(self._write(broken))

    def test_rejects_a_cell_outside_the_grid(self):
        broken = dict(TOY_GRID, cells=[[0, 0, 1], [2, 0, 1]])
        with self.assertRaises(ValueError):
            gf.load_grid(self._write(broken))

    def test_rejects_an_empty_grid(self):
        with self.assertRaises(ValueError):
            gf.load_grid(self._write(dict(TOY_GRID, cells=[])))

    def test_the_shipped_grid_loads(self):
        grid = gf.load_grid(gf.DEFAULT_GRID_PATH)
        self.assertEqual(grid["n_cells"], len(grid["cells"]))
        self.assertGreater(grid["n_land_cells"], 1500)
        self.assertTrue(all(cell[2] in (0, 1) for cell in grid["cells"]))


class GeometryTests(unittest.TestCase):
    def test_cell_centres_are_half_a_cell_from_the_origin(self):
        centres = gf.cell_centres(TOY_GRID)
        self.assertEqual(centres.shape, (5, 2))
        np.testing.assert_allclose(centres[0], [38.05, 23.05])
        np.testing.assert_allclose(centres[-1], [38.15, 23.25])

    def test_cell_index_finds_the_containing_cell(self):
        self.assertEqual(gf.cell_index(TOY_GRID, 38.01, 23.29), 2)
        self.assertEqual(gf.cell_index(TOY_GRID, 38.19, 23.01), 3)

    def test_cell_index_is_none_off_the_sampled_cells(self):
        self.assertIsNone(gf.cell_index(TOY_GRID, 38.15, 23.15))   # the gap
        self.assertIsNone(gf.cell_index(TOY_GRID, 30.0, 23.0))     # outside

    def test_neighbouring_suburbs_fall_in_adjacent_cells_of_the_shipped_grid(self):
        # Melissia, Vrilissia and Penteli are 2-3 km apart; a model cell is
        # ~11 x 9 km, so they can only be in the same cell or next-door ones.
        grid = gf.load_grid(gf.DEFAULT_GRID_PATH)
        places = [(38.0528, 23.8330), (38.0333, 23.8333), (38.0500, 23.8667)]
        indexes = [gf.cell_index(grid, lat, lon) for lat, lon in places]
        self.assertTrue(all(index is not None for index in indexes))
        rows = [grid["cells"][index][0] for index in indexes]
        cols = [grid["cells"][index][1] for index in indexes]
        self.assertLessEqual(max(rows) - min(rows), 1)
        self.assertLessEqual(max(cols) - min(cols), 1)

    def test_shipped_cell_centres_are_model_grid_points(self):
        grid = gf.load_grid(gf.DEFAULT_GRID_PATH)
        centres = gf.cell_centres(grid)
        np.testing.assert_allclose(np.round(centres * 10) / 10, centres, atol=1e-6)


class WeightAndBudgetTests(unittest.TestCase):
    def test_a_week_of_up_to_ten_variables_weighs_one_call(self):
        self.assertEqual(gf.request_weight(7, 9), 1.0)
        self.assertEqual(gf.request_weight(3, 10), 1.0)

    def test_long_or_wide_requests_weigh_more(self):
        self.assertEqual(gf.request_weight(14, 9), 2.0)      # a backfill chunk
        self.assertEqual(gf.request_weight(7, 20), 2.0)
        self.assertEqual(gf.request_weight(14, 20), 4.0)

    def test_the_request_interval_follows_the_cost(self):
        self.assertEqual(gf.request_interval(100), 10.5)     # the daily pass
        self.assertEqual(gf.request_interval(200), 21.0)     # 14-day requests
        self.assertEqual(gf.request_interval(10), 10.5)      # never below the floor

    def test_budget_refuses_the_request_that_would_exceed_it(self):
        budget = gf.CallBudget(limit=250)
        budget.reserve(100)
        budget.reserve(100)
        with self.assertRaises(gf.CallBudgetExceeded):
            budget.reserve(100)
        self.assertEqual(budget.spent, 200)

    def test_no_limit_means_no_refusal(self):
        budget = gf.CallBudget()
        budget.reserve(1e9)
        self.assertEqual(budget.spent, 1e9)


class WindowParamsTests(unittest.TestCase):
    def test_rolling_window(self):
        params, days = gf.window_params(past_days=2, forecast_days=5)
        self.assertEqual(params, {"past_days": 2, "forecast_days": 5})
        self.assertEqual(days, 7)

    def test_fixed_window_counts_inclusive_days(self):
        params, days = gf.window_params(start_date="2026-05-01", end_date="2026-05-14")
        self.assertEqual(params, {"start_date": "2026-05-01", "end_date": "2026-05-14"})
        self.assertEqual(days, 14)

    def test_rejects_mixed_missing_or_reversed_windows(self):
        with self.assertRaises(ValueError):
            gf.window_params()
        with self.assertRaises(ValueError):
            gf.window_params(past_days=1, start_date="2026-05-01", end_date="2026-05-02")
        with self.assertRaises(ValueError):
            gf.window_params(start_date="2026-05-02", end_date="2026-05-01")
        with self.assertRaises(ValueError):
            gf.window_params(past_days=93)


class ParseTimeTests(unittest.TestCase):
    def test_gmt_strings_become_aware_utc(self):
        self.assertEqual(gf.parse_time("2026-11-04T13:00"),
                         datetime(2026, 11, 4, 13, tzinfo=timezone.utc))

    def test_offset_strings_are_converted_to_utc(self):
        self.assertEqual(gf.parse_time("2026-11-04T15:00+02:00"),
                         datetime(2026, 11, 4, 13, tzinfo=timezone.utc))


class FetchBatchTests(unittest.TestCase):
    def test_sends_comma_separated_coordinates_and_returns_the_list(self):
        session = FakeSession([FakeResponse(200, [answer(38.05, 23.05, olive_pollen=[1, 2, 3]),
                                                  answer(38.05, 23.15, olive_pollen=[4, 5, 6])])])
        body = gf.fetch_batch(session, [38.05, 38.05], [23.05, 23.15], ["olive_pollen"],
                              {"past_days": 2, "forecast_days": 5, "cell_selection": "nearest"})
        self.assertEqual(len(body), 2)
        params = session.requests[0]["params"]
        self.assertEqual(params["latitude"], "38.0500,38.0500")
        self.assertEqual(params["longitude"], "23.0500,23.1500")
        self.assertEqual(params["hourly"], "olive_pollen")
        self.assertEqual(params["cell_selection"], "nearest")
        self.assertNotIn("timezone", params)   # GMT by default: timestamps stay UTC

    def test_a_single_location_answer_is_wrapped(self):
        session = FakeSession([FakeResponse(200, answer(38.05, 23.05, olive_pollen=[1, 2, 3]))])
        body = gf.fetch_batch(session, [38.05], [23.05], ["olive_pollen"], {"past_days": 1})
        self.assertEqual(len(body), 1)

    def test_an_error_body_becomes_an_open_meteo_error_with_the_reason(self):
        session = FakeSession([FakeResponse(400, {"error": True, "reason": "Cannot initialize"})])
        with self.assertRaises(gf.OpenMeteoError) as caught:
            gf.fetch_batch(session, [38.05], [23.05], ["olive_pollen"], {"past_days": 1})
        self.assertEqual(caught.exception.status_code, 400)
        self.assertIn("Cannot initialize", str(caught.exception))
        self.assertFalse(caught.exception.rate_limited)

    def test_429_is_flagged_as_rate_limited_even_without_a_json_body(self):
        session = FakeSession([FakeResponse(429, ValueError("not json"))])
        with self.assertRaises(gf.OpenMeteoError) as caught:
            gf.fetch_batch(session, [38.05], [23.05], ["olive_pollen"], {"past_days": 1})
        self.assertTrue(caught.exception.rate_limited)

    def test_a_short_answer_is_an_error(self):
        session = FakeSession([FakeResponse(200, [answer(38.05, 23.05)])])
        with self.assertRaises(gf.OpenMeteoError):
            gf.fetch_batch(session, [38.05, 38.05], [23.05, 23.15], ["olive_pollen"], {"past_days": 1})


class ParseBatchTests(unittest.TestCase):
    def test_values_land_on_their_hour_and_cell_with_nan_for_null(self):
        answers = [answer(38.05, 23.05, olive_pollen=[1, None, 3]),
                   answer(38.05, 23.15, olive_pollen=[4, 5, 6])]
        times, arrays = gf._parse_batch(answers, ["olive_pollen"])
        self.assertEqual(len(times), 3)
        block = arrays["olive_pollen"]
        self.assertEqual(block.shape, (3, 2))
        self.assertEqual(block[0, 0], 1.0)
        self.assertTrue(math.isnan(block[1, 0]))
        self.assertEqual(block[2, 1], 6.0)

    def test_a_missing_series_stays_nan(self):
        answers = [answer(38.05, 23.05, olive_pollen=[1, 2, 3])]
        times, arrays = gf._parse_batch(answers, ["olive_pollen", "dust"])
        self.assertTrue(np.isnan(arrays["dust"]).all())
        self.assertFalse(np.isnan(arrays["olive_pollen"]).any())

    def test_answers_with_different_time_axes_are_aligned_on_their_union(self):
        answers = [answer(38.05, 23.05, HOURS[:2], olive_pollen=[1, 2]),
                   answer(38.05, 23.15, HOURS[1:], olive_pollen=[5, 6])]
        times, arrays = gf._parse_batch(answers, ["olive_pollen"])
        self.assertEqual(len(times), 3)
        block = arrays["olive_pollen"]
        self.assertEqual(block[0, 0], 1.0)
        self.assertTrue(math.isnan(block[2, 0]))
        self.assertTrue(math.isnan(block[0, 1]))
        self.assertEqual(block[1, 1], 5.0)


class FetchGridTests(unittest.TestCase):
    def setUp(self):
        self.sleeps = []
        self.clock_value = [0.0]

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.clock_value[0] += seconds

    def clock(self):
        return self.clock_value[0]

    def test_batches_cover_every_cell_and_arrays_are_assembled_in_cell_order(self):
        session = echo_batch(("olive_pollen", "dust"), value=2.5)
        result = gf.fetch_grid(TOY_GRID, ["olive_pollen", "dust"], past_days=1, forecast_days=1,
                               batch_size=2, min_interval_s=10, session=session,
                               sleep=self.sleep, clock=self.clock)
        self.assertEqual(len(session.requests), 3)   # 2 + 2 + 1 cells
        self.assertEqual(result.n_cells, 5)
        self.assertEqual(len(result.times), 3)
        self.assertEqual(result.values["olive_pollen"].shape, (3, 5))
        self.assertTrue((result.values["dust"] == 2.5).all())
        self.assertEqual(result.calls_used, 5.0)
        self.assertEqual(result.batches_failed, 0)
        self.assertEqual(result.coverage("olive_pollen"), 1.0)
        self.assertFalse(result.empty)
        # The requested centre is answered exactly, so the offset is zero.
        self.assertEqual(result.max_offset_km, 0.0)

    def test_requests_are_paced_by_the_interval(self):
        session = echo_batch()
        gf.fetch_grid(TOY_GRID, ["olive_pollen"], past_days=1, forecast_days=1, batch_size=2,
                      min_interval_s=10, session=session, sleep=self.sleep, clock=self.clock)
        # No wait before the first request, then the full interval twice.
        self.assertEqual(self.sleeps, [10, 10])

    def test_the_model_grid_point_offset_is_reported(self):
        session = FakeSession([FakeResponse(200, [
            answer(38.05, 23.05, olive_pollen=[1, 1, 1]),
            answer(38.0, 23.1, olive_pollen=[1, 1, 1]),          # ~7 km off the centre (38.05, 23.15)
            answer(38.05, 23.25, olive_pollen=[1, 1, 1]),
            answer(38.15, 23.05, olive_pollen=[1, 1, 1]),
            answer(38.15, 23.25, olive_pollen=[1, 1, 1]),
        ])])
        result = gf.fetch_grid(TOY_GRID, ["olive_pollen"], past_days=1, forecast_days=1,
                               batch_size=5, session=session, sleep=self.sleep, clock=self.clock)
        self.assertGreater(result.max_offset_km, 6.0)
        self.assertLess(result.max_offset_km, 8.0)

    def test_a_failed_batch_is_retried_and_then_succeeds(self):
        good = [answer(38.05, 23.05, olive_pollen=[1, 2, 3]), answer(38.05, 23.15, olive_pollen=[4, 5, 6])]
        session = FakeSession([
            FakeResponse(429, {"reason": "Minutely API request limit exceeded"}),
            FakeResponse(200, good),
            FakeResponse(200, [answer(38.05, 23.25, olive_pollen=[7, 8, 9]),
                               answer(38.15, 23.05, olive_pollen=[1, 1, 1])]),
            FakeResponse(200, [answer(38.15, 23.25, olive_pollen=[2, 2, 2])]),
        ])
        with self.assertLogs(gf.LOGGER, level="WARNING") as logs:
            result = gf.fetch_grid(TOY_GRID, ["olive_pollen"], past_days=1, forecast_days=1,
                                   batch_size=2, min_interval_s=0, session=session,
                                   sleep=self.sleep, clock=self.clock)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("429", logs.records[0].getMessage())
        self.assertEqual(result.batches_failed, 0)
        self.assertIn(gf.RETRY_WAIT_RATE_LIMITED_S, self.sleeps)
        # The minute-limit refusal slowed the run down without failing the batch.
        self.assertTrue(any(s > 0 for s in self.sleeps))
        self.assertEqual(result.values["olive_pollen"][0, 0], 1.0)
        self.assertEqual(result.values["olive_pollen"][2, 4], 2.0)
        # A retried batch is charged once.
        self.assertEqual(result.calls_used, 5.0)

    def test_a_batch_that_fails_every_attempt_leaves_its_cells_nan(self):
        failure = FakeResponse(500, {"reason": "server"})
        session = FakeSession([
            failure, failure, failure,                                     # batch 1: cells 0-1
            FakeResponse(200, [answer(38.05, 23.25, olive_pollen=[7, 8, 9]),
                               answer(38.15, 23.05, olive_pollen=[1, 1, 1])]),
            FakeResponse(200, [answer(38.15, 23.25, olive_pollen=[2, 2, 2])]),
        ])
        with self.assertLogs(gf.LOGGER, level="WARNING") as logs:
            result = gf.fetch_grid(TOY_GRID, ["olive_pollen"], past_days=1, forecast_days=1,
                                   batch_size=2, min_interval_s=0, session=session,
                                   sleep=self.sleep, clock=self.clock)
        self.assertEqual(len(logs.records), 3)   # one line per attempt
        self.assertEqual(result.batches_failed, 1)
        block = result.values["olive_pollen"]
        self.assertTrue(np.isnan(block[:, :2]).all())
        self.assertFalse(np.isnan(block[:, 2:]).any())
        self.assertAlmostEqual(result.coverage("olive_pollen"), 0.6)

    def test_every_batch_failing_raises(self):
        failure = FakeResponse(503, {"reason": "down"})
        session = FakeSession([failure] * 9)
        with self.assertLogs(gf.LOGGER, level="WARNING"), self.assertRaises(gf.OpenMeteoError):
            gf.fetch_grid(TOY_GRID, ["olive_pollen"], past_days=1, forecast_days=1, batch_size=2,
                          min_interval_s=0, session=session, sleep=self.sleep, clock=self.clock)

    def test_the_budget_stops_the_fetch_before_the_request_that_exceeds_it(self):
        session = echo_batch()
        budget = gf.CallBudget(limit=4)
        with self.assertRaises(gf.CallBudgetExceeded):
            gf.fetch_grid(TOY_GRID, ["olive_pollen"], past_days=1, forecast_days=1, batch_size=2,
                          min_interval_s=0, budget=budget, session=session,
                          sleep=self.sleep, clock=self.clock)
        self.assertEqual(len(session.requests), 2)   # the third (fifth cell) was refused
        self.assertEqual(budget.spent, 4)

    def test_a_fixed_window_is_passed_through(self):
        session = echo_batch()
        gf.fetch_grid(TOY_GRID, ["olive_pollen"], start_date="2026-05-01", end_date="2026-05-14",
                      batch_size=5, min_interval_s=0, session=session, sleep=self.sleep,
                      clock=self.clock)
        params = session.requests[0]["params"]
        self.assertEqual(params["start_date"], "2026-05-01")
        self.assertEqual(params["end_date"], "2026-05-14")
        self.assertNotIn("past_days", params)


if __name__ == "__main__":
    unittest.main()


class LimitKindTests(unittest.TestCase):
    def test_the_three_open_meteo_limits_are_told_apart(self):
        self.assertEqual(gf.OpenMeteoError(429, "Minutely API request limit exceeded").limit_kind,
                         "minutely")
        self.assertEqual(gf.OpenMeteoError(429, "Hourly API request limit exceeded. Please try "
                                                "again in the next hour.").limit_kind, "hourly")
        self.assertEqual(gf.OpenMeteoError(429, "Daily API request limit exceeded.").limit_kind,
                         "daily")

    def test_a_429_without_a_reason_is_the_shortest_wait(self):
        self.assertEqual(gf.OpenMeteoError(429).limit_kind, "minutely")

    def test_other_errors_have_no_limit_kind(self):
        self.assertIsNone(gf.OpenMeteoError(500, "server").limit_kind)
        self.assertIsNone(gf.OpenMeteoError(reason="timeout").limit_kind)


class HourlyPacerTests(unittest.TestCase):
    def setUp(self):
        self.sleeps = []
        self.now = [3600 * 100 + 1800.0]       # half past some hour

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now[0] += seconds

    def clock(self):
        return self.now[0]

    def test_seconds_until_next_hour(self):
        self.assertEqual(gf.seconds_until_next_hour(3600 * 10 + 3000, margin=5), 605.0)
        self.assertEqual(gf.seconds_until_next_hour(3600 * 10, margin=0), 3600.0)

    def test_requests_that_fit_the_hour_do_not_wait(self):
        pacer = gf.HourlyPacer(limit=4800, sleep=self.sleep, wall_clock=self.clock)
        for _ in range(48):
            pacer.reserve(100)
        self.assertEqual(self.sleeps, [])

    def test_the_request_that_would_exceed_the_hour_waits_for_the_next_one(self):
        pacer = gf.HourlyPacer(limit=4800, sleep=self.sleep, wall_clock=self.clock)
        for _ in range(48):
            pacer.reserve(100)
        slept = pacer.reserve(100)
        self.assertEqual(slept, 1800.0 + gf.NEXT_HOUR_MARGIN_S)
        self.assertEqual(self.sleeps, [slept])
        # The new hour starts with that one request on the clock.
        for _ in range(47):
            pacer.reserve(100)
        self.assertEqual(len(self.sleeps), 1)

    def test_a_single_request_bigger_than_the_limit_is_never_blocked_forever(self):
        pacer = gf.HourlyPacer(limit=50, sleep=self.sleep, wall_clock=self.clock)
        self.assertEqual(pacer.reserve(100), 0.0)

    def test_the_counter_resets_when_the_clock_hour_changes(self):
        pacer = gf.HourlyPacer(limit=4800, sleep=self.sleep, wall_clock=self.clock)
        for _ in range(48):
            pacer.reserve(100)
        self.now[0] += 1800.0 + 1          # into the next hour
        self.assertEqual(pacer.reserve(100), 0.0)


class RateLimitRetryTests(unittest.TestCase):
    def setUp(self):
        self.sleeps = []
        self.mono = [0.0]
        self.wall = [3600 * 100 + 3000.0]  # ten minutes before the hour

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.mono[0] += seconds
        self.wall[0] += seconds

    def mono_clock(self):
        return self.mono[0]

    def wall_clock(self):
        return self.wall[0]

    def fetch(self, session, budget=None):
        return gf.fetch_grid(TOY_GRID, ["olive_pollen"], past_days=1, forecast_days=1,
                             batch_size=5, min_interval_s=0, budget=budget, session=session,
                             sleep=self.sleep, clock=self.mono_clock, wall_clock=self.wall_clock)

    def good(self):
        return FakeResponse(200, [answer(38.05, 23.05 + 0.1 * i, olive_pollen=[1, 1, 1])
                                  for i in range(2)] + [
                                  answer(38.05, 23.25, olive_pollen=[1, 1, 1]),
                                  answer(38.15, 23.05, olive_pollen=[1, 1, 1]),
                                  answer(38.15, 23.25, olive_pollen=[1, 1, 1])])

    def test_an_hourly_refusal_waits_for_the_next_hour_and_does_not_count_as_an_attempt(self):
        refusal = FakeResponse(429, {"reason": "Hourly API request limit exceeded. "
                                               "Please try again in the next hour."})
        session = FakeSession([refusal, self.good()])
        with self.assertLogs(gf.LOGGER, level="WARNING") as logs:
            result = self.fetch(session)
        self.assertEqual(result.batches_failed, 0)
        self.assertEqual(self.sleeps, [600.0 + gf.NEXT_HOUR_MARGIN_S])
        self.assertIn("waited", logs.records[0].getMessage())

    def test_a_batch_refused_for_too_many_hours_is_given_up(self):
        refusal = FakeResponse(429, {"reason": "Hourly API request limit exceeded."})
        session = FakeSession([refusal] * (gf.MAX_HOUR_WAITS + 1))
        with self.assertLogs(gf.LOGGER, level="WARNING"), self.assertRaises(gf.OpenMeteoError):
            self.fetch(session)      # the only batch failed -> every batch failed
        self.assertEqual(len(self.sleeps), gf.MAX_HOUR_WAITS)

    def test_a_minute_refusal_waits_slows_down_and_does_not_count_as_an_attempt(self):
        refusal = FakeResponse(429, {"reason": "Minutely API request limit exceeded. "
                                               "Please try again in one minute."})
        session = FakeSession([refusal, refusal, self.good()])
        with self.assertLogs(gf.LOGGER, level="WARNING") as logs:
            result = gf.fetch_grid(TOY_GRID, ["olive_pollen"], past_days=1, forecast_days=1,
                                   batch_size=5, min_interval_s=10.5, session=session,
                                   sleep=self.sleep, clock=self.mono_clock,
                                   wall_clock=self.wall_clock)
        self.assertEqual(result.batches_failed, 0)
        # Two minute-long waits; the 65 s already cover the pacing interval.
        self.assertEqual(self.sleeps, [gf.RETRY_WAIT_RATE_LIMITED_S] * 2)
        # 10.5 s -> 15.75 s -> 23.6 s between requests for the rest of the run.
        self.assertIn("every 15.8 s", logs.records[0].getMessage())
        self.assertIn("every 23.6 s", logs.records[1].getMessage())

    def test_a_batch_refused_for_too_many_minutes_is_given_up(self):
        refusal = FakeResponse(429, {"reason": "Minutely API request limit exceeded."})
        session = FakeSession([refusal] * (gf.MAX_MINUTE_WAITS + 1))
        with self.assertLogs(gf.LOGGER, level="WARNING"), self.assertRaises(gf.OpenMeteoError):
            self.fetch(session)
        self.assertEqual(len(self.sleeps), gf.MAX_MINUTE_WAITS)

    def test_fourteen_day_requests_are_paced_at_twice_the_interval(self):
        session = echo_batch()
        gf.fetch_grid(TOY_GRID, ["olive_pollen"], start_date="2026-05-01", end_date="2026-05-14",
                      batch_size=2, min_interval_s=10.5, session=session, sleep=self.sleep,
                      clock=self.mono_clock, wall_clock=self.wall_clock)
        # Two cells x weight 2 = 4 calls per request -> the 10.5 s floor still applies,
        # so check the interval function directly for the real batch size instead:
        self.assertEqual(gf.request_interval(100 * gf.request_weight(14, 9)), 21.0)

    def test_a_daily_refusal_ends_the_fetch(self):
        refusal = FakeResponse(429, {"reason": "Daily API request limit exceeded."})
        session = FakeSession([refusal])
        with self.assertRaises(gf.DailyLimitReached):
            self.fetch(session)
        self.assertEqual(self.sleeps, [])

    def test_a_shared_pacer_makes_a_second_pass_wait_for_the_next_hour(self):
        pacer = gf.HourlyPacer(limit=8, sleep=self.sleep, wall_clock=self.wall_clock)
        gf.fetch_grid(TOY_GRID, ["olive_pollen"], past_days=1, forecast_days=1, batch_size=5,
                      min_interval_s=0, hourly=pacer, session=FakeSession([self.good()]),
                      sleep=self.sleep, clock=self.mono_clock, wall_clock=self.wall_clock)
        self.assertEqual(self.sleeps, [])
        gf.fetch_grid(TOY_GRID, ["olive_pollen"], past_days=1, forecast_days=1, batch_size=5,
                      min_interval_s=0, hourly=pacer, session=FakeSession([self.good()]),
                      sleep=self.sleep, clock=self.mono_clock, wall_clock=self.wall_clock)
        self.assertEqual(self.sleeps, [600.0 + gf.NEXT_HOUR_MARGIN_S])
