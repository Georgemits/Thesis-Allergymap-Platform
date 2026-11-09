"""Unit tests for the station fetcher (OpenAQ provider).

Every test is offline: OpenAQ is replaced by a fake session answering from
canned v3 response bodies, and the pacing sleeps are recorded rather than
slept.
"""

import logging
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests  # noqa: E402

import grid_fetcher as gf  # noqa: E402
import station_fetcher as sf  # noqa: E402

UTC = timezone.utc

#: A 2 x 3 grid with five sampled cells (one gap at row 1, col 1), as in the grid tests.
TOY_GRID = {
    "grid_id": "toy",
    "cell_size_deg": 0.1,
    "lat_min": 38.0,
    "lon_min": 23.0,
    "n_lat": 2,
    "n_lon": 3,
    "cells": [[0, 0, 1], [0, 1, 1], [0, 2, 0], [1, 0, 1], [1, 2, 0]],
}


def location(loc_id=2162, name="Αγ. Παρασκευή", lat=38.01, lon=23.29, sensors=None, **extra):
    """One ``/locations`` result as OpenAQ v3 returns it."""
    if sensors is None:
        sensors = [(4431, "pm10"), (4432, "pm25"), (4433, "no2")]
    raw = {
        "id": loc_id,
        "name": name,
        "locality": "Athens",
        "country": {"id": 86, "code": "GR", "name": "Greece"},
        "owner": {"id": 4, "name": "Unknown Governmental Organization"},
        "provider": {"id": 2, "name": "EEA"},
        "isMonitor": True,
        "coordinates": {"latitude": lat, "longitude": lon},
        "sensors": [{"id": sensor_id, "name": f"{param} µg/m³",
                     "parameter": {"id": 1, "name": param, "units": "µg/m³", "displayName": param}}
                    for sensor_id, param in sensors],
        "datetimeFirst": {"utc": "2016-11-26T23:00:00Z", "local": "2016-11-27T01:00:00+02:00"},
        "datetimeLast": {"utc": "2026-11-09T12:00:00Z", "local": "2026-11-09T14:00:00+02:00"},
    }
    raw.update(extra)
    return raw


def latest_item(sensor_id, value, stamp="2026-11-09T13:00:00Z"):
    """One ``/locations/{id}/latest`` result."""
    return {"datetime": {"utc": stamp, "local": "2026-11-09T15:00:00+02:00"}, "value": value,
            "coordinates": {"latitude": 38.01, "longitude": 23.29}, "sensorsId": sensor_id,
            "locationsId": 2162}


def hour_item(start="2026-11-09T12:00:00Z", value=31.0, coverage=100):
    """One ``/sensors/{id}/hours`` result."""
    begin = sf.parse_time(start)
    item = {
        "value": value,
        "parameter": {"id": 1, "name": "pm10", "units": "µg/m³"},
        "period": {"label": "1hour", "interval": "01:00:00",
                   "datetimeFrom": {"utc": sf.iso_utc(begin), "local": "x"},
                   "datetimeTo": {"utc": sf.iso_utc(begin + timedelta(hours=1)), "local": "x"}},
        "summary": {"min": value, "max": value, "avg": value},
    }
    if coverage is not None:
        item["coverage"] = {"expectedCount": 1, "observedCount": 1, "percentComplete": coverage}
    return item


def page(results, found=None):
    """A list endpoint body."""
    return {"meta": {"name": "openaq-api", "page": 1, "limit": 1000,
                     "found": len(results) if found is None else found},
            "results": results}


class FakeResponse:
    def __init__(self, status_code, body, headers=None, text=None):
        self.status_code = status_code
        self._body = body
        self.ok = 200 <= status_code < 300
        self.headers = headers or {}
        self.text = text if text is not None else (body if isinstance(body, str) else "")

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        if isinstance(self._body, str):
            raise ValueError("not json")
        return self._body


class FakeSession:
    """Answers `.get` from a queue of responses, recording every request."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.requests.append({"url": url, "params": params, "headers": headers, "timeout": timeout})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def provider(session, **kwargs):
    """An OpenAQ provider with fake time."""
    kwargs.setdefault("grid", TOY_GRID)
    kwargs.setdefault("sleep", lambda s: None)
    kwargs.setdefault("clock", lambda: 0.0)
    kwargs.setdefault("wall_clock", lambda: 1_000_000.0)
    return sf.OpenAQProvider("test-key", session=session, **kwargs)


class TimeHelperTests(unittest.TestCase):
    def test_z_and_offset_strings_become_aware_utc(self):
        self.assertEqual(sf.parse_time("2026-11-09T12:00:00Z"), datetime(2026, 11, 9, 12, tzinfo=UTC))
        self.assertEqual(sf.parse_time("2026-11-09T14:00:00+02:00"), datetime(2026, 11, 9, 12, tzinfo=UTC))
        self.assertEqual(sf.parse_time("2026-11-09T12:00:00"), datetime(2026, 11, 9, 12, tzinfo=UTC))

    def test_iso_utc_round_trips(self):
        stamp = datetime(2026, 11, 9, 12, 30, tzinfo=timezone(timedelta(hours=2)))
        self.assertEqual(sf.iso_utc(stamp), "2026-11-09T10:30:00Z")

    def test_floor_hour(self):
        self.assertEqual(sf.floor_hour(datetime(2026, 11, 9, 12, 59, 59, tzinfo=UTC)),
                         datetime(2026, 11, 9, 12, tzinfo=UTC))

    def test_observation_hour_subtracts_an_hour_for_end_labels(self):
        label = datetime(2026, 11, 9, 13, tzinfo=UTC)
        self.assertEqual(sf.observation_hour(label, period_end=True), datetime(2026, 11, 9, 12, tzinfo=UTC))
        self.assertEqual(sf.observation_hour(label, period_end=False), label)
        self.assertTrue(sf.LATEST_IS_PERIOD_END)


class ValidValueTests(unittest.TestCase):
    def test_numbers_in_range_are_floats(self):
        self.assertEqual(sf.valid_value(31), 31.0)
        self.assertEqual(sf.valid_value(0), 0.0)
        self.assertEqual(sf.valid_value(1999.9), 1999.9)

    def test_sentinels_and_non_numbers_are_dropped(self):
        for bad in (-1, -999.0, 2000, 2000.0, 9999, float("nan"), float("inf"), None, "31", True, [31]):
            with self.subTest(bad=bad):
                self.assertIsNone(sf.valid_value(bad))


class CellForTests(unittest.TestCase):
    def test_toy_grid(self):
        self.assertEqual(sf.cell_for(38.01, 23.29, TOY_GRID), 2)
        self.assertEqual(sf.cell_for(38.19, 23.01, TOY_GRID), 3)
        self.assertIsNone(sf.cell_for(38.15, 23.15, TOY_GRID))   # the gap
        self.assertIsNone(sf.cell_for(30.0, 23.0, TOY_GRID))     # outside

    def test_without_a_grid_or_coordinates(self):
        self.assertIsNone(sf.cell_for(38.01, 23.29, None))
        self.assertIsNone(sf.cell_for(None, 23.29, TOY_GRID))

    def test_the_shipped_grid_places_the_athens_stations_and_not_libya(self):
        grid = gf.load_grid(gf.DEFAULT_GRID_PATH)
        index = sf.cell_for(37.995, 23.819, grid)          # Αγ. Παρασκευή
        self.assertIsNotNone(index)
        row, col, land = grid["cells"][index]
        self.assertEqual(land, 1)
        centre = gf.cell_centres(grid)[index]
        self.assertAlmostEqual(centre[0], 38.0, places=6)
        self.assertAlmostEqual(centre[1], 23.8, places=6)
        self.assertIsNotNone(sf.cell_for(40.64, 22.94, grid))   # Thessaloniki
        self.assertIsNone(sf.cell_for(32.0, 23.0, grid))        # Libya


class NormaliseLocationTests(unittest.TestCase):
    def test_maps_the_fields_and_keeps_only_pm_sensors(self):
        doc = sf.normalise_location(location(), TOY_GRID)
        self.assertEqual(doc["_id"], "openaq:2162")
        self.assertEqual(doc["provider"], "openaq")
        self.assertEqual(doc["provider_id"], 2162)
        self.assertEqual(doc["name"], "Αγ. Παρασκευή")
        self.assertEqual(doc["network"], sf.NETWORK_OPENAQ)
        self.assertEqual(doc["country"], "GR")
        self.assertEqual((doc["lat"], doc["lon"]), (38.01, 23.29))
        self.assertEqual(doc["location"], {"type": "Point", "coordinates": [23.29, 38.01]})
        self.assertIsNone(doc["elevation_m"])
        self.assertEqual(doc["sensors"], [{"sensor_id": 4431, "variable": "pm10", "units": "µg/m³"},
                                          {"sensor_id": 4432, "variable": "pm2_5", "units": "µg/m³"}])
        self.assertEqual(doc["variables"], ["pm10", "pm2_5"])
        self.assertEqual(doc["grid"], {"grid_id": "toy", "cell_index": 2})
        self.assertTrue(doc["is_monitor"])
        self.assertEqual(doc["first_seen"], datetime(2016, 11, 26, 23, tzinfo=UTC))
        self.assertEqual(doc["last_seen"], datetime(2026, 11, 9, 12, tzinfo=UTC))
        self.assertEqual(doc["owner"], "Unknown Governmental Organization")
        self.assertNotIn("updated_at", doc)

    def test_only_the_wanted_variables_are_kept(self):
        doc = sf.normalise_location(location(), TOY_GRID, variables=("pm10",))
        self.assertEqual(doc["variables"], ["pm10"])
        self.assertEqual(len(doc["sensors"]), 1)

    def test_locations_without_coordinates_or_pm_sensors_are_dropped(self):
        self.assertIsNone(sf.normalise_location(location(coordinates=None), TOY_GRID))
        self.assertIsNone(sf.normalise_location(location(sensors=[(9, "no2"), (10, "o3")]), TOY_GRID))
        self.assertIsNone(sf.normalise_location(location(sensors=[]), TOY_GRID))

    def test_a_station_outside_the_grid_or_without_a_grid_has_no_cell(self):
        self.assertIsNone(sf.normalise_location(location(lat=30.0), TOY_GRID)["grid"])
        self.assertIsNone(sf.normalise_location(location(), None)["grid"])

    def test_missing_optional_fields_are_tolerated(self):
        raw = location()
        del raw["datetimeFirst"], raw["datetimeLast"], raw["owner"], raw["name"]
        doc = sf.normalise_location(raw, TOY_GRID)
        self.assertIsNone(doc["first_seen"])
        self.assertIsNone(doc["last_seen"])
        self.assertIsNone(doc["owner"])
        self.assertEqual(doc["name"], "OpenAQ location 2162")


class NormaliseLatestTests(unittest.TestCase):
    def setUp(self):
        self.station = sf.normalise_location(location(), TOY_GRID)

    def test_sensor_ids_become_variables_and_the_hour_is_the_period_start(self):
        rows = list(sf.normalise_latest([latest_item(4431, 31.0), latest_item(4432, 17.5)], self.station))
        hour = datetime(2026, 11, 9, 12, tzinfo=UTC)      # labelled 13:00 = end of 12:00-13:00
        self.assertEqual(rows, [(hour, "pm10", 31.0), (hour, "pm2_5", 17.5)])

    def test_unknown_sensors_and_invalid_values_are_skipped(self):
        rows = list(sf.normalise_latest([latest_item(4433, 20.0), latest_item(4431, -1.0),
                                         latest_item(4431, 2500), latest_item(4432, None),
                                         {"sensorsId": 4431, "value": 5.0}], self.station))
        self.assertEqual(rows, [])


class NormaliseHoursTests(unittest.TestCase):
    def test_period_start_floored_to_the_hour(self):
        rows = list(sf.normalise_hours([hour_item("2026-11-09T12:00:00Z", 31.0),
                                        hour_item("2026-11-09T13:00:00Z", 28.25)], "pm10"))
        self.assertEqual(rows, [(datetime(2026, 11, 9, 12, tzinfo=UTC), "pm10", 31.0),
                                (datetime(2026, 11, 9, 13, tzinfo=UTC), "pm10", 28.25)])

    def test_low_coverage_is_dropped_only_when_stated(self):
        rows = list(sf.normalise_hours([hour_item(value=1.0, coverage=49.9),
                                        hour_item(value=2.0, coverage=50),
                                        hour_item(value=3.0, coverage=None)], "pm10"))
        self.assertEqual([value for _, _, value in rows], [2.0, 3.0])

    def test_invalid_values_and_rows_without_a_period_are_skipped(self):
        rows = list(sf.normalise_hours([hour_item(value=-999), hour_item(value=2000.0),
                                        {"value": 5.0, "period": {}}, {"value": 5.0}], "pm10"))
        self.assertEqual(rows, [])


class ErrorTests(unittest.TestCase):
    def test_classification(self):
        self.assertTrue(sf.OpenAQError(429, "slow down").rate_limited)
        self.assertTrue(sf.OpenAQError(429).retryable)
        self.assertTrue(sf.OpenAQError(503).retryable)
        self.assertTrue(sf.OpenAQError(reason="ConnectionError: reset").retryable)
        self.assertFalse(sf.OpenAQError(422, "bad param").retryable)
        self.assertFalse(sf.OpenAQError(401).retryable)
        self.assertTrue(sf.OpenAQError(401).auth_failed)
        self.assertTrue(sf.OpenAQError(403).auth_failed)
        self.assertFalse(sf.OpenAQError(404).auth_failed)
        self.assertEqual(str(sf.OpenAQError(422, "bad param")), "HTTP 422: bad param")
        self.assertEqual(str(sf.OpenAQError()), "request failed")

    def test_a_fastapi_validation_body_is_distilled_and_kept(self):
        body = {"detail": [{"type": "extra_forbidden", "loc": ["query", "datetime_from"],
                            "msg": "Extra inputs are not permitted", "input": "2026-01-01T00:00:00Z"}]}
        error = sf._parse_error(FakeResponse(422, body, text='{"detail": [...]}'))
        self.assertEqual(error.status_code, 422)
        self.assertEqual(error.reason, "query.datetime_from: Extra inputs are not permitted")
        self.assertEqual(error.body, '{"detail": [...]}')

    def test_string_details_and_non_json_bodies(self):
        self.assertEqual(sf._parse_error(FakeResponse(401, {"detail": "Invalid API key"})).reason,
                         "Invalid API key")
        self.assertEqual(sf._parse_error(FakeResponse(429, {"message": "Too Many Requests"})).reason,
                         "Too Many Requests")
        error = sf._parse_error(FakeResponse(502, "<html>Bad Gateway</html>"))
        self.assertEqual(error.reason, "<html>Bad Gateway</html>")

    def test_the_key_is_redacted_from_error_text(self):
        response = FakeResponse(401, {"detail": "key sekrit refused"}, text="key sekrit refused")
        error = sf._parse_error(response, secrets=("sekrit",))
        self.assertNotIn("sekrit", error.reason)
        self.assertNotIn("sekrit", error.body)


class ProviderConstructionTests(unittest.TestCase):
    def test_a_key_is_required(self):
        with self.assertRaises(ValueError):
            sf.OpenAQProvider("")

    def test_unknown_variables_are_refused(self):
        with self.assertRaises(ValueError):
            sf.OpenAQProvider("k", variables=("pm10", "ozone"))

    def test_make_provider(self):
        self.assertIsInstance(sf.make_provider("openaq", "k", session=FakeSession([])), sf.OpenAQProvider)
        self.assertIsInstance(sf.make_provider("noa", ""), sf.NoaProvider)
        with self.assertRaises(ValueError):
            sf.make_provider("meteo_gr", "k")

    def test_the_noa_stub_raises_not_implemented(self):
        noa = sf.NoaProvider()
        self.assertEqual(noa.name, "noa")
        for call in (noa.list_stations, lambda: noa.fetch_latest({}),
                     lambda: list(noa.fetch_hours({}, None, None))):
            with self.assertRaises(NotImplementedError) as caught:
                call()
            self.assertIn("NOA station feed not available yet", str(caught.exception))


class ListStationsTests(unittest.TestCase):
    def test_query_header_and_normalisation(self):
        session = FakeSession([FakeResponse(200, page([location(), location(loc_id=7, lat=30.0)]))])
        stations = provider(session).list_stations()
        self.assertEqual([s["_id"] for s in stations], ["openaq:2162", "openaq:7"])
        self.assertEqual(stations[0]["grid"]["cell_index"], 2)
        self.assertIsNone(stations[1]["grid"])
        request = session.requests[0]
        self.assertEqual(request["url"], "https://api.openaq.org/v3/locations")
        self.assertEqual(request["headers"], {"X-API-Key": "test-key"})
        self.assertEqual(request["params"], {"iso": "GR", "parameters_id": "1,2", "monitor": "true",
                                             "limit": 1000, "page": 1})
        self.assertEqual(request["timeout"], sf.REQUEST_TIMEOUT_S)

    def test_pages_are_followed_until_a_short_one(self):
        session = FakeSession([
            FakeResponse(200, page([location(loc_id=1), location(loc_id=2)], found=3)),
            FakeResponse(200, page([location(loc_id=3)], found=3)),
        ])
        with mock.patch.object(sf, "LOCATIONS_PAGE_LIMIT", 2):
            stations = provider(session).list_stations()
        self.assertEqual([s["provider_id"] for s in stations], [1, 2, 3])
        self.assertEqual([r["params"]["page"] for r in session.requests], [1, 2])

    def test_only_the_configured_parameters_are_asked_for(self):
        session = FakeSession([FakeResponse(200, page([location()]))])
        stations = provider(session, variables=("pm2_5",)).list_stations()
        self.assertEqual(session.requests[0]["params"]["parameters_id"], "2")
        self.assertEqual(stations[0]["variables"], ["pm2_5"])


class FetchLatestTests(unittest.TestCase):
    def test_rows_for_the_station_sensors(self):
        station = sf.normalise_location(location(), TOY_GRID)
        session = FakeSession([FakeResponse(200, page([latest_item(4431, 31.0), latest_item(4432, 17.5)]))])
        rows = provider(session).fetch_latest(station)
        self.assertEqual(session.requests[0]["url"], "https://api.openaq.org/v3/locations/2162/latest")
        self.assertEqual(rows, [(datetime(2026, 11, 9, 12, tzinfo=UTC), "pm10", 31.0),
                                (datetime(2026, 11, 9, 12, tzinfo=UTC), "pm2_5", 17.5)])


class FetchHoursTests(unittest.TestCase):
    def setUp(self):
        self.station = sf.normalise_location(location(), TOY_GRID)
        self.start = datetime(2026, 11, 7, 12, tzinfo=UTC)
        self.end = datetime(2026, 11, 9, 12, 20, tzinfo=UTC)

    def test_one_request_per_sensor_with_the_datetime_bounds(self):
        session = FakeSession([
            FakeResponse(200, page([hour_item("2026-11-09T11:00:00Z", 30.0)])),    # pm10 sensor 4431
            FakeResponse(200, page([hour_item("2026-11-09T11:00:00Z", 10.0)])),    # pm2_5 sensor 4432
        ])
        rows = list(provider(session).fetch_hours(self.station, self.start, self.end))
        self.assertEqual([r["url"] for r in session.requests],
                         ["https://api.openaq.org/v3/sensors/4431/hours",
                          "https://api.openaq.org/v3/sensors/4432/hours"])
        params = session.requests[0]["params"]
        self.assertEqual(params[sf.DATETIME_FROM_PARAM], "2026-11-07T12:00:00Z")
        self.assertEqual(params[sf.DATETIME_TO_PARAM], "2026-11-09T12:20:00Z")
        self.assertEqual(params["limit"], sf.HOURS_PAGE_LIMIT)
        self.assertEqual(params["page"], 1)
        self.assertEqual(rows, [(datetime(2026, 11, 9, 11, tzinfo=UTC), "pm10", 30.0),
                                (datetime(2026, 11, 9, 11, tzinfo=UTC), "pm2_5", 10.0)])

    def test_pages_are_followed_per_sensor(self):
        session = FakeSession([
            FakeResponse(200, page([hour_item("2026-11-09T10:00:00Z"), hour_item("2026-11-09T11:00:00Z")])),
            FakeResponse(200, page([hour_item("2026-11-09T12:00:00Z")])),
            FakeResponse(200, page([])),
        ])
        station = sf.normalise_location(location(sensors=[(4431, "pm10")]), TOY_GRID)
        with mock.patch.object(sf, "HOURS_PAGE_LIMIT", 2):
            rows = list(provider(session).fetch_hours(station, self.start, self.end))
        self.assertEqual(len(rows), 3)
        self.assertEqual([r["params"]["page"] for r in session.requests], [1, 2])


class PacingAndRetryTests(unittest.TestCase):
    def setUp(self):
        self.sleeps = []
        self.mono = [0.0]
        self.wall = [3600 * 100 + 3000.0]      # ten minutes before the hour

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.mono[0] += seconds
        self.wall[0] += seconds

    def mono_clock(self):
        return self.mono[0]

    def wall_clock(self):
        return self.wall[0]

    def provider(self, session, **kwargs):
        return provider(session, sleep=self.sleep, clock=self.mono_clock, wall_clock=self.wall_clock,
                        **kwargs)

    def station(self):
        return sf.normalise_location(location(sensors=[(4431, "pm10")]), TOY_GRID)

    def test_requests_are_spaced_by_the_interval(self):
        session = FakeSession([FakeResponse(200, page([location(loc_id=i)])) for i in range(3)])
        prov = self.provider(session, min_interval_s=1.2)
        for _ in range(3):
            prov.fetch_latest(self.station())
        # No wait before the first request, then the full interval twice.
        self.assertEqual(self.sleeps, [1.2, 1.2])
        self.assertEqual(prov.requests_made, 3)

    def test_the_default_interval_keeps_under_fifty_a_minute(self):
        self.assertGreaterEqual(sf.MIN_REQUEST_INTERVAL_S, 60 / 50)

    def test_a_429_is_waited_out_for_a_minute_and_retried(self):
        session = FakeSession([FakeResponse(429, {"detail": "Too Many Requests"}),
                               FakeResponse(200, page([latest_item(4431, 31.0)]))])
        with self.assertLogs(sf.LOGGER, level="WARNING") as logs:
            rows = self.provider(session, min_interval_s=0).fetch_latest(self.station())
        self.assertEqual(len(rows), 1)
        self.assertEqual(self.sleeps, [sf.RETRY_WAIT_RATE_LIMITED_S])
        self.assertIn("429", logs.records[0].getMessage())
        self.assertIn("attempt 1/3", logs.records[0].getMessage())

    def test_a_5xx_is_retried_with_a_short_pause_and_gives_up_after_three_attempts(self):
        failure = FakeResponse(503, {"detail": "unavailable"})
        session = FakeSession([failure, failure, failure])
        with self.assertLogs(sf.LOGGER, level="WARNING") as logs, self.assertRaises(sf.OpenAQError) as caught:
            self.provider(session, min_interval_s=0).fetch_latest(self.station())
        self.assertEqual(caught.exception.status_code, 503)
        self.assertEqual(self.sleeps, [sf.RETRY_WAIT_OTHER_S] * 2)
        self.assertEqual(len(logs.records), 2)       # the third failure is raised, not logged
        self.assertEqual(len(session.requests), 3)

    def test_a_transport_failure_is_retried(self):
        session = FakeSession([requests.ConnectionError("reset"),
                               FakeResponse(200, page([latest_item(4431, 31.0)]))])
        with self.assertLogs(sf.LOGGER, level="WARNING"):
            rows = self.provider(session, min_interval_s=0).fetch_latest(self.station())
        self.assertEqual(len(rows), 1)
        self.assertEqual(self.sleeps, [sf.RETRY_WAIT_OTHER_S])

    def test_other_4xx_are_raised_at_once_with_the_body(self):
        body = {"detail": [{"loc": ["query", "datetime_from"], "msg": "Extra inputs are not permitted"}]}
        session = FakeSession([FakeResponse(422, body, text='{"detail": "raw"}')])
        with self.assertRaises(sf.OpenAQError) as caught:
            list(self.provider(session).fetch_hours(self.station(), datetime(2026, 11, 8, tzinfo=UTC),
                                                    datetime(2026, 11, 9, tzinfo=UTC)))
        self.assertEqual(caught.exception.status_code, 422)
        self.assertIn("datetime_from", caught.exception.reason)
        self.assertEqual(caught.exception.body, '{"detail": "raw"}')
        self.assertEqual(self.sleeps, [])
        self.assertEqual(len(session.requests), 1)

    def test_a_bad_key_is_raised_at_once(self):
        session = FakeSession([FakeResponse(401, {"detail": "Invalid API key"})])
        with self.assertRaises(sf.OpenAQError) as caught:
            self.provider(session).list_stations()
        self.assertTrue(caught.exception.auth_failed)
        self.assertEqual(len(session.requests), 1)

    def test_rate_limit_headers_are_logged_at_debug(self):
        headers = {"x-ratelimit-limit": "60", "x-ratelimit-remaining": "57",
                   "x-ratelimit-used": "3", "x-ratelimit-reset": "41"}
        session = FakeSession([FakeResponse(200, page([latest_item(4431, 31.0)]), headers=headers)])
        with self.assertLogs(sf.LOGGER, level="DEBUG") as logs:
            self.provider(session).fetch_latest(self.station())
        debug = [r.getMessage() for r in logs.records if r.levelno == logging.DEBUG]
        self.assertTrue(any("57 remaining of 60" in message for message in debug))

    def test_the_hourly_ceiling_waits_for_the_next_clock_hour(self):
        session = FakeSession([FakeResponse(200, page([latest_item(4431, 31.0)])) for _ in range(3)])
        prov = self.provider(session, min_interval_s=0, hourly_limit=2)
        for _ in range(3):
            prov.fetch_latest(self.station())
        # The third request did not fit the hour: slept until just past it.
        self.assertEqual(self.sleeps, [600.0 + gf.NEXT_HOUR_MARGIN_S])

    def test_a_non_json_success_body_is_an_error(self):
        session = FakeSession([FakeResponse(200, "<html>")])
        with self.assertRaises(sf.OpenAQError) as caught:
            self.provider(session).list_stations()
        self.assertEqual(caught.exception.status_code, 200)
        self.assertIn("not JSON", caught.exception.reason)


class ApiKeyTests(unittest.TestCase):
    def test_the_key_comes_from_the_environment(self):
        with mock.patch.dict("os.environ", {"OPENAQ_API_KEY": " abc "}), \
             mock.patch.object(sf, "load_dotenv", None):
            self.assertEqual(sf.load_api_key(), "abc")

    def test_missing_key_is_an_empty_string(self):
        env = {k: v for k, v in __import__("os").environ.items() if k != "OPENAQ_API_KEY"}
        with mock.patch.dict("os.environ", env, clear=True), mock.patch.object(sf, "load_dotenv", None):
            self.assertEqual(sf.load_api_key(), "")


if __name__ == "__main__":
    unittest.main()
