"""Unit tests for the participant's own symptom summary (app/services/symptom_summary.py)."""

import sys
import unittest
from datetime import date, datetime, timedelta, timezone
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
        self.assertEqual(summary["series"], [{"date": "2026-11-21", "reports": 1, "overall": 3.0,
                                              "rhinitis": None, "asthma": None, "conjunctivitis": None}])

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
        blank = {"rhinitis": None, "asthma": None, "conjunctivitis": None}
        self.assertEqual(series, [
            {"date": "2026-11-16", "reports": 1, "overall": 2.0, **blank},
            {"date": "2026-11-21", "reports": 2, "overall": 5.5, **blank},
        ])

    def test_the_series_gives_every_question_its_mean_of_the_day(self):
        reports = [
            {**report(0.1, 8), "vas": {"overall": 8, "rhinitis": 9, "asthma": 2}},
            {**report(0.2, 4), "vas": {"overall": 4, "rhinitis": 5}},
            report(3, 6),                                   # an older report: no disease answers
        ]
        summary = ss.summarise(reports, NOW)
        self.assertEqual(summary["series"], [
            {"date": "2026-11-18", "reports": 1, "overall": 6.0, "rhinitis": None, "asthma": None,
             "conjunctivitis": None},
            {"date": "2026-11-21", "reports": 2, "overall": 6.0, "rhinitis": 7.0, "asthma": 2.0,
             "conjunctivitis": None},
        ])
        self.assertEqual([m["key"] for m in summary["measures"]],
                         ["overall", "rhinitis", "asthma", "conjunctivitis"])
        self.assertEqual(summary["measures"][0]["label"], "All symptoms")
        self.assertEqual(summary["symptom_days"], {"overall": 2, "rhinitis": 1, "asthma": 0, "conjunctivitis": 0})
        self.assertEqual((summary["threshold"], summary["episode_gap_days"]), (6, 3))
        self.assertEqual(summary["scale"]["edges"], [3, 6, 9])

    def test_a_period_of_two_days_replaces_the_days_back_from_today(self):
        reports = [report(0, 9), report(5, 7), report(6, 3), report(8, 5), report(20, 11)]
        summary = ss.summarise(reports, NOW, first_day=date(2026, 11, 13), last_day=date(2026, 11, 16))
        self.assertEqual((summary["from"], summary["to"], summary["days"]), ("2026-11-13", "2026-11-16", 4))
        self.assertEqual([point["date"] for point in summary["series"]], ["2026-11-13", "2026-11-15", "2026-11-16"])
        self.assertEqual(summary["overall"]["mean"], 5.0)
        # Too short to hold two whole weeks: no week is compared with another.
        self.assertEqual((summary["overall"]["last_7_days"], summary["overall"]["previous_7_days"],
                          summary["overall"]["change"]), (None, None, None))

    def test_the_last_week_is_the_last_week_of_the_period_not_of_today(self):
        reports = [report(0, 12), report(10, 4), report(12, 6), report(18, 8)]
        summary = ss.summarise(reports, NOW, first_day=date(2026, 11, 1), last_day=date(2026, 11, 14))
        self.assertEqual((summary["overall"]["last_7_days"], summary["overall"]["previous_7_days"],
                          summary["overall"]["change"]), (5.0, 8.0, -3.0))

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


def scores(start: date, values) -> list:
    """(day, score) from `start` on, one per day; None leaves a day without a report."""
    return [(start + timedelta(days=index), float(value))
            for index, value in enumerate(values) if value is not None]


class EpisodeTests(unittest.TestCase):
    START = date(2026, 11, 1)
    END = date(2026, 11, 30)

    def find(self, values, last_day=None):
        return ss.find_episodes(scores(self.START, values), last_day or self.END)

    def test_no_day_at_the_threshold_is_no_episode(self):
        self.assertEqual(self.find([0, 3, 5.9, 2]), [])
        self.assertEqual(self.find([]), [])

    def test_an_episode_starts_peaks_and_drops(self):
        episodes = self.find([2, 6, 9, 11, 8, 4, 1])
        self.assertEqual(episodes, [{
            "start": "2026-11-02", "last": "2026-11-05", "peak": {"date": "2026-11-04", "score": 11.0},
            "dropped": "2026-11-06", "ongoing": False, "days": 4, "report_days": 4,
        }])

    def test_the_threshold_itself_counts_and_the_first_of_equal_peaks_is_the_peak(self):
        episode = self.find([6, 10, 10, 6, 5])[0]
        self.assertEqual((episode["start"], episode["peak"], episode["dropped"]),
                         ("2026-11-01", {"date": "2026-11-02", "score": 10.0}, "2026-11-05"))

    def test_two_episodes_with_a_good_day_between_them(self):
        episodes = self.find([8, 7, 2, 9, 12, 3])
        self.assertEqual([(e["start"], e["last"], e["dropped"]) for e in episodes],
                         [("2026-11-01", "2026-11-02", "2026-11-03"), ("2026-11-04", "2026-11-05", "2026-11-06")])

    def test_days_without_a_report_neither_end_nor_split_an_episode(self):
        episode, = self.find([7, None, None, None, 9, 2])
        self.assertEqual((episode["start"], episode["last"], episode["days"], episode["report_days"],
                          episode["dropped"]), ("2026-11-01", "2026-11-05", 5, 2, "2026-11-06"))

    def test_a_longer_silence_closes_the_episode_with_no_drop_on_record(self):
        episodes = self.find([7, 8, None, None, None, None, 9, 1])
        self.assertEqual([(e["start"], e["last"], e["dropped"], e["ongoing"]) for e in episodes],
                         [("2026-11-01", "2026-11-02", None, False), ("2026-11-07", "2026-11-07", "2026-11-08", False)])
        # A good day after a long silence is not the drop of the old episode either.
        late = self.find([7, None, None, None, None, 2])
        self.assertEqual((late[0]["dropped"], len(late)), (None, 1))

    def test_an_episode_still_running_at_the_end_of_the_period_is_ongoing(self):
        values = [None] * 26 + [8, 9, 7]                          # 27, 28 and 29 November
        self.assertTrue(self.find(values)[0]["ongoing"])           # the period ends on the 30th
        self.assertTrue(self.find(values, date(2026, 12, 2))[0]["ongoing"])
        stale = self.find(values, date(2026, 12, 3))[0]            # four days without a report
        self.assertEqual((stale["ongoing"], stale["dropped"]), (False, None))

    def test_the_summary_finds_them_per_question(self):
        reports = [
            {**report(4, 8), "vas": {"overall": 8, "rhinitis": 9}},
            {**report(3, 10), "vas": {"overall": 10, "rhinitis": 4}},
            {**report(2, 7), "vas": {"overall": 7}},
            {**report(1, 2), "vas": {"overall": 2, "rhinitis": 1}},
        ]
        episodes = ss.summarise(reports, NOW)["episodes"]
        self.assertEqual([(e["start"], e["peak"]["date"], e["dropped"]) for e in episodes["overall"]],
                         [("2026-11-17", "2026-11-18", "2026-11-20")])
        self.assertEqual([(e["start"], e["last"], e["dropped"]) for e in episodes["rhinitis"]],
                         [("2026-11-17", "2026-11-17", "2026-11-18")])
        self.assertEqual(episodes["asthma"], [])


if __name__ == "__main__":
    unittest.main()
