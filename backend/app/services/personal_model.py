"""Personal model: what actually affects one participant (item #8, supervisor TODO #3).

The risk score (`app.services.risk`) reads the allergy profile: what a
participant *says* affects them. Their symptom reports show what *does*. This
module learns, for one participant, how the chance of a bad day moves with the
environment, and applies it to the providers' forecast for the next days.

Training data
-------------
One example per local day on which the participant reported:

* **target** -- 1 if the worst symptom reported that day reached
  `SYMPTOMATIC_VAS` (6 of 12), otherwise 0. A VAS of 50 on 100 marks moderate
  to severe allergic rhinitis (Klimek et al., Allergo J Int 2017). The worst
  symptom rather than the mean: a day of streaming eyes and nothing else is a
  bad day, and the mean of six symptoms would call it a 1.7.
* **features** -- for each allergen the participant declared, the day's
  mean concentration on a log scale (pollen counts span four orders of
  magnitude), plus the day's temperature and humidity: the allergen-and-weather
  combinations the supervisor's brief asks about. The conditions are those of
  the city the report was sent from. One feature per allergen keeps one weight
  per allergen, which is what makes the weights readable as "how much this
  allergen affects you"; a same-day and a previous-day feature would split one
  effect between two correlated weights.

Model
-----
Logistic regression with L2 regularisation on standardised features
(scikit-learn). A participant has tens of days, not thousands: a model with
one weight per feature cannot memorise them, and its weights are what an alert
explains itself with ("olive pollen raises your risk the most").

It is fitted only once the participant has `MIN_REPORT_DAYS` usable report
days, with at least `MIN_CLASS_DAYS` bad and good days each; before that there
is nothing to learn a difference from, and the profile score stands alone.

An allergen can only be learned once it has been in season: in June the
reports say nothing about how someone reacts to ragweed, which flowers in
August. The model therefore covers only the declared allergens that reached
the "low" band on at least `MIN_SEASON_DAYS` of the report days ("learned"
allergens); for the others the profile score keeps speaking alone.

Blending with the profile score
-------------------------------
::

    score = max((1 - w) x profile score over learned allergens + w x 100 x P(bad day),
                profile score over the allergens not yet learned)
    w     = n / (n + CREDIBILITY_DAYS)

where n is the number of usable report days. With few reports the declared
profile dominates; every report shifts trust towards the participant's own
history. This is credibility weighting, the actuarial answer to the same
problem: little data of one's own, and a sound prior to fall back on.

Nothing here touches Flask or MongoDB, and nothing is stored: the model is
refitted from the reports on every request, in milliseconds, so it always
reflects the latest report.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date

from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

from ..models.report import DISEASE_FIELDS, VAS_FIELDS, VAS_MAX
from .correlation import ALLERGEN_VARIABLES, as_utc, report_city
from .risk import allergen_level, risk_band, score_day
from .timeseries import LOCAL_TIMEZONE, local_date

#: Worst symptom from which a day counts as a bad day: the middle of the
#: scale (6 of 12).
SYMPTOMATIC_VAS = VAS_MAX // 2

#: Usable report days needed before a personal model is fitted, and how many
#: of them must be bad days and good days each.
MIN_REPORT_DAYS = 10
MIN_CLASS_DAYS = 3

#: Report days at which the personal model and the profile weigh the same.
CREDIBILITY_DAYS = 20

#: Report days on which an allergen must have been in season (at least the
#: "low" band) before the model tries to learn how the participant reacts to it.
MIN_SEASON_DAYS = 5

#: Weather features, read on the day itself.
WEATHER_VARIABLES = ("temperature", "humidity")

#: Inverse L2 regularisation strength (scikit-learn's default).
REGULARISATION_C = 1.0

#: Effects smaller than this (log-odds per standard deviation) are reported as
#: "no clear effect" rather than given a direction.
EFFECT_THRESHOLD = 0.1

#: Reports older than this are not learned from: allergies are seasonal, and
#: last spring's olive pollen says little about this autumn.
TRAINING_WINDOW_DAYS = 120


def worst_symptom(report: dict):
    """Return the highest score in a report, or None if it has none.

    The six symptoms, the three disease questions of the VAS tool and the
    answer to "Symptoms today?" all count: the six symptoms are optional on
    the form, and a participant who answers only the questions has still said
    how bad the day was.
    """
    symptoms = report.get("symptoms") or {}
    answers = report.get("vas") or {}
    scores = ([symptoms.get(field) for field in VAS_FIELDS]
              + [answers.get(field) for field in DISEASE_FIELDS]
              + [report.get("overall_severity")])
    scores = [float(s) for s in scores
              if isinstance(s, (int, float)) and not isinstance(s, bool)]
    return max(scores) if scores else None


def report_days(reports, tz=LOCAL_TIMEZONE) -> dict:
    """Collapse one participant's reports into one observation per local day.

    Args:
        reports: reports documents of one participant.
        tz: The timezone that defines a day.

    Returns:
        ``{date: {"worst": float, "city": str, "bad": bool}}``. Several reports
        on one day keep the worst symptom; the city is that of the day's latest
        report. Reports without symptoms or a timestamp are skipped.
    """
    days: dict = {}
    usable = [r for r in reports if r.get("timestamp") is not None]
    for report in sorted(usable, key=lambda r: as_utc(r["timestamp"])):
        worst = worst_symptom(report)
        if worst is None:
            continue
        entry = days.setdefault(local_date(report["timestamp"], tz), {"worst": worst})
        entry["worst"] = max(entry["worst"], worst)
        entry["city"] = report_city(report)
    for entry in days.values():
        entry["bad"] = entry["worst"] >= SYMPTOMATIC_VAS
    return dict(sorted(days.items()))


def feature_names(allergens) -> list:
    """Names of the features, in the order `feature_vector` builds them."""
    return sorted(allergens) + list(WEATHER_VARIABLES)


def feature_vector(row, allergens):
    """Build the features of one day from a `timeseries.daily_features` row.

    Args:
        row: The day's row, or None when there is no row for it.
        allergens: The declared allergens (keys of `ALLERGENS`).

    Returns:
        A list of floats, or None if any feature was not measured: a day is
        either described completely or not used.
    """
    if row is None:
        return None
    vector = []
    for allergen in sorted(allergens):
        value = row["value"].get(ALLERGEN_VARIABLES[allergen][0])
        if value is None:
            return None
        vector.append(math.log1p(max(float(value), 0.0)))
    for variable in WEATHER_VARIABLES:
        value = row["value"].get(variable)
        if value is None:
            return None
        vector.append(float(value))
    return vector


def learned_allergens(days: dict, rows_by_city: dict, allergens) -> list:
    """The declared allergens that were in season on enough report days to learn from.

    Args:
        days: From `report_days`.
        rows_by_city: ``{city: {date: daily_features row}}``.
        allergens: The declared allergens.

    Returns:
        The allergens, sorted, that reached the "low" band on at least
        `MIN_SEASON_DAYS` of the report days.
    """
    counts = dict.fromkeys(allergens, 0)
    for day, entry in days.items():
        row = rows_by_city.get(entry.get("city"), {}).get(day)
        if row is None:
            continue
        for allergen in counts:
            index = allergen_level(allergen, row["value"])[0]
            if index is not None and index >= 1:
                counts[allergen] += 1
    return sorted(a for a, n in counts.items() if n >= MIN_SEASON_DAYS)


def training_set(days: dict, rows_by_city: dict, allergens) -> tuple:
    """Pair each report day with the conditions of its city on that day.

    Args:
        days: From `report_days`.
        rows_by_city: ``{city: {date: daily_features row}}``.
        allergens: The declared allergens.

    Returns:
        ``(X, y, dates)``: feature vectors, 0/1 targets and the days used.
        Days whose conditions were not fully measured are left out.
    """
    features, targets, used = [], [], []
    for day, entry in days.items():
        vector = feature_vector(rows_by_city.get(entry.get("city"), {}).get(day), allergens)
        if vector is not None:
            features.append(vector)
            targets.append(1 if entry["bad"] else 0)
            used.append(day)
    return features, targets, used


@dataclass
class PersonalModel:
    """A fitted personal model and what it was fitted on."""

    allergens: tuple
    scaler: StandardScaler
    classifier: LogisticRegression
    report_days: int
    bad_days: int

    @property
    def weight(self) -> float:
        """How much the blended score trusts this model (0-1)."""
        return credibility_weight(self.report_days)

    def probability(self, row):
        """P(bad day) for a day's conditions, or None if they are incomplete."""
        vector = feature_vector(row, self.allergens)
        if vector is None:
            return None
        return float(self.classifier.predict_proba(self.scaler.transform([vector]))[0, 1])

    def driver(self, row):
        """The declared allergen pushing this day's risk up the most, or None.

        Only allergens the model found to *raise* risk qualify: a factor with
        no effect, or a protective-looking one, is never named as the cause of
        an alert. Among them, the largest contribution (weight x standardised
        value) wins, which reads as "more of it than on your usual day, and it
        affects you".
        """
        vector = feature_vector(row, self.allergens)
        if vector is None:
            return None
        scaled = self.scaler.transform([vector])[0]
        coefs = self.classifier.coef_[0]
        best, best_value = None, 0.0
        for i, allergen in enumerate(sorted(self.allergens)):
            if coefs[i] <= EFFECT_THRESHOLD:
                continue
            contribution = coefs[i] * scaled[i]
            if contribution > best_value:
                best, best_value = allergen, contribution
        return best

    def effects(self) -> list:
        """What the model learned: one entry per allergen and weather variable.

        Returns:
            ``[{"factor", "effect", "direction"}]``, strongest first. `effect`
            is the change in the log-odds of a bad day for one standard
            deviation more of the factor.
        """
        entries = list(zip(feature_names(self.allergens), self.classifier.coef_[0],
                           strict=True))
        return [
            {"factor": name, "effect": round(effect, 2),
             "direction": ("raises" if effect > EFFECT_THRESHOLD
                           else "lowers" if effect < -EFFECT_THRESHOLD
                           else "no clear effect")}
            for name, effect in sorted(entries, key=lambda e: -e[1])
        ]


def credibility_weight(report_days: int) -> float:
    """``n / (n + CREDIBILITY_DAYS)``: trust in the personal model after n days."""
    return report_days / (report_days + CREDIBILITY_DAYS) if report_days > 0 else 0.0


def fit_for_participant(days: dict, rows_by_city: dict, declared) -> tuple:
    """Choose the learnable allergens, build the training set and fit.

    Args:
        days: From `report_days`.
        rows_by_city: ``{city: {date: daily_features row}}``.
        declared: The declared allergens (a profile's allergen map or keys).

    Returns:
        ``(model or None, summary)`` as `fit_personal_model` returns, with the
        summary also listing the allergens not yet learned.
    """
    learned = learned_allergens(days, rows_by_city, declared)
    features, targets, _ = training_set(days, rows_by_city, learned)
    model, summary = fit_personal_model(features, targets, learned)
    summary["not_yet_learned"] = sorted(a for a in declared if a not in learned)
    return model, summary


def fit_personal_model(features, targets, allergens) -> tuple:
    """Fit the personal model, if there is enough to learn from.

    Args:
        features, targets: From `training_set`.
        allergens: The allergens the features were built for.

    Returns:
        ``(model or None, summary)``. `summary` says how many usable report
        days and bad days there were, and why no model was fitted if none was
        ("not_enough_days" or "needs_good_and_bad_days").
    """
    bad = sum(targets)
    summary = {"report_days": len(targets), "bad_days": bad,
               "needed_days": MIN_REPORT_DAYS, "status": "fitted"}
    if len(targets) < MIN_REPORT_DAYS:
        summary["status"] = "not_enough_days"
        return None, summary
    if bad < MIN_CLASS_DAYS or len(targets) - bad < MIN_CLASS_DAYS:
        summary["status"] = "needs_good_and_bad_days"
        return None, summary

    scaler = StandardScaler().fit(features)
    classifier = LogisticRegression(C=REGULARISATION_C, max_iter=1000)
    classifier.fit(scaler.transform(features), targets)
    model = PersonalModel(allergens=tuple(sorted(allergens)), scaler=scaler,
                          classifier=classifier, report_days=len(targets), bad_days=bad)
    return model, summary


def blend_score(profile_score, probability, weight: float):
    """Combine the profile score (0-100) with the model's P(bad day).

    Either side may be missing; the other is then used alone. Returns None
    only when both are.
    """
    if probability is None:
        return profile_score
    if profile_score is None:
        return round(100 * probability)
    return round((1 - weight) * profile_score + weight * 100 * probability)


def personal_score(declared: dict, model: PersonalModel, row) -> tuple:
    """Score one day for a participant with a fitted model.

    The model speaks for the allergens it has learned (blended with the
    profile score over those allergens); the profile alone speaks for the
    declared allergens not learned yet. The higher of the two is the day's
    score, as the profile score is the maximum over allergens too.

    Args:
        declared: The profile's ``{allergen: severity}`` map.
        model: A fitted `PersonalModel`.
        row: The day's `daily_features` row, or None.

    Returns:
        ``(score or None, probability or None, driver or None)``.
    """
    values = row["value"] if row else {}
    learned = {a: s for a, s in declared.items() if a in model.allergens}
    others = {a: s for a, s in declared.items() if a not in model.allergens}
    probability = model.probability(row)

    learned_day = score_day(learned, values)
    blended = blend_score(learned_day["score"], probability, model.weight)
    driver = (model.driver(row) if probability is not None else None) or learned_day["driver"]
    if others:
        other_day = score_day(others, values)
        if other_day["score"] is not None and (blended is None or other_day["score"] > blended):
            return other_day["score"], probability, other_day["driver"]
    return blended, probability, driver


def personalise(days: list, model: PersonalModel, rows_by_date: dict, declared: dict) -> list:
    """Blend the personal model into a `risk.forecast` result.

    Args:
        days: The profile forecast, from `app.services.risk.forecast`.
        model: A fitted `PersonalModel`.
        rows_by_date: ``{date: daily_features row}`` of the forecast city.
        declared: The profile's ``{allergen: severity}`` map.

    Returns:
        The same days, each with `profile_score` (the rule's own score),
        `model_probability` (0-100, or None) and `score`, `band` and `driver`
        recomputed with `personal_score`.
    """
    blended = []
    for day in days:
        row = rows_by_date.get(date.fromisoformat(day["date"]))
        score, probability, driver = personal_score(declared, model, row)
        entry = dict(day, profile_score=day["score"], score=score, band=risk_band(score),
                     model_probability=None if probability is None else round(100 * probability))
        if driver is not None:
            entry["driver"] = driver
        blended.append(entry)
    return blended
