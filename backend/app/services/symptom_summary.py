"""A participant's own symptom reports, summarised for the health status page.

The page shows a participant what they reported lately the way a clinic's
portal shows a patient their recent readings: how many reports, when the last
one was, the average score, whether the last week was better or worse than
the one before, which symptom weighs most, and one figure per day for a small
trend line. Everything is arithmetic on the participant's own reports; nothing
here is inferred, and no report of anyone else is read.

Days are local days (Europe/Athens), as everywhere a participant's "today"
matters (`app.services.timeseries`).

Like the rest of `app.services`, nothing here touches Flask or MongoDB.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from ..models.report import VAS_ANSWER_FIELDS, VAS_FIELDS, VAS_MAX
from .correlation import as_utc
from .timeseries import LOCAL_TIMEZONE, local_date

#: How far back the summary looks by default, and at most, in days.
DEFAULT_DAYS = 30
MAX_DAYS = 365

#: The two windows compared for the trend, in days.
TREND_WINDOW_DAYS = 7

SCORE_DECIMALS = 1


def _mean(values) -> float | None:
    values = list(values)
    return round(sum(values) / len(values), SCORE_DECIMALS) if values else None


def _score(value) -> float | None:
    """A stored score as a number, or None when it is not one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def summarise(reports, now: datetime, days: int = DEFAULT_DAYS, tz=LOCAL_TIMEZONE) -> dict:
    """Summarise one participant's reports of the last `days` local days.

    Args:
        reports: The participant's report documents (``timestamp``,
            ``symptoms``, ``overall_severity``), in any order. Reports
            outside the window are ignored.
        now: The current instant.
        days: Length of the window in local days, today included.
        tz: The time zone whose days are used.

    Returns:
        ``{"days", "from", "to", "reports", "report_days", "first_report_at",
        "last_report_at", "overall", "vas", "symptoms", "top_symptom",
        "series", "scale_max"}``. `vas` gives, for each disease question and
        the work question, how many reports answered it and their mean and
        maximum. `overall` holds the mean and maximum of the overall
        score and the means of the last `TREND_WINDOW_DAYS` days and of the
        `TREND_WINDOW_DAYS` before them, with their difference (`change`,
        None unless both weeks have a report). `symptoms` gives mean and
        maximum per symptom; `top_symptom` is the one with the highest mean
        (None when every mean is zero). `series` has one entry per local day
        that has a report: its date, the number of reports and their mean
        overall score. Datetimes are still datetime objects.
    """
    today = local_date(now, tz)
    first_day = today - timedelta(days=days - 1)
    kept = []
    for report in reports:
        stamp = report.get("timestamp")
        if stamp is None:
            continue
        stamp = as_utc(stamp)
        day = local_date(stamp, tz)
        if first_day <= day <= today:
            kept.append((stamp, day, report))
    kept.sort(key=lambda item: item[0])

    overall_scores = [(day, _score(report.get("overall_severity"))) for _, day, report in kept]
    overall_scores = [(day, score) for day, score in overall_scores if score is not None]

    recent_start = today - timedelta(days=TREND_WINDOW_DAYS - 1)
    earlier_start = recent_start - timedelta(days=TREND_WINDOW_DAYS)
    recent = _mean(score for day, score in overall_scores if day >= recent_start)
    earlier = _mean(score for day, score in overall_scores if earlier_start <= day < recent_start)

    symptoms = {}
    for field in VAS_FIELDS:
        scores = [score for score in (_score((report.get("symptoms") or {}).get(field))
                                      for _, _, report in kept) if score is not None]
        symptoms[field] = {"mean": _mean(scores), "max": max(scores) if scores else None}
    # The disease and work questions of the VAS tool: only the reports that
    # answered them (the form asks them since December 2026).
    answers = {}
    for field in VAS_ANSWER_FIELDS:
        scores = [score for score in (_score((report.get("vas") or {}).get(field))
                                      for _, _, report in kept) if score is not None]
        answers[field] = {"n": len(scores), "mean": _mean(scores),
                          "max": max(scores) if scores else None}
    ranked = [(entry["mean"], field) for field, entry in symptoms.items() if entry["mean"]]
    top_symptom = max(ranked)[1] if ranked else None

    by_day: dict = {}
    for day, score in overall_scores:
        by_day.setdefault(day, []).append(score)

    return {
        "days": days,
        "from": first_day.isoformat(),
        "to": today.isoformat(),
        "reports": len(kept),
        "report_days": len({day for _, day, _ in kept}),
        "first_report_at": kept[0][0] if kept else None,
        "last_report_at": kept[-1][0] if kept else None,
        "overall": {
            "mean": _mean(score for _, score in overall_scores),
            "max": max((score for _, score in overall_scores), default=None),
            "last_7_days": recent,
            "previous_7_days": earlier,
            "change": (None if recent is None or earlier is None
                       else round(recent - earlier, SCORE_DECIMALS)),
        },
        "vas": answers,
        "symptoms": symptoms,
        "top_symptom": top_symptom,
        "series": [{"date": day.isoformat(), "reports": len(scores), "overall": _mean(scores)}
                   for day, scores in sorted(by_day.items())],
        "scale_max": VAS_MAX,
    }
