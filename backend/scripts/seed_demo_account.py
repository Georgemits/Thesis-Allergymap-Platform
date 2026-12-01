"""Create or reset the demonstration account. ITS SYMPTOM DATA IS SIMULATED.

A new participant needs ten report days before the personal model has
anything to learn from, so a live presentation could otherwise only show the
profile-based forecast. This script creates one account whose reports are
simulated, so the trained model can be shown -- and labels it as such
everywhere it matters:

* the account document carries ``demo: true``, and every page the account
  signs in to shows a banner saying its symptom data is simulated;
* its reports carry ``synthetic: true`` and never reach a public view (report
  listing, heatmap, population and city correlations -- see
  ``app.models.report.PUBLIC_REPORT_FILTER``);
* the environmental data is the real collected record of its city.

The simulated participant comes from ``simulated_participants.py``: hidden
triggers among the allergens in season in the city over the last ``--days``
days, an imperfectly declared profile, and a report on most days. The hidden
truth is printed at the end, so the presenter can say what the model was
supposed to find and show that it did.

**The example is chosen, and that must be said.** Seeds are tried in order
until a draw shows the model working: at least `MIN_BAD_DAYS` bad days, every
hidden trigger the model could learn found to raise the risk, and the
strongest learned allergen being a real trigger. A demonstration shows the
mechanism on one participant; how *often* the model gets it right is what
``evaluate_personal_model.py`` measures over 200 participants, and that is the
figure to report.

Running it again resets the account: the password is set again and the
account's reports are replaced.

Usage (from backend/)::

    python scripts/seed_demo_account.py --password "a long passphrase"
    python scripts/seed_demo_account.py --password "..." --city Athens --days 60

With Docker (from the docker/ directory)::

    docker compose run --rm backend python scripts/seed_demo_account.py --password "..."
"""

from __future__ import annotations

import argparse
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pymongo import MongoClient
from pymongo.uri_parser import parse_uri
from werkzeug.security import generate_password_hash

# Make `app` importable when the script is run as a file.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from simulated_participants import (  # noqa: E402
    complete_days,
    make_participant,
    present_allergens,
    simulate_days,
)

from app.models.allergy_profile import COLLECTION_NAME as PROFILES  # noqa: E402
from app.models.allergy_profile import build_profile_upsert  # noqa: E402
from app.models.report import VAS_FIELDS, VAS_MAX, VAS_SCALE_FIELD  # noqa: E402
from app.models.user import COLLECTION_NAME as USERS  # noqa: E402
from app.models.user import build_user, normalize_email, validate_password  # noqa: E402
from app.services.personal_model import fit_for_participant  # noqa: E402
from app.services.timeseries import city_daily_features, local_date, local_day_bounds  # noqa: E402
from app.utils.geo import GREEK_CITIES  # noqa: E402

DEFAULT_EMAIL = "demo@example.com"   # example.com is reserved: no mail is ever delivered
DEFAULT_CITY = "Patras"
DEFAULT_DAYS = 90
DEFAULT_SEED = 7
#: The demo participant reports on this share of days.
REPORT_RATE = 0.8
#: Seeds tried after the first until a draw shows the model working.
MAX_ATTEMPTS = 50
#: Bad days the example must contain for the model to have learned something.
MIN_BAD_DAYS = 8
#: Written into every simulated report, so a raw database view says it too.
NOTE = "Simulated report (demo account)"
#: Symptoms a hay-fever day usually peaks in.
MAIN_SYMPTOMS = ("sneezing", "runny_nose", "itchy_eyes")


def _snapshots(db, city: str, first_day, last_day) -> list:
    start, _ = local_day_bounds(first_day)
    _, end = local_day_bounds(last_day)
    return list(db.env_snapshots.find(
        {"city": city, "timestamp": {"$gte": start, "$lt": end}},
        {"_id": 0, "timestamp": 1, "pollen": 1, "air_quality": 1,
         "weather.temperature_2m": 1, "weather.relative_humidity_2m": 1}))


def _report(rng: random.Random, user_id: str, city: str, day, worst: float) -> dict:
    """One simulated report, shaped like `app.models.report.build_report` output."""
    start, _ = local_day_bounds(day)
    symptoms = {field: rng.randint(0, int(worst)) for field in VAS_FIELDS}
    symptoms[rng.choice(MAIN_SYMPTOMS)] = int(worst)
    lat, lon = GREEK_CITIES[city]
    return {
        "user_id": user_id,
        "timestamp": start + timedelta(hours=rng.randint(18, 21), minutes=rng.randint(0, 59)),
        "location": {"type": "Point", "coordinates": [lon, lat]},
        "city": city,
        # "Symptoms today?" is answered with how bad the day was; the three
        # disease questions follow the symptoms that belong to each.
        "overall_severity": int(worst),
        "vas": {
            "rhinitis": max(symptoms["sneezing"], symptoms["runny_nose"]),
            "asthma": max(symptoms["cough"], symptoms["wheezing"]),
            "conjunctivitis": symptoms["itchy_eyes"],
        },
        "symptoms": symptoms,
        VAS_SCALE_FIELD: VAS_MAX,
        "notes": NOTE,
        "synthetic": True,
    }


def _shows_the_model_working(model, participant: dict, reported: dict) -> bool:
    """Whether a draw makes a fair demonstration (see the module docstring)."""
    if model is None or not model.allergens:
        return False
    if sum(1 for entry in reported.values() if entry["bad"]) < MIN_BAD_DAYS:
        return False
    effects = model.effects()
    learned = [t for t in participant["triggers"] if t in model.allergens]
    if not learned or any(e["direction"] != "raises" for e in effects if e["factor"] in learned):
        return False
    strongest = next(e["factor"] for e in effects if e["factor"] in model.allergens)
    return strongest in participant["triggers"]


def seed_demo_account(db, email: str, password: str, city: str = DEFAULT_CITY,
                      days: int = DEFAULT_DAYS, seed: int = DEFAULT_SEED, now=None) -> dict:
    """Create or reset the demo account in `db`.

    Args:
        db: A pymongo database (the application's).
        email, password: The account's sign-in; the password is not stored in
            the repository.
        city: One of `GREEK_CITIES`; its real collected data is used.
        days: Days of simulated reports, ending yesterday.
        seed: First random seed tried.
        now: The current instant (for tests).

    Returns:
        A summary, including the simulated participant's hidden truth.

    Raises:
        SystemExit: When the collected data cannot support a demo, e.g. the
            collector has not been running.
    """
    email = normalize_email(email)
    validate_password(password)
    if city not in GREEK_CITIES:
        raise SystemExit(f"Unknown city {city!r}. Known: {', '.join(GREEK_CITIES)}.")

    now = now or datetime.now(timezone.utc)
    today = local_date(now)
    first, last = today - timedelta(days=days), today - timedelta(days=1)
    rows = {row["date"]: row for row in city_daily_features(_snapshots(db, city, first, last))}
    window = [day for day in complete_days(rows) if first <= day <= last]
    if len(window) < 20:
        raise SystemExit(f"Only {len(window)} fully collected days for {city} in the last "
                         f"{days} days. Is the collector running? Try --backfill first.")
    present = present_allergens(rows, window)
    if not present:
        raise SystemExit(f"No allergen was in season in {city} over the last {days} days.")

    for attempt in range(MAX_ATTEMPTS):
        rng = random.Random(seed + attempt)
        participant = make_participant(rng, city, present)
        history = simulate_days(rng, participant, rows, window)
        reported = {day: entry for day, entry in history.items() if rng.random() < REPORT_RATE}
        model, summary = fit_for_participant(reported, {city: rows}, participant["declared"])
        if _shows_the_model_working(model, participant, reported):
            break
    else:
        raise SystemExit("No draw showed the model working; try another --city or more --days.")

    user = db[USERS].find_one({"email": email})
    if user is None:
        doc = build_user(email, generate_password_hash(password), now)
        doc["demo"] = True
        user_id = str(db[USERS].insert_one(doc).inserted_id)
    else:
        if not user.get("demo"):
            raise SystemExit(f"{email} is a real participant's account; refusing to touch it.")
        user_id = str(user["_id"])
        db[USERS].update_one({"_id": user["_id"]}, {"$set": {
            "password_hash": generate_password_hash(password), "password_changed_at": now}})

    db[PROFILES].update_one({"user_id": user_id},
                            build_profile_upsert(user_id, participant["declared"], now, city=city),
                            upsert=True)
    db.reports.delete_many({"user_id": user_id})
    db.reports.insert_many([_report(rng, user_id, city, day, entry["worst"])
                            for day, entry in sorted(reported.items())])

    return {
        "email": email,
        "city": city,
        "seed": seed + attempt,
        "report_days": len(reported),
        "bad_days": sum(1 for entry in reported.values() if entry["bad"]),
        "declared_profile": participant["declared"],
        "hidden_triggers": sorted(participant["triggers"]),
        "hidden_thresholds": {a: round(t, 1) for a, t in participant["thresholds"].items()},
        "temperature_effect": round(participant["gamma"], 2),
        "model_learned": [e for e in model.effects() if e["direction"] != "no clear effect"],
        "not_yet_learned": summary["not_yet_learned"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--password", required=True,
                        help="the demo account's password (not stored in the repository)")
    parser.add_argument("--email", default=DEFAULT_EMAIL)
    parser.add_argument("--city", default=DEFAULT_CITY)
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--mongo-uri",
                        default=os.getenv("MONGO_URI", "mongodb://localhost:27017/allergymap"))
    args = parser.parse_args()

    client = MongoClient(args.mongo_uri, serverSelectionTimeoutMS=5000)
    db = client[parse_uri(args.mongo_uri).get("database") or "allergymap"]
    try:
        summary = seed_demo_account(db, args.email, args.password, args.city,
                                    args.days, args.seed)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    print("=" * 72)
    print("DEMO ACCOUNT READY -- its symptom reports are SIMULATED (labelled in the app)")
    print("=" * 72)
    print(f"Sign in as {summary['email']} with the password you gave.")
    print(f"City: {summary['city']}; {summary['report_days']} simulated report days, "
          f"{summary['bad_days']} of them bad days (seed {summary['seed']}).")
    print("This example was chosen to show the model working; how often it does is "
          "measured by evaluate_personal_model.py.")
    print(f"Declared profile: {summary['declared_profile']}")
    print(f"Hidden truth -- reacts to: {', '.join(summary['hidden_triggers'])} "
          f"(from about {summary['hidden_thresholds']}); temperature effect "
          f"{summary['temperature_effect']}")
    print("What the model learned:")
    for effect in summary["model_learned"]:
        print(f"  {effect['factor']}: {effect['direction']} the risk ({effect['effect']:+})")
    if summary["not_yet_learned"]:
        print(f"Not learned yet (not in season): {', '.join(summary['not_yet_learned'])}")


if __name__ == "__main__":
    main()
