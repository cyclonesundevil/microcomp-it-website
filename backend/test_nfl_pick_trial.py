from datetime import datetime

import pytest

from experimental import pregame_edge_ledger as ledger
from experimental.pick_trial import TOTALS_MODEL, american_odds, frozen_totals, pick_metrics, totals_decision
from nfl_predictor import GAMES_URL


def build_snapshot():
    return {
        "generated_at": "2026-12-03T21:00:00+00:00",
        "games": [{
            "schedule": {
                "season": 2026, "week": 13, "game_id": "test", "gameday": "2026-12-03", "gametime": "20:15",
                "home_team": "BUF", "away_team": "KC", "spread_line": 3, "total_line": 44.5,
                "location": "home", "home_rest": 7, "away_rest": 7, "div_game": False,
                "home_spread_odds": -115, "away_spread_odds": -105, "over_odds": -110, "under_odds": -110,
                "market_source": GAMES_URL, "market_observed_at": "2026-12-03T18:00:00Z",
            },
            "models": {
                "enhanced": {"market_margin": 3, "spread_pick": "home", "pred_margin": 9.3},
                "rothstein_plus": {"market_margin": 3, "spread_pick": None, "pred_margin": 4},
            },
        }],
    }


def test_picked_side_price_is_frozen_and_passes_are_counted(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "pregame_ledger_data_root", lambda: tmp_path)
    board = build_snapshot()
    now = datetime.fromisoformat("2026-12-03T21:10:00+00:00")
    assert ledger.snapshot_pick_trial(board, now=now)["total_rows"] == 3
    stored = ledger.read_pregame_ledger()
    row = next(row for row in stored if row["model"] == "enhanced")
    assert row["market_source"] == GAMES_URL
    assert row["odds"] == -115
    assert row["quote_prices"] == {"home": -115, "away": -105}
    assert row["market_line"] == 3

    board["games"][0]["schedule"]["home_spread_odds"] = 110
    assert ledger.snapshot_pick_trial(board, now=now)["total_rows"] == 3
    assert ledger.read_pregame_ledger() == stored

    board["generated_at"] = "2026-12-03T22:00:00+00:00"
    ledger.snapshot_pick_trial(board, now=datetime.fromisoformat(board["generated_at"]))
    rows = ledger.read_pregame_ledger()
    scores = [{"game_id": "test", "home_score": 27, "away_score": 22, "spread_line": 6}]
    report = ledger.pick_trial_report(scores, rows)
    by_model = {row["model"]: row for row in report["models"]}
    assert by_model["enhanced"]["wins"] == 1
    assert by_model["enhanced"]["return_per_unit"] == pytest.approx(100 / 115)
    assert by_model["enhanced"]["return_ci95"] is None
    assert by_model["rothstein_plus"]["passes"] == 1
    assert by_model[TOTALS_MODEL]["passes"] == 1
    assert ledger.edge_quality_report(scores, rows)["graded_rows"] == []


def test_kickoff_and_missing_quote_rejections(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "pregame_ledger_data_root", lambda: tmp_path)
    board = build_snapshot()
    kickoff = datetime.fromisoformat("2026-12-04T01:15:00+00:00")
    assert ledger.snapshot_pick_trial(board, now=kickoff)["imported"] == 0
    game = board["games"][0]["schedule"]
    game.update(home_spread_odds=None, over_odds="NaN")
    now = datetime.fromisoformat(board["generated_at"])
    assert ledger.snapshot_pick_trial(board, now=now)["imported"] == 0
    assert ledger.read_pregame_ledger() == []


def test_probability_threshold_and_price_adjusted_returns():
    game = build_snapshot()["games"][0]["schedule"]
    assert american_odds("100.0") == 100
    assert american_odds(-99) is None
    assert totals_decision(game, *frozen_totals())["pick"] is None
    assert totals_decision(game, (0.3, 0, 0, 0, 0, 0), 0.02)["pick"] == "over"
    metrics = pick_metrics([
        {"season": 2026, "week": 1, "result": "win", "odds": 160},
        {"season": 2026, "week": 2, "result": "loss", "odds": -120},
        {"season": 2026, "week": 2, "result": "push", "odds": -120},
    ])
    assert metrics["picks"] == 3
    assert metrics["win_rate"] == 0.5
    assert metrics["return_per_unit"] == pytest.approx(0.2)
    assert metrics["return_ci95"][0] < 0 < metrics["return_ci95"][1]


def test_totals_pick_is_graded_at_its_original_line_and_price(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "pregame_ledger_data_root", lambda: tmp_path)
    monkeypatch.setattr(ledger, "frozen_totals", lambda: ((0.3, 0, 0, 0, 0, 0), 0.02))
    board = build_snapshot()
    board["games"][0]["schedule"]["over_odds"] = 105
    ledger.snapshot_pick_trial(board, now=datetime.fromisoformat(board["generated_at"]))
    rows = ledger.read_pregame_ledger()
    report = ledger.pick_trial_report([{
        "game_id": "test", "away_score": 20, "home_score": 27, "total_line": 49.5,
    }], rows)
    totals = next(row for row in report["models"] if row["model"] == TOTALS_MODEL)
    assert totals["wins"] == 1
    assert totals["return_per_unit"] == pytest.approx(1.05)


@pytest.mark.anyio
async def test_public_report_exposes_all_trial_profiles(tmp_path, monkeypatch):
    from app import app

    monkeypatch.setattr(ledger, "pregame_ledger_data_root", lambda: tmp_path)
    response = await app.test_client().get("/api/v1/nfl/pick-trial/performance")
    assert response.status_code == 200
    data = await response.get_json()
    assert {row["model"] for row in data["report"]["models"]} == {"enhanced", "rothstein_plus", TOTALS_MODEL}
    assert all(row["picks"] == 0 for row in data["report"]["models"])
