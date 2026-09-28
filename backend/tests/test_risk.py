"""Unit tests for app.services.risk (pure, no Mongo)."""

import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.models.allergy_profile import ALLERGENS  # noqa: E402
from app.services.correlation import ALLERGEN_VARIABLES  # noqa: E402
from app.services.risk import (  # noqa: E402
    ALERT_SCORE,
    SCALES,
    VARIABLE_SCALES,
    allergen_level,
    band_index,
    first_alert,
    forecast,
    risk_band,
    score_day,
    variable_level,
)

TODAY = date(2026, 9, 28)


class ScaleTests(unittest.TestCase):

    def test_nab_band_edges(self):
        # AAAAI/NAB trees: low 1-14, moderate 15-89, high 90-1499, very high >= 1500.
        cases = [(0.5, 0), (1, 1), (14.9, 1), (15, 2), (89, 2), (90, 3), (1499, 3), (1500, 4)]
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(band_index(value, SCALES["nab_trees"]), expected)

    def test_each_pollen_type_uses_its_own_scale(self):
        # 20 grains/m³ is "high" for grass but only "moderate" for olive.
        self.assertEqual(variable_level("grass_pollen", 20), 3)
        self.assertEqual(variable_level("olive_pollen", 20), 2)
        self.assertEqual(variable_level("ragweed_pollen", 20), 2)

    def test_dust_is_read_on_the_pm10_bands(self):
        self.assertEqual(VARIABLE_SCALES["dust"], "eaqi_pm10")
        self.assertEqual(variable_level("dust", 10), 0)    # good
        self.assertEqual(variable_level("dust", 130), 3)   # poor

    def test_unmeasured_is_not_zero(self):
        self.assertIsNone(variable_level("olive_pollen", None))

    def test_every_allergen_has_a_scale(self):
        for allergen in ALLERGENS:
            for variable in ALLERGEN_VARIABLES[allergen]:
                self.assertIn(variable, VARIABLE_SCALES)

    def test_particulates_take_the_worse_of_pm10_and_pm25(self):
        index, variable, _ = allergen_level("particulates", {"pm10": 20, "pm2_5": 60})
        self.assertEqual((index, variable), (3, "pm2_5"))
        index, variable, _ = allergen_level("particulates", {"pm10": 20, "pm2_5": None})
        self.assertEqual((index, variable), (1, "pm10"))


class ScoreTests(unittest.TestCase):

    def test_severity_times_level(self):
        high_olive = {"olive_pollen": 100}  # NAB trees: high (0.75)
        self.assertEqual(score_day({"olive_pollen": 3}, high_olive)["score"], 75)
        self.assertEqual(score_day({"olive_pollen": 1}, high_olive)["score"], 25)

    def test_the_worst_allergen_sets_the_score_and_is_named(self):
        values = {"olive_pollen": 100, "grass_pollen": 2}
        day = score_day({"olive_pollen": 2, "grass_pollen": 3}, values)
        self.assertEqual(day["score"], 50)
        self.assertEqual(day["driver"], "olive_pollen")
        self.assertEqual(day["band"], "high")
        self.assertEqual(len(day["factors"]), 2)

    def test_allergens_not_declared_do_not_count(self):
        day = score_day({"grass_pollen": 3}, {"olive_pollen": 5000, "grass_pollen": 0.2})
        self.assertEqual(day["score"], 0)
        self.assertIsNone(day["driver"])

    def test_empty_profile_scores_zero(self):
        day = score_day({}, {"olive_pollen": 5000})
        self.assertEqual((day["score"], day["band"], day["coverage"]), (0, "low", "complete"))

    def test_missing_measurement_is_reported_not_guessed(self):
        partial = score_day({"olive_pollen": 3, "saharan_dust": 3}, {"olive_pollen": 100})
        self.assertEqual(partial["coverage"], "partial")
        self.assertEqual(partial["score"], 75)
        nothing = score_day({"olive_pollen": 3}, {})
        self.assertEqual((nothing["score"], nothing["band"], nothing["coverage"]),
                         (None, None, "none"))

    def test_bands(self):
        for score, band in [(0, "low"), (24, "low"), (25, "moderate"), (49, "moderate"),
                            (50, "high"), (74, "high"), (75, "very high"), (100, "very high")]:
            with self.subTest(score=score):
                self.assertEqual(risk_band(score), band)
        self.assertEqual(risk_band(ALERT_SCORE), "high")


class ForecastTests(unittest.TestCase):

    def rows(self, olive_by_offset):
        return [{"date": TODAY + timedelta(days=offset), "value": {"olive_pollen": value}}
                for offset, value in olive_by_offset.items()]

    def test_today_plus_three_days(self):
        days = forecast({"olive_pollen": 3}, self.rows({0: 2, 1: 20, 2: 100, 3: 2000}), TODAY)
        self.assertEqual([d["days_ahead"] for d in days], [0, 1, 2, 3])
        self.assertEqual([d["date"] for d in days],
                         ["2026-09-28", "2026-09-29", "2026-09-30", "2026-10-01"])
        self.assertEqual([d["score"] for d in days], [25, 50, 75, 100])

    def test_a_day_beyond_the_data_has_no_score(self):
        days = forecast({"olive_pollen": 3}, self.rows({0: 2}), TODAY)
        self.assertEqual(days[3]["coverage"], "none")
        self.assertIsNone(days[3]["score"])

    def test_first_alert_skips_today(self):
        days = forecast({"olive_pollen": 3}, self.rows({0: 2000, 1: 2, 2: 100, 3: 100}), TODAY)
        alert = first_alert(days)
        self.assertEqual(alert["date"], "2026-09-30")
        self.assertEqual(alert["days_ahead"], 2)

    def test_no_alert_on_a_quiet_forecast(self):
        days = forecast({"olive_pollen": 3}, self.rows({0: 2, 1: 2, 2: 2, 3: 2}), TODAY)
        self.assertIsNone(first_alert(days))


if __name__ == "__main__":
    unittest.main()
