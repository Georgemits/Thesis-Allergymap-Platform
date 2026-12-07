"""A participant's own map, "where I had my symptoms": areas, period, route."""

import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from support import make_app, requires_mongomock, sign_up  # noqa: E402

from app.services import crowd_map as cm  # noqa: E402
from app.services import own_map as om  # noqa: E402
from app.services.timeseries import local_date, local_day_bounds  # noqa: E402

OWN_MAP = "/api/reports/me/map"
SUMMARY = "/api/reports/me/summary"

NOW = datetime(2026, 12, 7, 17, 0, tzinfo=timezone.utc)      # Monday 7 December, 19:00 in Athens
TODAY = date(2026, 12, 7)
# Two addresses of one suburb, about a hundred metres apart, and two other places.
HOME = (38.0531, 23.8300)
NEIGHBOUR = (38.0537, 23.8308)
WORK = (37.9838, 23.7275)
PATRAS = (38.2466, 21.7346)


def at(day: date, hour: float = 12.0) -> datetime:
    """An instant of a local (Athens) day, `hour` hours after its midnight."""
    start, _ = local_day_bounds(day)
    return start + timedelta(hours=hour)


def stored(position, overall, day=TODAY, hour=12.0, **extra):
    """One of the participant's reports as the database holds it."""
    lat, lon = position
    return {"timestamp": at(day, hour), "location": {"type": "Point", "coordinates": [lon, lat]},
            "overall_severity": overall, "vas": {}, "vas_max": 12, **extra}


def points(*reports):
    return [om.own_point(report) for report in reports]


class AreaSizeTests(unittest.TestCase):

    def test_areas_go_on_halving_past_the_floor_of_the_public_map(self):
        sizes = [om.own_cell_size(zoom)[0] for zoom in (3, 6, 11, 12, 13, 14, 18)]
        self.assertEqual(sizes, [0.128, 0.128, 0.004, 0.002, 0.001, 0.0005, 0.0005])
        self.assertEqual(om.own_cell_size("not a zoom")[0], 0.128)
        self.assertAlmostEqual(om.own_cell_size(14)[1] / om.own_cell_size(14)[0], cm.LON_FACTOR)
        metres = om.OWN_MIN_CELL_DEG * cm.KM_PER_DEGREE_LAT * 1000
        self.assertTrue(50 < metres < 60, metres)

    def test_the_public_map_keeps_its_own_floor(self):
        self.assertEqual(cm.cell_size(14)[0], cm.MIN_CELL_DEG)
        self.assertEqual(cm.cell_zoom(14), cm.MAX_ZOOM)
        self.assertEqual(cm.density_reference([1, 1]), cm.MIN_REFERENCE)

    def test_two_addresses_are_one_area_on_the_public_map_and_two_on_ones_own(self):
        closest_public = cm.cell_size(18)
        self.assertEqual(cm.cell_of(*HOME, closest_public), cm.cell_of(*NEIGHBOUR, closest_public))
        self.assertEqual(cm.cell_of(*HOME, om.own_cell_size(11)), cm.cell_of(*NEIGHBOUR, om.own_cell_size(11)))
        self.assertNotEqual(cm.cell_of(*HOME, om.own_cell_size(14)), cm.cell_of(*NEIGHBOUR, om.own_cell_size(14)))


class OwnPointTests(unittest.TestCase):

    def test_a_point_carries_its_local_day_and_whether_a_city_placed_it(self):
        point = om.own_point(stored(HOME, 7, day=TODAY, hour=0.5, location_source="pin"))
        self.assertEqual((point["day"], point["by_city"]), (TODAY, False))
        self.assertEqual(point["scores"], {"overall": 7.0})
        self.assertTrue(om.own_point(stored(WORK, 3, location_source="city"))["by_city"])
        self.assertFalse(om.own_point(stored(WORK, 3))["by_city"])        # stored before the field existed

    def test_a_report_without_a_position_or_a_time_is_left_out(self):
        self.assertIsNone(om.own_point({"timestamp": NOW, "overall_severity": 4}))
        self.assertIsNone(om.own_point({"location": {"coordinates": [23.7, 38.0]}, "overall_severity": 4}))

    def test_naive_timestamps_are_read_as_utc(self):
        report = stored(HOME, 5)
        report["timestamp"] = datetime(2026, 12, 6, 22, 30)                # 00:30 on the 7th in Athens
        self.assertEqual(om.own_point(report)["day"], TODAY)


class FindAreasTests(unittest.TestCase):

    def test_an_area_says_how_many_how_strong_and_on_which_days(self):
        monday, tuesday, friday = (TODAY - timedelta(days=offset) for offset in (7, 6, 3))
        areas = om.find_areas(points(
            stored(HOME, 4, day=monday), stored(HOME, 10, day=tuesday, hour=9), stored(HOME, 2, day=tuesday, hour=20),
            stored(HOME, 10, day=friday), stored(WORK, 1, day=friday, location_source="city"),
        ), zoom=10)
        self.assertEqual(len(areas), 2)
        home, work = areas                                               # the one with the most reports first
        self.assertEqual((home["n"], home["mean"], home["max"]), (4, 6.5, 10.0))
        self.assertEqual((home["days"], home["first_day"], home["last_day"]),
                         (3, monday.isoformat(), friday.isoformat()))
        # Tuesday's two reports average 6: at the threshold, a day with symptoms. So is Friday.
        self.assertEqual(home["symptom_days"], 2)
        self.assertEqual(home["max_day"], tuesday.isoformat())           # the first of the two days at 10
        self.assertEqual((home["by_city"], home["city"]), (0, "Athens"))
        self.assertEqual((work["n"], work["mean"], work["symptom_days"], work["by_city"]), (1, 1.0, 0, 1))

    def test_the_centre_of_an_area_is_inside_its_own_cell(self):
        for zoom in (6, 9, 12, 14):
            with self.subTest(zoom=zoom):
                size = om.own_cell_size(zoom)
                area = om.find_areas(points(stored(PATRAS, 5)), zoom)[0]
                self.assertEqual(cm.cell_of(area["lat"], area["lon"], size), cm.cell_of(*PATRAS, size))
                self.assertEqual(area["city"], "Patras")

    def test_zooming_in_parts_what_was_one_area(self):
        reports = points(stored(HOME, 8), stored(NEIGHBOUR, 2), stored(PATRAS, 5))
        for zoom in (6, 11):                      # the two addresses of the suburb are one area
            with self.subTest(zoom=zoom):
                self.assertEqual([(area["n"], area["mean"]) for area in om.find_areas(reports, zoom)],
                                 [(2, 5.0), (1, 5.0)])
        self.assertEqual(sorted(area["mean"] for area in om.find_areas(reports, 14)), [2.0, 5.0, 8.0])

    def test_the_mean_is_of_the_chosen_question_and_of_the_reports_that_answer_it(self):
        reports = points(stored(HOME, 4, vas={"rhinitis": 9}), stored(HOME, 6), stored(WORK, 3, vas={"asthma": 12}))
        rhinitis = om.find_areas(reports, 10, "rhinitis")
        self.assertEqual([(area["n"], area["mean"]) for area in rhinitis], [(1, 9.0)])
        self.assertEqual(om.find_areas(reports, 10, "conjunctivitis"), [])

    def test_the_threshold_of_a_day_with_symptoms_can_be_set(self):
        reports = points(stored(HOME, 4), stored(HOME, 5, day=TODAY - timedelta(days=1)))
        self.assertEqual(om.find_areas(reports, 10)[0]["symptom_days"], 0)
        self.assertEqual(om.find_areas(reports, 10, threshold=5)[0]["symptom_days"], 1)


class PayloadTests(unittest.TestCase):

    def test_no_reports_is_an_empty_map_not_an_error(self):
        body = om.map_payload([], NOW)
        self.assertEqual((body["days"], body["from"], body["to"]),
                         (30, (TODAY - timedelta(days=29)).isoformat(), TODAY.isoformat()))
        self.assertEqual(body["reports"], {"period": 0, "placed": 0, "total": 0, "by_city": 0})
        self.assertEqual((body["areas"], body["bounds"], body["mean"], body["max_count"]), ([], None, None, 0))
        self.assertEqual(body["density_reference"], om.OWN_MIN_REFERENCE)
        self.assertEqual(body["scale"], cm.scale_definition())
        self.assertEqual([measure["key"] for measure in body["measures"]], list(cm.MEASURES))

    def test_the_period_is_local_days_today_included(self):
        reports = [stored(HOME, 5, day=TODAY - timedelta(days=6), hour=0.2),     # the first day of a week
                   stored(HOME, 7, day=TODAY - timedelta(days=7), hour=23.8),    # the night before it: out
                   stored(HOME, 9, day=TODAY, hour=18)]
        body = om.map_payload(reports, NOW, days=7)
        self.assertEqual((body["reports"]["period"], body["reports"]["total"], body["mean"]), (2, 2, 7.0))
        self.assertEqual(body["from"], (TODAY - timedelta(days=6)).isoformat())

    def test_a_range_of_days_replaces_the_days_back_from_today(self):
        first, last = TODAY - timedelta(days=40), TODAY - timedelta(days=38)
        reports = [stored(PATRAS, 8, day=first), stored(PATRAS, 2, day=last, hour=23.5), stored(HOME, 12)]
        body = om.map_payload(reports, NOW, first_day=first, last_day=last)
        self.assertEqual((body["days"], body["from"], body["to"]), (3, first.isoformat(), last.isoformat()))
        self.assertEqual([(area["city"], area["n"], area["mean"]) for area in body["areas"]], [("Patras", 2, 5.0)])

    def test_it_is_about_the_same_reports_as_the_summary(self):
        from app.services import symptom_summary

        reports = [stored(HOME, 5, day=TODAY - timedelta(days=offset), symptoms={}) for offset in (0, 3, 29, 30, 45)]
        for days in (1, 30, 31, 90):
            with self.subTest(days=days):
                self.assertEqual(om.map_payload(reports, NOW, days)["reports"]["period"],
                                 symptom_summary.summarise(reports, NOW, days)["reports"])

    def test_the_counts_tell_placed_from_unplaced_and_answered_from_unanswered(self):
        reports = [stored(HOME, 6, vas={"asthma": 3}), stored(WORK, 2, location_source="city"),
                   {"timestamp": at(TODAY), "overall_severity": 9}]                      # no position
        overall = om.map_payload(reports, NOW)
        self.assertEqual(overall["reports"], {"period": 3, "placed": 2, "total": 2, "by_city": 1})
        asthma = om.map_payload(reports, NOW, measure="asthma")
        self.assertEqual(asthma["reports"], {"period": 3, "placed": 2, "total": 1, "by_city": 0})
        self.assertEqual((asthma["measure"], asthma["measure_label"], asthma["mean"]), ("asthma", "Asthma", 3.0))
        # The frame is the same for every question: it does not jump when the question changes.
        self.assertEqual(asthma["bounds"], overall["bounds"])

    def test_the_bounds_hold_every_placed_report(self):
        body = om.map_payload([stored(HOME, 5), stored(PATRAS, 5), stored(WORK, 5)], NOW)
        self.assertEqual(body["bounds"], {"south": WORK[0], "west": PATRAS[1], "north": PATRAS[0], "east": HOME[1]})

    def test_the_cell_follows_the_zoom_and_says_how_small_areas_get(self):
        far = om.map_payload([stored(HOME, 5)], NOW)
        self.assertEqual((far["cell"]["zoom"], far["cell"]["lat_deg"]), (6, 0.128))
        near = om.map_payload([stored(HOME, 5)], NOW, zoom=16.4)
        self.assertEqual((near["cell"]["zoom"], near["cell"]["lat_deg"], near["cell"]["lon_deg"]), (14, 0.0005, 0.00064))
        self.assertEqual(near["cell"]["approx_m"], near["smallest_cell_m"])
        self.assertEqual(near["smallest_cell_m"], 56)

    def test_an_area_is_solid_from_a_few_reports(self):
        few = om.map_payload([stored(HOME, 5), stored(WORK, 5)], NOW, zoom=10)
        self.assertEqual((few["max_count"], few["density_reference"]), (1, 3))
        many = om.map_payload([stored(HOME, 5, hour=hour) for hour in range(1, 13)] + [stored(WORK, 5)], NOW, zoom=10)
        self.assertEqual((many["max_count"], many["density_reference"]), (12, 12))
        self.assertEqual(many["threshold"], 6)


@requires_mongomock
class OwnMapRouteTests(unittest.TestCase):
    def setUp(self):
        self.app, self.db = make_app()
        self.client = self.app.test_client()
        sign_up(self.client, "map@example.com")
        self.user_id = str(self.db.users.find_one({"email": "map@example.com"})["_id"])
        self.today = local_date(datetime.now(timezone.utc))

    def plant(self, position, overall, days_ago=0, user_id=None, **extra):
        lat, lon = position
        self.db.reports.insert_one({
            "user_id": user_id or self.user_id,
            "timestamp": at(self.today - timedelta(days=days_ago), 0.1),
            "location": {"type": "Point", "coordinates": [lon, lat]},
            "city": "Athens", "symptoms": {}, "overall_severity": overall, "vas": {}, "notes": "private note",
            **extra,
        })

    def test_signed_out_is_401(self):
        self.assertEqual(self.app.test_client().get(OWN_MAP).status_code, 401)

    def test_a_new_account_gets_an_empty_map(self):
        response = self.client.get(OWN_MAP)
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual((body["days"], body["areas"], body["bounds"]), (30, [], None))
        self.assertEqual(body["cell"]["zoom"], 6)

    def test_only_my_own_reports_are_on_my_map(self):
        self.plant(HOME, 8)
        self.plant(HOME, 4, days_ago=2)
        self.plant(HOME, 12, user_id="someone-else")
        self.db.reports.insert_one({"timestamp": at(self.today, 0.1), "overall_severity": 12, "synthetic": True,
                                    "simulated_crowd": True,
                                    "location": {"type": "Point", "coordinates": [HOME[1], HOME[0]]}})
        body = self.client.get(OWN_MAP + "?zoom=14").get_json()
        self.assertEqual(body["reports"], {"period": 2, "placed": 2, "total": 2, "by_city": 0})
        self.assertEqual([(area["n"], area["mean"], area["max"], area["days"]) for area in body["areas"]],
                         [(2, 6.0, 8.0, 2)])
        self.assertEqual(body["areas"][0]["max_day"], self.today.isoformat())

    def test_a_demo_accounts_simulated_reports_are_its_own(self):
        self.plant(WORK, 7, synthetic=True)
        self.assertEqual(self.client.get(OWN_MAP).get_json()["reports"]["total"], 1)

    def test_the_question_and_the_zoom_can_be_chosen(self):
        self.plant(HOME, 8, vas={"rhinitis": 10})
        self.plant(NEIGHBOUR, 2)
        self.plant(PATRAS, 5, vas={"rhinitis": 1})
        self.assertEqual(len(self.client.get(OWN_MAP + "?zoom=11").get_json()["areas"]), 2)
        near = self.client.get(OWN_MAP + "?zoom=15.5").get_json()
        self.assertEqual((len(near["areas"]), near["cell"]["approx_m"]), (3, 56))
        rhinitis = self.client.get(OWN_MAP + "?zoom=11&measure=rhinitis").get_json()
        self.assertEqual((rhinitis["measure_label"], rhinitis["reports"]["total"], rhinitis["mean"]),
                         ("Rhinitis", 2, 5.5))
        self.assertEqual(rhinitis["reports"]["placed"], 3)

    def test_the_period_is_the_one_of_the_summary(self):
        for days_ago in (0, 5, 29, 30, 45, 100):
            self.plant(HOME, 5, days_ago=days_ago)
        first, last = self.today - timedelta(days=45), self.today - timedelta(days=29)
        for query in ("", "?days=31", "?days=365", f"?from={first.isoformat()}&to={last.isoformat()}",
                      f"?from={first.isoformat()}"):
            with self.subTest(query=query):
                mine = self.client.get(OWN_MAP + query).get_json()
                summary = self.client.get(SUMMARY + query).get_json()
                self.assertEqual((mine["from"], mine["to"], mine["days"]),
                                 (summary["from"], summary["to"], summary["days"]))
                self.assertEqual(mine["reports"]["period"], summary["reports"])
        ranged = self.client.get(f"{OWN_MAP}?from={first.isoformat()}&to={last.isoformat()}").get_json()
        self.assertEqual((ranged["days"], ranged["reports"]["total"]), (17, 3))

    def test_bad_parameters_are_400(self):
        today = self.today
        for bad in ("measure=sneezing", "zoom=close", "zoom=inf", "days=0", "days=abc", "from=monday",
                    f"from={today.isoformat()}&to={(today - timedelta(days=2)).isoformat()}",
                    f"from={(today + timedelta(days=2)).isoformat()}",
                    f"from={(today - timedelta(days=400)).isoformat()}&to={today.isoformat()}"):
            with self.subTest(query=bad):
                response = self.client.get(f"{OWN_MAP}?{bad}")
                self.assertEqual(response.status_code, 400)
                self.assertTrue(response.get_json()["error"])

    def test_the_answer_is_never_cached_and_carries_nothing_but_the_map(self):
        self.plant(HOME, 4)
        response = self.client.get(OWN_MAP)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        text = response.get_data(as_text=True)
        self.assertNotIn("private note", text)
        self.assertNotIn("user_id", text)
        self.assertNotIn(self.user_id, text)

    def test_a_report_sent_through_the_form_is_on_the_map_at_once(self):
        sent = self.client.post("/api/reports/", json={
            "lat": HOME[0], "lon": HOME[1], "symptoms": {"sneezing": 6}, "vas": {"overall": 9, "rhinitis": 7},
        })
        self.assertEqual(sent.status_code, 201)
        body = self.client.get(OWN_MAP + "?zoom=14").get_json()
        self.assertEqual([(area["n"], area["mean"], area["symptom_days"]) for area in body["areas"]], [(1, 9.0, 1)])
        area = body["areas"][0]
        self.assertLess(abs(area["lat"] - HOME[0]), body["cell"]["lat_deg"])
        self.assertLess(abs(area["lon"] - HOME[1]), body["cell"]["lon_deg"])


if __name__ == "__main__":
    unittest.main()
