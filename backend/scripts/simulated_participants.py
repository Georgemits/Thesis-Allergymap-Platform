"""Simulated participants living through the real environmental record.

SYNTHETIC SYMPTOMS, REAL ENVIRONMENT. Shared by two scripts:

* ``evaluate_personal_model.py`` -- the evaluation of the personal model
  (thesis Ch.7), which needs participants whose true sensitivities are known;
* ``seed_demo_account.py`` -- the clearly labelled demonstration account.

Nothing here is used by the running application.

Ground truth, per participant
-----------------------------
::

    logit P(bad day) = B0 + sum over triggers beta x max(0, log(1 + c) - log(1 + theta))
                          + gamma x (temperature - 25) / 5

* `c` is the day's concentration of the trigger in the participant's city, and
  `theta` a *personal* threshold: people start reacting at different
  concentrations. It is drawn log-uniformly between the median and the 85th
  percentile of the trigger's in-season days in that city (days reaching the
  "low" band). The response is a hinge, so neither the profile rule (published
  bands) nor the personal model (log-linear) is handed its true form.
* `beta` is set by the *peak effect*: on the trigger's 95th-percentile day the
  log-odds rise by U(2, 4), i.e. from a 10 % chance of a bad day on quiet
  days (B0) to 45-86 % on the worst ones -- an allergic person in season.
* 1-2 triggers, drawn among the allergens present in the participant's city
  (in season on at least `PRESENT_SHARE` of the days).
* gamma is 0 for most participants and ~ +-U(0.4, 0.8) for `WEATHER_SHARE`
  of them.

Declared profile (imperfect self-knowledge, as in real life): each trigger is
declared with probability `P_DECLARE_TRIGGER`, with a severity that may be off
by one; with probability `P_FALSE_BELIEF` an allergen that is *not* a trigger
is declared as well.
"""

from __future__ import annotations

import math
import random
import sys
from collections import defaultdict
from pathlib import Path

# Make `app` importable when a script in this directory is run as a file.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.models.allergy_profile import ALLERGENS  # noqa: E402
from app.services.correlation import ALLERGEN_VARIABLES  # noqa: E402
from app.models.report import VAS_MAX  # noqa: E402
from app.services.personal_model import SYMPTOMATIC_VAS  # noqa: E402
from app.services.risk import LEVEL_NAMES, SCALES, VARIABLE_SCALES, allergen_level  # noqa: E402
from app.services.statistics import quantile  # noqa: E402
from app.services.timeseries import city_daily_features  # noqa: E402

B0 = -2.2
PEAK_EFFECT_RANGE = (2.0, 4.0)
WEATHER_SHARE = 0.3
GAMMA_RANGE = (0.4, 0.8)
P_DECLARE_TRIGGER = 0.85
P_FALSE_BELIEF = 0.4
#: An allergen counts as "present" in a city if it reaches at least the "low"
#: band on this share of the days.
PRESENT_SHARE = 0.10


# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------

def daily_rows_by_city(snapshots) -> dict:
    """``{city: {date: daily_features row}}`` from raw snapshots."""
    grouped = defaultdict(list)
    for snapshot in snapshots:
        grouped[snapshot["city"]].append(snapshot)
    return {city: {row["date"]: row for row in city_daily_features(docs)}
            for city, docs in sorted(grouped.items())}


def complete_days(rows: dict) -> list:
    """Days on which every allergen and the weather were measured."""
    days = []
    for day, row in sorted(rows.items()):
        values = row["value"]
        if all(allergen_level(a, values)[0] is not None for a in ALLERGENS) \
                and values.get("temperature") is not None and values.get("humidity") is not None:
            days.append(day)
    return days


def level(allergen: str, values: dict) -> float:
    """The allergen's level on the published scale, 0-1."""
    index = allergen_level(allergen, values)[0]
    return index / (len(LEVEL_NAMES) - 1)


def concentration(allergen: str, values: dict) -> float:
    """The day's concentration of an allergen (its main measured variable)."""
    return max(float(values[ALLERGEN_VARIABLES[allergen][0]]), 0.0)


def season_values(rows: dict, days: list, allergen: str) -> list:
    """Sorted concentrations of the days the allergen reaches the "low" band."""
    edge = SCALES[VARIABLE_SCALES[ALLERGEN_VARIABLES[allergen][0]]][0]
    return sorted(c for c in (concentration(allergen, rows[d]["value"]) for d in days)
                  if c >= edge)


def present_allergens(rows: dict, days: list) -> dict:
    """``{allergen: in-season values}`` for allergens in season on PRESENT_SHARE of days."""
    present = {}
    for allergen in ALLERGENS:
        values = season_values(rows, days, allergen)
        if len(values) >= PRESENT_SHARE * len(days):
            present[allergen] = values
    return present


# ---------------------------------------------------------------------------
# Simulated participants
# ---------------------------------------------------------------------------

def sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x))


def make_participant(rng: random.Random, city: str, present: dict) -> dict:
    """Hidden triggers and weather response, and the (imperfect) declared profile."""
    triggers, thresholds, peak_effects = {}, {}, {}
    for allergen in rng.sample(sorted(present), min(rng.choice([1, 2]), len(present))):
        values = present[allergen]
        low, high = quantile(values, 0.5), quantile(values, 0.85)
        theta = math.exp(rng.uniform(math.log(low), math.log(max(high, low))))
        peak_effects[allergen] = rng.uniform(*PEAK_EFFECT_RANGE)
        span = math.log1p(quantile(values, 0.95)) - math.log1p(theta)
        triggers[allergen] = peak_effects[allergen] / max(span, 0.1)
        thresholds[allergen] = theta
    gamma = (rng.choice([-1, 1]) * rng.uniform(*GAMMA_RANGE)
             if rng.random() < WEATHER_SHARE else 0.0)

    declared = {}
    low_effect, high_effect = PEAK_EFFECT_RANGE
    for allergen, effect in peak_effects.items():
        if rng.random() < P_DECLARE_TRIGGER:
            true_severity = 1 + round(2 * (effect - low_effect) / (high_effect - low_effect))
            declared[allergen] = min(3, max(1, true_severity + rng.choice([-1, 0, 0, 1])))
    others = [a for a in ALLERGENS if a not in triggers]
    if rng.random() < P_FALSE_BELIEF or not declared:
        declared[rng.choice(others)] = rng.randint(1, 3)
    return {"city": city, "triggers": triggers, "thresholds": thresholds,
            "gamma": gamma, "declared": declared}


def true_probability(participant: dict, values: dict) -> float:
    logit = B0 + participant["gamma"] * (values["temperature"] - 25.0) / 5.0
    for allergen, beta in participant["triggers"].items():
        excess = (math.log1p(concentration(allergen, values))
                  - math.log1p(participant["thresholds"][allergen]))
        logit += beta * max(0.0, excess)
    return sigmoid(logit)


def simulate_days(rng: random.Random, participant: dict, rows: dict, days: list) -> dict:
    """The participant's true bad / good day, and a worst-symptom score, per day."""
    history = {}
    for day in days:
        p = true_probability(participant, rows[day]["value"])
        bad = rng.random() < p
        worst = (rng.randint(SYMPTOMATIC_VAS, VAS_MAX - 1) if bad
                 else rng.randint(0, SYMPTOMATIC_VAS - 1))
        history[day] = {"p": p, "bad": bad, "worst": float(worst), "city": participant["city"]}
    return history
