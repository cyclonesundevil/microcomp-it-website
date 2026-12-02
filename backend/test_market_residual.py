from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest

import nfl_predictor as nfl
from experimental import pregame_edge_ledger as ledger
from experimental.market_residual import MARKET_BENCHMARK, MODEL_VERSION, frozen_model
from nfl_refresh_service import refresh_active_week_final_scores


def utc(iso):
    return datetime.fromisoformat(iso).astimezone(timezone.utc)


def schedule(**fields):
    return {
        "season": 2026, "week": 13, "game_id": "fixture",
        "away_team": "BUF", "home_team": "KC",
        "gameday": "2026-12-06", "gametime": "13:00", "location": "home",
        "spread_line": 4.5, "total_line": 46.5,
        "home_rest": 7.0, "away_rest": 7.0, "div_game": False,
        "market_source": nfl.GAMES_URL, "market_observed_at": "2026-12-06T13:00:00Z",
        **fields,
    }


def forecast(game):
    return {
        "schedule": game,
        "models": {
            MODEL_VERSION: nfl.predict_upcoming_with_trained_model(game, MODEL_VERSION, frozen_model()),
            "market_blend": nfl.predict_upcoming_with_trained_model(game, "market_blend", nfl.MarketBlendNFLModel()),
        },
    }


def test_upcoming_feed_and_prediction_use_home_margin_and_neutral_site(tmp_path, monkeypatch):
    path = tmp_path / "games.csv"
    path.write_text(
        "game_type,season,week,game_id,gameday,gametime,home_team,away_team,location,spread_line,total_line\n"
        "REG,2026,13,fixture,2026-12-06,13:00,KC,BUF,Neutral,4.5,46.5\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(nfl, "download_games", lambda: str(path))
    game, = nfl.load_upcoming_games(2026, 13)
    prediction = forecast(game)["models"][MODEL_VERSION]
    home_site = forecast({**game, "location": "home"})["models"][MODEL_VERSION]
    assert game["location"] == "neutral"
    assert prediction["market_margin"] == 4.5
    assert prediction["spread_line"] == -4.5
    assert prediction["pred_margin"] > 0
    assert prediction["pred_margin"] - home_site["pred_margin"] == pytest.approx(0.07741954762382236)
    assert prediction["pred_total"] - home_site["pred_total"] == pytest.approx(-0.03479509832461886)
    assert prediction["spread_pick"] is prediction["total_pick"] is None
    assert game["market_source"] == nfl.GAMES_URL and game["market_observed_at"]


@pytest.mark.parametrize("field", ["spread_line", "total_line", "location"])
def test_required_inputs_are_explicitly_unavailable(field):
    prediction = forecast(schedule(**{field: None}))["models"][MODEL_VERSION]
    assert prediction["status"] == "unavailable"
    assert prediction["unavailable_reason"]
    assert prediction["pred_margin"] is prediction["pred_total"] is None
    assert prediction["spread_pick"] is prediction["total_pick"] is None


def test_pick_em_and_away_favorite_signs():
    zero = forecast(schedule(spread_line=0))["models"][MODEL_VERSION]
    away_favored = forecast(schedule(spread_line=-4.5))["models"][MODEL_VERSION]
    assert zero["status"] == "available"
    assert away_favored["market_margin"] == -4.5
    assert away_favored["spread_line"] == 4.5
    assert away_favored["pred_margin"] < 0


@pytest.mark.parametrize(("day", "kickoff_utc"), [("2026-10-04", 17), ("2026-12-06", 18)])
def test_capture_cutoff_uses_eastern_daylight_and_standard_time(tmp_path, monkeypatch, day, kickoff_utc):
    monkeypatch.setattr(ledger, "pregame_ledger_data_root", lambda: tmp_path)
    game = schedule(gameday=day, market_observed_at=f"{day}T12:00:00Z")
    before = utc(f"{day}T{kickoff_utc - 1}:59:59Z")
    kickoff = utc(f"{day}T{kickoff_utc}:00:00Z")
    snapshot = {"generated_at": before.isoformat(), "games": [forecast(game)]}
    assert ledger.snapshot_market_comparison(snapshot, now=kickoff)["imported"] == 0
    assert ledger.snapshot_market_comparison(snapshot, now=before)["imported"] == 6
    assert all(row["kickoff_at"] == kickoff.isoformat() for row in ledger.read_pregame_ledger())
    for invalid in (
        {**game, "gametime": ""},
        {**game, "home_score": 0},
        {**game, "total_line": None},
        {**game, "market_observed_at": kickoff.isoformat()},
    ):
        assert ledger.snapshot_market_comparison({**snapshot, "games": [forecast(invalid)]}, now=before)["imported"] == 0


def test_publish_and_concurrent_retries_keep_original_comparison(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "pregame_ledger_data_root", lambda: tmp_path)
    now = utc("2026-12-06T14:02:00Z")
    snapshot = {"generated_at": "2026-12-06T14:00:00Z", "games": [forecast(schedule())]}
    snap = ledger.snapshot_market_comparison
    monkeypatch.setattr(ledger, "snapshot_market_comparison", lambda board: snap(board, now=now))
    target = str(tmp_path / "board.json")
    nfl._publish_upcoming_prediction_cache(target, snapshot)
    rows = ledger.read_pregame_ledger()
    assert len(rows) == 6
    assert {row["model"] for row in rows} == {MODEL_VERSION, "market_blend", MARKET_BENCHMARK}
    assert all(row["model_pick"] is None and row["market_source"] == nfl.GAMES_URL for row in rows)
    assert len({row["observed_at"] for row in rows}) == 1
    retry = utc("2026-12-06T15:00:00Z")
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: snap(snapshot, now=retry), range(4)))
    assert ledger.read_pregame_ledger() == rows
    raw = next(row for row in rows if row["model"] == MARKET_BENCHMARK and row["market_type"] == "ATS")
    assert raw["market_line"] == raw["model_projection"] == 4.5


def test_report_uses_first_complete_capture_and_requires_100_matched_finals(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "pregame_ledger_data_root", lambda: tmp_path)
    first = "2026-12-06T14:00:00Z"
    games = [schedule(game_id=f"fixture-{i}", week=13 + i % 2) for i in range(100)]
    final_scores = [{"game_id": game["game_id"], "home_score": 28, "away_score": 21} for game in games]
    ledger.snapshot_market_comparison({"generated_at": first, "games": [forecast(game) for game in games]}, now=utc(first))
    later = "2026-12-06T15:00:00Z"
    ledger.snapshot_market_comparison(
        {"generated_at": later, "games": [forecast({**games[0], "spread_line": 7})]}, now=utc(later),
    )
    rows = ledger.read_pregame_ledger()
    pending = ledger.market_comparison_report(final_scores[:-1], rows)
    report = ledger.market_comparison_report(final_scores, rows)
    assert pending["status"] == "collecting"
    assert pending["pending_games"] == 1
    assert report["status"] == "sample_ready"
    assert report["matched_games"] == report["captured_games"] == 100
    assert report["metrics"]["margin"]["mae"][MARKET_BENCHMARK] == 2.5
    assert report["metrics"]["total"]["mae"][MARKET_BENCHMARK] == 2.5
    assert report["metrics"]["margin"]["comparisons"]["market_blend"]["weekly_block_ci95"]
    assert all("result" not in row for row in ledger.grade_ledger_rows(rows, final_scores))


def test_final_scores_do_not_depend_on_closing_lines(tmp_path):
    path = tmp_path / "games.csv"
    path.write_text(
        "season,game_type,game_id,home_score,away_score,spread_line,total_line\n"
        "2026,REG,closed,0,14,,\n2026,REG,upcoming,,,3.5,44\n",
        encoding="utf-8",
    )
    assert nfl.load_final_scores({2026}, str(path)) == [
        {"game_id": "closed", "home_score": 0.0, "away_score": 14.0},
    ]


def test_nightly_refresh_schedules_capture_when_missing_lines_arrive(tmp_path, monkeypatch):
    old_game = schedule(spread_line=None, gameday="2099-12-06", season=2099)
    new_game = {**old_game, "spread_line": 4.5, "is_completed": False}
    cache_path = tmp_path / "board.json"
    nfl._write_upcoming_prediction_cache(
        str(cache_path), {"season": 2099, "week": 13, "games": [forecast(old_game)]},
    )
    monkeypatch.setattr(nfl, "upcoming_prediction_cache_path", lambda: str(cache_path))
    monkeypatch.setattr(nfl, "load_upcoming_games", lambda *args: [new_game])
    calls = []
    result = refresh_active_week_final_scores(
        lambda refresh: ["loaded"],
        nfl.refresh_upcoming_final_scores_in_cache,
        lambda *args: calls.append(args) or True,
    )
    assert result["market_comparison_rebuild_scheduled"] is True
    assert calls == [(["loaded"], 2099, 13)]


@pytest.mark.anyio
async def test_live_comparison_api_reports_empty_ledger(tmp_path, monkeypatch):
    from app import app

    monkeypatch.setattr(ledger, "pregame_ledger_data_root", lambda: tmp_path)
    response = await app.test_client().get("/api/v1/nfl/market-residual/performance")
    report = (await response.get_json())["report"]
    assert response.status_code == 200
    assert report["status"] == "collecting"
    assert report["matched_games"] == report["captured_games"] == 0
    assert report["metrics"]["margin"]["mae"][MODEL_VERSION] is None
