"""Unit tests for the city status (app/services/health_status.py).

The snapshots are fixtures shaped like the collector's documents: 24 hourly
values per local day with the figures a test needs. They prove the status
reads the right days and the right bands; they are not data.
"""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import health_status as hs  # noqa: E402
from app.services.correlation import ENV_VARIABLES  # noqa: E402
from app.services.risk import SCALES  # noqa: E402
from app.services.timeseries import local_date, local_day_bounds  # noqa: E402

#: 21 November 2026, 13:00 in Athens.
NOW = datetime(2026, 11, 21, 11, 0, tzinfo=timezone.utc)
TODAY = local_date(NOW)


def day_of_snapshots(offset: int, hours: int = 24, **values) -> list:
    """Hourly snapshots for the local day `offset` days from today.

    Keyword values are ENV_VARIABLES keys; the others are left out of the
    documents, as a provider leaves out what it does not cover.
    """
    start, _ = local_day_bounds(TODAY + timedelta(days=offset))
    docs = []
    for hour in range(hours):
        doc = {"city": "Athens", "timestamp": start + timedelta(hours=hour)}
        for key, value in values.items():
            section, field = ENV_VARIABLES[key]["path"].split(".")
            doc.setdefault(section, {})[field] = value
        docs.append(doc)
    return docs


class ScaleTests(unittest.TestCase):
    def test_pollen_and_particles_have_their_published_scales(self):
        self.assertEqual(hs.scale_of("olive_pollen")["edges"], list(SCALES["nab_trees"]))
        self.assertEqual(hs.scale_of("dust")["name"], "eaqi_pm10")
        self.assertIn("National Allergy Bureau", hs.scale_of("grass_pollen")["source"])
        self.assertEqual(hs.scale_of("pm2_5")["levels"], ["none", "low", "moderate", "high", "very high"])

    def test_the_weather_has_no_scale_and_no_level(self):
        for variable in ("temperature", "humidity"):
            self.assertIsNone(hs.scale_of(variable))
            self.assertIsNone(hs.level_of(variable, 40.0))

    def test_levels_follow_the_band_edges(self):
        self.assertEqual(hs.level_of("olive_pollen", 0.4), {"index": 0, "name": "none"})
        self.assertEqual(hs.level_of("olive_pollen", 15), {"index": 2, "name": "moderate"})
        self.assertEqual(hs.level_of("pm10", 120), {"index": 3, "name": "high"})
        self.assertIsNone(hs.level_of("olive_pollen", None))


class FactorReadingTests(unittest.TestCase):
    def setUp(self):
        snapshots = (day_of_snapshots(-1, olive_pollen=4.0, temperature=20.0)
                     + day_of_snapshots(0, olive_pollen=20.0, temperature=18.5)
                     + day_of_snapshots(1, olive_pollen=100.0)
                     + day_of_snapshots(2, olive_pollen=0.0))
        self.status = hs.build_status("Athens", snapshots, NOW)
        self.by_key = {reading["key"]: reading for reading in self.status["readings"]}

    def test_every_collected_factor_has_a_line_in_catalogue_order(self):
        self.assertEqual([r["key"] for r in self.status["readings"]], list(ENV_VARIABLES))
        self.assertEqual(len(self.status["readings"]), 11)

    def test_todays_mean_its_level_and_the_change_from_yesterday(self):
        olive = self.by_key["olive_pollen"]
        self.assertEqual(olive["value"], 20.0)
        self.assertEqual(olive["level"], {"index": 2, "name": "moderate"})
        self.assertEqual(olive["previous"], 4.0)
        self.assertEqual(olive["change"], 16.0)
        self.assertEqual(olive["unit"], "grains/m³")
        self.assertEqual(olive["label"], "Olive pollen")
        self.assertEqual(olive["scale"]["edges"], [1, 15, 90, 1500])

    def test_the_outlook_carries_each_coming_day_and_says_when_one_is_missing(self):
        outlook = self.by_key["olive_pollen"]["outlook"]
        self.assertEqual([day["days_ahead"] for day in outlook], [1, 2, 3])
        self.assertEqual(outlook[0]["date"], (TODAY + timedelta(days=1)).isoformat())
        self.assertEqual((outlook[0]["value"], outlook[0]["level"]["name"]), (100.0, "high"))
        self.assertEqual((outlook[1]["value"], outlook[1]["level"]["name"]), (0.0, "none"))
        self.assertEqual((outlook[2]["value"], outlook[2]["level"]), (None, None))

    def test_the_weather_is_a_number_without_a_flag(self):
        temperature = self.by_key["temperature"]
        self.assertEqual(temperature["value"], 18.5)
        self.assertEqual(temperature["change"], -1.5)
        self.assertIsNone(temperature["level"])
        self.assertIsNone(temperature["scale"])
        self.assertEqual(temperature["unit"], "°C")

    def test_a_factor_nobody_measured_is_missing_not_zero(self):
        dust = self.by_key["dust"]
        self.assertEqual((dust["value"], dust["level"], dust["previous"], dust["change"]),
                         (None, None, None, None))

    def test_a_day_with_too_few_hours_has_no_daily_value(self):
        snapshots = day_of_snapshots(0, hours=10, olive_pollen=500.0)
        status = hs.build_status("Athens", snapshots, NOW)
        olive = next(r for r in status["readings"] if r["key"] == "olive_pollen")
        self.assertIsNone(olive["value"])
        self.assertIsNone(olive["level"])


class CurrentValueTests(unittest.TestCase):
    def test_the_latest_hour_at_or_before_now_is_shown_beside_the_daily_mean(self):
        snapshots = day_of_snapshots(0, pm10=10.0)
        stamp = NOW.replace(minute=0)
        for doc in snapshots:
            if doc["timestamp"] == stamp:
                doc["air_quality"]["pm10"] = 55.0
            if doc["timestamp"] == stamp + timedelta(hours=1):
                doc["air_quality"]["pm10"] = 999.0      # a forecast hour: not "current"
        status = hs.build_status("Athens", snapshots, NOW + timedelta(minutes=20))
        pm10 = next(r for r in status["readings"] if r["key"] == "pm10")
        self.assertEqual(pm10["current"], 55.0)
        self.assertEqual(status["current_at"], stamp)

    def test_a_stale_hour_is_not_called_current(self):
        start, _ = local_day_bounds(TODAY)
        snapshots = [{"city": "Athens", "timestamp": NOW - timedelta(hours=4),
                      "air_quality": {"pm10": 30.0}}]
        stamp, values = hs.current_values(snapshots, NOW)
        self.assertIsNone(stamp)
        self.assertEqual(values, {})
        status = hs.build_status("Athens", snapshots, NOW)
        self.assertIsNone(status["current_at"])
        self.assertIsNone(next(r for r in status["readings"] if r["key"] == "pm10")["current"])
        self.assertIsNotNone(start)


class OverallStatusTests(unittest.TestCase):
    def status_for(self, **values):
        return hs.build_status("Athens", day_of_snapshots(0, **values), NOW)

    def test_the_highest_level_names_the_day_and_its_factor(self):
        status = self.status_for(olive_pollen=20.0, grass_pollen=3.0, pm10=130.0, pm2_5=4.0, dust=2.0)
        overall = status["overall"]
        self.assertEqual(overall["level"], {"index": 3, "name": "high"})
        self.assertEqual((overall["driver"], overall["label"], overall["value"]), ("pm10", "PM10", 130.0))
        self.assertEqual(overall["groups"]["pollen"]["driver"], "olive_pollen")
        self.assertEqual(overall["groups"]["pollen"]["level"]["name"], "moderate")
        self.assertEqual(overall["groups"]["particles"]["driver"], "pm10")

    def test_on_a_tie_the_factor_further_up_its_scale_is_named(self):
        # Both "moderate": grass 19 of a high edge at 20, olive 20 of a high edge at 90.
        status = self.status_for(olive_pollen=20.0, grass_pollen=19.0)
        self.assertEqual(status["overall"]["driver"], "grass_pollen")

    def test_the_weather_never_drives_the_status(self):
        status = self.status_for(temperature=45.0, humidity=99.0, olive_pollen=0.0)
        self.assertEqual(status["overall"]["level"], {"index": 0, "name": "none"})
        self.assertEqual(status["overall"]["driver"], "olive_pollen")

    def test_coverage_says_how_much_of_the_panel_has_a_value(self):
        everything = {key: 1.0 for key in ENV_VARIABLES}
        self.assertEqual(self.status_for(**everything)["overall"]["coverage"], "complete")
        self.assertEqual(self.status_for(olive_pollen=1.0)["overall"]["coverage"], "partial")
        empty = hs.build_status("Athens", [], NOW)
        self.assertEqual(empty["overall"]["coverage"], "none")
        self.assertIsNone(empty["overall"]["level"])
        self.assertEqual(empty["overall"]["groups"], {"pollen": None, "particles": None})

    def test_only_the_weather_measured_is_no_status(self):
        status = self.status_for(temperature=20.0)
        self.assertEqual(status["overall"]["coverage"], "none")
        self.assertIsNone(status["overall"]["level"])

    def test_the_outlook_gives_each_coming_day_its_own_status(self):
        snapshots = (day_of_snapshots(0, olive_pollen=0.0)
                     + day_of_snapshots(1, olive_pollen=2.0, pm2_5=60.0)
                     + day_of_snapshots(3, grass_pollen=250.0))
        outlook = hs.build_status("Athens", snapshots, NOW)["outlook"]
        self.assertEqual([day["days_ahead"] for day in outlook], [1, 2, 3])
        self.assertEqual((outlook[0]["level"]["name"], outlook[0]["driver"]), ("high", "pm2_5"))
        self.assertEqual((outlook[1]["level"], outlook[1]["driver"]), (None, None))
        self.assertEqual((outlook[2]["level"]["name"], outlook[2]["label"]), ("very high", "Grass pollen"))
        self.assertEqual(outlook[2]["date"], (TODAY + timedelta(days=3)).isoformat())


class PayloadTests(unittest.TestCase):
    def test_the_payload_names_the_day_the_place_and_the_caveats(self):
        status = hs.build_status("Patras", day_of_snapshots(0, olive_pollen=1.0), NOW)
        self.assertEqual(status["city"], "Patras")
        self.assertEqual(status["date"], "2026-11-21")
        self.assertEqual(status["timezone"], "Europe/Athens")
        self.assertEqual(status["generated_at"], NOW)
        self.assertEqual(status["levels"], ["none", "low", "moderate", "high", "very high"])
        self.assertIn("not medical advice", status["note"])
        self.assertIn("not measurements", status["note"])
        self.assertEqual(len(status["sources"]), 3)

    def test_the_day_is_the_local_day(self):
        # 22:30 UTC on 21 November is already 22 November in Athens.
        late = datetime(2026, 11, 21, 22, 30, tzinfo=timezone.utc)
        self.assertEqual(hs.build_status("Athens", [], late)["date"], "2026-11-22")


if __name__ == "__main__":
    unittest.main()
