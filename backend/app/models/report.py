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
                             # "pin": a pin the participant put on the form's
                             # map (to correct the fix, or for want of one);
                             # "city": the participant picked a city and the
                             # report sits at that city's reference point.
                             # Absent on reports stored before October 2026
                             # and on simulated ones.
    "city": str,             # the collected city this report belongs to: the
                             # one nearest to the coordinates, or the one the
                             # participant picked. Older reports hold whatever
                             # was typed in the form, often nothing.
    "overall_severity": int, # 0-12: the answer to "Symptoms today?", the
                             # first question of the VAS tool. When a client
                             # does not send it, the rounded mean of the six
                             # symptoms below.
    "vas": {                 # the other daily questions of the VAS tool,
        "rhinitis":       int,   # 0-12 each; a question the client did not
        "asthma":         int,   # answer is absent
        "conjunctivitis": int,
        "work_impact":    int,   # only when the participant was at work/school
    },
    "at_work": bool,         # "Work/School today?"; absent when not answered
    "symptoms": {            # the same day in detail, 0-12 each
        "sneezing":    int,
        "runny_nose":  int,
        "itchy_eyes":  int,
        "cough":       int,
        "skin_rash":   int,
        "wheezing":    int,
    },
    "vas_max": int,          # the top of the scale the scores are stored on
                             # (`VAS_MAX`). Absent on reports stored before
                             # December 2026, which were on 0-10 until
                             # app/db_upgrades.py converted them.
    "notes": str,            # optional free text
    "synthetic": True,       # only on simulated reports: the demo account's
                             # (scripts/seed_demo_account.py) and the simulated
                             # crowd's (scripts/seed_crowd_reports.py)
    "simulated_crowd": True, # only on the simulated crowd's reports, which
                             # the crowdsensing map can show on request
}

The scale and the questions are those of the VAS tool of the Allergymap
platform (Kalogiros et al., 2018, Fig. 2; "A Complementary Sensing Platform
for a holistic approach to Allergic Rhinitis monitoring", Fig. 4): sliders
from "Low" to "High" on a scale from zero to twelve, "where zero corresponds
to the absence of symptoms and twelve to a severe allergic outbreak".

Simulated reports never reach a public view of real participants -- the
report listing, the heatmap, or the population and city correlations -- which
is what `PUBLIC_REPORT_FILTER` is for. The demo account's are visible only to
that account, whose pages say that they are simulated; the simulated crowd's
are drawn by the crowdsensing map only when the visitor asks for them, and
labelled as simulated there (`app.services.crowd_map`).

Indexes (created at startup by app/db_indexes.py):
  - location (2dsphere)
  - timestamp (-1)
  - city (1)
  - user_id (1)
"""

from datetime import datetime, timezone

#: Top of the scale every score is given on: 0 (no symptoms) .. 12 (a severe
#: allergic outbreak), the scale of the Allergymap VAS tool.
VAS_MAX = 12
#: Top of the scale reports were stored on before December 2026.
LEGACY_VAS_MAX = 10
#: Name of the field that says which scale a stored report is on.
VAS_SCALE_FIELD = "vas_max"

#: Values of `location_source`: where a report's coordinates came from.
LOCATION_FROM_DEVICE = "device"
LOCATION_FROM_PIN = "pin"
LOCATION_FROM_CITY = "city"

#: Query fragment every public view of the reports collection must include:
#: it keeps the demo account's simulated reports out of anything shown as
#: data about real participants.
PUBLIC_REPORT_FILTER = {"synthetic": {"$ne": True}}

#: Marks the reports of the simulated crowd (scripts/seed_crowd_reports.py).
SIMULATED_CROWD_FIELD = "simulated_crowd"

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

#: The daily questions of the VAS tool, in the order of the papers' figure,
#: with their wording. "overall" is stored as `overall_severity`; the others
#: under `vas`. The report form (frontend/report.html) asks the same
#: questions under the same keys.
VAS_QUESTIONS = (
    ("overall", "Symptoms today?"),
    ("rhinitis", "Rhinitis symptoms today?"),
    ("asthma", "Asthma symptoms today?"),
    ("conjunctivitis", "Conjunctivitis (eyes) symptoms today?"),
    ("work_impact", "Allergy symptoms affect your work today?"),
)
#: The questions stored under `vas` (every one but "overall").
VAS_ANSWER_FIELDS = tuple(key for key, _ in VAS_QUESTIONS if key != "overall")
#: The three diseases the tool asks about, which the map can be read by.
DISEASE_FIELDS = ("rhinitis", "asthma", "conjunctivitis")
#: The question asked only of someone who was at work or school that day.
WORK_FIELD = "work_impact"


def clean_score(value) -> int:
    """Return a score as a whole number within the scale.

    Args:
        value: What a client sent for one slider.

    Returns:
        The score, between 0 and `VAS_MAX`.

    Raises:
        TypeError, ValueError: If `value` is not a number.
    """
    if isinstance(value, bool):
        raise TypeError("a score is a number, not true or false")
    return max(0, min(VAS_MAX, int(value)))


def rescale_score(value, from_max: int = LEGACY_VAS_MAX, to_max: int = VAS_MAX) -> int:
    """Move a score from one scale to another, keeping its share of the scale.

    A 5 on 0-10 is the middle of the scale and becomes a 6 on 0-12; 10
    becomes 12 and 0 stays 0.

    Args:
        value: The stored score.
        from_max: Top of the scale it is on.
        to_max: Top of the scale wanted.

    Returns:
        The score on the new scale, rounded to a whole number.
    """
    return max(0, min(to_max, round(float(value) * to_max / from_max)))


def scale_upgrade(report: dict) -> dict:
    """What to change in a stored report to bring it onto the current scale.

    Args:
        report: A report document (``symptoms``, ``overall_severity`` and the
            scale field, if it has one).

    Returns:
        A dotted-path mapping for a ``$set`` update: the rescaled scores and
        the scale field. Empty when the report is on the current scale.
    """
    stored_max = report.get(VAS_SCALE_FIELD) or LEGACY_VAS_MAX
    if stored_max == VAS_MAX:
        return {}

    def numeric(value) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    changes = {VAS_SCALE_FIELD: VAS_MAX}
    for group in ("symptoms", "vas"):
        for field, value in (report.get(group) or {}).items():
            if numeric(value):
                changes[f"{group}.{field}"] = rescale_score(value, stored_max)
    if numeric(report.get("overall_severity")):
        changes["overall_severity"] = rescale_score(report["overall_severity"], stored_max)
    return changes


def build_report(user_id: str, lon: float, lat: float, symptoms: dict,
                 city: str = "", notes: str = "",
                 location_source: str = LOCATION_FROM_DEVICE,
                 vas: dict = None, at_work=None) -> dict:
    """Return a validated report document ready for insertion.

    Args:
        user_id: The reporting account.
        lon: Longitude of the report.
        lat: Latitude of the report.
        symptoms: Symptom name -> 0-12 score; missing symptoms count as 0.
        city: The collected city the report belongs to.
        notes: Free text, cut to 500 characters.
        location_source: `LOCATION_FROM_DEVICE`, `LOCATION_FROM_PIN` or
            `LOCATION_FROM_CITY`.
        vas: Answers to the daily questions of the VAS tool, question key ->
            0-12 score (`VAS_QUESTIONS`). Questions left out stay unanswered.
        at_work: The answer to "Work/School today?", or None when not asked.
            With False, an answer to the work question is not kept: there
            was no work for the symptoms to affect.

    Returns:
        The report document. Its `overall_severity` is the answer to
        "Symptoms today?" when `vas` has one, otherwise the rounded mean of
        the six symptoms.

    Raises:
        TypeError, ValueError: If a coordinate or a score is not a number.
    """
    clean_symptoms = {field: clean_score(symptoms.get(field, 0)) for field in VAS_FIELDS}

    vas = vas or {}
    answers = {field: clean_score(vas[field]) for field in VAS_ANSWER_FIELDS
               if vas.get(field) is not None}
    if at_work is not None:
        at_work = bool(at_work)
        if not at_work:
            answers.pop(WORK_FIELD, None)

    if vas.get("overall") is not None:
        overall = clean_score(vas["overall"])
    else:
        overall = round(sum(clean_symptoms.values()) / len(VAS_FIELDS))

    document = {
        "user_id": str(user_id),
        "timestamp": datetime.now(timezone.utc),
        "location": {
            "type": "Point",
            "coordinates": [float(lon), float(lat)],
        },
        "location_source": str(location_source),
        "city": str(city),
        "overall_severity": overall,
        "vas": answers,
        "symptoms": clean_symptoms,
        VAS_SCALE_FIELD: VAS_MAX,
        "notes": str(notes)[:500],
    }
    if at_work is not None:
        document["at_work"] = at_work
    return document
