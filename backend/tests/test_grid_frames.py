"""Unit tests for app.services.grid_frames (pure, no Flask, no Mongo)."""

import json
import math
import sys
import unittest
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import grid_frames as gf  # noqa: E402
from app.services.risk import LEVEL_NAMES, SCALES, VARIABLE_SCALES  # noqa: E402
from app.utils.geo import GREEK_CITIES  # noqa: E402

NOW = datetime(2026, 11, 6, 12, 30, tzinfo=timezone.utc)
HOUR = NOW.replace(minute=0)

#: The collector's committed grid. Present in a repository checkout; absent in
#: the backend Docker image (which copies backend/ and frontend/ only), where
#: the tests that cross-check against it are skipped.
REAL_GRID_PATH = Path(__file__).resolve().parents[2] / "data_collection" / "greece_grid.json"
requires_real_grid = unittest.skipUnless(
    REAL_GRID_PATH.is_file(),
    f"{REAL_GRID_PATH} is not available (run the tests from a repository checkout)",
)

#: A 2 x 3 grid: row 0 at lat 38.0-38.1, col 0 at lon 23.0-23.1; cell (1, 1)
#: is not sampled at all, cell (0, 2) is sea.
GRID = {
    "_id": "test_grid",
    "cell_size_deg": 0.1,
    "lat_min": 38.0,
    "lon_min": 23.0,
    "n_lat": 2,
    "n_lon": 3,
    "cells": [[0, 0, 1], [0, 1, 1], [0, 2, 0], [1, 0, 1], [1, 2, 1]],
    "cells_format": "[row, col, land]",
    "source": "test",
    "updated_at": NOW,
}


def encode(values) -> bytes:
    """Encode a frame the way the collector does (float32le+zlib)."""
    return zlib.compress(np.asarray(values, dtype="<f4").tobytes())


def hourly_doc(variable, values, hours_from_now=0, **extra) -> dict:
    """A minimal env_grid_hourly document (timestamps naive, as pymongo returns them)."""
    doc = {
        "grid_id": GRID["_id"], "variable": variable,
        "timestamp": (HOUR + timedelta(hours=hours_from_now)).replace(tzinfo=None),
        "values": encode(values), "encoding": gf.ENCODING, "n_cells": len(values),
        "coverage": 0.8, "is_forecast": hours_from_now > 0, "source": "open_meteo",
        "fetched_at": NOW.replace(tzinfo=None),
    }
    doc.update(extra)
    return doc


def load_real_grid() -> dict:
    """The committed greece_grid.json as the collector stores it (grid_id -> _id)."""
    grid = json.loads(REAL_GRID_PATH.read_text(encoding="utf-8"))
    grid["_id"] = grid.pop("grid_id")
    return grid


class TestDecoding(unittest.TestCase):
    def test_round_trip_keeps_values_and_nan(self):
        decoded = gf.decode_values(encode([1.5, float("nan"), 0.0]), 3)
        self.assertEqual(decoded.dtype, np.dtype("<f4"))
        self.assertEqual(decoded[0], 1.5)
        self.assertTrue(np.isnan(decoded[1]))
        self.assertEqual(decoded[2], 0.0)

    def test_unknown_encoding_is_refused(self):
        with self.assertRaises(ValueError):
            gf.decode_values(encode([1.0]), 1, encoding="float64le")

    def test_length_mismatch_is_refused(self):
        with self.assertRaises(ValueError):
            gf.decode_values(encode([1.0, 2.0]), 3)

    def test_values_to_json_rounds_to_one_decimal_and_nulls_nan(self):
        array = np.array([1.26, 1.24, float("nan"), 0.0, 1500.049], dtype="<f4")
        self.assertEqual(gf.values_to_json(array), [1.3, 1.2, None, 0.0, 1500.0])
        for value in gf.values_to_json(array):
            self.assertIn(type(value), (float, type(None)))

    def test_values_to_json_takes_plain_lists_too(self):
        self.assertEqual(gf.values_to_json([2.56, float("nan")]), [2.6, None])


class TestScales(unittest.TestCase):
    def test_pollen_scale_is_the_risk_scores(self):
        scale = gf.scale_for("olive_pollen")
        self.assertEqual(scale["name"], "nab_trees")
        self.assertEqual(scale["edges"], [1, 15, 90, 1500])
        self.assertEqual(scale["levels"], ["none", "low", "moderate", "high", "very high"])
        self.assertIn("National Allergy Bureau", scale["source"])

    def test_particulate_scale_is_the_european_index(self):
        scale = gf.scale_for("pm2_5")
        self.assertEqual(scale["name"], "eaqi_pm2_5")
        self.assertEqual(scale["edges"], list(SCALES["eaqi_pm2_5"]))
        self.assertIn("European Air Quality Index", scale["source"])
        self.assertEqual(gf.scale_for("dust")["name"], "eaqi_pm10", "dust reads on the PM10 bands")

    def test_every_variable_has_a_scale_and_a_catalogue_entry(self):
        catalogue = gf.variable_catalogue()
        self.assertEqual([entry["key"] for entry in catalogue], list(gf.VARIABLES))
        for entry in catalogue:
            with self.subTest(variable=entry["key"]):
                self.assertEqual(set(entry),
                                 {"key", "label", "group", "category", "unit", "allergen", "scale"})
                self.assertEqual(set(entry["scale"]), {"name", "kind", "source", "edges", "levels"})
                if entry["group"] == "weather":
                    self.assertEqual(entry["scale"]["kind"], "classes")
                    self.assertIsNone(entry["scale"]["levels"])
                    self.assertIsNone(entry["allergen"])
                else:
                    self.assertEqual(entry["scale"]["kind"], "levels")
                    self.assertEqual(entry["scale"]["name"], VARIABLE_SCALES[entry["key"]])

    def test_weather_has_classes_of_equal_width_and_no_levels(self):
        temperature = gf.scale_for("temperature_2m")
        self.assertEqual(temperature["edges"], [0, 5, 10, 15, 20, 25, 30, 35, 40])
        humidity = gf.scale_for("relative_humidity_2m")
        self.assertEqual(humidity["edges"], [20, 30, 40, 50, 60, 70, 80, 90])
        for scale in (temperature, humidity):
            steps = {b - a for a, b in zip(scale["edges"], scale["edges"][1:])}
            self.assertEqual(len(steps), 1)
            self.assertIn("No allergy threshold", scale["source"])
        # A temperature is never called "high": there is no published level.
        self.assertIsNone(gf.level_of("temperature_2m", 41.0))
        self.assertIsNone(gf.level_of("relative_humidity_2m", 95.0))

    def test_three_categories_cover_every_variable_once(self):
        categories = gf.category_catalogue()
        self.assertEqual([c["key"] for c in categories], ["allergens", "weather", "particles"])
        self.assertEqual(categories[0]["variables"],
                         ["olive_pollen", "grass_pollen", "birch_pollen", "alder_pollen",
                          "ragweed_pollen", "mugwort_pollen"])
        self.assertEqual(categories[1]["variables"], ["temperature_2m", "relative_humidity_2m"])
        self.assertEqual(categories[2]["variables"], ["dust", "pm10", "pm2_5"])
        listed = [key for category in categories for key in category["variables"]]
        self.assertEqual(sorted(listed), sorted(gf.VARIABLES))
        for key in gf.VARIABLES:
            self.assertIn(gf.category_of(key), {"allergens", "weather", "particles"})

    def test_level_edges_belong_to_the_upper_band(self):
        # NAB trees: low from 1, moderate from 15, high from 90, very high from 1500.
        cases = [(0, "none"), (0.9, "none"), (1, "low"), (14.9, "low"), (15, "moderate"),
                 (89.9, "moderate"), (90, "high"), (1500, "very high"), (99999, "very high")]
        for value, name in cases:
            with self.subTest(value=value):
                level = gf.level_of("olive_pollen", value)
                self.assertEqual(level["name"], name)
                self.assertEqual(LEVEL_NAMES[level["index"]], name)

    def test_level_of_a_missing_value_is_none_not_the_none_band(self):
        self.assertIsNone(gf.level_of("olive_pollen", None))
        self.assertIsNone(gf.level_of("olive_pollen", float("nan")))
        self.assertIsNone(gf.level_of("olive_pollen", np.float32("nan")))
        self.assertEqual(gf.level_of("olive_pollen", np.float32(20))["name"], "moderate")

    def test_the_same_value_is_a_different_level_per_variable(self):
        self.assertEqual(gf.level_of("grass_pollen", 20)["name"], "high")
        self.assertEqual(gf.level_of("olive_pollen", 20)["name"], "moderate")
        self.assertEqual(gf.level_of("pm10", 20)["name"], "low")


class TestGeometry(unittest.TestCase):
    def setUp(self):
        self.lookup = gf.cell_lookup(GRID)

    def test_lookup_maps_row_col_to_frame_index(self):
        self.assertEqual(self.lookup, {(0, 0): 0, (0, 1): 1, (0, 2): 2, (1, 0): 3, (1, 2): 4})

    def test_point_inside_a_sampled_cell(self):
        cell = gf.cell_at(GRID, self.lookup, 38.05, 23.15)
        self.assertEqual(cell, {"index": 1, "row": 0, "col": 1, "land": True,
                                "centre": {"lat": 38.05, "lon": 23.15}})

    def test_sea_cells_say_so(self):
        self.assertFalse(gf.cell_at(GRID, self.lookup, 38.05, 23.25)["land"])

    def test_points_off_the_grid(self):
        for lat, lon in [(37.95, 23.05), (38.25, 23.05), (38.05, 22.95), (38.05, 23.35),
                         (38.15, 23.15)]:   # the last one is the unsampled (1, 1) cell
            with self.subTest(lat=lat, lon=lon):
                self.assertIsNone(gf.cell_at(GRID, self.lookup, lat, lon))

    def test_a_point_exactly_on_a_cell_edge_belongs_to_the_upper_cell(self):
        # (38.1 - 38.0) / 0.1 is 0.99999... in binary; without the epsilon the
        # row would be 0. The same at the lower-left corner of the grid.
        self.assertEqual(gf.cell_at(GRID, self.lookup, 38.1, 23.0)["row"], 1)
        self.assertEqual(gf.cell_at(GRID, self.lookup, 38.0, 23.2)["col"], 2)
        self.assertEqual(gf.cell_at(GRID, self.lookup, 38.0, 23.0)["index"], 0)

    @requires_real_grid
    def test_the_real_grid_places_the_cities_on_land(self):
        grid = load_real_grid()
        lookup = gf.cell_lookup(grid)
        self.assertEqual(len(lookup), 2955)
        for city, (lat, lon) in GREEK_CITIES.items():
            with self.subTest(city=city):
                cell = gf.cell_at(grid, lookup, lat, lon)
                self.assertIsNotNone(cell)
                self.assertTrue(cell["land"])
        athens = gf.cell_at(grid, lookup, *GREEK_CITIES["Athens"])
        self.assertEqual((athens["row"], athens["col"]), (33, 44))
        self.assertEqual(grid["cells"][athens["index"]][:2], [33, 44])
        # Open Ionian sea, Albania and Turkey are not sampled.
        for lat, lon in [(38.0, 20.0), (41.0, 20.0), (39.0, 30.0)]:
            with self.subTest(lat=lat, lon=lon):
                self.assertIsNone(gf.cell_at(grid, lookup, lat, lon))

    def test_nearest_city(self):
        self.assertEqual(gf.nearest_city(37.9838, 23.7275), {"name": "Athens", "distance_km": 0.0})
        patras = gf.nearest_city(38.3, 21.8)
        self.assertEqual(patras["name"], "Patras")
        self.assertGreater(patras["distance_km"], 0)
        self.assertLess(patras["distance_km"], 15)


class TestTime(unittest.TestCase):
    def test_as_utc_treats_naive_as_utc_and_converts_aware(self):
        self.assertEqual(gf.as_utc(datetime(2026, 11, 6, 10, 0)), datetime(2026, 11, 6, 10, 0,
                                                                            tzinfo=timezone.utc))
        athens = datetime(2026, 11, 6, 12, 0, tzinfo=timezone(timedelta(hours=2)))
        self.assertEqual(gf.as_utc(athens).hour, 10)

    def test_parse_instant_accepts_the_common_spellings(self):
        expected = datetime(2026, 11, 6, 17, 0, tzinfo=timezone.utc)
        cases = {
            "2026-11-06T17:00:00Z": expected,
            "2026-11-06T17:30:00Z": expected,                 # floored to the hour
            "2026-11-06T19:37:00+02:00": expected,
            "2026-11-06T19:37:00 02:00": expected,            # "+" lost in the query string
            "2026-11-06 19:37:00 02:00": expected,
            "2026-11-06T19:37 02:00": expected,
            "2026-11-06 17:15": expected,                     # space separator, no offset
            "2026-11-06T17:00:00": expected,                  # no offset: read as UTC
            "  2026-11-06T17:00:00Z  ": expected,
        }
        for raw, instant in cases.items():
            with self.subTest(raw=raw):
                parsed = gf.parse_instant(raw, NOW)
                self.assertEqual(parsed, instant)
                self.assertEqual(parsed.tzinfo, timezone.utc)

    def test_parse_instant_refuses_what_is_not_a_date_time(self):
        for raw in ("yesterday", "2026-13-06T17:00:00Z", "17:00", "2026-11-06T25:00:00Z",
                    "2026-11-06T17:00:00+25:00"):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    gf.parse_instant(raw, NOW)

    def test_parse_instant_without_a_value_is_now_on_the_hour(self):
        for raw in (None, "", "   "):
            with self.subTest(raw=raw):
                self.assertEqual(gf.parse_instant(raw, NOW), HOUR)

    def test_window_start(self):
        self.assertEqual(gf.window_start(HOUR), HOUR - timedelta(hours=gf.MATCH_WINDOW_HOURS))
        self.assertEqual(gf.MATCH_WINDOW_HOURS, 3)


class TestPayloads(unittest.TestCase):
    def test_definition_payload(self):
        availability = {v: {"hourly": None, "daily": None} for v in gf.VARIABLES}
        availability["olive_pollen"]["hourly"] = {"first": HOUR, "last": HOUR, "frames": 1}
        payload = gf.definition_payload(GRID, availability, "Europe/Athens")
        self.assertEqual(payload["grid_id"], "test_grid")
        self.assertEqual((payload["n_lat"], payload["n_lon"], payload["n_cells"]), (2, 3, 5))
        self.assertEqual(payload["cells"], GRID["cells"])
        self.assertEqual(payload["lat_min"], 38.0)
        self.assertEqual(payload["cell_size_deg"], 0.1)
        self.assertEqual(len(payload["variables"]), 11)
        self.assertEqual([c["key"] for c in payload["categories"]], ["allergens", "weather", "particles"])
        self.assertIsNone(payload["regions"], "no prefecture index was given")
        self.assertIs(payload["availability"], availability)
        self.assertEqual(payload["daily_timezone"], "Europe/Athens")
        self.assertEqual(payload["daily_stats"], ["mean", "max"])
        self.assertEqual(payload["match_window_hours"], 3)
        self.assertIn("not station measurements", payload["note"])
        self.assertTrue(payload["sources"])

    def test_hourly_payload(self):
        doc = hourly_doc("olive_pollen", [1.26, float("nan"), 0.0, 20.0, 1500.0], hours_from_now=-1)
        payload = gf.hourly_payload(doc, "olive_pollen", HOUR, NOW, 5)
        self.assertEqual(payload["values"], [1.3, None, 0.0, 20.0, 1500.0])
        self.assertEqual(payload["timestamp"], HOUR - timedelta(hours=1))
        self.assertEqual(payload["timestamp"].tzinfo, timezone.utc)
        self.assertEqual(payload["requested_at"], HOUR)
        self.assertFalse(payload["is_forecast"])
        self.assertEqual(payload["unit"], "grains/m³")
        self.assertEqual(payload["scale"]["name"], "nab_trees")
        self.assertEqual(payload["coverage"], 0.8)
        self.assertEqual(payload["grid_id"], "test_grid")

    def test_hourly_payload_labels_a_future_hour_as_forecast(self):
        doc = hourly_doc("pm10", [1.0] * 5, hours_from_now=6)
        self.assertTrue(gf.hourly_payload(doc, "pm10", HOUR + timedelta(hours=6), NOW, 5)["is_forecast"])

    def test_hourly_payload_refuses_a_frame_of_the_wrong_size(self):
        doc = hourly_doc("pm10", [1.0] * 4)
        with self.assertRaises(ValueError):
            gf.hourly_payload(doc, "pm10", HOUR, NOW, 5)

    def test_daily_payload_serves_the_statistic_asked_for(self):
        doc = {
            "grid_id": "test_grid", "variable": "dust", "date": "2026-11-05",
            "timezone": "Europe/Athens", "day_start": datetime(2026, 11, 4, 22, 0), "hours": 24,
            "mean": encode([10.0, 20.0, float("nan"), 0.0, 5.56]),
            "max": encode([30.0, 40.0, float("nan"), 0.0, 9.99]),
            "encoding": gf.ENCODING, "n_cells": 5, "coverage": 0.8, "is_forecast": True,
            "source": "open_meteo", "fetched_at": NOW,
        }
        mean = gf.daily_payload(doc, "dust", "mean", NOW, 5)
        self.assertEqual(mean["values"], [10.0, 20.0, None, 0.0, 5.6])
        self.assertEqual(mean["stat"], "mean")
        self.assertEqual(mean["date"], "2026-11-05")
        self.assertEqual(mean["day_start"], datetime(2026, 11, 4, 22, 0, tzinfo=timezone.utc))
        self.assertEqual(mean["hours"], 24)
        self.assertTrue(mean["is_forecast"])
        self.assertEqual(mean["unit"], "μg/m³")
        self.assertEqual(mean["scale"]["name"], "eaqi_pm10")
        self.assertEqual(gf.daily_payload(doc, "dust", "max", NOW, 5)["values"],
                         [30.0, 40.0, None, 0.0, 10.0])

    def test_point_payload_reads_every_variable_at_the_cell(self):
        cell = gf.cell_at(GRID, gf.cell_lookup(GRID), 38.05, 23.15)   # index 1
        docs = {
            "olive_pollen": hourly_doc("olive_pollen", [0.0, 20.04, 0.0, 0.0, 0.0], -1),
            "pm2_5": hourly_doc("pm2_5", [0.0, float("nan"), 0.0, 0.0, 0.0]),
        }
        payload = gf.point_payload(38.05, 23.15, cell, docs, HOUR, NOW, 5)
        self.assertEqual((payload["lat"], payload["lon"]), (38.05, 23.15))
        self.assertEqual(payload["cell"], cell)
        self.assertEqual(payload["requested_at"], HOUR)
        self.assertEqual(payload["nearest_city"]["name"], "Athens")
        self.assertEqual(set(payload["readings"]), set(gf.VARIABLES))
        olive = payload["readings"]["olive_pollen"]
        self.assertEqual(olive["value"], 20.0)
        self.assertEqual(olive["level"], {"index": 2, "name": "moderate"})
        self.assertEqual(olive["timestamp"], HOUR - timedelta(hours=1))
        self.assertFalse(olive["is_forecast"])
        self.assertEqual(olive["unit"], "grains/m³")
        # A NaN cell and a variable with no frame both read as "nothing stored".
        for variable in ("pm2_5", "grass_pollen"):
            with self.subTest(variable=variable):
                self.assertEqual(payload["readings"][variable],
                                 {"value": None, "unit": gf.VARIABLES[variable]["unit"],
                                  "level": None, "timestamp": None, "is_forecast": None})
        self.assertIn("not station measurements", payload["note"])

    def test_point_payload_off_the_grid_reads_nothing(self):
        docs = {"olive_pollen": hourly_doc("olive_pollen", [5.0] * 5)}
        payload = gf.point_payload(41.0, 20.0, None, docs, HOUR, NOW, 5)
        self.assertIsNone(payload["cell"])
        self.assertTrue(all(r["value"] is None for r in payload["readings"].values()))
        self.assertEqual(payload["nearest_city"]["name"], "Ioannina")

    def test_point_payload_zero_is_a_real_value(self):
        cell = gf.cell_at(GRID, gf.cell_lookup(GRID), 38.05, 23.05)   # index 0
        docs = {"grass_pollen": hourly_doc("grass_pollen", [0.0, 1.0, 1.0, 1.0, 1.0])}
        reading = gf.point_payload(38.05, 23.05, cell, docs, HOUR, NOW, 5)["readings"]["grass_pollen"]
        self.assertEqual(reading["value"], 0.0)
        self.assertEqual(reading["level"]["name"], "none")
        self.assertFalse(math.isnan(reading["value"]))


if __name__ == "__main__":
    unittest.main()
