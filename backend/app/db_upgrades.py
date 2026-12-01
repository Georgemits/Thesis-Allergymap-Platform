"""Changes to stored documents that a new version of the app needs.

Run when the app starts, next to the indexes (`app.db_indexes`), for the same
reason: a local volume, a fresh clone and the hosted database all end up in
the same state with no command to remember.

Every step here is safe to run again and safe to run from two gunicorn
workers at once: a document is changed by an update whose filter still
requires the old state, so the second attempt matches nothing.

Steps:

* **Symptom scores on 0-12** (December 2026). Reports were stored on a 0-10
  scale; the VAS tool of the Allergymap papers, which the report form now
  follows, runs from 0 to 12. A report without the scale field is on the old
  scale: its scores are moved to the same share of the new one (a 5 of 10
  becomes a 6 of 12, `app.models.report.rescale_score`) and the field is
  written, which is what keeps it from being converted twice.
"""

from __future__ import annotations

import logging

from pymongo.errors import PyMongoError

from .models.report import VAS_SCALE_FIELD, scale_upgrade

log = logging.getLogger("allergymap.db")

#: The parts of a report the scale conversion reads.
SCALE_PROJECTION = {"symptoms": 1, "vas": 1, "overall_severity": 1, VAS_SCALE_FIELD: 1}


def upgrade_report_scale(db) -> int:
    """Move the reports still on the 0-10 scale onto the current one.

    Args:
        db: A pymongo (or mongomock) database.

    Returns:
        How many reports were converted.
    """
    still_old = {VAS_SCALE_FIELD: {"$exists": False}}
    converted = 0
    for report in db.reports.find(still_old, SCALE_PROJECTION):
        changes = scale_upgrade(report)
        if not changes:
            continue
        result = db.reports.update_one({"_id": report["_id"], **still_old}, {"$set": changes})
        converted += result.modified_count
    return converted


def run_upgrades(db) -> None:
    """Run every upgrade step.

    Args:
        db: A pymongo (or mongomock) database.

    Raises:
        pymongo.errors.PyMongoError: When the database cannot be reached.
            `safe_run_upgrades` logs instead.
    """
    converted = upgrade_report_scale(db)
    if converted:
        log.warning("Converted %d symptom report(s) from the 0-10 scale to 0-12.", converted)


def safe_run_upgrades(db) -> bool:
    """`run_upgrades`, but a database problem is logged, not raised.

    Args:
        db: A pymongo (or mongomock) database.

    Returns:
        True when the upgrades ran, False when the database could not be used.
    """
    try:
        run_upgrades(db)
        return True
    except PyMongoError as exc:
        log.error("Could not run the data upgrades (%s). Old reports stay on "
                  "their old scale until the next start.", exc)
        return False
