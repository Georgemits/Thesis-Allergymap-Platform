"""Unit tests for the station store.

The database parts run against mongomock, with the bulk writer swapped for
single writes because mongomock's bulk API lags behind pymongo's; they are
skipped without mongomock. The pure helpers run everywhere.
"""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import station_store as ss  # noqa: E402

try:
    import mongomock
except ImportError:  # pragma: no cover - optional test dependency
    mongomock = None

UTC = timezone.utc
NAN = float("nan")


def station(station_id="openaq:2162", name="Αγ. Παρασκευή", lat=37.995, lon=23.819):
    """A station document as `station_fetcher.normalise_location` builds it."""
    return {
        "_id": station_id,
        "provider": station_id.split(":")[0],
        "provider_id": int(station_id.split(":")[1]),
        "name": name,
        "network": "ΕΔΠΑΡ (Ministry of Environment) via EEA / OpenAQ",
        "country": "GR",
        "lat": lat, "lon": lon,
        "location": {"type": "Point", "coordinates": [lon, lat]},
        "elevation_m": None,
        "sensors": [{"sensor_id": 4431, "variable": "pm10", "units": "µg/m³"},
                    {"sensor_id": 4432, "variable": "pm2_5", "units": "µg/m³"}],
        "variables": ["pm10", "pm2_5"],
        "grid": {"grid_id": "greece_0.1deg_v2", "cell_index": 1234},
        "is_monitor": True,
        "first_seen": datetime(2016, 11, 26, 23, tzinfo=UTC),
        "last_seen": datetime(2026, 11, 9, 12, tzinfo=UTC),
    }


class PureHelperTests(unittest.TestCase):
    def test_provider_of(self):
        self.assertEqual(ss.provider_of("openaq:2162"), "openaq")
        self.assertEqual(ss.provider_of("noa:ATH-01:x"), "noa")

    def test_storable_values(self):
        self.assertTrue(ss._storable(3))
        self.assertTrue(ss._storable(3.5))
        for bad in (None, NAN, float("inf"), True, "3"):
            with self.subTest(bad=bad):
                self.assertFalse(ss._storable(bad))

    def test_indexes_match_the_spec(self):
        unique = [(collection, keys) for collection, keys, options in ss.INDEXES if options.get("unique")]
        self.assertEqual(unique, [(ss.OBS_COLLECTION, [("station_id", 1), ("timestamp", -1)])])
        station_keys = [keys[0] for collection, keys, _ in ss.INDEXES if collection == ss.STATIONS_COLLECTION]
        self.assertEqual(station_keys, [("location", "2dsphere"), ("provider", 1), ("variables", 1)])


@unittest.skipUnless(mongomock is not None, "mongomock is not installed (pip install mongomock)")
class StationDocumentTests(unittest.TestCase):
    def setUp(self):
        self.db = mongomock.MongoClient(tz_aware=True)["allergymap_test"]
        patcher = mock.patch.object(ss, "_apply", ss.apply_one_by_one)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.now = datetime(2026, 11, 9, 12, 20, tzinfo=UTC)

    def test_indexes_are_created(self):
        ss.ensure_indexes(self.db)
        obs = self.db[ss.OBS_COLLECTION].index_information()
        unique = [info for info in obs.values() if info.get("unique")]
        self.assertEqual(len(unique), 1)
        self.assertEqual([k for k, _ in unique[0]["key"]], ["station_id", "timestamp"])
        stations = self.db[ss.STATIONS_COLLECTION].index_information()
        self.assertIn("location_2dsphere", stations)

    def test_stations_are_inserted_then_refreshed_in_place(self):
        inserted, modified = ss.upsert_stations(self.db, [station(), station("openaq:7", "Patras")], self.now)
        self.assertEqual((inserted, modified), (2, 0))
        later = self.now + timedelta(days=1)
        renamed = station()
        renamed["name"] = "Agia Paraskevi"
        inserted, modified = ss.upsert_stations(self.db, [renamed], later)
        self.assertEqual((inserted, modified), (0, 1))
        self.assertEqual(self.db[ss.STATIONS_COLLECTION].count_documents({}), 2)
        doc = self.db[ss.STATIONS_COLLECTION].find_one({"_id": "openaq:2162"})
        self.assertEqual(doc["name"], "Agia Paraskevi")
        self.assertEqual(doc["updated_at"], later)
        self.assertEqual(doc["location"]["coordinates"], [23.819, 37.995])
        self.assertEqual(doc["grid"]["cell_index"], 1234)

    def test_loading_by_provider(self):
        ss.upsert_stations(self.db, [station("openaq:7", "Patras"), station()], self.now)
        self.db[ss.STATIONS_COLLECTION].insert_one({"_id": "noa:1", "provider": "noa"})
        self.assertEqual(ss.station_ids(self.db, "openaq"), ["openaq:2162", "openaq:7"])
        self.assertEqual([d["_id"] for d in ss.load_stations(self.db, "openaq")], ["openaq:2162", "openaq:7"])
        self.assertEqual(ss.load_stations(self.db, "meteo"), [])

    def test_stations_updated_at_is_the_newest_refresh(self):
        self.assertIsNone(ss.stations_updated_at(self.db, "openaq"))
        ss.upsert_stations(self.db, [station()], self.now)
        ss.upsert_stations(self.db, [station("openaq:7")], self.now + timedelta(hours=1))
        self.assertEqual(ss.stations_updated_at(self.db, "openaq"), self.now + timedelta(hours=1))
        self.assertIsNone(ss.stations_updated_at(self.db, "noa"))


@unittest.skipUnless(mongomock is not None, "mongomock is not installed (pip install mongomock)")
class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.db = mongomock.MongoClient(tz_aware=True)["allergymap_test"]
        patcher = mock.patch.object(ss, "_apply", ss.apply_one_by_one)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.now = datetime(2026, 11, 9, 12, 20, tzinfo=UTC)
        self.hour = datetime(2026, 11, 9, 12, tzinfo=UTC)

    def doc(self, station_id="openaq:2162", stamp=None):
        return self.db[ss.OBS_COLLECTION].find_one({"station_id": station_id,
                                                    "timestamp": stamp or self.hour})

    def test_one_document_per_station_and_hour_with_only_the_variables_present(self):
        rows = [("openaq:2162", self.hour, "pm10", 31.0), ("openaq:2162", self.hour, "pm2_5", 17.5),
                ("openaq:7", self.hour, "pm10", 12)]
        inserted, modified = ss.upsert_observations(self.db, rows, self.now)
        self.assertEqual((inserted, modified), (2, 0))
        doc = self.doc()
        self.assertEqual(doc["values"], {"pm10": 31.0, "pm2_5": 17.5})
        self.assertEqual(doc["provider"], "openaq")
        self.assertEqual(doc["fetched_at"], self.now)
        self.assertEqual(doc["timestamp"], self.hour)
        self.assertEqual(self.doc("openaq:7")["values"], {"pm10": 12.0})
        self.assertIsInstance(self.doc("openaq:7")["values"]["pm10"], float)

    def test_a_new_value_overwrites_but_a_missing_variable_never_deletes(self):
        ss.upsert_observations(self.db, [("openaq:2162", self.hour, "pm10", 31.0),
                                         ("openaq:2162", self.hour, "pm2_5", 17.5)], self.now)
        later = self.now + timedelta(hours=1)
        inserted, modified = ss.upsert_observations(
            self.db, [("openaq:2162", self.hour, "pm10", 29.0)], later)      # revised, pm2_5 absent
        self.assertEqual((inserted, modified), (0, 1))
        doc = self.doc()
        self.assertEqual(doc["values"], {"pm10": 29.0, "pm2_5": 17.5})
        self.assertEqual(doc["fetched_at"], later)
        self.assertEqual(self.db[ss.OBS_COLLECTION].count_documents({}), 1)

    def test_rerunning_the_same_rows_changes_nothing(self):
        rows = [("openaq:2162", self.hour, "pm10", 31.0)]
        ss.upsert_observations(self.db, rows, self.now)
        self.assertEqual(ss.upsert_observations(self.db, rows, self.now), (0, 0))

    def test_nan_none_and_booleans_are_never_stored(self):
        rows = [("openaq:2162", self.hour, "pm10", NAN), ("openaq:2162", self.hour, "pm2_5", None),
                ("openaq:2162", self.hour, "pm10", True), ("openaq:7", self.hour, "pm10", 5.0)]
        inserted, _ = ss.upsert_observations(self.db, rows, self.now)
        self.assertEqual(inserted, 1)
        self.assertIsNone(self.doc())

    def test_the_last_row_for_a_variable_wins_within_one_write(self):
        rows = [("openaq:2162", self.hour, "pm10", 31.0), ("openaq:2162", self.hour, "pm10", 33.0)]
        ss.upsert_observations(self.db, rows, self.now)
        self.assertEqual(self.doc()["values"], {"pm10": 33.0})

    def test_naive_timestamps_are_taken_as_utc(self):
        naive = self.hour.replace(tzinfo=None)
        ss.upsert_observations(self.db, [("openaq:2162", naive, "pm10", 1.0)], self.now)
        self.assertIsNotNone(self.doc())

    def test_latest_timestamp(self):
        self.assertIsNone(ss.latest_timestamp(self.db, "openaq:2162"))
        rows = [("openaq:2162", self.hour - timedelta(hours=2), "pm10", 1.0),
                ("openaq:2162", self.hour, "pm10", 2.0),
                ("openaq:7", self.hour + timedelta(hours=1), "pm10", 3.0)]
        ss.upsert_observations(self.db, rows, self.now)
        self.assertEqual(ss.latest_timestamp(self.db, "openaq:2162"), self.hour)

    def test_prune_deletes_only_observations_older_than_the_window(self):
        rows = [("openaq:2162", self.now - timedelta(days=age), "pm10", 1.0) for age in (1, 399, 401)]
        ss.upsert_observations(self.db, rows, self.now)
        self.assertEqual(ss.prune_observations(self.db, self.now, 400), 1)
        self.assertEqual(self.db[ss.OBS_COLLECTION].count_documents({}), 2)
        self.assertEqual(ss.prune_observations(self.db, self.now, 0), 0)
        self.assertEqual(ss.prune_observations(self.db, self.now, None), 0)
        self.assertEqual(self.db[ss.OBS_COLLECTION].count_documents({}), 2)


if __name__ == "__main__":
    unittest.main()
