"""Price-aware NFL totals candidate and shared trial metrics."""

import json
import math
import random
from functools import lru_cache
from pathlib import Path
from statistics import fmean


TOTALS_MODEL = "totals-price-calibration-v1"
ARTIFACT_PATH = Path(__file__).resolve().parents[1] / "config" / f"{TOTALS_MODEL}.json"
TRIAL_MODELS = (("enhanced", "ATS"), ("rothstein_plus", "ATS"), (TOTALS_MODEL, "OU"))
ODDS_FIELDS = ("home_spread_odds", "away_spread_odds", "over_odds", "under_odds")
TRAINING_SEASONS = range(2016, 2026)


def american_odds(value):
    try:
        odds = float(value)
    except (TypeError, ValueError):
        return None
    return int(odds) if math.isfinite(odds) and odds.is_integer() and abs(odds) >= 100 else None


def profit_on_win(odds):
    return odds / 100 if odds > 0 else -100 / odds


def quote_is_complete(game, market):
    fields = ODDS_FIELDS[:2] if market == "ATS" else ODDS_FIELDS[2:]
    line = game.get("spread_line" if market == "ATS" else "total_line")
    return (
        isinstance(line, (int, float)) and math.isfinite(line)
        and all(american_odds(game.get(field)) is not None for field in fields)
    )


def _sigmoid(value):
    return 1 / (1 + math.exp(-value)) if value >= 0 else math.exp(value) / (1 + math.exp(value))


def _inputs(game):
    total = game.get("total_line")
    spread = game.get("spread_line")
    location = str(game.get("location") or "").strip().lower()
    if (not quote_is_complete(game, "OU") or not isinstance(spread, (int, float))
            or not math.isfinite(spread) or location not in {"home", "neutral"}):
        return None
    over = 1 / (1 + profit_on_win(american_odds(game["over_odds"])))
    under = 1 / (1 + profit_on_win(american_odds(game["under_odds"])))
    features = (
        1.0, (total - 44) / 7, (abs(spread) - 5) / 7,
        float(game["div_game"]), float(location == "neutral"),
        float(min(game["home_rest"], game["away_rest"]) <= 5),
    )
    return features, math.log(over / under)


def fit_totals(games, seasons=TRAINING_SEASONS, ridge=128):
    """Fit a ridge logistic correction to the no-vig market log odds."""
    from rsm.fitting import _solve

    observations = []
    for game in games:
        if game["season"] not in seasons or game["actual_total"] == game["total_line"]:
            continue
        inputs = _inputs(game)
        if inputs:
            features, offset = inputs
            observations.append((features, offset, float(game["actual_total"] > game["total_line"]),
                                 2 ** (-(seasons[-1] - game["season"]) / 4)))
    if not observations:
        raise ValueError("No eligible totals training data")
    width = len(observations[0][0])
    coefficients = [0.0] * width
    for _ in range(12):
        gradient = [-ridge * value for value in coefficients]
        hessian = [[float(ridge) if i == j else 0.0 for j in range(width)] for i in range(width)]
        for features, offset, outcome, weight in observations:
            p = _sigmoid(offset + sum(a * b for a, b in zip(features, coefficients, strict=True)))
            scale = weight * p * (1 - p)
            for i, left in enumerate(features):
                gradient[i] += weight * left * (outcome - p)
                for j, right in enumerate(features):
                    hessian[i][j] += scale * left * right
        coefficients = [value + step for value, step in zip(coefficients, _solve(hessian, gradient), strict=True)]
    return coefficients, len(observations)


@lru_cache(maxsize=1)
def frozen_totals():
    artifact = json.loads(ARTIFACT_PATH.read_text(encoding="utf-8"))
    coefficients = tuple(artifact["coefficients"])
    if (artifact["model_version"] != TOTALS_MODEL or len(coefficients) != 6
            or not all(math.isfinite(value) for value in coefficients)):
        raise ValueError("Invalid frozen totals artifact")
    return coefficients, artifact["minimum_modeled_return"]


def totals_decision(game, coefficients, minimum_return):
    inputs = _inputs(game)
    if inputs is None:
        return None
    features, offset = inputs
    over_probability = _sigmoid(offset + sum(a * b for a, b in zip(features, coefficients, strict=True)))
    returns = {
        side: probability * (1 + profit_on_win(american_odds(game[f"{side}_odds"]))) - 1
        for side, probability in (("over", over_probability), ("under", 1 - over_probability))
    }
    side = max(returns, key=returns.get)
    return {
        "pick": side if returns[side] >= minimum_return else None,
        "over_probability": over_probability,
        "no_vig_over_probability": _sigmoid(offset),
        "expected_return": returns[side],
    }


def pick_metrics(rows):
    wins = losses = pushes = 0
    returns = {}
    for row in rows:
        result = row.get("result")
        if result not in {"win", "loss", "push"}:
            continue
        wins += result == "win"
        losses += result == "loss"
        pushes += result == "push"
        net = profit_on_win(row["odds"]) if result == "win" else -1 if result == "loss" else 0
        returns.setdefault((row["season"], row["week"]), []).append(net)
    picks = wins + losses + pushes
    interval = None
    if len(returns) >= 2:
        blocks = [(sum(values), len(values)) for values in returns.values()]
        rng = random.Random(2026)
        samples = []
        for _ in range(10_000):
            selected = rng.choices(blocks, k=len(blocks))
            samples.append(sum(net for net, _ in selected) / sum(count for _, count in selected))
        samples.sort()
        interval = [samples[250], samples[9749]]
    return {
        "picks": picks, "wins": wins, "losses": losses, "pushes": pushes,
        "week_blocks": len(returns),
        "win_rate": wins / (wins + losses) if wins + losses else None,
        "return_per_unit": fmean(net for values in returns.values() for net in values) if picks else None,
        "return_ci95": interval,
    }


def replay(games, season, through_week):
    """Evaluate historical closing-line decisions independently of the live ledger."""
    from nfl_predictor import _grade_total_pick, postgame_game_results

    targets = {g["game_id"]: g for g in games if g["season"] == season and g["week"] <= through_week}
    if not targets:
        raise ValueError("No completed games in the replay window")
    records = {model: [] for model, _ in TRIAL_MODELS}
    priced = dict.fromkeys(records, 0)
    for week in sorted({game["week"] for game in targets.values()}):
        for row in postgame_game_results(games, season, week, ("enhanced", "rothstein_plus")):
            game = targets[row["game_id"]]
            if quote_is_complete(game, "ATS"):
                for model, prediction in row["models"].items():
                    priced[model] += 1
                    if pick := prediction["spread_pick"]:
                        records[model].append({
                            **game, "odds": american_odds(game[f"{pick}_spread_odds"]),
                            "result": prediction["spread_result"],
                        })
            decision = totals_decision(game, *frozen_totals())
            if decision is not None:
                priced[TOTALS_MODEL] += 1
                if pick := decision["pick"]:
                    records[TOTALS_MODEL].append({
                        **game, "odds": american_odds(game[f"{pick}_odds"]),
                        "result": _grade_total_pick(game, pick),
                    })
    return {
        "season": season, "through_week": through_week, "games": len(targets),
        "models": {model: {"priced_games": priced[model], **pick_metrics(rows)} for model, rows in records.items()},
    }


if __name__ == "__main__":
    import argparse

    from nfl_predictor import load_games

    parser = argparse.ArgumentParser(description="Replay pick trials at historical closing odds")
    parser.add_argument("--games", type=Path, required=True, help="Frozen nflverse games CSV")
    parser.add_argument("--season", type=int, default=2026)
    parser.add_argument("--through-week", type=int, choices=range(1, 19), required=True)
    args = parser.parse_args()
    path = args.games.resolve(strict=True)
    print(json.dumps(replay(load_games(str(path), ttl_seconds=0), args.season, args.through_week), indent=2))
