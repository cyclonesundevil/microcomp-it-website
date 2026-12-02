"""Frozen NFL Market Residual scorer and its offline evaluation command."""

import argparse
import hashlib
import json
import math
import random
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from statistics import fmean

MODEL_VERSION = "market-residual-v1"
MARKET_BLEND_VERSION = "market-blend-v1"
MARKET_BENCHMARK = "raw_market"
ARTIFACT_PATH = Path(__file__).resolve().parents[1] / "config" / f"{MODEL_VERSION}.json"
TRAINING_YEARS = 10
HALF_LIFE = 4
RIDGE = 256
HUBER_POINTS = 6
FIT_ITERATIONS = 20


def _features(game):
    spread = game["spread_line"]
    total = game["total_line"]
    favorite_size = (abs(spread) - 5) / 7
    rest_difference = max(-7, min(7, game["home_rest"] - game["away_rest"])) / 7
    neutral = float(game["location"].strip().lower() == "neutral")
    division = float(game["div_game"])
    short_rest = float(min(game["home_rest"], game["away_rest"]) <= 5)
    return (
        (1.0, spread / 7, favorite_size, rest_difference, division, neutral),
        (1.0, (total - 44) / 7, favorite_size, division, neutral, short_rest),
    )


def _dot(features, coefficients):
    return sum(value * coefficient for value, coefficient in zip(features, coefficients, strict=True))


def unavailable_reason(game):
    if not all(isinstance(game.get(key), (int, float)) and math.isfinite(game[key])
               for key in ("spread_line", "total_line")):
        return "Both pregame market lines are required."
    if str(game.get("location") or "").strip().lower() not in {"home", "neutral"}:
        return "Scheduled venue status is missing."
    return None


def _fit_head(rows):
    from rsm.fitting import _solve

    width = len(rows[0][0])
    coefficients = [0.0] * width
    # Huber IRLS with one season of zero-centered regularization.
    for _ in range(FIT_ITERATIONS):
        weights = [
            recency * HUBER_POINTS / max(HUBER_POINTS, abs(target - _dot(features, coefficients)))
            for features, target, recency in rows
        ]
        gram = [
            [sum(w * x[i] * x[j] for (x, _, _), w in zip(rows, weights)) for j in range(width)]
            for i in range(width)
        ]
        rhs = [sum(w * x[i] * y for (x, y, _), w in zip(rows, weights)) for i in range(width)]
        for i in range(width):
            gram[i][i] += RIDGE
        coefficients = _solve(gram, rhs)
    return tuple(coefficients)


@dataclass(frozen=True)
class MarketResidual:
    margin_coefficients: tuple[float, ...]
    total_coefficients: tuple[float, ...]

    def predict(self, game):
        if unavailable_reason(game):
            return None, None
        margin, total = _features(game)
        return (
            game["spread_line"] + _dot(margin, self.margin_coefficients),
            game["total_line"] + _dot(total, self.total_coefficients),
        )


@lru_cache(maxsize=1)
def frozen_model():
    artifact = json.loads(ARTIFACT_PATH.read_text(encoding="utf-8"))
    coefficients = tuple(tuple(artifact[key]) for key in ("margin_coefficients", "total_coefficients"))
    if artifact["model_version"] != MODEL_VERSION or any(
        len(head) != 6 or not all(math.isfinite(value) for value in head) for head in coefficients
    ):
        raise ValueError(f"Invalid frozen artifact for {MODEL_VERSION}")
    return MarketResidual(*coefficients)


def fit(games, evaluation_season):
    margin_rows, total_rows = [], []
    for game in games:
        season = game["season"]
        if not evaluation_season - TRAINING_YEARS <= season < evaluation_season:
            continue
        weight = 2 ** (-(evaluation_season - 1 - season) / HALF_LIFE)
        margin, total = _features(game)
        margin_rows.append((margin, game["actual_margin"] - game["spread_line"], weight))
        total_rows.append((total, game["actual_total"] - game["total_line"], weight))
    if not margin_rows:
        raise ValueError("No completed training games in the preceding ten seasons")
    return MarketResidual(_fit_head(margin_rows), _fit_head(total_rows)), len(margin_rows)


def paired_mae_delta(candidate, benchmark):
    by_week = [
        (sum(a - b for a, b in zip(values, benchmark[week], strict=True)), len(values))
        for week, values in sorted(candidate.items())
    ]
    delta = sum(total for total, _ in by_week) / sum(count for _, count in by_week)
    rng = random.Random(2026)
    interval = None
    if len(by_week) > 1:
        samples = []
        for _ in range(10_000):
            selected = rng.choices(by_week, k=len(by_week))
            samples.append(sum(total for total, _ in selected) / sum(count for _, count in selected))
        samples.sort()
        interval = [samples[250], samples[9749]]
    return {
        "mae_difference": delta,
        "weekly_block_ci95": interval,
        "weeks_won": sum(total < 0 for total, _ in by_week),
    }


def evaluate(games, season, through_week, model):
    from nfl_predictor import postgame_game_results

    targets = [game for game in games if game["season"] == season and game["week"] <= through_week]
    by_id = {game["game_id"]: game for game in targets}
    if not targets:
        raise ValueError("No completed games in the evaluation period")
    losses = defaultdict(lambda: (defaultdict(list), defaultdict(list)))
    for week in sorted({game["week"] for game in targets}):
        for row in postgame_game_results(games, season, week):
            game = by_id[row["game_id"]]
            margin, total = model.predict(game)
            projections = {
                MODEL_VERSION: (margin, total),
                "closing_market": (game["spread_line"], game["total_line"]),
                **{name: (p["pred_margin"], p["pred_total"]) for name, p in row["models"].items()},
            }
            for name, (pred_margin, pred_total) in projections.items():
                if pred_margin is None or pred_total is None:
                    raise ValueError(f"Missing projection for {name} on {row['game_id']}")
                losses[name][0][week].append(abs(pred_margin - game["actual_margin"]))
                losses[name][1][week].append(abs(pred_total - game["actual_total"]))
    return {
        "game_count": len(targets),
        "mae": {
            name: [fmean(value for week in head.values() for value in week) for head in heads]
            for name, heads in losses.items()
        },
        "paired_mae_deltas": {
            benchmark: [
                paired_mae_delta(candidate, reference)
                for candidate, reference in zip(losses[MODEL_VERSION], losses[benchmark], strict=True)
            ]
            for benchmark in ("market_blend", "closing_market")
        },
        "candidate_pick_records": {
            market: {"win": 0, "loss": 0, "push": 0, "pass": len(targets)}
            for market in ("ats", "total")
        },
        "weekly_mae": {
            name: {week: [fmean(head[week]) for head in losses[name]] for week in sorted(losses[name][0])}
            for name in (MODEL_VERSION, "market_blend", "closing_market")
        },
    }


def main():
    from nfl_predictor import load_games

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--games", required=True, type=Path, help="Frozen nflverse games.csv")
    parser.add_argument("--season", required=True, type=int, help="Held-out evaluation season")
    parser.add_argument("--through-week", required=True, type=int, choices=range(1, 19))
    parser.add_argument("--refit", action="store_true", help="Reproduce and check the frozen coefficients from source data")
    args = parser.parse_args()
    source = args.games.resolve()
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    games = load_games(str(source), ttl_seconds=0)
    model = frozen_model()
    artifact = json.loads(ARTIFACT_PATH.read_text(encoding="utf-8"))
    if args.refit:
        trained, count = fit(games, args.season)
        coefficients_match = all(
            math.isclose(a, b, rel_tol=0, abs_tol=1e-12)
            for actual, saved in (
                (trained.margin_coefficients, model.margin_coefficients),
                (trained.total_coefficients, model.total_coefficients),
            )
            for a, b in zip(actual, saved, strict=True)
        )
        if count != artifact["training_games"] or not coefficients_match:
            raise ValueError("The supplied training data did not reproduce the frozen coefficients")
    result = evaluate(games, args.season, args.through_week, model)
    print(json.dumps({
        "model_version": MODEL_VERSION,
        "source_sha256": source_hash,
        "evaluation_season": args.season,
        "through_week": args.through_week,
        "training_games": artifact["training_games"],
        "margin_coefficients": model.margin_coefficients,
        "total_coefficients": model.total_coefficients,
        **result,
    }, indent=2))


if __name__ == "__main__":
    main()
