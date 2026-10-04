"""Unit tests for redact_fallback_reasons.py, against an in-memory collection."""

import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import redact_fallback_reasons as rfr  # noqa: E402

FAKE_KEY = "AIzaSyFAKE" + "0" * 29
LEAKY = ("Google Pollen API error: 403 Client Error: Forbidden for url: "
         f"https://pollen.googleapis.com/v1/forecast:lookup?key={FAKE_KEY}&location.longitude=23.75&days=5")


class FakeCollection:
    """Just enough of a pymongo collection for these tests."""

    def __init__(self, docs):
        self.docs = docs

    def _matches(self, doc, query):
        value = doc.get(rfr.FIELD)
        condition = query[rfr.FIELD]
        if isinstance(condition, dict):
            return value is not None and re.search(condition["$regex"], value) is not None
        return value == condition

    def distinct(self, field, query):
        return sorted({d[field] for d in self.docs if self._matches(d, query)})

    def count_documents(self, query):
        return sum(1 for d in self.docs if self._matches(d, query))

    def update_many(self, query, update):
        changed = 0
        for d in self.docs:
            if self._matches(d, query):
                d.update(update["$set"])
                changed += 1
        return SimpleNamespace(modified_count=changed)


def _collection():
    return FakeCollection(
        [{rfr.FIELD: LEAKY} for _ in range(3)]
        + [{rfr.FIELD: "date outside Google's 5-day forecast window"}]
        + [{"pollen_source": "google"}]
    )


class TestRedactCollection(unittest.TestCase):
    def test_redacts_every_leaking_document(self):
        coll = _collection()
        summary = rfr.redact_collection(coll)
        self.assertEqual(summary, {"values": 1, "documents": 3, "remaining": 0})
        stored = [d.get(rfr.FIELD) for d in coll.docs]
        self.assertFalse(any(FAKE_KEY in (v or "") for v in stored))
        self.assertIn("key=[REDACTED]", stored[0])

    def test_leaves_other_reasons_and_documents_alone(self):
        coll = _collection()
        rfr.redact_collection(coll)
        self.assertEqual(coll.docs[3][rfr.FIELD], "date outside Google's 5-day forecast window")
        self.assertNotIn(rfr.FIELD, coll.docs[4])

    def test_dry_run_writes_nothing(self):
        coll = _collection()
        summary = rfr.redact_collection(coll, dry_run=True)
        self.assertEqual(summary["documents"], 3)
        self.assertEqual(coll.docs[0][rfr.FIELD], LEAKY)

    def test_second_run_changes_nothing(self):
        coll = _collection()
        rfr.redact_collection(coll)
        self.assertEqual(rfr.redact_collection(coll), {"values": 0, "documents": 0, "remaining": 0})


class TestDatabaseName(unittest.TestCase):
    def test_follows_mongo_importer(self):
        self.assertEqual(rfr.database_name("mongodb://mongo:27017/allergymap"), "allergymap")
        self.assertEqual(rfr.database_name("mongodb://mongo:27017/other"), "other")
        self.assertEqual(rfr.database_name("mongodb://h:27017/x?retryWrites=true"), "allergymap")


if __name__ == "__main__":
    unittest.main()
