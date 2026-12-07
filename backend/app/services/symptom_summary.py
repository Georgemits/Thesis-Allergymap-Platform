"""A participant's own symptom reports over a period, for myHealth ("My symptoms").

The page shows a participant what they reported the way a clinic's portal
shows a patient their readings: how many reports, when the last one was, the
average score, whether the last week was better or worse than the one
before, which symptom weighs most, and one figure per day and question for
the chart of their symptoms over time (the "myHealth status line graph" of
the Allergymap papers). Everything is arithmetic on the participant's own
reports; nothing here is inferred, and no report of anyone else is read.

**Episodes.** The chart also says when symptoms started, peaked and dropped.
An episode is a run of report days whose score is at or above
`EPISODE_THRESHOLD` (6 of 12: the same score from which the personal model
counts a day as a bad day). It starts on the first such day, peaks on its
highest day, and has dropped on the first later report day below the
threshold. A participant does not report every day, so two rules cover the
days without a report: such days neither start nor end an episode, and when
more than `EPISODE_MAX_GAP_DAYS` of them pass in a row the episode is closed
at its last day, with no drop on record (it is not known when the symptoms
went). An episode is found among the reports of the period asked for: one
that the edge of the period cuts shows only its part inside.

Days are local days (Europe/Athens), as everywhere a participant's "today"
matters (`app.services.timeseries`).

Like the rest of `app.services`, nothing here touches Flask or MongoDB.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from ..models.report import VAS_ANSWER_FIELDS, VAS_FIELDS, VAS_MAX
from .correlation import as_utc
from .crowd_map import MEASURE_LABELS, MEASURES, scale_definition
from .personal_model import SYMPTOMATIC_VAS
from .timeseries import LOCAL_TIMEZONE, local_date

#: How far back the summary looks by default, and at most, in days.
DEFAULT_DAYS = 30
MAX_DAYS = 365

#: The two windows compared for the trend, in days.
TREND_WINDOW_DAYS = 7

SCORE_DECIMALS = 1

#: A day counts as a day with symptoms from this score up: the personal
#: model's bad day (`app.services.personal_model.SYMPTOMATIC_VAS`).
EPISODE_THRESHOLD = SYMPTOMATIC_VAS
#: An episode does not run across more than this many days in a row without
#: a report: after that it is not known whether the symptoms went on.
EPISODE_MAX_GAP_DAYS = 3


def _mean(values) -> float | None:
    values = list(values)
    return round(sum(values) / len(values), SCORE_DECIMALS) if values else None


def _score(value) -> float | None:
    """A stored score as a number, or None when it is not one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def measure_score(report: dict, measure: str) -> float | None:
    """A report's score for one question of `MEASURES`, or None when it has none."""
    if measure == "overall":
        return _score(report.get("overall_severity"))
    return _score((report.get("vas") or {}).get(measure))


def find_episodes(days, last_day: date, threshold: float = EPISODE_THRESHOLD,
                  max_gap: int = EPISODE_MAX_GAP_DAYS) -> list:
    """Find when symptoms started, peaked and dropped (the module docstring has the rules).

    Args:
        days: ``(local day, score)`` for every day that has a score, oldest
            first, one entry per day.
        last_day: The last day of the period looked at.
        threshold: A day at or above it is a day with symptoms.
        max_gap: The longest run of days without a score an episode crosses.

    Returns:
        The episodes, oldest first, each ``{"start", "last", "peak":
        {"date", "score"}, "dropped", "ongoing", "days", "report_days"}``.
        `start` and `last` are the first and the last day at or above the
        threshold, `days` the length from one to the other and `report_days`
        how many of those days have a score. `peak` is the highest day (the
        first of them when several tie). `dropped` is the first later day
        with a score below the threshold, None when the scores stop before
        one. `ongoing` says that no drop is on record and the scores have
        not stopped for longer than `max_gap` days by `last_day` either.
        Dates are ISO strings.
    """
    episodes = []
    current = []          # the (day, score) of the episode being read
    previous = None

    def close(dropped):
        start, last = current[0][0], current[-1][0]
        peak_day, peak_score = max(current, key=lambda item: (item[1], -item[0].toordinal()))
        episodes.append({
            "start": start.isoformat(),
            "last": last.isoformat(),
            "peak": {"date": peak_day.isoformat(), "score": peak_score},
            "dropped": dropped.isoformat() if dropped else None,
            "ongoing": dropped is None and (last_day - last).days <= max_gap,
            "days": (last - start).days + 1,
            "report_days": len(current),
        })
        current.clear()

    for day, score in days:
        if current and previous is not None and (day - previous).days - 1 > max_gap:
            close(None)                       # the scores stopped: no drop on record
        if score >= threshold:
            current.append((day, score))
        elif current:
            close(day)
        previous = day
    if current:
        close(None)
    return episodes


def period_days(now: datetime, days: int = DEFAULT_DAYS, tz=LOCAL_TIMEZONE,
                first_day: date = None, last_day: date = None) -> tuple:
    """The period a participant looks at, as local days.

    Everything "My symptoms" shows is of one period: the summary and the
    chart here, and the participant's own map (`app.services.own_map`). Both
    read it through this function, so that they are about the same days.

    Args:
        now: The current instant.
        days: Length of the period in local days, today included; used when
            `first_day` and `last_day` are not given.
        tz: The time zone whose days are used.
        first_day, last_day: The period as two local days, both included,
            in place of `days`.

    Returns:
        ``(first_day, last_day, days)``: the two ends and the length.
    """
    if first_day is None or last_day is None:
        last_day = local_date(now, tz)
        first_day = last_day - timedelta(days=days - 1)
    return first_day, last_day, (last_day - first_day).days + 1


def summarise(reports, now: datetime, days: int = DEFAULT_DAYS, tz=LOCAL_TIMEZONE,
              first_day: date = None, last_day: date = None) -> dict:
    """Summarise one participant's reports of a period of local days.

    Args:
        reports: The participant's report documents (``timestamp``,
            ``symptoms``, ``vas``, ``overall_severity``), in any order.
            Reports outside the period are ignored.
        now: The current instant.
        days: Length of the period in local days, today included; used when
            `first_day` and `last_day` are not given.
        tz: The time zone whose days are used.
        first_day, last_day: The period as two local days, both included,
            in place of `days`.

    Returns:
        ``{"days", "from", "to", "reports", "report_days", "first_report_at",
        "last_report_at", "overall", "vas", "symptoms", "top_symptom",
        "series", "measures", "episodes", "symptom_days", "threshold",
        "episode_gap_days", "scale", "scale_max"}``. `vas` gives, for each
        disease question and the work question, how many reports answered it
        and their mean and maximum. `overall` holds the mean and maximum of
        the overall score and the means of the last `TREND_WINDOW_DAYS` days
        of the period and of the `TREND_WINDOW_DAYS` before them, with their
        difference (`change`, None unless both weeks have a report); all
        three are None for a period shorter than the two weeks.
        `symptoms` gives mean and maximum per symptom; `top_symptom` is the
        one with the highest mean (None when every mean is zero). `series`
        has one entry per local day that has a report: its date, the number
        of reports and, for each question of `measures` (the overall score
        and the three diseases, with their labels), the mean of that day's
        reports, None where no report of the day answers it. `episodes`
        gives `find_episodes` of each question's daily means, and
        `symptom_days` how many days of each are at or above `threshold`.
        `scale` is the classes the scores are coloured in, as on the reports
        map. Datetimes are still datetime objects.
    """
    first_day, last_day, days = period_days(now, days, tz, first_day, last_day)
    kept = []
    for report in reports:
        stamp = report.get("timestamp")
        if stamp is None:
            continue
        stamp = as_utc(stamp)
        day = local_date(stamp, tz)
        if first_day <= day <= last_day:
            kept.append((stamp, day, report))
    kept.sort(key=lambda item: item[0])

    overall_scores = [(day, _score(report.get("overall_severity"))) for _, day, report in kept]
    overall_scores = [(day, score) for day, score in overall_scores if score is not None]

    # The last week against the one before: only where the period holds both
    # weeks whole (a week against three days would not be a fair comparison).
    recent = earlier = None
    if days >= 2 * TREND_WINDOW_DAYS:
        recent_start = last_day - timedelta(days=TREND_WINDOW_DAYS - 1)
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

    # One entry per report day, with every question's scores of that day.
    by_day: dict = {}
    for _, day, report in kept:
        entry = by_day.setdefault(day, {"reports": 0, **{measure: [] for measure in MEASURES}})
        entry["reports"] += 1
        for measure in MEASURES:
            score = measure_score(report, measure)
            if score is not None:
                entry[measure].append(score)
    series = [{"date": day.isoformat(), "reports": entry["reports"],
               **{measure: _mean(entry[measure]) for measure in MEASURES}}
              for day, entry in sorted(by_day.items())]
    episodes, symptom_days = {}, {}
    for measure in MEASURES:
        scored = [(date.fromisoformat(point["date"]), point[measure])
                  for point in series if point[measure] is not None]
        episodes[measure] = find_episodes(scored, last_day)
        symptom_days[measure] = sum(1 for _, score in scored if score >= EPISODE_THRESHOLD)

    return {
        "days": days,
        "from": first_day.isoformat(),
        "to": last_day.isoformat(),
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
        "series": series,
        "measures": [{"key": measure, "label": MEASURE_LABELS[measure]} for measure in MEASURES],
        "episodes": episodes,
        "symptom_days": symptom_days,
        "threshold": EPISODE_THRESHOLD,
        "episode_gap_days": EPISODE_MAX_GAP_DAYS,
        "scale": scale_definition(),
        "scale_max": VAS_MAX,
    }
