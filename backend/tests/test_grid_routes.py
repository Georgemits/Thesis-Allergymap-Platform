"""Route-level tests for the Greece-wide grid endpoints, /api/env/grid (mongomock).

The frames are seeded the way data_collection/grid_store.py writes them: one
document per (variable, hour or day) holding a zlib-compressed little-endian
float32 array with one value per grid cell, NaN where the model had none.
"""

import json
import sys
import unittest
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
from bson.binary import Binary

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from pymongo.errors import DuplicateKeyError  # noqa: E402

from support import make_app, requires_mongomock  # noqa: E402

from app.routes.grid import clear_grid_cache  # noqa: E402
from app.services import grid_frames as gf  # noqa: E402

#: The collector's committed grid: present in a repository checkout, absent in
#: the backend Docker image (backend/ and frontend/ only), where TestRealGrid
#: is skipped.
REAL_GRID_PATH = Path(__file__).resolve().parents[2] / "data_collection" / "greece_grid.json"
requires_real_grid = unittest.skipUnless(
    REAL_GRID_PATH.is_file(),
    f"{REAL_GRID_PATH} is not available (run the tests from a repository checkout)",
)

#: A 2 x 3 grid of five sampled cells: row 0 at lat 38.0-38.1, col 0 at lon
#: 23.0-23.1. Cell (0, 2) is sea; cell (1, 1) is not sampled at all.
GRID = {
    "grid_id": "test_grid",
    "cell_size_deg": 0.1,
    "lat_min": 38.0,
    "lon_min": 23.0,
    "n_lat": 2,
    "n_lon": 3,
    "n_cells": 5,
    "cells_format": "[row, col, land]",
    "source": "test",
    "cells": [[0, 0, 1], [0, 1, 1], [0, 2, 0], [1, 0, 1], [1, 2, 1]],
}
N_CELLS = len(GRID["cells"])
VARIABLES = list(gf.VARIABLES)
ATHENS = ZoneInfo("Europe/Athens")


def blob(values) -> Binary:
    """Encode a frame the way the collector does (float32le+zlib)."""
    return Binary(zlib.compress(np.asarray(values, dtype="<f4").tobytes()))


def seed_grid(db, grid=GRID, now=None) -> str:
    """Store a grid definition as grid_store.upsert_grid_definition does."""
    document = {key: value for key, value in grid.items() if key != "grid_id"}
    document["variables"] = VARIABLES
    document["updated_at"] = now or datetime.now(timezone.utc)
    db[gf.GRIDS_COLLECTION].update_one({"_id": grid["grid_id"]}, {"$set": document}, upsert=True)
    return grid["grid_id"]


def insert_hourly(db, variable, timestamp, values, grid_id="test_grid", fetched_at=None):
    """Insert one env_grid_hourly document."""
    fetched = fetched_at or datetime.now(timezone.utc)
    db[gf.HOURLY_COLLECTION].insert_one({
        "grid_id": grid_id, "variable": variable, "timestamp": timestamp,
        "values": blob(values), "encoding": gf.ENCODING, "n_cells": len(values),
        "coverage": round(float(np.count_nonzero(~np.isnan(np.asarray(values, dtype="<f4"))))
                          / len(values), 4),
        "is_forecast": timestamp > fetched, "source": "open_meteo", "fetched_at": fetched,
    })


def insert_daily(db, variable, day, mean, maximum, grid_id="test_grid", is_forecast=False):
    """Insert one env_grid_daily document for a Europe/Athens calendar day."""
    start = datetime(day.year, day.month, day.day, tzinfo=ATHENS).astimezone(timezone.utc)
    db[gf.DAILY_COLLECTION].insert_one({
        "grid_id": grid_id, "variable": variable, "date": day.isoformat(),
        "timezone": "Europe/Athens", "day_start": start, "hours": 24,
        "mean": blob(mean), "max": blob(maximum), "encoding": gf.ENCODING, "n_cells": len(mean),
        "coverage": 1.0, "is_forecast": is_forecast, "source": "open_meteo",
        "fetched_at": datetime.now(timezone.utc),
    })


def this_hour() -> datetime:
    """The current UTC hour, as the routes take it when no `at` is given."""
    return datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)


def iso(instant: datetime) -> str:
    """`2026-11-06T17:00:00Z`, the spelling the page sends."""
    return instant.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@requires_mongomock
class GridTestCase(unittest.TestCase):
    def setUp(self):
        self.app, self.db = make_app()
        self.client = self.app.test_client()
        self.hour = this_hour()
        seed_grid(self.db)


@requires_mongomock
class TestBeforeTheFirstPass(unittest.TestCase):
    def setUp(self):
        self.app, self.db = make_app()
        self.client = self.app.test_client()

    def test_every_endpoint_is_503_without_a_grid(self):
        for url in ("/api/env/grid", "/api/env/grid/times?variable=olive_pollen",
                    "/api/env/grid/hourly?variable=olive_pollen",
                    "/api/env/grid/daily?variable=olive_pollen",
                    "/api/env/grid/point?lat=38.05&lon=23.05"):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 503)
                self.assertIn("No grid data", response.get_json()["error"])
                self.assertNotIn("Cache-Control", response.headers)

    def test_the_first_pass_is_seen_by_the_next_request(self):
        self.assertEqual(self.client.get("/api/env/grid").status_code, 503)
        seed_grid(self.db)
        self.assertEqual(self.client.get("/api/env/grid").status_code, 200)

    def test_startup_creates_the_collectors_grid_indexes(self):
        # Same keys and directions as data_collection/grid_store.py INDEXES, so
        # the names MongoDB generates are the same on both sides.
        hourly = self.db[gf.HOURLY_COLLECTION].index_information()
        daily = self.db[gf.DAILY_COLLECTION].index_information()
        self.assertTrue(hourly["grid_id_1_variable_1_timestamp_-1"]["unique"])
        self.assertIn("timestamp_-1", hourly)
        self.assertTrue(daily["grid_id_1_variable_1_date_-1"]["unique"])
        self.assertIn("day_start_-1", daily)
        stamp = this_hour()
        insert_hourly(self.db, "pm10", stamp, [1.0] * N_CELLS)
        with self.assertRaises(DuplicateKeyError):
            insert_hourly(self.db, "pm10", stamp, [2.0] * N_CELLS)
        insert_hourly(self.db, "pm2_5", stamp, [2.0] * N_CELLS)   # another variable is fine


class TestDefinition(GridTestCase):
    def setUp(self):
        super().setUp()
        for hours in (-2, -1, 0, 24):
            insert_hourly(self.db, "olive_pollen", self.hour + timedelta(hours=hours), [1.0] * N_CELLS)
        insert_hourly(self.db, "pm10", self.hour, [1.0] * N_CELLS)
        today = datetime.now(ATHENS).date()
        for days in (-2, -1):
            insert_daily(self.db, "dust", today + timedelta(days=days), [1.0] * N_CELLS, [2.0] * N_CELLS)

    def test_grid_fields(self):
        response = self.client.get("/api/env/grid")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["grid_id"], "test_grid")
        self.assertEqual(body["cell_size_deg"], 0.1)
        self.assertEqual((body["lat_min"], body["lon_min"]), (38.0, 23.0))
        self.assertEqual((body["n_lat"], body["n_lon"], body["n_cells"]), (2, 3, N_CELLS))
        self.assertEqual(body["cells"], GRID["cells"])
        self.assertEqual(body["cells_format"], "[row, col, land]")
        self.assertEqual(body["source"], "test")
        self.assertTrue(body["updated_at"].endswith("+00:00"))
        self.assertEqual(body["daily_timezone"], "Europe/Athens")
        self.assertEqual(body["daily_stats"], ["mean", "max"])
        self.assertEqual(body["match_window_hours"], 3)
        self.assertIn("not station measurements", body["note"])
        self.assertTrue(body["sources"])

    def test_eleven_variables_with_their_scales(self):
        variables = self.client.get("/api/env/grid").get_json()["variables"]
        self.assertEqual([v["key"] for v in variables], VARIABLES)
        self.assertEqual(len(variables), 11)
        for entry in variables:
            with self.subTest(variable=entry["key"]):
                self.assertEqual(set(entry),
                                 {"key", "label", "group", "category", "unit", "allergen", "scale"})
                self.assertEqual(set(entry["scale"]), {"name", "kind", "source", "edges", "levels"})
                if entry["category"] == "weather":
                    # No published levels: classes of equal width, and no allergen.
                    self.assertEqual(entry["scale"]["kind"], "classes")
                    self.assertIsNone(entry["scale"]["levels"])
                    self.assertIsNone(entry["allergen"])
                else:
                    self.assertEqual(entry["scale"]["kind"], "levels")
                    self.assertEqual(len(entry["scale"]["edges"]), 4)
                    self.assertEqual(entry["scale"]["levels"][0], "none")
        by_key = {v["key"]: v for v in variables}
        self.assertEqual(by_key["temperature_2m"]["unit"], "°C")
        self.assertEqual(by_key["relative_humidity_2m"]["unit"], "%")
        self.assertEqual(by_key["grass_pollen"]["scale"]["edges"], [1, 5, 20, 200])
        self.assertEqual(by_key["pm2_5"]["scale"]["name"], "eaqi_pm2_5")
        self.assertEqual(by_key["pm2_5"]["allergen"], "particulates")
        self.assertEqual(by_key["dust"]["allergen"], "saharan_dust")

    def test_availability_per_variable_and_kind(self):
        availability = self.client.get("/api/env/grid").get_json()["availability"]
        self.assertEqual(set(availability), set(VARIABLES))
        olive = availability["olive_pollen"]
        self.assertEqual(olive["hourly"]["frames"], 4)
        self.assertEqual(olive["hourly"]["first"], gf.as_utc(self.hour - timedelta(hours=2)).isoformat())
        self.assertEqual(olive["hourly"]["last"], gf.as_utc(self.hour + timedelta(hours=24)).isoformat())
        self.assertIsNone(olive["daily"])
        dust = availability["dust"]
        self.assertIsNone(dust["hourly"])
        self.assertEqual(dust["daily"]["frames"], 2)
        today = datetime.now(ATHENS).date()
        self.assertEqual(dust["daily"]["first"], (today - timedelta(days=2)).isoformat())
        self.assertEqual(dust["daily"]["last"], (today - timedelta(days=1)).isoformat())
        self.assertEqual(availability["pm10"]["hourly"]["frames"], 1)
        self.assertEqual(availability["ragweed_pollen"], {"hourly": None, "daily": None})

    def test_is_public_and_cached_for_five_minutes(self):
        response = self.client.get("/api/env/grid")
        self.assertEqual(response.headers["Cache-Control"], "public, max-age=300")


class TestTimes(GridTestCase):
    def setUp(self):
        super().setUp()
        for hours in (24, -1, -2):    # inserted out of order on purpose
            insert_hourly(self.db, "olive_pollen", self.hour + timedelta(hours=hours), [1.0] * N_CELLS)
        today = datetime.now(ATHENS).date()
        insert_daily(self.db, "olive_pollen", today, [1.0] * N_CELLS, [2.0] * N_CELLS, is_forecast=True)
        insert_daily(self.db, "olive_pollen", today - timedelta(days=1), [1.0] * N_CELLS, [2.0] * N_CELLS)

    def test_hourly_times_oldest_first_with_forecast_flags(self):
        response = self.client.get("/api/env/grid/times?variable=olive_pollen")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual((body["grid_id"], body["variable"], body["kind"]),
                         ("test_grid", "olive_pollen", "hourly"))
        self.assertEqual([item["timestamp"] for item in body["items"]],
                         [gf.as_utc(self.hour + timedelta(hours=h)).isoformat() for h in (-2, -1, 24)])
        self.assertEqual([item["is_forecast"] for item in body["items"]], [False, False, True])
        self.assertEqual(response.headers["Cache-Control"], "public, max-age=60")

    def test_daily_times(self):
        body = self.client.get("/api/env/grid/times?variable=olive_pollen&kind=daily").get_json()
        self.assertEqual(body["kind"], "daily")
        today = datetime.now(ATHENS).date()
        self.assertEqual(body["items"], [
            {"date": (today - timedelta(days=1)).isoformat(), "is_forecast": False, "hours": 24},
            {"date": today.isoformat(), "is_forecast": True, "hours": 24},
        ])

    def test_a_variable_without_frames_has_an_empty_list(self):
        body = self.client.get("/api/env/grid/times?variable=pm10&kind=daily").get_json()
        self.assertEqual(body["items"], [])

    def test_bad_parameters(self):
        for url in ("/api/env/grid/times", "/api/env/grid/times?variable=pollen",
                    "/api/env/grid/times?variable=olive_pollen&kind=weekly"):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.get_json())


class TestHourly(GridTestCase):
    def setUp(self):
        super().setUp()
        self.frames = {
            -2: [2.0, 2.0, 2.0, 2.0, 2.0],
            -1: [1.26, float("nan"), 0.0, 20.0, 1500.0],
            1: [3.0, 3.0, 3.0, 3.0, 3.0],
        }
        for hours, values in self.frames.items():
            insert_hourly(self.db, "olive_pollen", self.hour + timedelta(hours=hours), values)

    def test_now_serves_the_latest_frame_at_or_before_this_hour(self):
        response = self.client.get("/api/env/grid/hourly?variable=olive_pollen")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["timestamp"], gf.as_utc(self.hour - timedelta(hours=1)).isoformat())
        self.assertEqual(body["requested_at"], gf.as_utc(self.hour).isoformat())
        self.assertEqual(body["values"], [1.3, None, 0.0, 20.0, 1500.0])
        self.assertEqual(len(body["values"]), N_CELLS)
        self.assertFalse(body["is_forecast"])
        self.assertEqual((body["grid_id"], body["variable"], body["unit"]),
                         ("test_grid", "olive_pollen", "grains/m³"))
        self.assertEqual(body["scale"]["name"], "nab_trees")
        self.assertEqual(body["coverage"], 0.8)
        self.assertTrue(body["fetched_at"].endswith("+00:00"))
        self.assertEqual(response.headers["Cache-Control"], "public, max-age=300")

    def test_explicit_at_serves_that_hour_and_labels_the_future_as_forecast(self):
        at = self.hour + timedelta(hours=1)
        body = self.client.get(f"/api/env/grid/hourly?variable=olive_pollen&at={iso(at)}").get_json()
        self.assertEqual(body["timestamp"], gf.as_utc(at).isoformat())
        self.assertEqual(body["requested_at"], gf.as_utc(at).isoformat())
        self.assertEqual(body["values"], [3.0] * N_CELLS)
        self.assertTrue(body["is_forecast"])
        # Minutes are dropped and an offset is honoured: 14:37 at +02:00 is the 12:00 UTC hour.
        local = at.astimezone(ZoneInfo("Europe/Athens")).replace(minute=37)
        body = self.client.get("/api/env/grid/hourly?variable=olive_pollen&at="
                               + local.isoformat().replace("+", "%2B")).get_json()
        self.assertEqual(body["timestamp"], gf.as_utc(at).isoformat())

    def test_an_hour_without_a_frame_takes_the_latest_within_three_hours(self):
        at = self.hour + timedelta(hours=2)   # nothing stored at +2: the +1 frame is within 3 h
        body = self.client.get(f"/api/env/grid/hourly?variable=olive_pollen&at={iso(at)}").get_json()
        self.assertEqual(body["timestamp"], gf.as_utc(self.hour + timedelta(hours=1)).isoformat())
        self.assertEqual(body["requested_at"], gf.as_utc(at).isoformat())

    def test_a_frame_older_than_three_hours_is_not_served(self):
        self.db[gf.HOURLY_COLLECTION].delete_many({})
        insert_hourly(self.db, "olive_pollen", self.hour - timedelta(hours=4), [1.0] * N_CELLS)
        insert_hourly(self.db, "olive_pollen", self.hour - timedelta(hours=3), [1.0] * N_CELLS)
        response = self.client.get("/api/env/grid/hourly?variable=olive_pollen")
        self.assertEqual(response.status_code, 404)
        self.assertIn("No olive_pollen frame", response.get_json()["error"])
        self.assertNotIn("Cache-Control", response.headers)
        # The window is relative to the hour asked for, so asking for that hour works.
        at = self.hour - timedelta(hours=4)
        response = self.client.get(f"/api/env/grid/hourly?variable=olive_pollen&at={iso(at)}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["timestamp"], gf.as_utc(at).isoformat())

    def test_a_future_hour_beyond_the_stored_forecast_is_404(self):
        at = self.hour + timedelta(hours=48)
        response = self.client.get(f"/api/env/grid/hourly?variable=olive_pollen&at={iso(at)}")
        self.assertEqual(response.status_code, 404)

    def test_another_variable_is_not_served_in_its_place(self):
        self.assertEqual(self.client.get("/api/env/grid/hourly?variable=pm10").status_code, 404)

    def test_bad_parameters(self):
        for url in ("/api/env/grid/hourly", "/api/env/grid/hourly?variable=olive",
                    "/api/env/grid/hourly?variable=olive_pollen&at=yesterday",
                    "/api/env/grid/hourly?variable=olive_pollen&at=2026-13-01T00:00:00Z"):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.get_json())


class TestDaily(GridTestCase):
    def setUp(self):
        super().setUp()
        self.today = datetime.now(ATHENS).date()
        self.yesterday = self.today - timedelta(days=1)
        insert_daily(self.db, "dust", self.today, [10.0, float("nan"), 0.0, 46.0, 200.0],
                     [30.0, float("nan"), 0.0, 90.0, 400.0], is_forecast=True)
        insert_daily(self.db, "dust", self.yesterday, [1.0] * N_CELLS, [2.0] * N_CELLS)

    def test_default_is_today_in_athens_and_the_mean(self):
        response = self.client.get("/api/env/grid/daily?variable=dust")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["date"], self.today.isoformat())
        self.assertEqual(body["stat"], "mean")
        self.assertEqual(body["values"], [10.0, None, 0.0, 46.0, 200.0])
        self.assertEqual(body["timezone"], "Europe/Athens")
        self.assertTrue(body["day_start"].endswith("+00:00"))
        self.assertEqual(body["hours"], 24)
        self.assertTrue(body["is_forecast"])
        self.assertEqual((body["variable"], body["unit"], body["scale"]["name"]),
                         ("dust", "μg/m³", "eaqi_pm10"))
        self.assertEqual(response.headers["Cache-Control"], "public, max-age=300")

    def test_explicit_date_and_the_maximum(self):
        url = f"/api/env/grid/daily?variable=dust&date={self.today.isoformat()}&stat=max"
        body = self.client.get(url).get_json()
        self.assertEqual(body["stat"], "max")
        self.assertEqual(body["values"], [30.0, None, 0.0, 90.0, 400.0])
        url = f"/api/env/grid/daily?variable=dust&date={self.yesterday.isoformat()}"
        body = self.client.get(url).get_json()
        self.assertEqual(body["date"], self.yesterday.isoformat())
        self.assertEqual(body["values"], [1.0] * N_CELLS)
        self.assertFalse(body["is_forecast"])

    def test_an_unknown_day_is_404(self):
        response = self.client.get("/api/env/grid/daily?variable=dust&date=2001-01-01")
        self.assertEqual(response.status_code, 404)
        self.assertIn("2001-01-01", response.get_json()["error"])
        self.assertEqual(self.client.get("/api/env/grid/daily?variable=pm10").status_code, 404)

    def test_bad_parameters(self):
        for url in ("/api/env/grid/daily", "/api/env/grid/daily?variable=dust&stat=median",
                    "/api/env/grid/daily?variable=dust&date=05-11-2026",
                    "/api/env/grid/daily?variable=dust&date=2026-11-31"):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.get_json())


class TestPoint(GridTestCase):
    def setUp(self):
        super().setUp()
        insert_hourly(self.db, "olive_pollen", self.hour - timedelta(hours=1),
                      [0.0, 20.04, 5.0, 0.0, 0.0])
        insert_hourly(self.db, "olive_pollen", self.hour - timedelta(hours=2), [99.0] * N_CELLS)
        insert_hourly(self.db, "pm2_5", self.hour, [0.0, float("nan"), 60.0, 0.0, 0.0])
        insert_hourly(self.db, "grass_pollen", self.hour + timedelta(hours=1), [7.0] * N_CELLS)

    def test_a_land_point_reads_every_variable_from_the_latest_frames(self):
        response = self.client.get("/api/env/grid/point?lat=38.05&lon=23.15")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["cell"], {"index": 1, "row": 0, "col": 1, "land": True,
                                        "centre": {"lat": 38.05, "lon": 23.15}})
        self.assertEqual((body["lat"], body["lon"]), (38.05, 23.15))
        self.assertEqual(body["requested_at"], gf.as_utc(self.hour).isoformat())
        self.assertEqual(set(body["readings"]), set(VARIABLES))
        olive = body["readings"]["olive_pollen"]
        self.assertEqual(olive["value"], 20.0, "the newest frame in the window, not the 99.0 one")
        self.assertEqual(olive["level"], {"index": 2, "name": "moderate"})
        self.assertEqual(olive["timestamp"], gf.as_utc(self.hour - timedelta(hours=1)).isoformat())
        self.assertFalse(olive["is_forecast"])
        self.assertEqual(olive["unit"], "grains/m³")
        # NaN in the cell, a frame only after the hour, and no frame at all all read as nothing.
        for variable in ("pm2_5", "grass_pollen", "dust"):
            with self.subTest(variable=variable):
                reading = body["readings"][variable]
                self.assertIsNone(reading["value"])
                self.assertIsNone(reading["level"])
                self.assertIsNone(reading["timestamp"])
        self.assertEqual(body["nearest_city"]["name"], "Athens")
        self.assertLess(body["nearest_city"]["distance_km"], 60)
        self.assertIn("not station measurements", body["note"])
        self.assertEqual(response.headers["Cache-Control"], "public, max-age=60")

    def test_a_sea_cell_has_values_but_says_it_is_sea(self):
        body = self.client.get("/api/env/grid/point?lat=38.05&lon=23.25").get_json()
        self.assertFalse(body["cell"]["land"])
        self.assertEqual(body["readings"]["pm2_5"]["value"], 60.0)
        self.assertEqual(body["readings"]["pm2_5"]["level"], {"index": 3, "name": "high"})

    def test_off_the_grid_the_cell_is_null_and_the_city_still_named(self):
        response = self.client.get("/api/env/grid/point?lat=41.0&lon=20.0")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertIsNone(body["cell"])
        self.assertEqual(set(body["readings"]), set(VARIABLES))
        for variable, reading in body["readings"].items():
            with self.subTest(variable=variable):
                self.assertEqual(reading, {"value": None, "unit": gf.VARIABLES[variable]["unit"],
                                           "level": None, "timestamp": None, "is_forecast": None})
        self.assertEqual(body["nearest_city"]["name"], "Ioannina")

    def test_explicit_at_reads_the_frames_of_that_hour(self):
        at = self.hour + timedelta(hours=1)
        body = self.client.get(f"/api/env/grid/point?lat=38.05&lon=23.05&at={iso(at)}").get_json()
        grass = body["readings"]["grass_pollen"]
        self.assertEqual(grass["value"], 7.0)
        self.assertEqual(grass["level"]["name"], "moderate")
        self.assertTrue(grass["is_forecast"])
        self.assertEqual(body["readings"]["olive_pollen"]["value"], 0.0, "still within 3 h")

    def test_bad_coordinates(self):
        for query in ("lat=abc&lon=23.0", "lat=38.0", "lon=23.0", "", "lat=91&lon=23.0",
                      "lat=38.0&lon=181", "lat=nan&lon=23.0", "lat=38.0&lon=inf",
                      "lat=38.05&lon=23.05&at=soon"):
            with self.subTest(query=query):
                response = self.client.get(f"/api/env/grid/point?{query}")
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.get_json())


class TestCache(GridTestCase):
    def test_a_served_frame_outlives_its_document_until_the_cache_is_cleared(self):
        stamp = self.hour - timedelta(hours=1)
        insert_hourly(self.db, "olive_pollen", stamp, [4.0] * N_CELLS)
        first = self.client.get("/api/env/grid/hourly?variable=olive_pollen").get_json()
        self.assertEqual(first["values"], [4.0] * N_CELLS)
        self.db[gf.HOURLY_COLLECTION].delete_many({})
        again = self.client.get("/api/env/grid/hourly?variable=olive_pollen")
        self.assertEqual(again.status_code, 200, "served from the worker's cache")
        self.assertEqual(again.get_json()["timestamp"], first["timestamp"])
        clear_grid_cache()
        self.assertEqual(self.client.get("/api/env/grid/hourly?variable=olive_pollen").status_code, 404)

    def test_a_missing_hourly_frame_is_not_remembered(self):
        self.assertEqual(self.client.get("/api/env/grid/hourly?variable=olive_pollen").status_code, 404)
        insert_hourly(self.db, "olive_pollen", self.hour, [1.0] * N_CELLS)
        response = self.client.get("/api/env/grid/hourly?variable=olive_pollen")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["timestamp"], gf.as_utc(self.hour).isoformat())

    def test_a_missing_daily_frame_is_not_remembered(self):
        today = datetime.now(ATHENS).date()
        self.assertEqual(self.client.get("/api/env/grid/daily?variable=dust").status_code, 404)
        insert_daily(self.db, "dust", today, [1.0] * N_CELLS, [2.0] * N_CELLS)
        self.assertEqual(self.client.get("/api/env/grid/daily?variable=dust").status_code, 200)

    def test_a_point_with_nothing_stored_is_not_remembered(self):
        url = "/api/env/grid/point?lat=38.05&lon=23.05"
        self.assertIsNone(self.client.get(url).get_json()["readings"]["pm10"]["value"])
        insert_hourly(self.db, "pm10", self.hour, [50.0] * N_CELLS)
        self.assertEqual(self.client.get(url).get_json()["readings"]["pm10"]["value"], 50.0)

    def test_a_daily_frame_is_cached_per_day_and_cleared(self):
        today = datetime.now(ATHENS).date()
        insert_daily(self.db, "dust", today, [1.0] * N_CELLS, [2.0] * N_CELLS)
        self.assertEqual(self.client.get("/api/env/grid/daily?variable=dust").status_code, 200)
        self.db[gf.DAILY_COLLECTION].delete_many({})
        self.assertEqual(self.client.get("/api/env/grid/daily?variable=dust&stat=max").get_json()["values"],
                         [2.0] * N_CELLS, "both statistics come from the one cached document")
        clear_grid_cache()
        self.assertEqual(self.client.get("/api/env/grid/daily?variable=dust").status_code, 404)

    def test_the_cache_is_cleared_between_tests(self):
        # make_app() in support.py calls clear_grid_cache(); the frames the
        # other tests served must not be visible here.
        self.assertEqual(self.client.get("/api/env/grid/hourly?variable=olive_pollen").status_code, 404)
        self.assertEqual(self.client.get("/api/env/grid/times?variable=olive_pollen").get_json()["items"],
                         [])


@requires_mongomock
@requires_real_grid
class TestRealGrid(unittest.TestCase):
    """The committed grid (2,955 cells): one frame goes through every endpoint whole."""

    def setUp(self):
        self.app, self.db = make_app()
        self.client = self.app.test_client()
        self.hour = this_hour()
        self.grid = json.loads(REAL_GRID_PATH.read_text(encoding="utf-8"))
        self.grid_id = seed_grid(self.db, self.grid)
        # Sea cells have no value; land cells carry their frame index as a value.
        self.values = np.array([float(i) if cell[2] else float("nan")
                                for i, cell in enumerate(self.grid["cells"])], dtype="<f4")
        insert_hourly(self.db, "olive_pollen", self.hour, self.values, grid_id=self.grid_id)

    def test_definition_matches_the_file(self):
        body = self.client.get("/api/env/grid").get_json()
        self.assertEqual(body["grid_id"], "greece_0.1deg_v2")
        self.assertEqual(body["n_cells"], 2955)
        self.assertEqual(len(body["cells"]), 2955)
        self.assertEqual((body["n_lat"], body["n_lon"]), (72, 105))
        self.assertEqual(body["availability"]["olive_pollen"]["hourly"]["frames"], 1)

    def test_one_value_per_cell_in_cell_order(self):
        body = self.client.get("/api/env/grid/hourly?variable=olive_pollen").get_json()
        self.assertEqual(len(body["values"]), 2955)
        self.assertEqual(body["values"].count(None), 2955 - 2039, "one null per sea cell")
        land = [i for i, cell in enumerate(self.grid["cells"]) if cell[2]]
        self.assertEqual(body["values"][land[0]], float(land[0]))
        self.assertEqual(body["values"][land[-1]], float(land[-1]))
        self.assertAlmostEqual(body["coverage"], 2039 / 2955, places=4)

    def test_a_city_reads_the_value_of_its_cell(self):
        body = self.client.get("/api/env/grid/point?lat=37.9838&lon=23.7275").get_json()
        self.assertEqual((body["cell"]["row"], body["cell"]["col"]), (33, 44))
        self.assertTrue(body["cell"]["land"])
        self.assertEqual(body["readings"]["olive_pollen"]["value"], float(body["cell"]["index"]))
        self.assertEqual(body["readings"]["olive_pollen"]["level"]["name"], "high")   # 1191 < 1500
        self.assertEqual(body["nearest_city"], {"name": "Athens", "distance_km": 0.0})
        sea = self.client.get("/api/env/grid/point?lat=34.7&lon=24.0").get_json()
        self.assertFalse(sea["cell"]["land"])
        self.assertIsNone(sea["readings"]["olive_pollen"]["value"])


# ---------------------------------------------------------------------------
# Prefectures (one value per νομός) and the weather variables
# ---------------------------------------------------------------------------

import math  # noqa: E402
import tempfile  # noqa: E402
from unittest import mock  # noqa: E402

from app.services import regions  # noqa: E402

#: Two prefectures over the five cells of GRID: "West" holds cells 0 and 3
#: and half of cell 1; "East" the other half of cell 1, cell 4 and a sliver
#: of the sea cell 2.
MEMBERSHIP = {
    "grid_id": "test_grid",
    "n_cells": N_CELLS,
    "source": "test boundaries",
    "attribution": "Administrative boundaries: © EuroGeographics",
    "regions": [
        {"code": "EL241", "name": "West", "name_el": "Δύση", "region": "R1", "region_el": "Π1",
         "label": [23.05, 38.1], "area_km2": 250.0, "cells": [[0, 1.0], [1, 0.5], [3, 1.0]]},
        {"code": "EL300", "name": "East", "name_el": "Ανατολή", "region": "R2", "region_el": "Π2",
         "label": [23.25, 38.1], "area_km2": 160.0, "cells": [[1, 0.5], [2, 0.05], [4, 1.0]]},
    ],
    "cell_region": [0, 0, None, 0, 1],
}

COS0 = math.cos(math.radians(38.05))   # row 0
COS1 = math.cos(math.radians(38.15))   # row 1


class TestDailyRange(GridTestCase):
    """`/daily` with `to`: several days reduced to one frame."""

    def setUp(self):
        super().setUp()
        today = datetime.now(ATHENS).date()
        self.mon, self.tue, self.wed, self.thu = (today - timedelta(days=back) for back in (5, 4, 3, 2))
        nan = float("nan")
        insert_daily(self.db, "dust", self.mon, [10.0, 2.0, nan, 0.0, 6.0], [20.0, 4.0, nan, 0.0, 9.0])
        insert_daily(self.db, "dust", self.tue, [20.0, nan, nan, 0.0, 0.0], [90.0, nan, nan, 0.0, 1.0])
        # Wednesday was not collected.
        insert_daily(self.db, "dust", self.thu, [30.0, 4.0, nan, 3.0, 0.0], [40.0, 5.0, nan, 8.0, 0.0],
                     is_forecast=True)

    def get(self, first, last, stat="mean"):
        return self.client.get(
            f"/api/env/grid/daily?variable=dust&date={first.isoformat()}&to={last.isoformat()}&stat={stat}")

    def test_the_mean_is_of_the_days_each_cell_has(self):
        body = self.get(self.mon, self.thu).get_json()
        # cell 0: (10+20+30)/3; cell 1: (2+4)/2, Tuesday has none; cell 2: never; cell 4: (6+0+0)/3
        self.assertEqual(body["values"], [20.0, 3.0, None, 1.0, 2.0])
        self.assertEqual((body["date"], body["to"], body["stat"]),
                         (self.mon.isoformat(), self.thu.isoformat(), "mean"))
        self.assertEqual(body["days"], {"asked": 4, "stored": 3, "missing": 1,
                                        "first_stored": self.mon.isoformat(),
                                        "last_stored": self.thu.isoformat()})
        self.assertTrue(body["is_forecast"])           # one of its days is
        self.assertEqual(body["hours"], 72)
        self.assertEqual(body["coverage"], 0.8)
        self.assertEqual(body["scale"]["name"], "eaqi_pm10")

    def test_the_maximum_is_the_highest_day(self):
        body = self.get(self.mon, self.thu, "max").get_json()
        self.assertEqual(body["values"], [90.0, 5.0, None, 8.0, 9.0])
        self.assertEqual(body["stat"], "max")

    def test_a_shorter_range_and_a_single_day(self):
        two = self.get(self.mon, self.tue).get_json()
        self.assertEqual(two["values"], [15.0, 2.0, None, 0.0, 3.0])
        self.assertEqual((two["days"]["asked"], two["days"]["stored"]), (2, 2))
        self.assertFalse(two["is_forecast"])
        one = self.get(self.mon, self.mon).get_json()      # the same day twice is that day
        self.assertEqual(one["values"], [10.0, 2.0, None, 0.0, 6.0])
        self.assertNotIn("days", one)
        self.assertNotIn("to", one)

    def test_nothing_stored_in_the_range_is_404_and_not_remembered(self):
        response = self.get(self.wed, self.wed + timedelta(days=0))
        self.assertEqual(response.status_code, 404)
        empty = self.client.get(f"/api/env/grid/daily?variable=pm10&date={self.mon}&to={self.thu}")
        self.assertEqual(empty.status_code, 404)
        self.assertIn("from", empty.get_json()["error"])
        insert_daily(self.db, "pm10", self.tue, [1.0] * N_CELLS, [2.0] * N_CELLS)
        again = self.client.get(f"/api/env/grid/daily?variable=pm10&date={self.mon}&to={self.thu}")
        self.assertEqual(again.status_code, 200)

    def test_bad_ranges(self):
        long_ago = self.mon - timedelta(days=gf.MAX_RANGE_DAYS)
        for query in (f"date={self.tue}&to={self.mon}", f"date={self.mon}&to=wednesday",
                      f"date={long_ago}&to={self.mon}"):
            with self.subTest(query=query):
                response = self.client.get(f"/api/env/grid/daily?variable=dust&{query}")
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.get_json())


def west_mean(values) -> float:
    """What regions.py should make of "West" for a full frame."""
    weights = (1.0 * COS0, 0.5 * COS0, 1.0 * COS1)
    cells = (values[0], values[1], values[3])
    return round(sum(v * w for v, w in zip(cells, weights)) / sum(weights), 1)


@requires_mongomock
class RegionTestCase(unittest.TestCase):
    """The app with a prefecture file made for the test grid."""

    def setUp(self):
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        json.dump(MEMBERSHIP, handle)
        handle.close()
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        patcher = mock.patch.object(regions, "DEFAULT_MEMBERSHIP_PATH", Path(handle.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(clear_grid_cache)
        self.app, self.db = make_app()     # clears the caches, the prefecture index included
        self.client = self.app.test_client()
        self.hour = this_hour()
        seed_grid(self.db)


class TestRegionsInTheDefinition(RegionTestCase):
    def test_the_prefectures_are_listed_in_frame_order_with_the_notice(self):
        block = self.client.get("/api/env/grid").get_json()["regions"]
        self.assertEqual([item["code"] for item in block["items"]], ["EL241", "EL300"])
        self.assertEqual(block["items"][1], {
            "index": 1, "code": "EL300", "name": "East", "name_el": "Ανατολή", "region": "R2",
            "region_el": "Π2", "label": [23.25, 38.1], "area_km2": 160.0, "cells": 3})
        self.assertIn("© EuroGeographics", block["attribution"])
        self.assertEqual(block["source"], "test boundaries")
        self.assertEqual(block["peak_min_share"], 0.1)
        self.assertIn("average of the grid cells", block["note"])

    def test_three_categories_name_their_variables(self):
        categories = self.client.get("/api/env/grid").get_json()["categories"]
        self.assertEqual([c["key"] for c in categories], ["allergens", "weather", "particles"])
        self.assertEqual([c["label"] for c in categories],
                         ["Allergens", "Humidity and temperature", "Dust and particles"])
        self.assertEqual(categories[1]["variables"], ["temperature_2m", "relative_humidity_2m"])
        self.assertEqual(sorted(key for c in categories for key in c["variables"]), sorted(VARIABLES))


class TestRegionValuesInFrames(RegionTestCase):
    VALUES = [10.0, 20.0, 99.0, 40.0, 30.0]

    def test_an_hourly_frame_carries_a_mean_and_a_maximum_per_prefecture(self):
        insert_hourly(self.db, "olive_pollen", self.hour, self.VALUES)
        body = self.client.get("/api/env/grid/hourly?variable=olive_pollen").get_json()
        self.assertEqual(body["values"], self.VALUES)
        figures = body["region_values"]
        self.assertEqual(set(figures), {"mean", "max"})
        self.assertEqual(figures["mean"][0], west_mean(self.VALUES))
        # "East": the sliver of the 99.0 cell counts a little towards the mean,
        # and not at all towards the maximum.
        east = (20.0 * 0.5 * COS0 + 99.0 * 0.05 * COS0 + 30.0 * COS1) / (0.55 * COS0 + COS1)
        self.assertEqual(figures["mean"][1], round(east, 1))
        self.assertEqual(figures["max"], [40.0, 30.0])

    def test_cells_without_a_value_are_left_out_and_an_empty_prefecture_is_null(self):
        insert_hourly(self.db, "dust", self.hour, [float("nan"), float("nan"), 5.0, float("nan"), 7.0])
        figures = self.client.get("/api/env/grid/hourly?variable=dust").get_json()["region_values"]
        self.assertEqual(figures["mean"][0], None)
        self.assertEqual(figures["max"][0], None)
        self.assertEqual(figures["max"][1], 7.0)

    def test_a_daily_frame_reduces_the_chosen_statistic(self):
        today = datetime.now(ATHENS).date()
        insert_daily(self.db, "pm10", today, [1.0, 2.0, 3.0, 4.0, 5.0], [10.0, 20.0, 30.0, 40.0, 50.0])
        mean = self.client.get("/api/env/grid/daily?variable=pm10").get_json()
        self.assertEqual(mean["region_values"]["mean"][0], west_mean([1.0, 2.0, 3.0, 4.0, 5.0]))
        self.assertEqual(mean["region_values"]["max"], [4.0, 5.0])
        peak = self.client.get("/api/env/grid/daily?variable=pm10&stat=max").get_json()
        self.assertEqual(peak["region_values"]["mean"][0], west_mean([10.0, 20.0, 30.0, 40.0, 50.0]))
        self.assertEqual(peak["region_values"]["max"], [40.0, 50.0])

    def test_a_point_names_the_prefecture_of_its_cell(self):
        insert_hourly(self.db, "olive_pollen", self.hour, self.VALUES)
        west = self.client.get("/api/env/grid/point?lat=38.15&lon=23.05").get_json()
        self.assertEqual(west["region"], {"index": 0, "code": "EL241", "name": "West",
                                          "name_el": "Δύση", "region": "R1", "region_el": "Π1"})
        east = self.client.get("/api/env/grid/point?lat=38.15&lon=23.25").get_json()
        self.assertEqual(east["region"]["code"], "EL300")
        sea = self.client.get("/api/env/grid/point?lat=38.05&lon=23.25").get_json()
        self.assertIsNone(sea["region"], "the sea cell belongs to no prefecture")
        off_grid = self.client.get("/api/env/grid/point?lat=41.0&lon=20.0").get_json()
        self.assertIsNone(off_grid["region"])


class TestRegionValuesOfARange(RegionTestCase):
    def test_a_range_of_days_is_reduced_per_prefecture(self):
        today = datetime.now(ATHENS).date()
        first, last = today - timedelta(days=3), today - timedelta(days=2)
        insert_daily(self.db, "dust", first, [10.0, 2.0, 0.0, 0.0, 6.0], [1.0] * N_CELLS)
        insert_daily(self.db, "dust", last, [20.0, 2.0, 0.0, 0.0, 0.0], [1.0] * N_CELLS)
        body = self.client.get(f"/api/env/grid/daily?variable=dust&date={first.isoformat()}"
                               f"&to={last.isoformat()}").get_json()
        self.assertEqual(body["values"], [15.0, 2.0, 0.0, 0.0, 3.0])
        self.assertEqual(body["region_values"]["mean"][0], west_mean([15.0, 2.0, 0.0, 0.0, 3.0]))


class TestRegionEndpoint(RegionTestCase):
    def setUp(self):
        super().setUp()
        insert_hourly(self.db, "olive_pollen", self.hour - timedelta(hours=1), [10.0, 20.0, 99.0, 40.0, 30.0])
        insert_hourly(self.db, "olive_pollen", self.hour - timedelta(hours=2), [500.0] * N_CELLS)
        insert_hourly(self.db, "pm10", self.hour, [50.0] * N_CELLS)
        insert_hourly(self.db, "temperature_2m", self.hour, [31.0, 31.0, 31.0, 33.0, 33.0])
        insert_hourly(self.db, "grass_pollen", self.hour + timedelta(hours=1), [7.0] * N_CELLS)

    def test_every_variable_over_the_prefecture_at_this_hour(self):
        response = self.client.get("/api/env/grid/region?id=EL241")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["kind"], "hourly")
        self.assertEqual(body["region"]["name"], "West")
        self.assertEqual(body["region"]["cells"], 3)
        self.assertEqual(body["region"]["area_km2"], 250.0)
        self.assertEqual(body["requested_at"], gf.as_utc(self.hour).isoformat())
        self.assertEqual(set(body["readings"]), set(VARIABLES))
        olive = body["readings"]["olive_pollen"]
        self.assertEqual(olive["mean"], west_mean([10.0, 20.0, 99.0, 40.0, 30.0]),
                         "the newest frame in the window, not the 500.0 one")
        self.assertEqual(olive["max"], 40.0)
        self.assertEqual(olive["cells"], 3)
        self.assertEqual(olive["level"], {"index": 2, "name": "moderate"}, "the level of the mean")
        self.assertEqual(olive["timestamp"], gf.as_utc(self.hour - timedelta(hours=1)).isoformat())
        self.assertFalse(olive["is_forecast"])
        self.assertEqual(olive["unit"], "grains/m³")
        self.assertEqual(body["readings"]["pm10"]["level"]["name"], "moderate")
        self.assertIn("average of the grid cells", body["note"])
        self.assertEqual(response.headers["Cache-Control"], "public, max-age=60")

    def test_the_weather_is_given_without_a_level(self):
        body = self.client.get("/api/env/grid/region?id=EL241").get_json()
        temperature = body["readings"]["temperature_2m"]
        expected = (31.0 * COS0 + 31.0 * 0.5 * COS0 + 33.0 * COS1) / (1.5 * COS0 + COS1)
        self.assertEqual(temperature["mean"], round(expected, 1))
        self.assertEqual(temperature["max"], 33.0)
        self.assertEqual(temperature["unit"], "°C")
        self.assertIsNone(temperature["level"])

    def test_nothing_stored_reads_as_nothing(self):
        body = self.client.get("/api/env/grid/region?id=EL241").get_json()
        for variable in ("grass_pollen", "dust", "relative_humidity_2m"):   # future frame, none, none
            with self.subTest(variable=variable):
                self.assertEqual(body["readings"][variable], {
                    "mean": None, "max": None, "cells": 0, "unit": gf.VARIABLES[variable]["unit"],
                    "level": None, "is_forecast": None, "timestamp": None})

    def test_the_prefecture_can_be_named_by_its_index_and_the_hour_chosen(self):
        at = self.hour + timedelta(hours=1)
        body = self.client.get(f"/api/env/grid/region?id=1&at={iso(at)}").get_json()
        self.assertEqual(body["region"]["code"], "EL300")
        grass = body["readings"]["grass_pollen"]
        self.assertEqual((grass["mean"], grass["max"]), (7.0, 7.0))
        self.assertTrue(grass["is_forecast"])

    def test_the_daily_form_reduces_the_daily_means(self):
        day = datetime.now(ATHENS).date() - timedelta(days=1)
        insert_daily(self.db, "olive_pollen", day, [1.0, 2.0, 3.0, 4.0, 5.0], [100.0] * N_CELLS)
        body = self.client.get(f"/api/env/grid/region?id=EL241&date={day.isoformat()}").get_json()
        self.assertEqual((body["kind"], body["date"], body["stat"]), ("daily", day.isoformat(), "mean"))
        olive = body["readings"]["olive_pollen"]
        self.assertEqual(olive["mean"], west_mean([1.0, 2.0, 3.0, 4.0, 5.0]))
        self.assertEqual(olive["max"], 4.0, "the highest daily mean among the cells")
        self.assertEqual(olive["date"], day.isoformat())
        self.assertFalse(olive["is_forecast"])
        self.assertNotIn("timestamp", olive)
        self.assertIsNone(body["readings"]["pm10"]["mean"], "no daily frame that day")

    def test_a_range_of_days_reduces_the_mean_of_the_days(self):
        today = datetime.now(ATHENS).date()
        first, second, last = (today - timedelta(days=back) for back in (4, 3, 2))
        insert_daily(self.db, "olive_pollen", first, [1.0, 2.0, 3.0, 4.0, 5.0], [100.0] * N_CELLS)
        insert_daily(self.db, "olive_pollen", last, [3.0, 4.0, 5.0, 6.0, 7.0], [100.0] * N_CELLS)
        body = self.client.get(
            f"/api/env/grid/region?id=EL241&date={first.isoformat()}&to={last.isoformat()}").get_json()
        self.assertEqual((body["kind"], body["date"], body["to"], body["stat"]),
                         ("daily", first.isoformat(), last.isoformat(), "mean"))
        self.assertEqual(body["days"], {"asked": 3, "stored": 2})
        olive = body["readings"]["olive_pollen"]
        self.assertEqual(olive["mean"], west_mean([2.0, 3.0, 4.0, 5.0, 6.0]))
        self.assertEqual(olive["max"], 5.0, "the highest mean of the days among the cells")
        self.assertEqual((olive["date"], olive["to"], olive["days"]), (first.isoformat(), last.isoformat(), 2))
        self.assertEqual((body["readings"]["pm10"]["mean"], body["readings"]["pm10"]["days"]), (None, 0))
        self.assertEqual(second, first + timedelta(days=1))
        bad = self.client.get(f"/api/env/grid/region?id=EL241&date={last.isoformat()}&to={first.isoformat()}")
        self.assertEqual(bad.status_code, 400)

    def test_bad_parameters(self):
        cases = (("", 400), ("id=", 400), ("id=EL999", 404), ("id=7", 404),
                 ("id=EL241&at=soon", 400), ("id=EL241&date=yesterday", 400))
        for query, status in cases:
            with self.subTest(query=query):
                response = self.client.get(f"/api/env/grid/region?{query}")
                self.assertEqual(response.status_code, status)
                self.assertIn("error", response.get_json())

    def test_503_before_the_first_pass(self):
        self.db[gf.GRIDS_COLLECTION].delete_many({})
        clear_grid_cache()
        self.assertEqual(self.client.get("/api/env/grid/region?id=EL241").status_code, 503)


class TestWithoutAPrefectureLayer(GridTestCase):
    """The shipped prefecture file is for the real grid, not for the test grid."""

    def test_the_grid_is_served_without_prefectures(self):
        insert_hourly(self.db, "olive_pollen", self.hour, [1.0] * N_CELLS)
        self.assertIsNone(self.client.get("/api/env/grid").get_json()["regions"])
        frame = self.client.get("/api/env/grid/hourly?variable=olive_pollen").get_json()
        self.assertIsNone(frame["region_values"])
        self.assertEqual(frame["values"], [1.0] * N_CELLS)
        point = self.client.get("/api/env/grid/point?lat=38.05&lon=23.05").get_json()
        self.assertIsNone(point["region"])
        response = self.client.get("/api/env/grid/region?id=EL300")
        self.assertEqual(response.status_code, 404)
        self.assertIn("no prefecture layer", response.get_json()["error"])


class TestWeatherVariables(GridTestCase):
    """Temperature and humidity are frames like any other, without levels."""

    def setUp(self):
        super().setUp()
        insert_hourly(self.db, "temperature_2m", self.hour, [-3.5, 12.0, 18.26, 31.0, 41.0])
        insert_hourly(self.db, "relative_humidity_2m", self.hour, [15.0, 45.0, 60.0, 88.0, 100.0])
        today = datetime.now(ATHENS).date()
        insert_daily(self.db, "temperature_2m", today - timedelta(days=1),
                     [10.0] * N_CELLS, [17.0] * N_CELLS)

    def test_they_are_stored_times_and_frames_like_the_others(self):
        times = self.client.get("/api/env/grid/times?variable=temperature_2m").get_json()
        self.assertEqual(len(times["items"]), 1)
        frame = self.client.get("/api/env/grid/hourly?variable=temperature_2m").get_json()
        self.assertEqual(frame["values"], [-3.5, 12.0, 18.3, 31.0, 41.0], "negative values are values")
        self.assertEqual(frame["unit"], "°C")
        self.assertEqual(frame["scale"]["kind"], "classes")
        self.assertEqual(frame["scale"]["edges"], [0, 5, 10, 15, 20, 25, 30, 35, 40])
        self.assertIsNone(frame["scale"]["levels"])
        daily = self.client.get("/api/env/grid/daily?variable=temperature_2m"
                                f"&date={(datetime.now(ATHENS).date() - timedelta(days=1)).isoformat()}"
                                "&stat=max").get_json()
        self.assertEqual(daily["values"], [17.0] * N_CELLS)
        availability = self.client.get("/api/env/grid").get_json()["availability"]
        self.assertEqual(availability["temperature_2m"]["hourly"]["frames"], 1)
        self.assertEqual(availability["relative_humidity_2m"]["daily"], None)

    def test_a_point_reads_them_without_a_level(self):
        body = self.client.get("/api/env/grid/point?lat=38.15&lon=23.25").get_json()
        temperature = body["readings"]["temperature_2m"]
        self.assertEqual(temperature["value"], 41.0)
        self.assertIsNone(temperature["level"], "no published level for a temperature")
        self.assertEqual(body["readings"]["relative_humidity_2m"]["value"], 100.0)
        self.assertEqual(body["readings"]["relative_humidity_2m"]["unit"], "%")

    def test_no_station_measures_them(self):
        response = self.client.get("/api/env/stations?variable=temperature_2m")
        self.assertIn(response.status_code, (400, 503))


@requires_mongomock
@requires_real_grid
class TestRealGridPrefectures(unittest.TestCase):
    """The shipped prefecture file against the committed grid, through the routes."""

    def setUp(self):
        self.app, self.db = make_app()
        self.client = self.app.test_client()
        self.hour = this_hour()
        self.grid = json.loads(REAL_GRID_PATH.read_text(encoding="utf-8"))
        self.grid_id = seed_grid(self.db, self.grid)
        # 100 in the northern half of the grid, 0 in the southern half.
        self.values = np.array([100.0 if cell[0] >= 36 else 0.0 for cell in self.grid["cells"]],
                               dtype="<f4")
        insert_hourly(self.db, "olive_pollen", self.hour, self.values, grid_id=self.grid_id)

    def test_52_units_are_listed_and_every_frame_carries_52_values(self):
        definition = self.client.get("/api/env/grid").get_json()
        items = definition["regions"]["items"]
        self.assertEqual(len(items), 52)
        self.assertEqual(sum(1 for item in items if item["code"] != "EL-ATHOS"), 51)
        self.assertIn("© EuroGeographics", definition["regions"]["attribution"])
        frame = self.client.get("/api/env/grid/hourly?variable=olive_pollen").get_json()
        self.assertEqual(len(frame["region_values"]["mean"]), 52)
        self.assertNotIn(None, frame["region_values"]["mean"])
        by_name = {item["name"]: frame["region_values"]["mean"][item["index"]] for item in items}
        # The split at 38.25 N puts Thessaloniki and Evros north, Crete and Laconia south.
        for north in ("Thessaloniki", "Evros", "Ioannina", "Larissa"):
            self.assertEqual(by_name[north], 100.0, north)
        for south in ("Heraklion", "Chania", "Laconia", "Dodecanese"):
            self.assertEqual(by_name[south], 0.0, south)
        # Attica straddles it.
        self.assertTrue(0.0 < by_name["Attica"] < 100.0)

    def test_athens_is_in_attica_and_attica_reads_through_the_region_endpoint(self):
        point = self.client.get("/api/env/grid/point?lat=37.9838&lon=23.7275").get_json()
        self.assertEqual(point["region"]["name"], "Attica")
        self.assertEqual(point["region"]["name_el"], "Αττική")
        region = self.client.get("/api/env/grid/region?id=EL300").get_json()
        self.assertEqual(region["region"]["name"], "Attica")
        self.assertEqual(region["readings"]["olive_pollen"]["max"], 100.0)
        self.assertGreater(region["region"]["cells"], 30)


if __name__ == "__main__":
    unittest.main()
