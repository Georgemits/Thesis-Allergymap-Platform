"""Unit tests for the participant's own symptom summary (app/services/symptom_summary.py)."""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.models.report import VAS_FIELDS  # noqa: E402
from app.services import symptom_summary as ss  # noqa: E402

#: 21 November 2026, 13:00 in Athens.
NOW = datetime(2026, 11, 21, 11, 0, tzinfo=timezone.utc)


def report(days_ago: float, overall, **symptoms) -> dict:
    scores = {field: 0 for field in VAS_FIELDS}
    scores.update(symptoms)
    return {"timestamp": NOW - timedelta(days=days_ago), "symptoms": scores,
            "overall_severity": overall}


class SummariseTests(unittest.TestCase):
    def test_no_reports_is_an_empty_summary_not_an_error(self):
        summary = ss.summarise([], NOW)
        self.assertEqual((summary["reports"], summary["report_days"]), (0, 0))
        self.assertIsNone(summary["last_report_at"])
        self.assertEqual(summary["overall"], {"mean": None, "max": None, "last_7_days": None,
                                              "previous_7_days": None, "change": None})
        self.assertEqual(summary["series"], [])
        self.assertIsNone(summary["top_symptom"])
        self.assertEqual(set(summary["symptoms"]), set(VAS_FIELDS))
        self.assertEqual(summary["symptoms"]["cough"], {"mean": None, "max": None})
        self.assertEqual(summary["scale_max"], 12)

    def test_counts_days_and_the_first_and_last_report(self):
        reports = [report(0.1, 4), report(0.2, 6), report(3, 2), report(10, 8)]
        summary = ss.summarise(reports, NOW)
        self.assertEqual(summary["reports"], 4)
        self.assertEqual(summary["report_days"], 3)
        self.assertEqual(summary["last_report_at"], NOW - timedelta(days=0.1))
        self.assertEqual(summary["first_report_at"], NOW - timedelta(days=10))
        self.assertEqual(summary["overall"]["mean"], 5.0)
        self.assertEqual(summary["overall"]["max"], 8.0)

    def test_the_window_is_local_days_today_included(self):
        summary = ss.summarise([report(0, 5), report(29, 5), report(30.5, 9)], NOW, days=30)
        self.assertEqual(summary["reports"], 2)
        self.assertEqual(summary["to"], "2026-11-21")
        self.assertEqual(summary["from"], "2026-10-23")
        self.assertEqual(summary["days"], 30)

    def test_a_report_after_midnight_athens_time_belongs_to_the_new_day(self):
        # 22:30 UTC on the 20th is 00:30 on the 21st in Athens.
        late = {"timestamp": datetime(2026, 11, 20, 22, 30, tzinfo=timezone.utc),
                "symptoms": {}, "overall_severity": 3}
        summary = ss.summarise([late], NOW)
        self.assertEqual(summary["series"], [{"date": "2026-11-21", "reports": 1, "overall": 3.0}])

    def test_the_last_week_is_compared_with_the_week_before(self):
        reports = [report(1, 6), report(2, 8), report(8, 2), report(9, 4), report(20, 10)]
        overall = ss.summarise(reports, NOW)["overall"]
        self.assertEqual(overall["last_7_days"], 7.0)
        self.assertEqual(overall["previous_7_days"], 3.0)
        self.assertEqual(overall["change"], 4.0)

    def test_no_change_is_claimed_without_reports_in_both_weeks(self):
        overall = ss.summarise([report(1, 6)], NOW)["overall"]
        self.assertEqual(overall["last_7_days"], 6.0)
        self.assertIsNone(overall["previous_7_days"])
        self.assertIsNone(overall["change"])

    def test_each_symptom_gets_its_mean_and_maximum_and_the_heaviest_is_named(self):
        reports = [report(1, 3, sneezing=8, itchy_eyes=2), report(2, 3, sneezing=4, itchy_eyes=6)]
        summary = ss.summarise(reports, NOW)
        self.assertEqual(summary["symptoms"]["sneezing"], {"mean": 6.0, "max": 8.0})
        self.assertEqual(summary["symptoms"]["itchy_eyes"], {"mean": 4.0, "max": 6.0})
        self.assertEqual(summary["symptoms"]["cough"], {"mean": 0.0, "max": 0.0})
        self.assertEqual(summary["top_symptom"], "sneezing")

    def test_all_zero_symptoms_name_no_heaviest_symptom(self):
        self.assertIsNone(ss.summarise([report(1, 0)], NOW)["top_symptom"])

    def test_the_series_has_one_entry_per_day_with_reports_oldest_first(self):
        reports = [report(0.1, 4), report(0.2, 7), report(5, 2)]
        series = ss.summarise(reports, NOW)["series"]
        self.assertEqual(series, [
            {"date": "2026-11-16", "reports": 1, "overall": 2.0},
            {"date": "2026-11-21", "reports": 2, "overall": 5.5},
        ])

    def test_reports_without_a_timestamp_or_a_score_are_skipped_not_fatal(self):
        reports = [{"symptoms": {}, "overall_severity": 5},
                   {"timestamp": NOW, "symptoms": {"cough": "bad"}, "overall_severity": None},
                   report(1, 4)]
        summary = ss.summarise(reports, NOW)
        self.assertEqual(summary["reports"], 2)
        self.assertEqual(summary["overall"]["mean"], 4.0)
        self.assertEqual(summary["symptoms"]["cough"], {"mean": 0.0, "max": 0.0})

    def test_naive_timestamps_are_read_as_utc(self):
        naive = {"timestamp": (NOW - timedelta(hours=1)).replace(tzinfo=None), "symptoms": {},
                 "overall_severity": 2}
        summary = ss.summarise([naive], NOW)
        self.assertEqual(summary["reports"], 1)
        self.assertEqual(summary["last_report_at"], NOW - timedelta(hours=1))


if __name__ == "__main__":
    unittest.main()
