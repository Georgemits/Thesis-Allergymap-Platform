"""Unit tests for google_pollen_fetcher.py. HTTP calls are mocked."""

import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import google_pollen_fetcher as gpf  # noqa: E402

#: Shaped like a real Google key (AIza + 35 characters) but not one.
FAKE_KEY = "AIzaSyFAKE" + "0" * 29

SERVICE_DISABLED_BODY = {
    "error": {
        "code": 403,
        "message": "Pollen API has not been used in project 123456789 before or it is disabled.",
        "status": "PERMISSION_DENIED",
        "details": [
            {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "SERVICE_DISABLED",
             "domain": "googleapis.com"},
        ],
    }
}


def _error_response(status_code, body=None):
    resp = Mock()
    resp.ok = False
    resp.status_code = status_code
    if body is None:
        resp.json.side_effect = ValueError("not JSON")
    else:
        resp.json.return_value = body
    return resp

SAMPLE_RAW_RESPONSE = {
    "regionCode": "GR",
    "dailyInfo": [
        {
            "date": {"year": 2026, "month": 8, "day": 3},
            "pollenTypeInfo": [
                {"code": "GRASS", "displayName": "Grass", "inSeason": True,
                 "indexInfo": {"value": 3, "category": "Moderate"}},
                {"code": "TREE", "displayName": "Tree", "inSeason": False,
                 "indexInfo": {"value": 0, "category": "None"}},
            ],
            "plantInfo": [
                {"code": "OLIVE", "displayName": "Olive", "inSeason": True,
                 "indexInfo": {"value": 4, "category": "High"}},
                {"code": "OAK", "displayName": "Oak", "inSeason": False,
                 "indexInfo": {"value": 0, "category": "None"}},
            ],
        },
        {
            "date": {"year": 2026, "month": 8, "day": 4},
            "pollenTypeInfo": [],
            "plantInfo": [],
        },
    ],
}


class TestFetchForecast(unittest.TestCase):
    def test_raises_without_api_key(self):
        with self.assertRaises(ValueError):
            gpf.fetch_forecast(37.98, 23.73, api_key="")

    def test_clamps_days_and_sends_key_in_header_not_url(self):
        mock_resp = Mock(ok=True)
        mock_resp.json.return_value = SAMPLE_RAW_RESPONSE
        with patch("google_pollen_fetcher.requests.get", return_value=mock_resp) as mock_get:
            gpf.fetch_forecast(37.98, 23.73, api_key=FAKE_KEY, days=99)
        called_params = mock_get.call_args.kwargs["params"]
        self.assertEqual(called_params["days"], gpf.MAX_FORECAST_DAYS)
        self.assertNotIn("key", called_params)
        self.assertEqual(mock_get.call_args.kwargs["headers"][gpf.API_KEY_HEADER], FAKE_KEY)

    def test_http_error_keeps_googles_reason(self):
        with patch("google_pollen_fetcher.requests.get",
                   return_value=_error_response(403, SERVICE_DISABLED_BODY)):
            with self.assertRaises(gpf.GooglePollenError) as ctx:
                gpf.fetch_forecast(37.98, 23.73, api_key=FAKE_KEY)
        err = ctx.exception
        self.assertEqual(err.status_code, 403)
        self.assertEqual(err.status, "PERMISSION_DENIED")
        self.assertEqual(err.reason, "SERVICE_DISABLED")
        self.assertIn("HTTP 403 PERMISSION_DENIED SERVICE_DISABLED", str(err))
        self.assertNotIn(FAKE_KEY, str(err))

    def test_error_message_echoing_the_key_is_redacted(self):
        body = {"error": {"code": 400, "status": "INVALID_ARGUMENT",
                          "message": f"API key not valid: {FAKE_KEY}"}}
        with patch("google_pollen_fetcher.requests.get", return_value=_error_response(400, body)):
            with self.assertRaises(gpf.GooglePollenError) as ctx:
                gpf.fetch_forecast(37.98, 23.73, api_key=FAKE_KEY)
        self.assertNotIn(FAKE_KEY, str(ctx.exception))
        self.assertIn("[REDACTED]", str(ctx.exception))

    def test_non_json_error_body_still_reports_status(self):
        with patch("google_pollen_fetcher.requests.get", return_value=_error_response(502)):
            with self.assertRaises(gpf.GooglePollenError) as ctx:
                gpf.fetch_forecast(37.98, 23.73, api_key=FAKE_KEY)
        self.assertEqual(str(ctx.exception), "HTTP 502")

    def test_connection_error_hides_url_key_and_original_exception(self):
        leaky = gpf.requests.ConnectionError(
            f"Max retries exceeded with url: /v1/forecast:lookup?key={FAKE_KEY}&days=5")
        with patch("google_pollen_fetcher.requests.get", side_effect=leaky):
            with self.assertRaises(gpf.GooglePollenError) as ctx:
                gpf.fetch_forecast(37.98, 23.73, api_key=FAKE_KEY)
        err = ctx.exception
        self.assertIsNone(err.status_code)
        self.assertNotIn(FAKE_KEY, str(err))
        self.assertIn("ConnectionError", str(err))
        self.assertIsNone(err.__cause__)
        self.assertTrue(err.__suppress_context__)

    def test_cli_loop_never_prints_the_key(self):
        leaky = RuntimeError(f"403 Client Error: Forbidden for url: https://pollen.googleapis.com/v1?key={FAKE_KEY}")
        with tempfile.TemporaryDirectory() as tmp, \
             patch("google_pollen_fetcher.run_for_location", side_effect=leaky), \
             patch("sys.stderr", new_callable=io.StringIO) as err:
            df = gpf.run_all_greek_cities(api_key=FAKE_KEY, output_dir=Path(tmp))
        self.assertTrue(df.empty)
        self.assertNotIn(FAKE_KEY, err.getvalue())
        self.assertIn("[REDACTED]", err.getvalue())


class TestParseDailyInfo(unittest.TestCase):
    def test_flattens_days_types_and_plants(self):
        days = gpf.parse_daily_info(SAMPLE_RAW_RESPONSE)
        self.assertEqual(len(days), 2)
        self.assertEqual(days[0]["date"], "2026-08-03")
        self.assertEqual(days[0]["types"]["grass"]["value"], 3)
        self.assertEqual(days[0]["types"]["grass"]["category"], "Moderate")
        # OLIVE maps onto our normalized "olive" key via PLANT_CODE_MAP
        self.assertEqual(days[0]["plants"]["olive"]["value"], 4)
        # OAK has no mapping -> kept under its own lowercase code, not dropped
        self.assertIn("oak", days[0]["plants"])
        self.assertEqual(days[0]["plants"]["oak"]["value"], 0)

    def test_empty_day_produces_empty_dicts(self):
        days = gpf.parse_daily_info(SAMPLE_RAW_RESPONSE)
        self.assertEqual(days[1]["types"], {})
        self.assertEqual(days[1]["plants"], {})

    def test_no_daily_info_returns_empty_list(self):
        self.assertEqual(gpf.parse_daily_info({}), [])


class TestBuildDataframe(unittest.TestCase):
    def test_one_row_per_day_with_flattened_columns(self):
        days = gpf.parse_daily_info(SAMPLE_RAW_RESPONSE)
        df = gpf.build_dataframe(days, "Athens", 37.98, 23.73)
        self.assertEqual(len(df), 2)
        self.assertIn("upi_type_grass", df.columns)
        self.assertIn("upi_olive", df.columns)
        self.assertIn("upi_olive_category", df.columns)
        self.assertEqual(df.iloc[0]["upi_olive"], 4)
        self.assertEqual(df.iloc[0]["location"], "Athens")


class TestLoadApiKey(unittest.TestCase):
    def test_reads_from_environment(self):
        with patch.dict("os.environ", {"GOOGLE_POLLEN_API_KEY": "env-key"}, clear=False):
            with patch("google_pollen_fetcher.load_dotenv"):
                self.assertEqual(gpf.load_api_key(), "env-key")

    def test_returns_empty_string_when_unset(self):
        env = {k: v for k, v in __import__("os").environ.items() if k != "GOOGLE_POLLEN_API_KEY"}
        with patch.dict("os.environ", env, clear=True):
            with patch("google_pollen_fetcher.load_dotenv"):
                self.assertEqual(gpf.load_api_key(), "")


if __name__ == "__main__":
    unittest.main()
