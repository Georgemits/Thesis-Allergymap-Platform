"""
Symptom report document schema (stored in MongoDB collection: reports).

Document shape:
{
    "_id": ObjectId,
    "user_id": str,          # string form of users._id of the reporter; unset
                             # when the account is erased, so it may be absent.
                             # Never returned by a public route.
    "timestamp": datetime,
    "location": {
        "type": "Point",
        "coordinates": [lon, lat]   # GeoJSON order
    },
    "location_source": str,  # "device": the browser's own position;
                             # "city": the participant picked a city and the
                             # report sits at that city's reference point.
                             # Absent on reports stored before October 2026
                             # and on simulated ones.
    "city": str,             # the collected city this report belongs to: the
                             # one nearest to the coordinates, or the one the
                             # participant picked. Older reports hold whatever
                             # was typed in the form, often nothing.
    "symptoms": {
        "sneezing":    int,  # 0-10 VAS scale (Visual Analogue Scale)
        "runny_nose":  int,
        "itchy_eyes":  int,
        "cough":       int,
        "skin_rash":   int,
        "wheezing":    int,
    },
    "overall_severity": int, # 0-10 computed or user-provided
    "notes": str,            # optional free text
    "synthetic": True,       # only on the simulated reports of the demo
                             # account (scripts/seed_demo_account.py)
}

Simulated reports never reach a public view -- the report listing, the
heatmap, or the population and city correlations -- which is what
`PUBLIC_REPORT_FILTER` is for. They are visible only to the demo account
itself, whose pages say that they are simulated.

Indexes (created at startup by app/db_indexes.py):
  - location (2dsphere)
  - timestamp (-1)
  - city (1)
  - user_id (1)
"""

from datetime import datetime, timezone

VAS_MAX = 10  # symptom slider scale: 0 (none) .. VAS_MAX (severe)

#: Values of `location_source`: where a report's coordinates came from.
LOCATION_FROM_DEVICE = "device"
LOCATION_FROM_CITY = "city"

#: Query fragment every public view of the reports collection must include:
#: it keeps the demo account's simulated reports out of anything shown as
#: data about real participants.
PUBLIC_REPORT_FILTER = {"synthetic": {"$ne": True}}

#: The symptoms a participant rates, in the order the form presents them.
#: Defined once here because the correlation engine iterates the same list --
#: a second copy would eventually disagree with the documents in the database.
VAS_FIELDS = (
    "sneezing",
    "runny_nose",
    "itchy_eyes",
    "cough",
    "skin_rash",
    "wheezing",
)


def build_report(user_id: str, lon: float, lat: float, symptoms: dict,
                 city: str = "", notes: str = "",
                 location_source: str = LOCATION_FROM_DEVICE) -> dict:
    """Return a validated report document ready for insertion.

    Args:
        user_id: The reporting account.
        lon: Longitude of the report.
        lat: Latitude of the report.
        symptoms: Symptom name -> 0-10 score; missing symptoms count as 0.
        city: The collected city the report belongs to.
        notes: Free text, cut to 500 characters.
        location_source: `LOCATION_FROM_DEVICE` or `LOCATION_FROM_CITY`.

    Returns:
        The report document.

    Raises:
        TypeError, ValueError: If a coordinate or a score is not a number.
    """
    clean_symptoms = {}
    for field in VAS_FIELDS:
        val = symptoms.get(field, 0)
        clean_symptoms[field] = max(0, min(VAS_MAX, int(val)))

    overall = round(sum(clean_symptoms.values()) / len(VAS_FIELDS))

    return {
        "user_id": str(user_id),
        "timestamp": datetime.now(timezone.utc),
        "location": {
            "type": "Point",
            "coordinates": [float(lon), float(lat)],
        },
        "location_source": str(location_source),
        "city": str(city),
        "symptoms": clean_symptoms,
        "overall_severity": overall,
        "notes": str(notes)[:500],
    }
