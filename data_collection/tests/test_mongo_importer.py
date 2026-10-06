"""Unit tests for mongo_importer.py: row -> document conversion and the write rules.

Covers task-3 verification: African/Saharan dust (CAMS, via Open-Meteo) must
survive into the air_quality sub-document alongside pollen.

`PlannedWritesOnADatabaseTests` applies the planned writes to mongomock, an
in-memory stand-in for MongoDB, and is skipped when it is not installed
(`pip install mongomock`).
"""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
from pymongo import UpdateOne

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import mongo_importer as mi  # noqa: E402
from pollen_source import build_pollen_fields  # noqa: E402

try:
    import mongomock
except ImportError:  # pragma: no cover - depends on the environment
    mongomock = None


class TestRowToDocument(unittest.TestCase):
    def _row(self, **overrides):
        base = {
            "datetime": pd.Timestamp("2026-08-03T12:00:00"),
            "location": "Athens",
            "latitude": 37.9838,
            "longitude": 23.7275,
            "temperature_2m": 29.5,
            "olive_pollen": 6.0,
            "dust": 14.2,
            "pm10": 22.1,
            "european_aqi": 45,
        }
        base.update(overrides)
        return pd.Series(base)

    def test_dust_lands_in_air_quality(self):
        doc = mi.row_to_document(self._row())
        self.assertEqual(doc["air_quality"]["dust"], 14.2)
        self.assertEqual(doc["air_quality"]["pm10"], 22.1)
        self.assertEqual(doc["air_quality"]["european_aqi"], 45)

    def test_pollen_and_weather_also_split_correctly(self):
        doc = mi.row_to_document(self._row())
        self.assertEqual(doc["pollen"]["olive_pollen"], 6.0)
        self.assertEqual(doc["weather"]["temperature_2m"], 29.5)
        # dust must not leak into the pollen sub-document
        self.assertNotIn("dust", doc["pollen"])

    def test_missing_dust_column_is_simply_absent(self):
        row = self._row()
        row = row.drop("dust")
        doc = mi.row_to_document(row)
        self.assertNotIn("dust", doc["air_quality"])

    def test_nan_dust_becomes_none(self):
        doc = mi.row_to_document(self._row(dust=float("nan")))
        self.assertIsNone(doc["air_quality"]["dust"])

    def test_location_is_geojson_point_lon_lat_order(self):
        doc = mi.row_to_document(self._row())
        self.assertEqual(doc["location"]["type"], "Point")
        self.assertEqual(doc["location"]["coordinates"], [23.7275, 37.9838])


class FlattenForSetTests(unittest.TestCase):
    """Partial sources must merge, not overwrite.

    Regression guard for a hazard found on 2026-08-26: the archive API returns
    weather only, so `row_to_document` produced `pollen: {}`, and a whole
    sub-document `$set` would have wiped 92 days of collected pollen.
    """

    def test_measurement_groups_become_dotted_paths(self):
        flat = mi.flatten_for_set({"city": "Athens", "weather": {"temperature_2m": 28.1}})
        self.assertEqual(flat, {"city": "Athens", "weather.temperature_2m": 28.1})

    def test_empty_group_contributes_nothing(self):
        flat = mi.flatten_for_set({"city": "Athens", "pollen": {}, "air_quality": {}})
        self.assertEqual(flat, {"city": "Athens"})
        self.assertNotIn("pollen", flat)

    def test_a_weather_only_row_never_mentions_pollen(self):
        doc = {
            "city": "Athens",
            "weather": {"temperature_2m": 28.1, "relative_humidity_2m": 55},
            "pollen": {},
            "air_quality": {},
        }
        flat = mi.flatten_for_set(doc)
        self.assertFalse([k for k in flat if k.startswith(("pollen", "air_quality"))])
        self.assertIn("weather.temperature_2m", flat)

    def test_non_group_dicts_are_set_whole(self):
        point = {"type": "Point", "coordinates": [23.73, 37.98]}
        flat = mi.flatten_for_set({"location": point})
        self.assertEqual(flat, {"location": point})

    def test_null_values_are_preserved_not_dropped(self):
        flat = mi.flatten_for_set({"weather": {"uv_index": None}})
        self.assertEqual(flat, {"weather.uv_index": None})


class BuildUpsertUpdateTests(unittest.TestCase):
    """Nulls must never overwrite a value another pass supplied.

    Regression guard for data loss seen on 2026-08-26: an archive weather fill
    blanked olive pollen for 6000 hours, because
    `pollen_source.normalize_open_meteo({})` returns all six plant keys
    explicitly set to None and dotted-path `$set` wrote them faithfully.
    """

    def test_real_values_go_to_set(self):
        update = mi.build_upsert_update({"city": "Athens", "weather": {"temperature_2m": 19.7}})
        self.assertEqual(update["$set"], {"city": "Athens", "weather.temperature_2m": 19.7})

    def test_nulls_go_to_set_on_insert_only(self):
        update = mi.build_upsert_update({"city": "Athens", "pollen": {"olive_pollen": None}})
        self.assertNotIn("pollen.olive_pollen", update["$set"])
        self.assertEqual(update["$setOnInsert"], {"pollen.olive_pollen": None})

    def test_a_weather_only_row_cannot_blank_existing_pollen(self):
        """The exact shape that caused the loss: weather values, pollen all None."""
        doc = {
            "city": "Athens",
            "weather": {"temperature_2m": 19.7, "relative_humidity_2m": 61},
            "pollen": {k: None for k in
                       ("alder_pollen", "birch_pollen", "grass_pollen",
                        "mugwort_pollen", "olive_pollen", "ragweed_pollen")},
            "pollen_upi": None,
        }
        update = mi.build_upsert_update(doc)
        self.assertFalse([k for k in update["$set"] if k.startswith("pollen")])
        self.assertEqual(len(update["$setOnInsert"]), 7)

    def test_a_brand_new_hour_still_gets_the_full_field_shape(self):
        doc = {"city": "Athens", "weather": {"temperature_2m": 19.7, "uv_index": None}}
        update = mi.build_upsert_update(doc)
        written = set(update["$set"]) | set(update["$setOnInsert"])
        self.assertEqual(written, {"city", "weather.temperature_2m", "weather.uv_index"})

    def test_set_and_set_on_insert_never_share_a_path(self):
        doc = {"weather": {"a": 1, "b": None}, "pollen": {"a": None, "b": 2}}
        update = mi.build_upsert_update(doc)
        self.assertFalse(set(update["$set"]) & set(update["$setOnInsert"]))

    def test_a_row_with_no_nulls_omits_set_on_insert(self):
        update = mi.build_upsert_update({"city": "Athens", "weather": {"temperature_2m": 19.7}})
        self.assertNotIn("$setOnInsert", update)


GOOGLE_DAY = {"date": "2026-10-06", "types": {"GRASS": {"value": 2, "category": "Low"}},
              "plants": {"OLIVE": {"value": 1, "category": "Very Low"}}}
OUT_OF_WINDOW = "date outside Google's 5-day forecast window"
KEY_BLOCKED = "Google Pollen API error: HTTP 403 PERMISSION_DENIED (API_KEY_IP_ADDRESS_BLOCKED)"


def enriched(hour=0, google_day=None, reason=None, temperature=20.0, olive=4.0):
    """One hourly document as `import_dataframe` hands it to the writer."""
    doc = {
        "city": "Patras",
        "timestamp": datetime(2026, 10, 6, tzinfo=timezone.utc) + timedelta(hours=hour),
        "weather": {"temperature_2m": temperature},
        "pollen": {"olive_pollen": olive},
    }
    doc.update(build_pollen_fields(doc["pollen"], google_day, fallback_reason=reason))
    return doc


class SourceLabelUpdateTests(unittest.TestCase):
    """`pollen_source` says whether the document holds a Google index.

    Regression guard for a mislabel found on 2026-10-06: the reanalysis pass
    runs after the forecast pass in every cycle and its request also returns
    the coming days, so its "open_meteo" replaced the "google" label on every
    document. The index itself survived (a null goes to `$setOnInsert`), so
    1458 documents held a Google index and none said so.
    """

    def test_a_row_with_an_index_says_google_and_clears_the_old_reason(self):
        update = mi.build_upsert_update(enriched(google_day=GOOGLE_DAY))
        self.assertEqual(update["$set"]["pollen_source"], "google")
        self.assertEqual(update["$set"]["pollen_upi"]["plants"], GOOGLE_DAY["plants"])
        self.assertEqual(update["$unset"], {"pollen_source_fallback_reason": ""})
        self.assertNotIn("pollen_source", update.get("$setOnInsert", {}))

    def test_a_row_without_an_index_labels_only_a_new_document(self):
        """The reanalysis and backfill shape: Open-Meteo only, Google not asked."""
        update = mi.build_upsert_update(enriched())
        self.assertNotIn("pollen_source", update["$set"])
        self.assertEqual(update["$setOnInsert"]["pollen_source"], "open_meteo")
        self.assertIsNone(update["$setOnInsert"]["pollen_upi"])
        self.assertNotIn("$unset", update)

    def test_a_failed_google_call_keeps_its_reason_out_of_set_too(self):
        update = mi.build_upsert_update(enriched(reason=KEY_BLOCKED))
        self.assertFalse([k for k in update["$set"] if k.startswith("pollen_source")])
        self.assertEqual(update["$setOnInsert"]["pollen_source"], "open_meteo")
        self.assertEqual(update["$setOnInsert"]["pollen_source_fallback_reason"], KEY_BLOCKED)

    def test_no_operator_shares_a_path_with_another(self):
        for doc in (enriched(google_day=GOOGLE_DAY), enriched(), enriched(reason=KEY_BLOCKED)):
            update = mi.build_upsert_update(doc)
            paths = [path for operator in update.values() for path in operator]
            self.assertEqual(len(paths), len(set(paths)))

    def test_a_row_that_was_never_enriched_is_left_as_before(self):
        update = mi.build_upsert_update({"city": "Athens", "weather": {"temperature_2m": 19.7}})
        self.assertEqual(set(update), {"$set"})

    def test_label_update_only_when_google_was_asked_and_gave_nothing(self):
        self.assertIsNone(mi.build_label_update(enriched(google_day=GOOGLE_DAY)))
        self.assertIsNone(mi.build_label_update(enriched()))
        self.assertEqual(
            mi.build_label_update(enriched(reason=KEY_BLOCKED)),
            {"$set": {"pollen_source": "open_meteo", "pollen_source_fallback_reason": KEY_BLOCKED}},
        )


class FakeBulkResult:
    upserted_count = 3
    modified_count = 2


class RecordingCollection:
    """Records what `write_documents` sends, in order."""

    def __init__(self):
        self.calls = []

    def bulk_write(self, operations, ordered=True):
        self.calls.append((list(operations), ordered))
        return FakeBulkResult()


class WriteDocumentsTests(unittest.TestCase):
    def test_upserts_first_then_the_conditional_label_updates(self):
        docs = [enriched(0, google_day=GOOGLE_DAY), enriched(1), enriched(2, reason=KEY_BLOCKED)]
        collection = RecordingCollection()
        self.assertEqual(mi.write_documents(collection, docs), (3, 2))

        (upserts, _), (labels, _) = collection.calls
        self.assertEqual(upserts, [
            UpdateOne({"city": "Patras", "timestamp": doc["timestamp"]},
                      mi.build_upsert_update(doc), upsert=True)
            for doc in docs
        ])
        # Only the row where Google was asked and gave nothing, and only onto
        # a stored document that holds no index.
        self.assertEqual(labels, [
            UpdateOne({"city": "Patras", "timestamp": docs[2]["timestamp"], "pollen_upi": None},
                      mi.build_label_update(docs[2])),
        ])

    def test_no_second_step_when_no_row_needs_one(self):
        collection = RecordingCollection()
        mi.write_documents(collection, [enriched(0, google_day=GOOGLE_DAY), enriched(1)])
        self.assertEqual(len(collection.calls), 1)


def apply_plan(collection, docs):
    """Apply `plan_writes` to a collection one write at a time.

    Same writes in the same order as `write_documents`; single updates
    because mongomock's bulk API lags behind pymongo's.

    Returns:
        ``(inserted, modified)`` of the upserts.
    """
    upserts, label_updates = mi.plan_writes(docs)
    inserted = modified = 0
    for key, update in upserts:
        result = collection.update_one(key, update, upsert=True)
        inserted += 1 if result.upserted_id is not None else 0
        modified += result.modified_count
    for key, update in label_updates:
        collection.update_one(key, update)
    return inserted, modified


@unittest.skipUnless(mongomock is not None, "mongomock is not installed (pip install mongomock)")
class PlannedWritesOnADatabaseTests(unittest.TestCase):
    """The same rules, applied to a collection in the order a cycle applies them."""

    def setUp(self):
        self.collection = mongomock.MongoClient(tz_aware=True)["allergymap_test"]["env_snapshots"]

    def stored(self, hour=0):
        when = datetime(2026, 10, 6, tzinfo=timezone.utc) + timedelta(hours=hour)
        return self.collection.find_one({"city": "Patras", "timestamp": when})

    def test_reanalysis_after_forecast_keeps_the_google_label(self):
        """One whole cycle: the forecast pass, then the reanalysis pass."""
        hours = range(4)
        forecast = [enriched(h, google_day=GOOGLE_DAY, temperature=20.0) for h in hours]
        self.assertEqual(apply_plan(self.collection, forecast), (4, 0))

        reanalysis = [enriched(h, temperature=21.5) for h in hours]
        self.assertEqual(apply_plan(self.collection, reanalysis), (0, 4))

        for hour in hours:
            doc = self.stored(hour)
            self.assertEqual(doc["pollen_source"], "google")
            self.assertEqual(doc["pollen_upi"]["plants"], GOOGLE_DAY["plants"])
            self.assertEqual(doc["weather"]["temperature_2m"], 21.5)   # the analysed value did land
        self.assertEqual(self.collection.count_documents({"pollen_source": "google"}), 4)

    def test_a_new_hour_without_an_index_is_labelled_open_meteo(self):
        apply_plan(self.collection, [enriched()])
        doc = self.stored()
        self.assertEqual(doc["pollen_source"], "open_meteo")
        self.assertIsNone(doc["pollen_upi"])
        self.assertNotIn("pollen_source_fallback_reason", doc)

    def test_the_index_arriving_later_relabels_and_drops_the_reason(self):
        """A day first stored a week ahead, outside Google's window, then inside it."""
        apply_plan(self.collection, [enriched(reason=OUT_OF_WINDOW)])
        self.assertEqual(self.stored()["pollen_source_fallback_reason"], OUT_OF_WINDOW)

        apply_plan(self.collection, [enriched(google_day=GOOGLE_DAY)])
        doc = self.stored()
        self.assertEqual(doc["pollen_source"], "google")
        self.assertNotIn("pollen_source_fallback_reason", doc)

    def test_a_later_failure_cannot_take_the_label_from_a_stored_index(self):
        apply_plan(self.collection, [enriched(google_day=GOOGLE_DAY)])
        apply_plan(self.collection, [enriched(reason=KEY_BLOCKED)])
        doc = self.stored()
        self.assertEqual(doc["pollen_source"], "google")
        self.assertEqual(doc["pollen_upi"]["plants"], GOOGLE_DAY["plants"])
        self.assertNotIn("pollen_source_fallback_reason", doc)

    def test_the_latest_reason_is_recorded_while_there_is_no_index(self):
        """What made the blocked key of early October 2026 visible in the data."""
        apply_plan(self.collection, [enriched(reason=OUT_OF_WINDOW)])
        apply_plan(self.collection, [enriched(reason=KEY_BLOCKED)])
        doc = self.stored()
        self.assertEqual(doc["pollen_source"], "open_meteo")
        self.assertEqual(doc["pollen_source_fallback_reason"], KEY_BLOCKED)

    def test_a_pass_that_did_not_ask_google_leaves_a_stored_reason_alone(self):
        apply_plan(self.collection, [enriched(reason=KEY_BLOCKED)])
        apply_plan(self.collection, [enriched(temperature=22.0)])
        self.assertEqual(self.stored()["pollen_source_fallback_reason"], KEY_BLOCKED)

    def test_passes_can_arrive_in_either_order(self):
        """Reanalysis first (a backfilled hour), forecast with an index afterwards."""
        apply_plan(self.collection, [enriched()])
        apply_plan(self.collection, [enriched(google_day=GOOGLE_DAY)])
        apply_plan(self.collection, [enriched(olive=5.5)])
        doc = self.stored()
        self.assertEqual(doc["pollen_source"], "google")
        self.assertEqual(doc["pollen"]["olive_pollen"], 5.5)

    def test_a_null_still_cannot_blank_a_stored_value(self):
        """The August rule is untouched by the label rule."""
        apply_plan(self.collection, [enriched(google_day=GOOGLE_DAY, olive=4.0)])
        apply_plan(self.collection, [enriched(olive=None)])
        self.assertEqual(self.stored()["pollen"]["olive_pollen"], 4.0)


if __name__ == "__main__":
    unittest.main()
