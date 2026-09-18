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
    "city": str,             # optional resolved city name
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
}

Indexes (created at startup by app/db_indexes.py):
  - location (2dsphere)
  - timestamp (-1)
  - city (1)
  - user_id (1)
"""

from datetime import datetime, timezone

VAS_MAX = 10  # symptom slider scale: 0 (none) .. VAS_MAX (severe)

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
                 city: str = "", notes: str = "") -> dict:
    """Return a validated report document ready for insertion."""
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
        "city": str(city),
        "symptoms": clean_symptoms,
        "overall_severity": overall,
        "notes": str(notes)[:500],
    }
