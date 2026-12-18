"""The 0-12 VAS scale: the report model, the VAS questions and the upgrade of old reports."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from support import make_app, requires_mongomock  # noqa: E402

from app import db_upgrades  # noqa: E402
from app.models import report as rm  # noqa: E402


class ScaleTests(unittest.TestCase):

    def test_the_scale_is_zero_to_twelve(self):
        self.assertEqual(rm.VAS_MAX, 12)
        self.assertEqual([key for key, _ in rm.VAS_QUESTIONS],
                         ["overall", "rhinitis", "asthma", "conjunctivitis", "work_impact"])

    def test_scores_are_clamped_to_the_scale(self):
        self.assertEqual([rm.clean_score(v) for v in (-3, 0, 7, 12, 13, "9", 4.9)],
                         [0, 0, 7, 12, 12, 9, 4])
        for bad in ("a lot", None, True, float("nan")):
            with self.subTest(value=bad), self.assertRaises((TypeError, ValueError)):
                rm.clean_score(bad)

    def test_rescaling_keeps_the_share_of_the_scale(self):
        self.assertEqual([rm.rescale_score(v) for v in range(11)],
                         [0, 1, 2, 4, 5, 6, 7, 8, 10, 11, 12])
        self.assertEqual(rm.rescale_score(15), 12)


class BuildReportTests(unittest.TestCase):

    def test_overall_is_the_answer_to_the_first_question(self):
        doc = rm.build_report("u1", 21.73, 38.25, {"sneezing": 2},
                              vas={"overall": 9, "rhinitis": 8, "asthma": 0, "conjunctivitis": 5,
                                   "work_impact": 4}, at_work=True)
        self.assertEqual(doc["overall_severity"], 9)
        self.assertEqual(doc["vas"], {"rhinitis": 8, "asthma": 0, "conjunctivitis": 5, "work_impact": 4})
        self.assertIs(doc["at_work"], True)
        self.assertEqual(doc["vas_max"], 12)
        self.assertEqual(doc["symptoms"]["sneezing"], 2)

    def test_without_the_questions_overall_is_the_mean_of_the_symptoms(self):
        doc = rm.build_report("u1", 21.73, 38.25, {"sneezing": 12, "cough": 6})
        self.assertEqual(doc["overall_severity"], 3)       # 18 / 6
        self.assertEqual(doc["vas"], {})
        self.assertNotIn("at_work", doc)

    def test_no_work_means_no_work_answer(self):
        doc = rm.build_report("u1", 21.73, 38.25, {}, vas={"overall": 4, "work_impact": 7},
                              at_work=False)
        self.assertNotIn("work_impact", doc["vas"])
        self.assertIs(doc["at_work"], False)

    def test_scores_above_the_scale_are_cut(self):
        doc = rm.build_report("u1", 21.73, 38.25, {"sneezing": 40}, vas={"overall": 99, "asthma": -2})
        self.assertEqual((doc["symptoms"]["sneezing"], doc["overall_severity"], doc["vas"]["asthma"]),
                         (12, 12, 0))


class ScaleUpgradeTests(unittest.TestCase):

    def test_an_old_report_is_moved_to_the_new_scale(self):
        changes = rm.scale_upgrade({"symptoms": {"sneezing": 10, "cough": 5, "odd": "x"},
                                    "overall_severity": 3})
        self.assertEqual(changes, {"vas_max": 12, "symptoms.sneezing": 12, "symptoms.cough": 6,
                                   "overall_severity": 4})

    def test_a_current_report_is_left_alone(self):
        self.assertEqual(rm.scale_upgrade({"symptoms": {"sneezing": 10}, "vas_max": 12}), {})


class DiseaseQuestionTests(unittest.TestCase):
    """The disease questions reach the correlation engine and the summary."""

    def test_a_disease_question_is_a_symptom_the_engine_can_correlate(self):
        from app.services.correlation import SYMPTOM_KEYS, symptom_value
        self.assertTrue({"rhinitis", "asthma", "conjunctivitis"} <= set(SYMPTOM_KEYS))
        report = {"overall_severity": 7, "vas": {"rhinitis": 9}, "symptoms": {"sneezing": 4}}
        self.assertEqual(symptom_value(report, "rhinitis"), 9.0)
        self.assertIsNone(symptom_value(report, "asthma"))            # not answered
        self.assertIsNone(symptom_value({"symptoms": {"sneezing": 4}}, "rhinitis"))   # an older report
        self.assertEqual(symptom_value(report, "sneezing"), 4.0)
        self.assertEqual(symptom_value(report, "overall_severity"), 7.0)

    def test_the_summary_counts_only_the_reports_that_answered(self):
        from datetime import datetime, timedelta, timezone
        from app.services import symptom_summary
        now = datetime.now(timezone.utc)
        reports = [
            {"timestamp": now - timedelta(hours=2), "overall_severity": 8, "symptoms": {},
             "vas": {"rhinitis": 10, "work_impact": 4}},
            {"timestamp": now - timedelta(hours=30), "overall_severity": 2, "symptoms": {},
             "vas": {"rhinitis": 6}},
            {"timestamp": now - timedelta(hours=50), "overall_severity": 5, "symptoms": {}},
        ]
        summary = symptom_summary.summarise(reports, now)
        self.assertEqual(summary["vas"]["rhinitis"], {"n": 2, "mean": 8.0, "max": 10.0})
        self.assertEqual(summary["vas"]["work_impact"], {"n": 1, "mean": 4.0, "max": 4.0})
        self.assertEqual(summary["vas"]["asthma"], {"n": 0, "mean": None, "max": None})
        self.assertEqual([reading["rhinitis"] for reading in summary["readings"]], [None, 6.0, 10.0])


@requires_mongomock
class UpgradeStoredReportsTests(unittest.TestCase):

    def setUp(self):
        self.app, self.db = make_app()

    def test_old_reports_are_converted_once(self):
        self.db.reports.insert_many([
            {"symptoms": {"sneezing": 10, "cough": 3}, "overall_severity": 5},
            {"symptoms": {"sneezing": 10}, "overall_severity": 10, "vas_max": 12},
        ])
        self.assertEqual(db_upgrades.upgrade_report_scale(self.db), 1)
        old, new = self.db.reports.find().sort("overall_severity", 1)
        self.assertEqual((old["symptoms"], old["overall_severity"], old["vas_max"]),
                         ({"sneezing": 12, "cough": 4}, 6, 12))
        self.assertEqual((new["symptoms"], new["overall_severity"]), ({"sneezing": 10}, 10))
        # A second run finds nothing left to convert.
        self.assertEqual(db_upgrades.upgrade_report_scale(self.db), 0)
        self.assertEqual(self.db.reports.find_one({"overall_severity": 6})["symptoms"]["sneezing"], 12)

    def test_the_safe_wrapper_runs_them(self):
        self.db.reports.insert_one({"symptoms": {"sneezing": 5}, "overall_severity": 5})
        self.assertTrue(db_upgrades.safe_run_upgrades(self.db))
        self.assertEqual(self.db.reports.find_one()["symptoms"]["sneezing"], 6)


if __name__ == "__main__":
    unittest.main()
