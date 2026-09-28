"""Evaluate the personal risk model on simulated participants (item #8, Ch.7).

SIMULATED PARTICIPANTS, REAL ENVIRONMENT. The symptom histories this script
creates are synthetic, and everything it prints must be reported as such: it
validates the *method*, it is not a finding about real people. The
environmental series, however, are the ones the platform collected.

Why a simulation
----------------
Whether the personal model finds what affects a person can only be checked
against a known answer, and a real participant's true sensitivities are never
known. Here each simulated participant is given hidden triggers, lives in one
of the ten cities through the real collected conditions, and reports on some
days. The model sees only what the app would see (the declared profile and the
reports); the script then compares its predictions with the hidden truth.

Ground truth
------------
Each simulated participant has hidden triggers, personal thresholds and an
imperfectly declared profile; the model is described in
``simulated_participants.py``. A trigger the participant did not declare is a
limitation the model cannot overcome, because it learns only over declared
allergens; it is kept so the results show it.

Protocol
--------
Rolling origin, as the app would have run through the season: after a
`--warmup-days` start, every day is predicted by a model fitted only on the
reports available `LEAD_DAYS` (2) days earlier -- the warning is issued two
days ahead. Models are refitted weekly here to keep the run short; the app
refits on every request. On every predicted day each method gives a
probability of a bad day:

* **profile** -- the rule of item #6 (score / 100);
* **personal** -- the personal model alone (the profile where none is fitted);
* **blend** -- what the app shows (`personal_model.personal_score`): the model
  blended with the profile for the allergens it has learned, the profile alone
  for the rest;
* **oracle** -- the true probability: the best any method could do;

and is scored with ROC AUC, the Brier score, and the precision and recall of
alerts (score >= 50). Test days use the collected values as the forecast, so
the provider's own forecast error is not included: a limitation to state.

The learning curve repeats this with each participant's training reports
capped at the most recent 0, 10, 20 and 40 report days, to show how many days
of reporting personalisation needs before it pays off.

Usage (from backend/)::

    python scripts/evaluate_personal_model.py --export ../../data/env_snapshots.json
    python scripts/evaluate_personal_model.py --mongo-uri mongodb://localhost:27017/allergymap
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import defaultdict
from pathlib import Path

from sklearn.metrics import brier_score_loss, roc_auc_score

# Make `app` importable when the script is run as a file.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from simulated_participants import (  # noqa: E402
    complete_days,
    daily_rows_by_city,
    make_participant,
    present_allergens,
    simulate_days,
)

from app.models.allergy_profile import ALLERGENS  # noqa: E402
from app.services.personal_model import fit_for_participant, personal_score  # noqa: E402
from app.services.risk import ALERT_SCORE, score_day  # noqa: E402

#: Training report days tried for the learning curve (None = all of them).
LEARNING_CURVE = (0, 10, 20, 40, None)
#: A warning for a day is issued this many days before it.
LEAD_DAYS = 2
#: The simulation refits every participant's model this often (days).
REFIT_EVERY = 7

PROJECTION = {"_id": 0, "city": 1, "timestamp": 1, "pollen": 1, "air_quality": 1,
              "weather.temperature_2m": 1, "weather.relative_humidity_2m": 1}


def load_snapshots(export: str = None, mongo_uri: str = None) -> list:
    """Read env_snapshots from a mongoexport --jsonArray file or from MongoDB."""
    if export:
        from bson import json_util
        return json_util.loads(Path(export).read_text())
    from pymongo import MongoClient
    from pymongo.uri_parser import parse_uri
    client = MongoClient(mongo_uri, serverSelectionTimeoutMS=5000)
    database = parse_uri(mongo_uri).get("database") or "allergymap"
    return list(client[database].env_snapshots.find({}, PROJECTION))


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def fit_on(participant: dict, history: dict, rows: dict, days: list, max_train_days):
    """Fit as the app would, on the participant's reports among `days`.

    With a cap, only the most recent `max_train_days` report days are used.
    """
    reported = [d for d in days if history[d]["reported"]]
    if max_train_days is not None:
        reported = reported[-max_train_days:] if max_train_days else []
    return fit_for_participant({d: history[d] for d in reported},
                               {participant["city"]: rows}, participant["declared"])[0]


def predictions(participant: dict, history: dict, rows: dict, days: list,
                warmup: int, max_train_days) -> tuple:
    """Rolling-origin predictions of each method, and the last fitted model.

    Days are predicted in weekly blocks after the warm-up. A block is predicted
    by a model fitted on the reports available LEAD_DAYS before it starts.
    """
    declared = participant["declared"]
    out = {"profile": [], "personal": [], "blend": [], "oracle": [], "truth": []}
    model = None
    for start in range(warmup, len(days), REFIT_EVERY):
        model = fit_on(participant, history, rows, days[:max(0, start - LEAD_DAYS + 1)],
                       max_train_days)
        for day in days[start:start + REFIT_EVERY]:
            profile = score_day(declared, rows[day]["value"])["score"]
            if model is None:
                probability, blended = None, profile
            else:
                blended, probability, _ = personal_score(declared, model, rows[day])
            out["profile"].append(profile / 100)
            out["personal"].append(probability if probability is not None else profile / 100)
            out["blend"].append(blended / 100)
            out["oracle"].append(history[day]["p"])
            out["truth"].append(1 if history[day]["bad"] else 0)
    return out, model


def score(pooled: dict, method: str) -> dict:
    truth, predicted = pooled["truth"], pooled[method]
    alerts = [p >= ALERT_SCORE / 100 for p in predicted]
    hits = sum(1 for a, t in zip(alerts, truth, strict=True) if a and t)
    return {
        "auc": round(roc_auc_score(truth, predicted), 3),
        "brier": round(brier_score_loss(truth, predicted), 3),
        "alert_precision": round(hits / sum(alerts), 3) if any(alerts) else None,
        "alert_recall": round(hits / sum(truth), 3) if any(truth) else None,
        "alerts": sum(alerts),
    }


def run(rows_by_city: dict, participants: int, warmup: int, report_rate: float,
        seed: int) -> dict:
    rng = random.Random(seed)
    cities = {}
    for city, rows in rows_by_city.items():
        days = complete_days(rows)
        if len(days) > warmup + 2 * REFIT_EVERY:
            cities[city] = (rows, days, present_allergens(rows, days))
    if not cities:
        raise SystemExit("Not enough complete days in the data for the warm-up.")

    people = []
    for _ in range(participants):
        city = rng.choice(sorted(cities))
        rows, days, present = cities[city]
        participant = make_participant(rng, city, present)
        history = simulate_days(rng, participant, rows, days)
        for entry in history.values():
            entry["reported"] = rng.random() < report_rate
        people.append((participant, history))

    curve, final = [], None
    for max_train in LEARNING_CURVE:
        pooled = defaultdict(list)
        top_trigger_hits, fitted = 0, 0
        for participant, history in people:
            rows, days, _ = cities[participant["city"]]
            out, model = predictions(participant, history, rows, days, warmup, max_train)
            for key, values in out.items():
                pooled[key].extend(values)
            if model is not None and model.allergens:
                # Identification is judged on models that learned an allergen.
                fitted += 1
                top = next(e["factor"] for e in model.effects() if e["factor"] in ALLERGENS)
                top_trigger_hits += top in participant["triggers"]
        entry = {
            "train_report_days": "all" if max_train is None else max_train,
            "models_with_a_learned_allergen": fitted,
            "top_effect_is_true_trigger": round(top_trigger_hits / fitted, 3) if fitted else None,
            **{m: score(pooled, m) for m in ("profile", "personal", "blend", "oracle")},
        }
        curve.append(entry)
        if max_train is None:
            final = entry

    declared_hits = sum(1 for p, _ in people
                        if max(p["declared"], key=p["declared"].get) in p["triggers"])
    return {
        "label": ("SIMULATED participants on REAL environmental data -- "
                  "not a finding about real people"),
        "config": {"participants": participants, "warmup_days": warmup,
                   "lead_days": LEAD_DAYS, "refit_every_days": REFIT_EVERY,
                   "report_rate": report_rate, "seed": seed, "cities": sorted(cities),
                   "period": [str(min(d for _, d, _ in cities.values())[0]),
                              str(max(d for _, d, _ in cities.values())[-1])]},
        "participants": {
            "undeclared_trigger_share": round(sum(
                any(t not in p["declared"] for t in p["triggers"]) for p, _ in people)
                / len(people), 3),
            "false_belief_share": round(sum(
                any(a not in p["triggers"] for a in p["declared"]) for p, _ in people)
                / len(people), 3),
            "bad_day_rate": round(sum(h[d]["bad"] for _, h in people for d in h)
                                  / sum(len(h) for _, h in people), 3),
            "top_declared_is_true_trigger": round(declared_hits / len(people), 3),
        },
        "present_allergens": {c: sorted(v[2]) for c, v in cities.items()},
        "final": final,
        "learning_curve": curve,
    }


def print_report(result: dict) -> None:
    print("=" * 78)
    print(result["label"])
    print("=" * 78)
    config = result["config"]
    print(f"{config['participants']} participants, {len(config['cities'])} cities, "
          f"period {config['period'][0]} .. {config['period'][1]}; every day after a "
          f"{config['warmup_days']}-day warm-up predicted {config['lead_days']} days ahead")
    print("participants:", json.dumps(result["participants"]))
    final = result["final"]
    print(f"\nAll training reports ({final['models_with_a_learned_allergen']} models "
          "learned at least one allergen):")
    print(f"  {'method':9s} {'AUC':>6s} {'Brier':>6s} {'alert prec.':>12s} {'alert recall':>13s}")
    for method in ("profile", "personal", "blend", "oracle"):
        s = final[method]
        print(f"  {method:9s} {s['auc']:6.3f} {s['brier']:6.3f} "
              f"{str(s['alert_precision']):>12s} {str(s['alert_recall']):>13s}")
    print("\nLearning curve (training report days -> blend AUC / Brier):")
    for entry in result["learning_curve"]:
        s = entry["blend"]
        print(f"  {str(entry['train_report_days']):>4s} days: AUC {s['auc']:.3f}  "
              f"Brier {s['brier']:.3f}  models {entry['models_with_a_learned_allergen']:3d}  "
              f"top effect = true trigger: {entry['top_effect_is_true_trigger']}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--export", help="env_snapshots exported with mongoexport --jsonArray")
    source.add_argument("--mongo-uri", help="read env_snapshots from this MongoDB")
    parser.add_argument("--participants", type=int, default=200)
    parser.add_argument("--warmup-days", type=int, default=30,
                        help="days at the start that are only learned from (default 30)")
    parser.add_argument("--report-rate", type=float, default=0.7,
                        help="share of days a participant reports on (default 0.7)")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out", help="also write the results as JSON to this file")
    args = parser.parse_args()

    rows = daily_rows_by_city(load_snapshots(args.export, args.mongo_uri))
    result = run(rows, args.participants, args.warmup_days, args.report_rate, args.seed)
    print_report(result)
    if args.out:
        Path(args.out).write_text(json.dumps(result, indent=2, default=str))
        print(f"\nWritten to {args.out}")


if __name__ == "__main__":
    main()
