"""Unit tests for app.services.personal_model (pure, no Mongo).

The daily rows and reports here are generated fixtures with a planted effect,
used to prove the model recovers what was planted. They are not data.
"""

import random
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.personal_model import (  # noqa: E402
    MIN_REPORT_DAYS,
    SYMPTOMATIC_VAS,
    blend_score,
    credibility_weight,
    feature_names,
    feature_vector,
    fit_for_participant,
    fit_personal_model,
    learned_allergens,
    personalise,
    report_days,
    training_set,
    worst_symptom,
)
from app.services.risk import forecast  # noqa: E402

PATRAS = [21.7346, 38.2466]   # GeoJSON order: lon, lat
ATHENS = [23.7275, 37.9838]
DAY0 = date(2026, 6, 1)


def report(when, scores, coordinates=PATRAS):
    return {"timestamp": when, "location": {"type": "Point", "coordinates": coordinates},
            "symptoms": scores}


def row(day, olive, olive_before, grass=1.0, temp=25.0, humidity=50.0):
    return {"date": day,
            "value": {"olive_pollen": olive, "grass_pollen": grass,
                      "temperature": temp, "humidity": humidity},
            "lag1": {"olive_pollen": olive_before, "grass_pollen": grass}}


def planted_history(days=60, seed=7):
    """Bad days follow olive pollen; grass is noise. Returns (report days, rows)."""
    rng = random.Random(seed)
    olive = [rng.choice([1, 5, 20, 80, 300]) for _ in range(days + 1)]
    rows, entries = {}, {}
    for i in range(1, days + 1):
        day = DAY0 + timedelta(days=i)
        rows[day] = row(day, olive[i], olive[i - 1], grass=rng.uniform(0, 50),
                        temp=rng.uniform(18, 32), humidity=rng.uniform(30, 80))
        bad = olive[i] >= 80 if rng.random() > 0.1 else olive[i] < 80  # 10% label noise
        entries[day] = {"worst": 7.0 if bad else 1.0, "city": "Patras", "bad": bad}
    return entries, {"Patras": rows}


class ReportDayTests(unittest.TestCase):

    def test_worst_symptom(self):
        self.assertEqual(worst_symptom({"symptoms": {"sneezing": 2, "itchy_eyes": 8}}), 8.0)
        self.assertIsNone(worst_symptom({"symptoms": {}}))
        self.assertEqual(worst_symptom({"symptoms": {"cough": True, "wheezing": 3}}), 3.0)
        # The VAS questions count too: the six symptoms are optional on the form.
        self.assertEqual(worst_symptom({"symptoms": {"sneezing": 0}, "overall_severity": 9}), 9.0)
        self.assertEqual(worst_symptom({"symptoms": {}, "vas": {"asthma": 7, "work_impact": 11}}), 7.0)

    def test_one_observation_per_local_day_keeping_the_worst(self):
        morning = datetime(2026, 6, 1, 6, 0, tzinfo=timezone.utc)
        reports = [report(morning, {"sneezing": 3}),
                   report(morning + timedelta(hours=8), {"sneezing": 6}),
                   # 21:30 UTC is 00:30 the next day in Athens.
                   report(datetime(2026, 6, 1, 21, 30, tzinfo=timezone.utc), {"cough": 2},
                          coordinates=ATHENS)]
        days = report_days(reports)
        self.assertEqual(list(days), [date(2026, 6, 1), date(2026, 6, 2)])
        self.assertEqual(days[date(2026, 6, 1)], {"worst": 6.0, "city": "Patras", "bad": True})
        self.assertEqual(days[date(2026, 6, 2)]["city"], "Athens")
        self.assertFalse(days[date(2026, 6, 2)]["bad"])

    def test_bad_day_threshold_is_half_the_scale(self):
        self.assertEqual(SYMPTOMATIC_VAS, 6)   # of 12


class FeatureTests(unittest.TestCase):

    def test_features_are_log_concentrations_then_weather(self):
        vector = feature_vector(row(DAY0, olive=9.0, olive_before=0.0, temp=20.0),
                                ["olive_pollen", "grass_pollen"])
        self.assertAlmostEqual(vector[0], 0.693147, places=5)   # grass: log(1 + 1)
        self.assertAlmostEqual(vector[1], 2.302585, places=5)   # olive: log(1 + 9)
        self.assertEqual(vector[2:], [20.0, 50.0])
        self.assertEqual(feature_names(["olive_pollen", "grass_pollen"]),
                         ["grass_pollen", "olive_pollen", "temperature", "humidity"])

    def test_an_incomplete_day_is_not_used(self):
        self.assertIsNone(feature_vector(row(DAY0, olive=None, olive_before=5.0), ["olive_pollen"]))
        self.assertIsNone(feature_vector(None, ["olive_pollen"]))

    def test_training_set_uses_the_report_city(self):
        entries = {DAY0: {"worst": 7.0, "city": "Patras", "bad": True},
                   DAY0 + timedelta(days=1): {"worst": 1.0, "city": "Athens", "bad": False}}
        rows = {"Patras": {DAY0: row(DAY0, 10.0, 10.0)}}
        features, targets, used = training_set(entries, rows, ["olive_pollen"])
        self.assertEqual((len(features), targets, used), (1, [1], [DAY0]))


class FitTests(unittest.TestCase):

    def test_too_few_days(self):
        entries, rows = planted_history(days=MIN_REPORT_DAYS - 1)
        model, summary = fit_personal_model(*training_set(entries, rows, ["olive_pollen"])[:2],
                                            ["olive_pollen"])
        self.assertIsNone(model)
        self.assertEqual(summary["status"], "not_enough_days")

    def test_needs_both_good_and_bad_days(self):
        entries, rows = planted_history(days=30)
        for entry in entries.values():
            entry["bad"] = False
        model, summary = fit_personal_model(*training_set(entries, rows, ["olive_pollen"])[:2],
                                            ["olive_pollen"])
        self.assertIsNone(model)
        self.assertEqual(summary["status"], "needs_good_and_bad_days")

    def test_recovers_the_planted_allergen(self):
        allergens = ["grass_pollen", "olive_pollen"]
        entries, rows = planted_history(days=60)
        features, targets, _ = training_set(entries, rows, allergens)
        model, summary = fit_personal_model(features, targets, allergens)
        self.assertEqual(summary["status"], "fitted")
        effects = {e["factor"]: e for e in model.effects()}
        self.assertEqual(model.effects()[0]["factor"], "olive_pollen")
        self.assertEqual(effects["olive_pollen"]["direction"], "raises")
        self.assertLess(abs(effects["grass_pollen"]["effect"]), effects["olive_pollen"]["effect"])

        high = row(DAY0, olive=300.0, olive_before=300.0, grass=10.0)
        low = row(DAY0, olive=1.0, olive_before=1.0, grass=10.0)
        self.assertGreater(model.probability(high), 0.7)
        self.assertLess(model.probability(low), 0.3)
        self.assertEqual(model.driver(high), "olive_pollen")
        self.assertIsNone(model.driver(low))


class BlendTests(unittest.TestCase):

    def test_credibility_weight(self):
        self.assertEqual(credibility_weight(0), 0.0)
        self.assertEqual(credibility_weight(20), 0.5)
        self.assertGreater(credibility_weight(60), credibility_weight(20))

    def test_blend(self):
        self.assertEqual(blend_score(20, 0.8, 0.5), 50)
        self.assertEqual(blend_score(20, None, 0.5), 20)
        self.assertEqual(blend_score(None, 0.8, 0.5), 80)
        self.assertIsNone(blend_score(None, None, 0.5))

    def test_personalise_marks_both_sources(self):
        allergens = ["olive_pollen"]
        entries, rows = planted_history(days=60)
        model, _ = fit_personal_model(*training_set(entries, rows, allergens)[:2], allergens)
        today = DAY0 + timedelta(days=61)
        forecast_rows = {today + timedelta(days=k): row(today + timedelta(days=k), olive, olive)
                         for k, olive in enumerate([1.0, 300.0, 1.0, 1.0])}
        profile = forecast({"olive_pollen": 1}, list(forecast_rows.values()), today)
        days = personalise(profile, model, forecast_rows, {"olive_pollen": 1})
        self.assertEqual([d["profile_score"] for d in days], [8, 25, 8, 8])
        self.assertGreater(days[1]["model_probability"], 70)
        # With 60 report days the model carries 75 % of the weight, so the
        # participant's history turns a "moderate" day into an alert.
        self.assertGreaterEqual(days[1]["score"], 50)
        self.assertIn(days[1]["band"], ("high", "very high"))
        self.assertEqual(days[1]["driver"], "olive_pollen")
        self.assertLess(days[0]["score"], 25)


class SeasonTests(unittest.TestCase):
    """An allergen that has not been in season cannot be learned."""

    def test_only_allergens_seen_in_season_are_learned(self):
        entries, rows = planted_history(days=30)
        for day_rows in rows.values():
            for r in day_rows.values():
                r["value"]["ragweed_pollen"] = 0.0     # out of season all along
        self.assertEqual(learned_allergens(entries, rows, ["olive_pollen", "ragweed_pollen"]),
                         ["olive_pollen"])

    def test_unlearned_allergen_keeps_its_profile_score(self):
        entries, rows = planted_history(days=60)
        for day_rows in rows.values():
            for r in day_rows.values():
                r["value"]["ragweed_pollen"] = 0.0
        declared = {"olive_pollen": 1, "ragweed_pollen": 3}
        model, summary = fit_for_participant(entries, rows, declared)
        self.assertEqual(summary["not_yet_learned"], ["ragweed_pollen"])
        self.assertEqual(model.allergens, ("olive_pollen",))

        # August: olive gone, ragweed high. The model never saw ragweed, so the
        # declared "severe" ragweed allergy must still raise the alarm.
        today = DAY0 + timedelta(days=70)
        august = row(today, olive=0.0, olive_before=0.0)
        august["value"]["ragweed_pollen"] = 60.0          # NAB weeds: high
        days = personalise(forecast(declared, [august], today, days_ahead=0),
                           model, {today: august}, declared)
        self.assertEqual(days[0]["score"], 75)
        self.assertEqual(days[0]["driver"], "ragweed_pollen")


if __name__ == "__main__":
    unittest.main()
