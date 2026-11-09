"""Route-level tests for the measuring-station endpoints, /api/env/stations (mongomock).

Stations and observations are seeded the way data_collection/station_store.py
writes them: one env_stations document per station (with the grid cell that
contains it) and one env_station_obs document per station and UTC hour. The
grid frames the model values are read from are seeded with the helpers of
test_grid_routes, as the collector writes them.
"""

import json
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from pymongo.errors import DuplicateKeyError  # noqa: E402

from support import make_app, requires_mongomock  # noqa: E402
from test_grid_routes import (  # noqa: E402
    N_CELLS, REAL_GRID_PATH, insert_daily, insert_hourly, iso, requires_real_grid, seed_grid, this_hour,
)

from app.routes.stations import clear_station_cache  # noqa: E402
from app.services import grid_frames as gf  # noqa: E402
from app.services import station_frames as sf  # noqa: E402
from app.services.statistics import pearson  # noqa: E402

NETWORK = "ΕΔΠΑΡ (Ministry of Environment) via EEA / OpenAQ"
LISTING_KEYS = {"id", "name", "network", "lat", "lon", "value", "units", "observed_at", "level", "model",
                "cell_index"}
STATS_KEYS = {"n", "mean_obs", "mean_model", "bias", "mae", "rmse", "r"}
EMPTY_STATS = {"n": 0, "mean_obs": None, "mean_model": None, "bias": None, "mae": None, "rmse": None,
               "r": None}
EVALUATION_KEYS = {"variable", "resolution", "days", "from", "to", "min_pairs", "stations",
                   "stations_listed", "stations_with_pairs", "overall", "pairs", "source", "note"}
ATHENS = ZoneInfo("Europe/Athens")
NAN = float("nan")


def station(station_id, name, lat, lon, variables, grid, provider="openaq") -> dict:
    """An env_stations document as station_store.upsert_stations writes it."""
    now = datetime.now(timezone.utc)
    return {
        "_id": station_id, "provider": provider, "provider_id": int(station_id.split(":")[1]),
        "name": name, "network": NETWORK, "country": "GR", "lat": lat, "lon": lon,
        "location": {"type": "Point", "coordinates": [lon, lat]}, "elevation_m": None,
        "sensors": [{"sensor_id": index + 1, "variable": variable, "units": "µg/m³"}
                    for index, variable in enumerate(variables)],
        "variables": sorted(variables), "grid": grid, "is_monitor": True,
        "first_seen": now - timedelta(days=400), "last_seen": now, "updated_at": now,
    }


#: Four stations on the 2 x 3 test grid (row 0: lat 38.0-38.1, col 0: lon 23.0-23.1).
#: Agia Paraskevi sits in cell 0 and Patras in cell 1; Sitia is outside the grid;
#: the fourth has a cell computed on another grid, which must not be used.
STATIONS = [
    station("openaq:1", "Αγ. Παρασκευή", 38.05, 23.05, ["pm10", "pm2_5"],
            {"grid_id": "test_grid", "cell_index": 0}),
    station("openaq:2", "Πάτρα", 38.05, 23.15, ["pm10"], {"grid_id": "test_grid", "cell_index": 1}),
    station("openaq:3", "Σητεία", 35.2, 26.1, ["pm10", "pm2_5"], None),
    station("openaq:4", "Παλιό πλέγμα", 38.15, 23.05, ["pm10"], {"grid_id": "another_grid", "cell_index": 3}),
]


def seed_stations(db, stations=STATIONS) -> None:
    db[sf.STATIONS_COLLECTION].insert_many([dict(doc) for doc in stations])


def insert_obs(db, station_id, timestamp, **values) -> None:
    """Insert one env_station_obs document."""
    db[sf.OBS_COLLECTION].insert_one({
        "station_id": station_id, "timestamp": timestamp, "values": values,
        "provider": station_id.split(":")[0], "fetched_at": datetime.now(timezone.utc),
    })


@requires_mongomock
class StationTestCase(unittest.TestCase):
    def setUp(self):
        self.app, self.db = make_app()
        self.client = self.app.test_client()
        self.hour = this_hour()
        seed_grid(self.db)
        seed_stations(self.db)

    def at(self, hours):
        return self.hour + timedelta(hours=hours)

    def stamp(self, hours):
        return gf.as_utc(self.at(hours)).isoformat()


@requires_mongomock
class TestBeforeTheFirstPass(unittest.TestCase):
    def setUp(self):
        self.app, self.db = make_app()
        self.client = self.app.test_client()
        seed_grid(self.db)

    def test_every_endpoint_is_503_without_a_station(self):
        for url in ("/api/env/stations?variable=pm10", "/api/env/stations",
                    "/api/env/stations/evaluation?variable=pm10",
                    "/api/env/stations/openaq:1?variable=pm10"):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 503)
                self.assertIn("No station data", response.get_json()["error"])
                self.assertNotIn("Cache-Control", response.headers)

    def test_the_first_station_is_seen_by_the_next_request(self):
        self.assertEqual(self.client.get("/api/env/stations?variable=pm10").status_code, 503)
        seed_stations(self.db, STATIONS[:1])
        response = self.client.get("/api/env/stations?variable=pm10")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["stations"], [])

    def test_the_point_endpoint_names_no_station(self):
        body = self.client.get("/api/env/grid/point?lat=38.05&lon=23.05").get_json()
        self.assertIsNone(body["nearest_station"])

    def test_startup_creates_the_collectors_station_indexes(self):
        stations = self.db[sf.STATIONS_COLLECTION].index_information()
        observations = self.db[sf.OBS_COLLECTION].index_information()
        self.assertIn("location_2dsphere", stations)
        self.assertIn("provider_1", stations)
        self.assertIn("variables_1", stations)
        self.assertTrue(observations["station_id_1_timestamp_-1"]["unique"])
        self.assertIn("timestamp_-1", observations)
        stamp = this_hour()
        insert_obs(self.db, "openaq:1", stamp, pm10=1.0)
        with self.assertRaises(DuplicateKeyError):
            insert_obs(self.db, "openaq:1", stamp, pm10=2.0)
        insert_obs(self.db, "openaq:2", stamp, pm10=2.0)   # another station, same hour, is fine


class TestListing(StationTestCase):
    def setUp(self):
        super().setUp()
        insert_obs(self.db, "openaq:1", self.at(-1), pm10=31.0, pm2_5=17.5)
        insert_obs(self.db, "openaq:2", self.at(0), pm10=50.0)
        insert_obs(self.db, "openaq:3", self.at(-4), pm10=12.0, pm2_5=6.0)   # 4 h old: outside the window
        insert_obs(self.db, "openaq:4", self.at(-2), pm10=8.0)
        insert_hourly(self.db, "pm10", self.at(-1), [24.0, 60.0, 1.0, 2.0, 3.0])
        insert_hourly(self.db, "pm2_5", self.at(-1), [9.0, 9.0, 9.0, 9.0, 9.0])

    def get(self, query="variable=pm10"):
        response = self.client.get(f"/api/env/stations?{query}")
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()

    def by_id(self, body):
        return {entry["id"]: entry for entry in body["stations"]}

    def test_bad_parameters(self):
        cases = {
            "": "variable is required",
            "variable=pollen": "No station measures pollen",
            "variable=olive_pollen": "No station measures olive_pollen",   # a grid variable without stations
            "variable=values.pm10": "variable is required",
            "variable=PM10": "variable is required",
            "variable=pm10&at=yesterday": "ISO-8601",
        }
        for query, message in cases.items():
            with self.subTest(query=query):
                response = self.client.get(f"/api/env/stations?{query}")
                self.assertEqual(response.status_code, 400)
                self.assertIn(message, response.get_json()["error"])
                self.assertNotIn("Cache-Control", response.headers)
        body = self.client.get("/api/env/stations?variable=olive_pollen").get_json()
        self.assertEqual(body["variables"], ["pm10", "pm2_5"], "the page learns which variables have them")

    def test_each_stations_latest_measurement_for_this_hour(self):
        response = self.client.get("/api/env/stations?variable=pm10")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual((body["variable"], body["at"], body["window_hours"]), ("pm10", self.stamp(0), 3))
        self.assertEqual(body["count"], 3)
        self.assertEqual(body["units"], "µg/m³")
        self.assertEqual(body["scale"]["name"], "eaqi_pm10")
        self.assertIn("OpenAQ", body["source"])
        self.assertIn("not model estimates", body["note"])
        entries = self.by_id(body)
        self.assertEqual(set(entries), {"openaq:1", "openaq:2", "openaq:4"}, "Sitia's 4 h old value is out")
        for entry in body["stations"]:
            self.assertEqual(set(entry), LISTING_KEYS)

        agia = entries["openaq:1"]
        self.assertEqual((agia["name"], agia["network"]), ("Αγ. Παρασκευή", NETWORK))
        self.assertEqual((agia["lat"], agia["lon"]), (38.05, 23.05))
        self.assertEqual(agia["value"], 31.0)
        self.assertEqual(agia["units"], "µg/m³")
        self.assertEqual(agia["observed_at"], self.stamp(-1))
        self.assertEqual(agia["level"], {"index": 1, "name": "low"})
        self.assertEqual(agia["model"], {"value": 24.0, "level": {"index": 1, "name": "low"},
                                         "frame_at": self.stamp(-1)})
        self.assertEqual(agia["cell_index"], 0)

        patras = entries["openaq:2"]
        self.assertEqual(patras["value"], 50.0)
        self.assertEqual(patras["observed_at"], self.stamp(0))
        self.assertEqual(patras["level"]["name"], "moderate")
        self.assertEqual(patras["model"]["value"], 60.0, "cell 1 of the frame an hour before the measurement")
        self.assertEqual(patras["model"]["frame_at"], self.stamp(-1))
        self.assertEqual(patras["model"]["level"]["name"], "moderate")

        other_grid = entries["openaq:4"]
        self.assertEqual(other_grid["value"], 8.0)
        self.assertIsNone(other_grid["model"], "a cell computed on another grid is not read")
        self.assertEqual(other_grid["cell_index"], 3, "but the stored index is still reported")
        self.assertEqual(response.headers["Cache-Control"], "public, max-age=60")

    def test_stations_are_sorted_by_name(self):
        names = [entry["name"] for entry in self.get()["stations"]]
        self.assertEqual(names, sorted(names))

    def test_explicit_at_lists_the_measurements_of_that_hour(self):
        body = self.get(f"variable=pm10&at={iso(self.at(-4))}")
        entries = self.by_id(body)
        self.assertEqual(set(entries), {"openaq:3"}, "only Sitia had measured by then")
        sitia = entries["openaq:3"]
        self.assertEqual(sitia["value"], 12.0)
        self.assertEqual(sitia["observed_at"], self.stamp(-4))
        self.assertIsNone(sitia["model"], "outside the grid there is no cell to compare with")
        self.assertIsNone(sitia["cell_index"])
        self.assertEqual(body["at"], self.stamp(-4))
        # Minutes are dropped: 13:37 asks for the 13:00 hour.
        body = self.get("variable=pm10&at=" + iso(self.at(-4)).replace(":00:00Z", ":37:00Z"))
        self.assertEqual(body["at"], self.stamp(-4))

    def test_a_measurement_three_hours_old_still_stands_for_the_hour_four_does_not(self):
        self.db[sf.OBS_COLLECTION].delete_many({})
        insert_obs(self.db, "openaq:2", self.at(-3), pm10=40.0)
        body = self.get()
        self.assertEqual([entry["id"] for entry in body["stations"]], ["openaq:2"])
        self.assertEqual(body["stations"][0]["observed_at"], self.stamp(-3))
        self.assertEqual(body["stations"][0]["model"]["frame_at"], self.stamp(-1), "2 h from the measurement")
        clear_station_cache()
        self.db[sf.OBS_COLLECTION].delete_many({})
        insert_obs(self.db, "openaq:2", self.at(-4), pm10=40.0)
        body = self.get()
        self.assertEqual(body["stations"], [])
        self.assertEqual(body["count"], 0)

    def test_the_newest_measurement_in_the_window_wins(self):
        insert_obs(self.db, "openaq:1", self.at(-2), pm10=99.0)
        insert_obs(self.db, "openaq:1", self.at(-3), pm10=98.0)
        self.assertEqual(self.by_id(self.get())["openaq:1"]["value"], 31.0)

    def test_model_from_a_frame_two_hours_away_and_none_beyond_three(self):
        self.db[gf.HOURLY_COLLECTION].delete_many({})
        insert_hourly(self.db, "pm10", self.at(-2), [20.0, 55.0, 1.0, 2.0, 3.0])
        entries = self.by_id(self.get())
        self.assertEqual(entries["openaq:2"]["model"], {"value": 55.0, "frame_at": self.stamp(-2),
                                                        "level": {"index": 2, "name": "moderate"}})
        self.assertEqual(entries["openaq:1"]["model"]["frame_at"], self.stamp(-2))
        clear_station_cache()
        self.db[gf.HOURLY_COLLECTION].delete_many({})
        insert_hourly(self.db, "pm10", self.at(-4), [20.0, 55.0, 1.0, 2.0, 3.0])
        entries = self.by_id(self.get())
        self.assertEqual(entries["openaq:1"]["model"]["frame_at"], self.stamp(-4), "3 h from the measurement")
        self.assertIsNone(entries["openaq:2"]["model"], "4 h from the measurement is too far")
        self.assertEqual(entries["openaq:2"]["value"], 50.0, "the measurement is shown regardless")
        clear_station_cache()
        self.db[gf.HOURLY_COLLECTION].delete_many({})
        entries = self.by_id(self.get())
        self.assertEqual(len(entries), 3)
        self.assertTrue(all(entry["model"] is None for entry in entries.values()))

    def test_a_tie_goes_to_the_earlier_frame(self):
        self.db[gf.HOURLY_COLLECTION].delete_many({})
        insert_hourly(self.db, "pm10", self.at(-1), [1.0, 11.0, 1.0, 1.0, 1.0])
        insert_hourly(self.db, "pm10", self.at(1), [2.0, 22.0, 2.0, 2.0, 2.0])
        patras = self.by_id(self.get())["openaq:2"]   # measured at the hour itself
        self.assertEqual(patras["model"]["value"], 11.0)
        self.assertEqual(patras["model"]["frame_at"], self.stamp(-1))

    def test_a_cell_without_a_value_has_no_model(self):
        self.db[gf.HOURLY_COLLECTION].delete_many({})
        insert_hourly(self.db, "pm10", self.at(-1), [float("nan"), 60.0, 1.0, 2.0, 3.0])
        entries = self.by_id(self.get())
        self.assertIsNone(entries["openaq:1"]["model"])
        self.assertEqual(entries["openaq:1"]["value"], 31.0)
        self.assertEqual(entries["openaq:2"]["model"]["value"], 60.0)

    def test_without_a_grid_the_measurements_are_still_listed(self):
        self.db[gf.GRIDS_COLLECTION].delete_many({})
        clear_station_cache()
        entries = self.by_id(self.get())
        self.assertEqual(len(entries), 3)
        self.assertTrue(all(entry["model"] is None for entry in entries.values()))

    def test_another_variable(self):
        body = self.get("variable=pm2_5")
        self.assertEqual(body["count"], 1)
        agia = body["stations"][0]
        self.assertEqual((agia["id"], agia["value"]), ("openaq:1", 17.5))
        self.assertEqual(agia["level"], {"index": 2, "name": "moderate"})
        self.assertEqual(agia["model"]["value"], 9.0)
        self.assertEqual(agia["model"]["level"]["name"], "low")
        self.assertEqual(body["scale"]["name"], "eaqi_pm2_5")

    def test_a_value_for_a_variable_the_station_does_not_list_is_not_shown(self):
        # Patras lists pm10 only; a stray pm2_5 value in its observation does not make it a pm2_5 station.
        self.db[sf.OBS_COLLECTION].update_one({"station_id": "openaq:2"}, {"$set": {"values.pm2_5": 3.0}})
        self.assertEqual([entry["id"] for entry in self.get("variable=pm2_5")["stations"]], ["openaq:1"])

    def test_nothing_measured_is_an_empty_list_that_is_not_remembered(self):
        self.db[sf.OBS_COLLECTION].delete_many({})
        response = self.client.get("/api/env/stations?variable=pm10")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["stations"], [])
        self.assertEqual(response.headers["Cache-Control"], "public, max-age=60")
        insert_obs(self.db, "openaq:2", self.at(0), pm10=50.0)
        self.assertEqual(self.get()["count"], 1, "the pass that landed is seen at once")

    def test_a_served_listing_outlives_its_documents_until_the_cache_is_cleared(self):
        self.assertEqual(self.get()["count"], 3)
        self.db[sf.OBS_COLLECTION].delete_many({})
        self.assertEqual(self.get()["count"], 3, "served from the worker's cache")
        clear_station_cache()
        self.assertEqual(self.get()["count"], 0)

    def test_the_cache_is_cleared_between_tests(self):
        # make_app() in support.py calls clear_station_cache(); a listing another
        # test served must not be visible here with different documents.
        self.db[sf.OBS_COLLECTION].delete_many({})
        self.db[sf.STATIONS_COLLECTION].delete_many({})
        self.assertEqual(self.client.get("/api/env/stations?variable=pm10").status_code, 503)


class TestStation(StationTestCase):
    def setUp(self):
        super().setUp()
        insert_obs(self.db, "openaq:1", self.at(-1), pm10=31.0, pm2_5=17.5)
        insert_obs(self.db, "openaq:1", self.at(-2), pm10=29.5)
        insert_obs(self.db, "openaq:1", self.at(-24), pm10=99.0)   # just outside hours=24
        insert_obs(self.db, "openaq:1", self.at(1), pm10=98.0)     # the future is never part of the series
        insert_hourly(self.db, "pm10", self.at(-1), [24.0, 60.0, 1.0, 2.0, 3.0])
        insert_hourly(self.db, "pm10", self.at(-3), [20.0, 50.0, 1.0, 2.0, 3.0])

    def test_bad_parameters(self):
        cases = {
            "/api/env/stations/openaq:1": "variable is required",
            "/api/env/stations/openaq:2?variable=pm2_5": "No station measures pm2_5",
            "/api/env/stations/openaq:1?variable=pm10&hours=23": "hours must be",
            "/api/env/stations/openaq:1?variable=pm10&hours=721": "hours must be",
            "/api/env/stations/openaq:1?variable=pm10&hours=week": "hours must be",
            "/api/env/stations/openaq:1?variable=pm10&hours=1.5": "hours must be",
        }
        for url, message in cases.items():
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 400)
                self.assertIn(message, response.get_json()["error"])
        body = self.client.get("/api/env/stations/openaq:2?variable=pm2_5").get_json()
        self.assertEqual(body["variables"], ["pm10"], "what this station does measure")

    def test_an_unknown_station_is_404(self):
        response = self.client.get("/api/env/stations/openaq:999?variable=pm10")
        self.assertEqual(response.status_code, 404)
        self.assertIn("openaq:999", response.get_json()["error"])
        self.assertNotIn("Cache-Control", response.headers)

    def test_the_series_has_one_entry_per_hour_oldest_first(self):
        response = self.client.get("/api/env/stations/openaq:1?variable=pm10&hours=24")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(len(body["series"]), 24)
        self.assertEqual(body["series"][0]["t"], self.stamp(-23))
        self.assertEqual(body["series"][-1]["t"], self.stamp(0))
        times = [point["t"] for point in body["series"]]
        self.assertEqual(times, sorted(times))
        self.assertEqual((body["from"], body["to"], body["hours"]), (self.stamp(-23), self.stamp(0), 24))
        by_time = {point["t"]: point for point in body["series"]}
        self.assertEqual(by_time[self.stamp(-1)], {"t": self.stamp(-1), "obs": 31.0, "model": 24.0})
        self.assertEqual(by_time[self.stamp(-2)], {"t": self.stamp(-2), "obs": 29.5, "model": 20.0},
                         "a tie between the frames 1 h before and after goes to the earlier")
        self.assertEqual(by_time[self.stamp(0)], {"t": self.stamp(0), "obs": None, "model": 24.0})
        self.assertEqual(by_time[self.stamp(-3)]["model"], 20.0)
        self.assertEqual(by_time[self.stamp(-6)]["model"], 20.0, "3 h from the frame is within the window")
        self.assertIsNone(by_time[self.stamp(-7)]["model"], "4 h is not")
        self.assertIsNone(by_time[self.stamp(-7)]["obs"])
        self.assertEqual(body["count"], 2, "hours with a measurement")
        self.assertEqual(sum(1 for point in body["series"] if point["model"] is not None), 7)
        self.assertEqual(response.headers["Cache-Control"], "public, max-age=60")

    def test_the_station_metadata_comes_with_the_series(self):
        body = self.client.get("/api/env/stations/openaq:1?variable=pm10&hours=24").get_json()
        for key in ("id", "provider", "name", "network", "lat", "lon", "elevation_m", "variables",
                    "is_monitor", "grid_id", "cell_index", "first_seen", "last_seen", "variable", "units",
                    "scale", "hours", "from", "to", "window_hours", "series", "count", "source", "note"):
            self.assertIn(key, body)
        self.assertEqual((body["id"], body["name"], body["provider"]),
                         ("openaq:1", "Αγ. Παρασκευή", "openaq"))
        self.assertEqual(body["variables"], ["pm10", "pm2_5"])
        self.assertEqual((body["grid_id"], body["cell_index"]), ("test_grid", 0))
        self.assertEqual((body["variable"], body["units"], body["window_hours"]), ("pm10", "µg/m³", 3))
        self.assertEqual(body["scale"]["name"], "eaqi_pm10")
        self.assertTrue(body["first_seen"].endswith("+00:00"))
        self.assertIn("OpenAQ", body["source"])
        self.assertNotIn("sensors", body)

    def test_the_default_is_a_week(self):
        body = self.client.get("/api/env/stations/openaq:1?variable=pm10").get_json()
        self.assertEqual(body["hours"], 168)
        self.assertEqual(len(body["series"]), 168)
        self.assertEqual(body["from"], self.stamp(-167))
        self.assertEqual(body["count"], 3, "a week reaches the -24 h measurement too")

    def test_the_bounds_of_the_window(self):
        body = self.client.get("/api/env/stations/openaq:1?variable=pm10&hours=25").get_json()
        self.assertEqual(body["series"][0], {"t": self.stamp(-24), "obs": 99.0, "model": None})
        self.assertEqual(body["count"], 3)
        long = self.client.get("/api/env/stations/openaq:1?variable=pm10&hours=720").get_json()
        self.assertEqual(len(long["series"]), 720)
        self.assertEqual(long["from"], self.stamp(-719))

    def test_another_variable_of_the_same_station(self):
        insert_hourly(self.db, "pm2_5", self.at(-1), [9.0] * N_CELLS)
        body = self.client.get("/api/env/stations/openaq:1?variable=pm2_5&hours=24").get_json()
        by_time = {point["t"]: point for point in body["series"]}
        self.assertEqual(by_time[self.stamp(-1)], {"t": self.stamp(-1), "obs": 17.5, "model": 9.0})
        self.assertEqual(by_time[self.stamp(-2)], {"t": self.stamp(-2), "obs": None, "model": 9.0},
                         "the -2 h observation has pm10 only; the model has the -1 h frame")
        self.assertEqual(body["count"], 1)

    def test_a_station_outside_the_grid_has_measurements_but_no_model(self):
        insert_obs(self.db, "openaq:3", self.at(-1), pm10=12.0)
        body = self.client.get("/api/env/stations/openaq:3?variable=pm10&hours=24").get_json()
        self.assertEqual(body["count"], 1)
        self.assertIsNone(body["cell_index"])
        self.assertTrue(all(point["model"] is None for point in body["series"]))
        self.assertEqual([point["obs"] for point in body["series"] if point["obs"] is not None], [12.0])

    def test_a_served_series_outlives_its_documents_until_the_cache_is_cleared(self):
        url = "/api/env/stations/openaq:1?variable=pm10&hours=24"
        self.assertEqual(self.client.get(url).get_json()["count"], 2)
        self.db[sf.OBS_COLLECTION].delete_many({})
        self.assertEqual(self.client.get(url).get_json()["count"], 2, "served from the worker's cache")
        clear_station_cache()
        self.assertEqual(self.client.get(url).get_json()["count"], 0)

    def test_a_series_without_measurements_is_not_remembered(self):
        url = "/api/env/stations/openaq:2?variable=pm10&hours=24"
        self.assertEqual(self.client.get(url).get_json()["count"], 0)
        insert_obs(self.db, "openaq:2", self.at(-1), pm10=40.0)
        body = self.client.get(url).get_json()
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["series"][-2], {"t": self.stamp(-1), "obs": 40.0, "model": 60.0})


class TestEvaluation(StationTestCase):
    """Hand-computed pairs.

    Agia Paraskevi (cell 0): twelve hours with the model reading exactly 3
    above the measurement. Patras (cell 1): three hours measured 40, 50, 60
    against a model of 45 every hour, plus one measurement with no frame
    within 3 hours. Sitia is outside the grid, the fourth station's cell is
    on another grid: neither can be paired.
    """

    def setUp(self):
        super().setUp()
        self.agia = [(10.0 + 2 * index, 13.0 + 2 * index) for index in range(12)]
        for index, (observed, modelled) in enumerate(self.agia):
            hours = -(index + 1)
            insert_obs(self.db, "openaq:1", self.at(hours), pm10=observed)
            insert_hourly(self.db, "pm10", self.at(hours), [modelled, 45.0, 1.0, 2.0, 3.0])
        for hours, observed in ((-1, 40.0), (-2, 50.0), (-3, 60.0)):
            insert_obs(self.db, "openaq:2", self.at(hours), pm10=observed)
        insert_obs(self.db, "openaq:2", self.at(-20), pm10=70.0)         # no frame within 3 h
        insert_obs(self.db, "openaq:3", self.at(-1), pm10=12.0)          # outside the grid
        insert_obs(self.db, "openaq:4", self.at(-1), pm10=8.0)           # cell on another grid
        insert_obs(self.db, "openaq:1", self.at(-13), pm10=50.0)         # its cell holds no value that hour
        insert_hourly(self.db, "pm10", self.at(-13), [float("nan"), 45.0, 1.0, 2.0, 3.0])
        self.patras = [(40.0, 45.0), (50.0, 45.0), (60.0, 45.0)]

    def get(self, query="variable=pm10&days=30"):
        response = self.client.get(f"/api/env/stations/evaluation?{query}")
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()

    def test_bad_parameters(self):
        for query in ("", "variable=pollen", "variable=olive_pollen", "variable=pm10&days=0",
                      "variable=pm10&days=181", "variable=pm10&days=month", "variable=pm10&days=-5",
                      "variable=pm10&resolution=hourly&days=181", "variable=pm10&resolution=weekly",
                      "variable=pm10&resolution=day", "variable=pm10&resolution=daily&days=201",
                      "variable=pm10&resolution=daily&days=0"):
            with self.subTest(query=query):
                response = self.client.get(f"/api/env/stations/evaluation?{query}")
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.get_json())
                self.assertNotIn("Cache-Control", response.headers)
        response = self.client.get("/api/env/stations/evaluation?variable=pm10&resolution=weekly")
        self.assertEqual(response.get_json()["error"], "resolution must be hourly or daily.")
        response = self.client.get("/api/env/stations/evaluation?variable=pm10&resolution=daily&days=201")
        self.assertIn("between 1 and 200", response.get_json()["error"])
        response = self.client.get("/api/env/stations/evaluation?variable=pm10&days=181")
        self.assertIn("between 1 and 180", response.get_json()["error"])

    def test_the_numbers(self):
        response = self.client.get("/api/env/stations/evaluation?variable=pm10&days=30&include_empty=1")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(set(body), EVALUATION_KEYS | {"window_hours"})
        self.assertEqual((body["variable"], body["days"], body["resolution"]), ("pm10", 30, "hourly"))
        self.assertEqual((body["from"], body["to"]), (gf.as_utc(self.hour - timedelta(days=30)).isoformat(),
                                                       self.stamp(0)))
        self.assertEqual((body["window_hours"], body["min_pairs"]), (3, 10))
        self.assertEqual(body["pairs"], 15)
        self.assertEqual((body["stations_listed"], body["stations_with_pairs"]), (4, 2))
        self.assertIn("within 3 hours", body["note"])
        rows = {row["id"]: row for row in body["stations"]}
        self.assertEqual(set(rows), {"openaq:1", "openaq:2", "openaq:3", "openaq:4"},
                         "with include_empty every station measuring the variable has a row")
        for row in body["stations"]:
            self.assertEqual(set(row), {"id", "name"} | STATS_KEYS)
        names = [row["name"] for row in body["stations"]]
        self.assertEqual(names, sorted(names))

        agia = rows["openaq:1"]
        self.assertEqual(agia["name"], "Αγ. Παρασκευή")
        self.assertEqual(agia["n"], 12)
        self.assertEqual(agia["mean_obs"], 21.0)
        self.assertEqual(agia["mean_model"], 24.0)
        self.assertEqual((agia["bias"], agia["mae"], agia["rmse"], agia["r"]), (3.0, 3.0, 3.0, 1.0))

        patras = rows["openaq:2"]
        self.assertEqual(patras["n"], 3, "the -20 h measurement has no frame near it")
        self.assertEqual((patras["mean_obs"], patras["mean_model"]), (50.0, 45.0))
        self.assertEqual(patras["bias"], -5.0)
        self.assertEqual(patras["mae"], round(25 / 3, 2))
        self.assertEqual(patras["rmse"], round((275 / 3) ** 0.5, 2))
        self.assertIsNone(patras["r"], "three pairs are too few for a coefficient")

        for station_id in ("openaq:3", "openaq:4"):
            self.assertEqual(rows[station_id], {"id": station_id, "name": rows[station_id]["name"],
                                                **EMPTY_STATS})

        overall = body["overall"]
        pairs = self.agia + self.patras
        self.assertEqual(overall["n"], 15)
        self.assertEqual(overall["bias"], round((12 * 3 - 15) / 15, 2))
        self.assertEqual(overall["mae"], round((12 * 3 + 25) / 15, 2))
        self.assertEqual(overall["rmse"], round(((12 * 9 + 275) / 15) ** 0.5, 2))
        self.assertEqual(overall["r"], round(pearson([o for o, _ in pairs], [m for _, m in pairs]), 3))
        self.assertIn("OpenAQ", body["source"])
        self.assertEqual(response.headers["Cache-Control"], "public, max-age=600")

    def test_stations_without_a_pair_are_left_out_unless_asked_for(self):
        full = self.get("variable=pm10&include_empty=1")
        default = self.get()
        self.assertEqual(default["resolution"], "hourly", "hourly is the default")
        self.assertEqual([row["id"] for row in default["stations"]], ["openaq:1", "openaq:2"])
        self.assertEqual(default["stations"], [row for row in full["stations"] if row["n"] > 0])
        self.assertEqual((default["stations_listed"], default["stations_with_pairs"]), (4, 2),
                         "the counts say what was left out")
        self.assertEqual({key: value for key, value in default.items() if key != "stations"},
                         {key: value for key, value in full.items() if key != "stations"})
        for query in ("variable=pm10&include_empty=0", "variable=pm10&include_empty=",
                      "variable=pm10&include_empty=no", "variable=pm10&resolution=hourly"):
            self.assertEqual(len(self.get(query)["stations"]), 2, query)
        for query in ("variable=pm10&include_empty=true", "variable=pm10&include_empty=YES"):
            self.assertEqual(len(self.get(query)["stations"]), 4, query)
        # Both spellings are one cache entry: the full answer is kept, the rows are dropped per request.
        self.db[sf.OBS_COLLECTION].delete_many({})
        self.assertEqual(len(self.get("variable=pm10&include_empty=1")["stations"]), 4)
        self.assertEqual(len(self.get()["stations"]), 2)

    def test_the_day_window_bounds_the_pairs(self):
        insert_obs(self.db, "openaq:1", self.at(-30), pm10=10.0)
        insert_hourly(self.db, "pm10", self.at(-30), [10.0, 45.0, 1.0, 2.0, 3.0])
        self.assertEqual(self.get("variable=pm10&days=1")["pairs"], 15, "the -30 h pair is outside one day")
        self.assertEqual(self.get("variable=pm10&days=2")["pairs"], 16)
        self.assertEqual(self.get("variable=pm10")["days"], 30)

    def test_each_frame_is_decoded_once_for_all_stations(self):
        calls = []
        original = sf.frame_values

        def counting(document, n_cells):
            calls.append(document["timestamp"])
            return original(document, n_cells)

        sf.frame_values = counting
        try:
            body = self.get("variable=pm10&days=2")
        finally:
            sf.frame_values = original
        self.assertEqual(body["pairs"], 15)
        self.assertEqual(len(calls), 13, "the twelve frames plus the one with the empty cell")
        self.assertEqual(len(set(calls)), 13)

    def test_without_a_grid_or_frames_there_are_no_pairs_and_the_miss_is_not_remembered(self):
        self.db[gf.HOURLY_COLLECTION].delete_many({})
        body = self.get()
        self.assertEqual(body["pairs"], 0)
        self.assertEqual(body["overall"], EMPTY_STATS)
        self.assertEqual(body["stations"], [], "no station has a pair")
        self.assertEqual((body["stations_listed"], body["stations_with_pairs"]), (4, 0))
        self.assertEqual(len(self.get("variable=pm10&include_empty=1")["stations"]), 4)
        insert_hourly(self.db, "pm10", self.at(-1), [13.0, 45.0, 1.0, 2.0, 3.0])
        # One frame at -1 h pairs with every measurement within 3 h of it: Agia
        # Paraskevi's -1..-4 h and Patras's -1..-3 h.
        self.assertEqual(self.get()["pairs"], 7, "the frame that landed is seen at once")
        self.db[gf.GRIDS_COLLECTION].delete_many({})
        clear_station_cache()
        self.assertEqual(self.get()["pairs"], 0)

    def test_a_served_evaluation_outlives_its_documents_until_the_cache_is_cleared(self):
        self.assertEqual(self.get()["pairs"], 15)
        self.db[sf.OBS_COLLECTION].delete_many({})
        self.assertEqual(self.get()["pairs"], 15, "served from the worker's cache")
        clear_station_cache()
        self.assertEqual(self.get()["pairs"], 0)

    def test_another_variable_has_its_own_pairs(self):
        insert_obs(self.db, "openaq:3", self.at(-2), pm2_5=6.0)
        body = self.get("variable=pm2_5&include_empty=1")
        self.assertEqual(body["pairs"], 0, "no pm2_5 frame is stored and Sitia is off the grid anyway")
        self.assertEqual({row["id"] for row in body["stations"]}, {"openaq:1", "openaq:3"})
        self.assertEqual((body["stations_listed"], body["stations_with_pairs"]), (2, 0))


class TestDailyEvaluation(StationTestCase):
    """Hand-computed station-days on Europe/Athens calendar days.

    ``day(1)`` is yesterday, ``day(2)`` the day before, ``day(3)`` the one
    before that. Hours are seeded from each local day's first hour, so the
    figures hold on a 23- and a 25-hour day too.

    Agia Paraskevi (cell 0): yesterday 20 hours averaging 25 against a model
    of 28; day 2, 18 hours averaging 15 against 12; day 3, 17 hours only.
    Patras (cell 1): yesterday 20 hours of 50 against 45; day 2, 20 hours of
    40 but its cell holds no value; day 3, 18 hours of 60 against 66. Sitia
    is outside the grid and the fourth station's cell is on another grid.
    Today has measurements and a frame too, and is not a complete day.
    """

    def setUp(self):
        super().setUp()
        self.today = datetime.now(timezone.utc).astimezone(ATHENS).date()
        self.fill("openaq:1", 1, [20.0] * 10 + [30.0] * 10)
        self.fill("openaq:1", 2, [10.0] * 9 + [20.0] * 9)
        self.fill("openaq:1", 3, [99.0] * 17)
        self.fill("openaq:2", 1, [50.0] * 20)
        self.fill("openaq:2", 2, [40.0] * 20)
        self.fill("openaq:2", 3, [60.0] * 18)
        self.fill("openaq:3", 1, [12.0] * 20)
        self.fill("openaq:4", 1, [8.0] * 20)
        insert_daily(self.db, "pm10", self.day(1), [28.0, 45.0, 1.0, 2.0, 3.0], [9.0] * N_CELLS)
        insert_daily(self.db, "pm10", self.day(2), [12.0, NAN, 1.0, 2.0, 3.0], [9.0] * N_CELLS)
        insert_daily(self.db, "pm10", self.day(3), [40.0, 66.0, 1.0, 2.0, 3.0], [9.0] * N_CELLS)
        # Today: whatever has been measured so far, and the day's (forecast) frame.
        insert_obs(self.db, "openaq:1", sf.local_day_start(self.today), pm10=500.0)
        insert_daily(self.db, "pm10", self.today, [500.0] * N_CELLS, [500.0] * N_CELLS, is_forecast=True)

    def day(self, back: int) -> date:
        return self.today - timedelta(days=back)

    def fill(self, station_id, back, values, variable="pm10", first_hour=0):
        """One observation per hour from the local day's `first_hour`-th hour on."""
        start = sf.local_day_start(self.day(back))
        for index, value in enumerate(values):
            insert_obs(self.db, station_id, start + timedelta(hours=first_hour + index), **{variable: value})

    def get(self, query="variable=pm10&resolution=daily&days=30"):
        response = self.client.get(f"/api/env/stations/evaluation?{query}")
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()

    def test_the_numbers(self):
        response = self.client.get(
            "/api/env/stations/evaluation?variable=pm10&resolution=daily&days=30&include_empty=1")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(set(body), EVALUATION_KEYS | {"timezone", "min_hours_per_day", "series"})
        self.assertNotIn("window_hours", body, "no 3-hour matching between daily means")
        self.assertEqual((body["variable"], body["resolution"], body["days"]), ("pm10", "daily", 30))
        self.assertEqual((body["from"], body["to"]), (self.day(30).isoformat(), self.day(1).isoformat()),
                         "thirty complete local days ending yesterday")
        self.assertEqual((body["timezone"], body["min_hours_per_day"], body["min_pairs"]),
                         ("Europe/Athens", 18, 10))
        self.assertEqual(body["pairs"], 4)
        self.assertEqual((body["stations_listed"], body["stations_with_pairs"]), (4, 2))
        self.assertIn("daily means", body["note"])
        self.assertIn("OpenAQ", body["source"])
        rows = {row["id"]: row for row in body["stations"]}
        self.assertEqual(set(rows), {"openaq:1", "openaq:2", "openaq:3", "openaq:4"})
        for row in body["stations"]:
            self.assertEqual(set(row), {"id", "name"} | STATS_KEYS)
        names = [row["name"] for row in body["stations"]]
        self.assertEqual(names, sorted(names))

        agia = rows["openaq:1"]   # (25, 28) and (15, 12); 17 hours on day 3 are no day
        self.assertEqual(agia["n"], 2)
        self.assertEqual((agia["mean_obs"], agia["mean_model"]), (20.0, 20.0))
        self.assertEqual((agia["bias"], agia["mae"], agia["rmse"]), (0.0, 3.0, 3.0))
        self.assertIsNone(agia["r"], "two station-days are too few for a coefficient")

        patras = rows["openaq:2"]   # (50, 45) and (60, 66); its cell is empty on day 2
        self.assertEqual(patras["n"], 2)
        self.assertEqual((patras["mean_obs"], patras["mean_model"]), (55.0, 55.5))
        self.assertEqual(patras["bias"], 0.5)
        self.assertEqual(patras["mae"], 5.5)
        self.assertEqual(patras["rmse"], round((61 / 2) ** 0.5, 2))

        for station_id in ("openaq:3", "openaq:4"):   # off the grid; a cell on another grid
            self.assertEqual(rows[station_id], {"id": station_id, "name": rows[station_id]["name"],
                                                **EMPTY_STATS})

        overall = body["overall"]
        self.assertEqual(overall["n"], 4)
        self.assertEqual((overall["mean_obs"], overall["mean_model"]), (37.5, 37.75))
        self.assertEqual(overall["bias"], 0.25)
        self.assertEqual(overall["mae"], 4.25)
        self.assertEqual(overall["rmse"], round((79 / 4) ** 0.5, 2))
        self.assertIsNone(overall["r"])
        self.assertEqual(response.headers["Cache-Control"], "public, max-age=600")

    def test_the_series_is_the_mean_over_stations_per_day_oldest_first(self):
        body = self.get()
        self.assertEqual(body["series"], [
            {"date": self.day(3).isoformat(), "n": 1, "mean_obs": 60.0, "mean_model": 66.0},
            {"date": self.day(2).isoformat(), "n": 1, "mean_obs": 15.0, "mean_model": 12.0},
            {"date": self.day(1).isoformat(), "n": 2, "mean_obs": 37.5, "mean_model": 36.5},
        ])
        self.assertEqual(sum(point["n"] for point in body["series"]), body["pairs"])
        self.assertNotIn("series", self.client.get("/api/env/stations/evaluation?variable=pm10").get_json(),
                         "the hourly answer has no series")

    def test_empty_rows_are_left_out_by_default(self):
        body = self.get()
        self.assertEqual([row["id"] for row in body["stations"]], ["openaq:1", "openaq:2"])
        self.assertEqual((body["stations_listed"], body["stations_with_pairs"]), (4, 2))
        self.assertEqual(len(self.get("variable=pm10&resolution=daily&include_empty=1")["stations"]), 4)

    def test_the_window_is_complete_local_days_ending_yesterday(self):
        one = self.get("variable=pm10&resolution=daily&days=1")
        self.assertEqual((one["from"], one["to"]), (self.day(1).isoformat(), self.day(1).isoformat()))
        self.assertEqual(one["pairs"], 2, "today's measurement and frame are not part of any window")
        self.assertEqual([point["date"] for point in one["series"]], [self.day(1).isoformat()])
        self.assertEqual(self.get("variable=pm10&resolution=daily&days=2")["pairs"], 3)
        self.assertEqual(self.get("variable=pm10&resolution=daily&days=3")["pairs"], 4)
        default = self.get("variable=pm10&resolution=daily")
        self.assertEqual((default["days"], default["pairs"]), (30, 4))
        longest = self.get("variable=pm10&resolution=daily&days=200")
        self.assertEqual((longest["from"], longest["pairs"]), (self.day(200).isoformat(), 4))
        self.assertEqual(self.get("variable=pm10&resolution=DAILY&days=181")["resolution"], "daily",
                         "more than the hourly evaluation's 180 days")

    def test_eighteen_hours_make_a_day_seventeen_do_not(self):
        self.db[sf.OBS_COLLECTION].delete_many({})
        self.fill("openaq:1", 1, [30.0] * 17)
        self.assertEqual(self.get()["pairs"], 0)
        self.fill("openaq:1", 1, [64.0], first_hour=17)       # the eighteenth hour
        body = self.get()
        self.assertEqual(body["pairs"], 1)
        self.assertEqual(body["overall"]["mean_obs"], round((17 * 30 + 64) / 18, 2))
        self.assertEqual(body["overall"]["mean_model"], 28.0)

    def test_a_missing_value_is_not_an_hour(self):
        self.db[sf.OBS_COLLECTION].delete_many({})
        self.fill("openaq:1", 1, [30.0] * 17)
        self.fill("openaq:1", 1, [7.0], variable="pm2_5", first_hour=17)   # the hour has pm2_5 only
        self.fill("openaq:1", 1, [NAN], first_hour=18)                     # a stored NaN
        self.assertEqual(self.get()["pairs"], 0)

    def test_the_hours_around_midnight_belong_to_their_own_local_day(self):
        self.db[sf.OBS_COLLECTION].delete_many({})
        self.fill("openaq:1", 1, [30.0] * 17)
        midnight = sf.local_day_start(self.day(1))             # 22:00 or 21:00 UTC of the day before
        self.assertIn(midnight.hour, (21, 22))
        insert_obs(self.db, "openaq:1", midnight - timedelta(hours=1), pm10=30.0)   # day 2's last hour
        self.fill("openaq:1", 0, [30.0], first_hour=1)                               # one of today's hours
        self.assertEqual(self.get()["pairs"], 0, "seventeen hours of yesterday, whatever lies around them")
        last_hour = sf.local_day_start(self.today) - timedelta(hours=1)             # yesterday 23:00 local
        insert_obs(self.db, "openaq:1", last_hour, pm10=30.0)
        body = self.get()
        self.assertEqual(body["pairs"], 1)
        self.assertEqual([point["date"] for point in body["series"]], [self.day(1).isoformat()])

    def test_a_day_without_a_frame_or_with_an_empty_cell_makes_no_pair(self):
        self.db[gf.DAILY_COLLECTION].delete_many({"date": self.day(1).isoformat()})
        body = self.get()
        self.assertEqual(body["pairs"], 2, "day 2 of Agia Paraskevi and day 3 of Patras remain")
        self.assertEqual([point["date"] for point in body["series"]],
                         [self.day(3).isoformat(), self.day(2).isoformat()])
        clear_station_cache()
        insert_daily(self.db, "pm10", self.day(1), [NAN, NAN, 1.0, 2.0, 3.0], [9.0] * N_CELLS)
        self.assertEqual(self.get()["pairs"], 2)

    def test_only_the_mean_of_the_current_grid_and_variable_is_read(self):
        self.db[gf.DAILY_COLLECTION].delete_many({})
        insert_daily(self.db, "pm10", self.day(1), [1.0] * 4, [1.0] * 4, grid_id="another_grid")
        insert_daily(self.db, "pm2_5", self.day(1), [1.0] * N_CELLS, [1.0] * N_CELLS)
        body = self.get()
        self.assertEqual(body["pairs"], 0, "the fourth station's cell 3 on another grid is never paired")
        insert_daily(self.db, "pm10", self.day(1), [28.0, 45.0, 1.0, 2.0, 3.0], [900.0] * N_CELLS)
        body = self.get()
        self.assertEqual(body["pairs"], 2)
        self.assertEqual(body["overall"]["mean_model"], 36.5, "the day's mean, not its maximum")

    def test_another_variable_has_its_own_days(self):
        # Yesterday's twenty documents of Agia Paraskevi carry a pm2_5 value beside the pm10 one.
        start, end = sf.daily_window_bounds(self.day(1), self.day(1))
        updated = self.db[sf.OBS_COLLECTION].update_many(
            {"station_id": "openaq:1", "timestamp": {"$gte": start, "$lt": end}},
            {"$set": {"values.pm2_5": 8.0}})
        self.assertEqual(updated.modified_count, 20)
        insert_daily(self.db, "pm2_5", self.day(1), [11.0] * N_CELLS, [20.0] * N_CELLS)
        body = self.get("variable=pm2_5&resolution=daily&include_empty=1")
        self.assertEqual(body["pairs"], 1)
        self.assertEqual({row["id"] for row in body["stations"]}, {"openaq:1", "openaq:3"})
        self.assertEqual((body["overall"]["mean_obs"], body["overall"]["bias"]), (8.0, 3.0))

    def test_a_coefficient_from_ten_station_days(self):
        self.db[sf.OBS_COLLECTION].delete_many({})
        self.db[gf.DAILY_COLLECTION].delete_many({})
        for back in range(1, 13):
            self.fill("openaq:1", back, [10.0 + 2 * back] * 18)
            insert_daily(self.db, "pm10", self.day(back), [13.0 + 2 * back, 45.0, 1.0, 2.0, 3.0],
                         [99.0] * N_CELLS)
        body = self.get()
        self.assertEqual(body["pairs"], 12)
        self.assertEqual(len(body["series"]), 12)
        row = body["stations"][0]
        self.assertEqual((row["id"], row["n"], row["bias"], row["mae"], row["rmse"], row["r"]),
                         ("openaq:1", 12, 3.0, 3.0, 3.0, 1.0))
        self.assertIsNone(self.get("variable=pm10&resolution=daily&days=9")["overall"]["r"],
                          "nine station-days are one too few")

    def test_each_daily_frame_is_decoded_once_and_no_hourly_frame_is_read(self):
        insert_hourly(self.db, "pm10", self.hour - timedelta(hours=30), [1.0] * N_CELLS)
        calls, hourly_calls = [], []
        original, original_hourly = sf.daily_frame_values, sf.frame_values

        def counting(document, n_cells, stat="mean"):
            calls.append((document["date"], stat))
            return original(document, n_cells, stat)

        def counting_hourly(document, n_cells):
            hourly_calls.append(document["timestamp"])
            return original_hourly(document, n_cells)

        sf.daily_frame_values, sf.frame_values = counting, counting_hourly
        try:
            body = self.get()
        finally:
            sf.daily_frame_values, sf.frame_values = original, original_hourly
        self.assertEqual(body["pairs"], 4)
        self.assertEqual(sorted(calls), [(self.day(back).isoformat(), "mean") for back in (3, 2, 1)],
                         "three frames in the window; today's is outside it")
        self.assertEqual(hourly_calls, [])

    def test_without_a_grid_or_frames_there_are_no_pairs_and_the_miss_is_not_remembered(self):
        self.db[gf.DAILY_COLLECTION].delete_many({})
        body = self.get()
        self.assertEqual((body["pairs"], body["overall"], body["stations"], body["series"]),
                         (0, EMPTY_STATS, [], []))
        self.assertEqual((body["stations_listed"], body["stations_with_pairs"]), (4, 0))
        self.assertEqual((body["from"], body["to"]), (self.day(30).isoformat(), self.day(1).isoformat()))
        insert_daily(self.db, "pm10", self.day(1), [28.0, 45.0, 1.0, 2.0, 3.0], [9.0] * N_CELLS)
        self.assertEqual(self.get()["pairs"], 2, "the frame that landed is seen at once")
        self.db[gf.GRIDS_COLLECTION].delete_many({})
        clear_station_cache()
        self.assertEqual(self.get()["pairs"], 0)

    def test_each_resolution_has_its_own_cache_entry(self):
        # Patras has no document today, so the last hour's cannot collide with a seeded one.
        insert_obs(self.db, "openaq:2", self.hour - timedelta(hours=1), pm10=10.0)
        insert_hourly(self.db, "pm10", self.hour - timedelta(hours=1), [13.0, 45.0, 1.0, 2.0, 3.0])
        hourly = self.get("variable=pm10&days=30")
        daily = self.get("variable=pm10&resolution=daily&days=30")
        self.assertEqual((hourly["resolution"], daily["resolution"]), ("hourly", "daily"))
        self.assertGreaterEqual(hourly["pairs"], 1)
        self.assertNotEqual(hourly["from"], daily["from"])
        self.assertEqual(daily["pairs"], 4)
        self.db[sf.OBS_COLLECTION].delete_many({})
        self.db[gf.DAILY_COLLECTION].delete_many({})
        self.assertEqual(self.get("variable=pm10&resolution=daily&days=30"), daily,
                         "served from the worker's cache")
        self.assertEqual(self.get("variable=pm10&days=30"), hourly)
        self.assertEqual(self.get("variable=pm10&resolution=daily&days=29")["pairs"], 0,
                         "another window is another entry")
        clear_station_cache()
        self.assertEqual(self.get("variable=pm10&resolution=daily&days=30")["pairs"], 0)
        self.assertEqual(self.get("variable=pm10&days=30")["pairs"], 0)


class TestPointNearestStation(StationTestCase):
    def setUp(self):
        super().setUp()
        insert_obs(self.db, "openaq:1", self.at(-1), pm10=31.04, pm2_5=17.5)
        insert_obs(self.db, "openaq:1", self.at(-2), pm10=29.0)
        insert_hourly(self.db, "pm10", self.at(-1), [24.0, 60.0, 1.0, 2.0, 3.0])

    def test_the_nearest_station_with_its_measurement_for_the_hour(self):
        body = self.client.get("/api/env/grid/point?lat=38.05&lon=23.05").get_json()
        self.assertEqual(body["nearest_station"], {
            "id": "openaq:1", "name": "Αγ. Παρασκευή", "network": NETWORK, "distance_km": 0.0,
            "observed_at": self.stamp(-1), "values": {"pm10": 31.0, "pm2_5": 17.5},
        })
        self.assertEqual(body["readings"]["pm10"]["value"], 24.0, "the model reading of the same cell stays")

    def test_the_hour_asked_for_selects_the_measurement(self):
        body = self.client.get(f"/api/env/grid/point?lat=38.05&lon=23.05&at={iso(self.at(-2))}").get_json()
        self.assertEqual(body["nearest_station"]["observed_at"], self.stamp(-2))
        self.assertEqual(body["nearest_station"]["values"], {"pm10": 29.0})
        body = self.client.get(f"/api/env/grid/point?lat=38.05&lon=23.05&at={iso(self.at(-6))}").get_json()
        self.assertEqual(body["nearest_station"]["id"], "openaq:1", "named even without a value")
        self.assertIsNone(body["nearest_station"]["observed_at"])
        self.assertEqual(body["nearest_station"]["values"], {})

    def test_a_point_more_than_thirty_kilometres_from_every_station(self):
        body = self.client.get("/api/env/grid/point?lat=41.0&lon=20.0").get_json()
        self.assertIsNone(body["cell"])
        self.assertIsNone(body["nearest_station"])
        body = self.client.get("/api/env/grid/point?lat=38.05&lon=23.25").get_json()   # the sea cell
        self.assertEqual(body["nearest_station"]["id"], "openaq:2")
        self.assertTrue(0 < body["nearest_station"]["distance_km"] < 12)


@requires_mongomock
@requires_real_grid
class TestRealGrid(unittest.TestCase):
    """A station on the committed grid (2,955 cells) reads the value of its own cell."""

    def setUp(self):
        self.app, self.db = make_app()
        self.client = self.app.test_client()
        self.hour = this_hour()
        self.grid = json.loads(REAL_GRID_PATH.read_text(encoding="utf-8"))
        self.grid_id = seed_grid(self.db, self.grid)
        definition = dict(self.grid, _id=self.grid_id)
        cell = gf.cell_at(definition, gf.cell_lookup(definition), 37.995, 23.819)
        self.cell_index = cell["index"]
        seed_stations(self.db, [station("openaq:2162", "Αγ. Παρασκευή", 37.995, 23.819, ["pm10", "pm2_5"],
                                        {"grid_id": self.grid_id, "cell_index": self.cell_index})])
        values = np.array([float(i) if c[2] else float("nan") for i, c in enumerate(self.grid["cells"])],
                          dtype="<f4")
        insert_hourly(self.db, "pm10", self.hour - timedelta(hours=1), values, grid_id=self.grid_id)
        insert_obs(self.db, "openaq:2162", self.hour - timedelta(hours=1), pm10=31.0)

    def test_the_station_reads_its_own_cell(self):
        self.assertEqual(self.grid_id, "greece_0.1deg_v2")
        self.assertTrue(self.grid["cells"][self.cell_index][2], "Agia Paraskevi is on land")
        body = self.client.get("/api/env/stations?variable=pm10").get_json()
        self.assertEqual(body["count"], 1)
        entry = body["stations"][0]
        self.assertEqual(entry["cell_index"], self.cell_index)
        self.assertEqual(entry["model"]["value"], float(self.cell_index))
        self.assertEqual(entry["value"], 31.0)
        series = self.client.get("/api/env/stations/openaq:2162?variable=pm10&hours=24").get_json()
        self.assertEqual(series["series"][-2], {"t": gf.as_utc(self.hour - timedelta(hours=1)).isoformat(),
                                                "obs": 31.0, "model": float(self.cell_index)})
        evaluation = self.client.get("/api/env/stations/evaluation?variable=pm10&days=1").get_json()
        self.assertEqual(evaluation["pairs"], 1)
        self.assertEqual(evaluation["overall"]["bias"], round(self.cell_index - 31.0, 2))

    def test_the_daily_evaluation_reads_the_stations_own_cell(self):
        yesterday = datetime.now(timezone.utc).astimezone(ATHENS).date() - timedelta(days=1)
        start = sf.local_day_start(yesterday)
        # Just after local midnight the measurement seeded in setUp is one of yesterday's hours.
        self.db[sf.OBS_COLLECTION].delete_many({})
        for hour in range(18):
            insert_obs(self.db, "openaq:2162", start + timedelta(hours=hour), pm10=20.0)
        mean = np.array([float(i) / 10 for i in range(len(self.grid["cells"]))], dtype="<f4")
        insert_daily(self.db, "pm10", yesterday, mean, mean, grid_id=self.grid_id)
        url = "/api/env/stations/evaluation?variable=pm10&resolution=daily&days=7"
        body = self.client.get(url).get_json()
        self.assertEqual(body["pairs"], 1)
        self.assertEqual(body["overall"]["mean_obs"], 20.0)
        self.assertEqual(body["overall"]["mean_model"], round(float(np.float32(self.cell_index / 10)), 2))
        self.assertEqual(body["series"][0]["date"], yesterday.isoformat())
        point = self.client.get("/api/env/grid/point?lat=37.9838&lon=23.7275").get_json()
        self.assertEqual(point["nearest_station"]["id"], "openaq:2162")
        self.assertTrue(5 < point["nearest_station"]["distance_km"] < 12)


if __name__ == "__main__":
    unittest.main()
