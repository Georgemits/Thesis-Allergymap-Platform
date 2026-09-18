"""Unit tests for app.services.map_snapshot (pure)."""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.models.allergy_profile import ALLERGENS, catalogue  # noqa: E402
from app.services import map_snapshot as ms  # noqa: E402

NOW = datetime(2026, 9, 17, 12, 30, tzinfo=timezone.utc)


def snapshot(city, hours_from_now, olive=None, pm10=None, pm2_5=None, dust=None,
             aqi=None, upi=None, temp=None):
    """A minimal env_snapshots document (timestamps naive, as pymongo returns them)."""
    stamp = (NOW + timedelta(hours=hours_from_now)).replace(minute=0, tzinfo=None)
    doc = {
        "city": city,
        "timestamp": stamp,
        "pollen": {"olive_pollen": olive, "grass_pollen": None},
        "air_quality": {"pm10": pm10, "pm2_5": pm2_5, "dust": dust, "european_aqi": aqi},
        "weather": {"temperature_2m": temp, "relative_humidity_2m": 55.0},
        "pollen_source": "google" if upi else "open_meteo",
    }
    if upi:
        doc["pollen_upi"] = {"plants": upi}
    return doc


class TestTimeSelection(unittest.TestCase):
    def test_offset_bounds_and_rounding_to_the_hour(self):
        hour = NOW.replace(minute=0)
        self.assertEqual(ms.resolve_time(NOW, 0), hour)
        self.assertEqual(ms.resolve_time(NOW, 24), hour + timedelta(hours=24))
        for bad in (-1, ms.MAX_OFFSET_HOURS + 1, 1.5, True, "3"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    ms.resolve_time(NOW, bad)

    def test_window_start(self):
        self.assertEqual(ms.window_start(NOW), NOW - timedelta(hours=ms.MATCH_WINDOW_HOURS))


class TestReadings(unittest.TestCase):
    def test_newest_non_null_value_in_the_window_wins(self):
        docs = [snapshot("Athens", 0, olive=None), snapshot("Athens", -1, olive=12.3456)]
        reading = ms.allergen_reading(docs, "olive_pollen", ALLERGENS["olive_pollen"], NOW)
        self.assertEqual(reading["value"], 12.35)
        self.assertEqual(reading["unit"], "grains/m³")
        self.assertEqual(reading["path"], "pollen.olive_pollen")
        self.assertFalse(reading["is_forecast"])
        self.assertEqual(reading["measured_at"].hour, 11)

    def test_missing_value_is_reported_as_missing_not_zero(self):
        reading = ms.allergen_reading([snapshot("Athens", 0)], "olive_pollen",
                                      ALLERGENS["olive_pollen"], NOW)
        self.assertIsNone(reading["value"])
        self.assertEqual(reading["reason"], "no_data")

    def test_zero_is_a_real_value(self):
        reading = ms.allergen_reading([snapshot("Athens", 0, olive=0.0)], "olive_pollen",
                                      ALLERGENS["olive_pollen"], NOW)
        self.assertEqual(reading["value"], 0.0)

    def test_particulates_fall_back_to_pm2_5_and_say_so(self):
        reading = ms.allergen_reading([snapshot("Athens", 0, pm10=None, pm2_5=8.0)],
                                      "particulates", ALLERGENS["particulates"], NOW)
        self.assertEqual(reading["value"], 8.0)
        self.assertEqual(reading["path"], "air_quality.pm2_5")

    def test_future_documents_are_labelled_forecasts(self):
        reading = ms.allergen_reading([snapshot("Athens", 24, olive=3.0)], "olive_pollen",
                                      ALLERGENS["olive_pollen"], NOW)
        self.assertTrue(reading["is_forecast"])

    def test_nan_is_treated_as_missing(self):
        reading = ms.allergen_reading([snapshot("Athens", 0, olive=float("nan"))],
                                      "olive_pollen", ALLERGENS["olive_pollen"], NOW)
        self.assertIsNone(reading["value"])

    def test_google_upi_is_attached_including_the_legacy_grass_key(self):
        upi = {"olive": {"value": 3, "category": "Moderate", "in_season": True},
               "graminales": {"value": 1, "category": "Very Low", "in_season": False}}
        doc = snapshot("Athens", 0, olive=40.0, upi=upi)
        doc["pollen"]["grass_pollen"] = 2.0
        olive = ms.allergen_reading([doc], "olive_pollen", ALLERGENS["olive_pollen"], NOW)
        grass = ms.allergen_reading([doc], "grass_pollen", ALLERGENS["grass_pollen"], NOW)
        self.assertEqual(olive["upi"]["category"], "Moderate")
        self.assertEqual(grass["upi"]["category"], "Very Low")

    def test_dust_has_no_upi(self):
        reading = ms.allergen_reading([snapshot("Athens", 0, dust=4.0)], "saharan_dust",
                                      ALLERGENS["saharan_dust"], NOW)
        self.assertIsNone(reading["upi"])


class TestScales(unittest.TestCase):
    def test_european_aqi_bands(self):
        cases = {0: "Good", 20: "Good", 20.5: "Fair", 40: "Fair", 55: "Moderate",
                 79: "Poor", 100: "Very poor", 101: "Extremely poor"}
        for value, label in cases.items():
            with self.subTest(value=value):
                self.assertEqual(ms.european_aqi_band(value), label)
        self.assertIsNone(ms.european_aqi_band(None))
        self.assertIsNone(ms.european_aqi_band(-1))

    def test_percentile_matches_the_numpy_definition(self):
        self.assertEqual(ms.percentile([1, 2, 3, 4], 50), 2.5)
        self.assertEqual(ms.percentile([10], 95), 10.0)
        self.assertIsNone(ms.percentile([], 95))
        self.assertAlmostEqual(ms.percentile(list(range(1, 101)), 95), 95.05)

    def test_reference_ignores_zeros_and_missing_values(self):
        values = [0, 0, 0, None, float("nan")] + list(range(1, 101))
        self.assertAlmostEqual(ms.reference_value(values), 95.05)
        self.assertIsNone(ms.reference_value([0, 0, None]))


class TestPayload(unittest.TestCase):
    def test_every_city_appears_even_without_data(self):
        coords = {"Athens": (37.98, 23.73), "Patras": (38.25, 21.73)}
        docs = [snapshot("Athens", 0, olive=5.0, aqi=35, temp=24.0),
                snapshot("Athens", -1, olive=4.0)]
        payload = ms.build_payload(
            at=NOW, now=NOW, offset_hours=0, coordinates=coords, window_docs=docs,
            allergens=ALLERGENS, catalogue=catalogue(),
            references={"olive_pollen": 60.0}, horizons={},
        )
        by_city = {c["city"]: c for c in payload["cities"]}
        self.assertEqual(set(by_city), {"Athens", "Patras"})
        self.assertTrue(by_city["Athens"]["has_data"])
        self.assertEqual(by_city["Athens"]["readings"]["olive_pollen"]["value"], 5.0)
        self.assertEqual(by_city["Athens"]["air_quality"], {"european_aqi": 35, "band": "Fair"})
        self.assertEqual(by_city["Athens"]["weather"]["temperature_2m"], 24.0)
        self.assertFalse(by_city["Patras"]["has_data"])
        self.assertIsNone(by_city["Patras"]["readings"]["olive_pollen"]["value"])

        olive = next(a for a in payload["allergens"] if a["key"] == "olive_pollen")
        self.assertEqual(olive["reference"], 60.0)
        self.assertNotIn("paths", olive)
        self.assertIn("not station measurements", payload["note"])

    def test_stored_locations_override_the_built_in_list(self):
        coords = ms.city_coordinates(
            {"Athens": (0.0, 0.0), "Volos": (39.37, 22.94)},
            [{"_id": "Athens", "location": {"type": "Point", "coordinates": [23.7275, 37.9838]}},
             {"_id": None, "location": {"coordinates": [1, 2]}},
             {"_id": "Broken", "location": {"coordinates": ["x"]}}],
        )
        self.assertEqual(coords["Athens"], (37.9838, 23.7275))
        self.assertEqual(coords["Volos"], (39.37, 22.94))
        self.assertNotIn("Broken", coords)

    def test_grouping_sorts_newest_first(self):
        grouped = ms.group_by_city([snapshot("Athens", -2), snapshot("Athens", 0),
                                    snapshot("Athens", -1), {"timestamp": None}])
        hours = [d["timestamp"].hour for d in grouped["Athens"]]
        self.assertEqual(hours, sorted(hours, reverse=True))
        self.assertEqual(list(grouped), ["Athens"])


if __name__ == "__main__":
    unittest.main()
