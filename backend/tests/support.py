"""Shared helpers for the route-level tests.

Those tests run the real Flask app against mongomock, an in-memory stand-in
for MongoDB (backend/requirements-dev.txt). When mongomock is not installed
they are skipped, so `python -m unittest discover` still works with only the
runtime requirements.
"""

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    import mongomock
except ImportError:  # pragma: no cover - depends on the environment
    mongomock = None

requires_mongomock = unittest.skipUnless(
    mongomock is not None,
    "mongomock is not installed (pip install -r requirements-dev.txt)",
)

STRONG_PASSWORD = "correct horse battery"
OTHER_PASSWORD = "another good passphrase"


def make_app():
    """Build the app in testing mode on a fresh in-memory database.

    Returns:
        ``(app, db)``.
    """
    from app import create_app
    from app.db_indexes import ensure_indexes
    from app.extensions import mongo
    from app.routes.env_data import clear_map_cache
    from app.routes.grid import clear_grid_cache
    from app.routes.reports import clear_crowd_cache
    from app.routes.stations import clear_station_cache
    from app.routes.status import clear_status_cache
    from app.services import mailer

    app = create_app("testing")
    mongo.cx = mongomock.MongoClient()
    mongo.db = mongo.cx["allergymap_test"]
    ensure_indexes(mongo.db)
    mailer.OUTBOX.clear()
    clear_map_cache()
    clear_grid_cache()
    clear_crowd_cache()
    clear_station_cache()
    clear_status_cache()
    return app, mongo.db


def last_code(email: str) -> str:
    """The code in the most recent email sent to `email` (memory backend)."""
    from app.services import mailer

    for message in reversed(mailer.OUTBOX):
        if message["to"] == email:
            match = re.search(r"\b(\d{6})\b", message["subject"])
            if match:
                return match.group(1)
    raise AssertionError(f"No code was emailed to {email}")


def sign_up(client, email: str, password: str = STRONG_PASSWORD):
    """Run the whole sign-up flow and return the final response."""
    response = client.post("/api/auth/register", json={"email": email, "password": password})
    assert response.status_code == 202, response.get_json()
    return client.post("/api/auth/verify-email", json={
        "email": email, "code": last_code(email), "password": password,
    })
