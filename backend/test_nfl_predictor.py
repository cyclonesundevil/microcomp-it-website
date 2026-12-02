import csv
import errno
import io
import json
import os
import pytest
from datetime import datetime
from zoneinfo import ZoneInfo

import nfl_predictor
from nfl_predictor import (
    MODEL_PROFILES,
    MarketBlendNFLModel,
    RsmStage7CComparisonModel,
    apply_rsm_roster_context_overlay,
    apply_upcoming_availability_adjustments,
    build_model_signals,
    current_season_matrix_operator_audit,
    _rsm_artifact,
    _games_source_signature,
    _availability_adjustments_signature,
    _UPCOMING_PREDICTION_LOCK,
    _schedule_upcoming_prediction_refresh,
    _set_upcoming_progress,
    _validate_games_csv,
    cached_weekly_model_performance,
    cached_weekly_model_performance_trend,
    current_nfl_schedule_week,
    cached_matchup_history,
    cached_upcoming_predictions,
    download_games,
    experimental_market_probabilities,
    find_upcoming_scheduled_match,
    load_upcoming_games,
    list_teams,
    matchup_history,
    betting_record,
    postgame_grading_summary,
    postgame_signal_label,
    predict_matchup,
    refresh_upcoming_final_scores_in_cache,
    run_backtest,
    side_from_edge,
    summarize,
    train_model,
    upcoming_predictions_for_roster_basis,
    weekly_model_performance,
)


def _feed_csv(rows=None):
    if rows is None:
        rows = ["2026_01_KC_BUF,2026,1,REG,KC,BUF,20,24,3.0,47.5"]
    header = "game_id,season,week,game_type,away_team,home_team,away_score,home_score,spread_line,total_line"
    return (header + "\n" + "\n".join(rows) + "\n").encode()


def _schedule_csv(rows):
    header = (
        "game_id,season,week,game_type,away_team,home_team,away_score,home_score,"
        "spread_line,total_line,gameday,gametime,away_rest,home_rest,div_game,roof,temp,wind"
    )
    return header + "\n" + "\n".join(rows) + "\n"


class _FeedResponse:
    def __init__(self, content):
        self.content = content

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.content


def _FixedDateTime(fixed_now):
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_now.replace(tzinfo=None)
            return fixed_now.astimezone(tz)

    return FixedDateTime


def _roster_basis_payload():
    return {
        "generated_at": "2026-09-28T20:00:00+00:00",
        "prediction_schema_version": nfl_predictor.UPCOMING_PREDICTION_SCHEMA_VERSION,
        "season": 2026,
        "week": 3,
        "models": list(MODEL_PROFILES),
        "games": [{
            "schedule": {
                "game_id": "2026_03_PHI_CHI",
                "season": 2026,
                "week": 3,
                "away_team": "PHI",
                "home_team": "CHI",
                "spread_line": -3.5,
                "total_line": 42.5,
            },
            "static_models": {
                "baseline": {
                    "model": "baseline",
                    "away_team": "PHI",
                    "home_team": "CHI",
                    "pred_margin": -1.0,
                    "pred_total": 43.0,
                    "market_margin": -3.5,
                    "total_line": 42.5,
                    "spread_pick": "home",
                    "total_pick": "over",
                },
            },
            "models": {
                "baseline": {
                    "model": "baseline",
                    "away_team": "PHI",
                    "home_team": "CHI",
                    "pred_margin": -5.0,
                    "pred_total": 40.0,
                    "market_margin": -3.5,
                    "total_line": 42.5,
                    "spread_pick": "away",
                    "total_pick": "under",
                    "availability_adjusted": True,
                    "availability_adjustments": [{
                        "team": "CHI",
                        "margin_delta": -4.0,
                        "total_delta": -3.0,
                        "label": "CHI QB downgrade confirmed.",
                        "source": "Official inactive report",
                    }],
                },
            },
        }],
    }


def test_forced_refresh_validates_and_atomically_replaces_cache(tmp_path, monkeypatch):
    cache_path = tmp_path / "nfl_games.csv"
    cache_path.write_bytes(b"previous-good-cache")
    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: _FeedResponse(_feed_csv()))

    assert download_games(str(cache_path), refresh=True) == str(cache_path)
    assert cache_path.read_bytes() == _feed_csv()
    assert not list(tmp_path.glob("*.tmp"))


def test_invalid_refresh_preserves_previous_cache(tmp_path, monkeypatch):
    cache_path = tmp_path / "nfl_games.csv"
    cache_path.write_bytes(b"previous-good-cache")
    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: _FeedResponse(b"not,the,nfl,feed\n1,2,3,4\n"))

    with pytest.raises(ValueError, match="missing required columns"):
        download_games(str(cache_path), refresh=True)

    assert cache_path.read_bytes() == b"previous-good-cache"
    assert not list(tmp_path.glob("*.tmp"))


def test_feed_validation_rejects_header_only_response():
    with pytest.raises(ValueError, match="no data rows"):
        _validate_games_csv(_feed_csv(rows=[]))


def test_games_source_signature_ignores_file_mtime_for_deploy_stability(tmp_path, monkeypatch):
    cache_path = tmp_path / "nfl_games.csv"
    cache_path.write_bytes(_feed_csv())
    monkeypatch.setattr("nfl_predictor.DEFAULT_CACHE_PATH", str(cache_path))

    first_signature = _games_source_signature()
    os.utime(cache_path, (100, 100))
    second_signature = _games_source_signature()

    assert first_signature == second_signature


def test_availability_adjustment_signature_changes_with_content(tmp_path, monkeypatch):
    adjustment_path = tmp_path / "availability.json"
    adjustment_path.write_text('{"adjustments":[]}', encoding="utf-8")
    monkeypatch.setenv("NFL_AVAILABILITY_ADJUSTMENTS_PATH", str(adjustment_path))

    first_signature = _availability_adjustments_signature()
    os.utime(adjustment_path, (100, 100))
    second_signature = _availability_adjustments_signature()
    adjustment_path.write_text('{"adjustments":[{"team":"ATL","margin_delta":-4}]}', encoding="utf-8")
    third_signature = _availability_adjustments_signature()

    assert first_signature == second_signature
    assert third_signature != first_signature


def test_upcoming_roster_basis_static_uses_unadjusted_predictions(monkeypatch):
    monkeypatch.setattr("nfl_predictor.upcoming_availability_adjustment_count", lambda season=None, week=None: 1)
    monkeypatch.setattr("nfl_predictor._availability_adjustments_signature", lambda: "adjustments")

    response = upcoming_predictions_for_roster_basis(_roster_basis_payload(), "static")

    prediction = response["games"][0]["models"]["baseline"]
    assert response["roster_basis"] == "static"
    assert response["availability_adjustments_applied"] is False
    assert prediction["pred_margin"] == -1.0
    assert prediction.get("availability_adjusted") is None


def test_upcoming_roster_basis_active_uses_adjusted_predictions(monkeypatch):
    monkeypatch.setattr("nfl_predictor.upcoming_availability_adjustment_count", lambda season=None, week=None: 1)
    monkeypatch.setattr("nfl_predictor._availability_adjustments_signature", lambda: "adjustments")

    response = upcoming_predictions_for_roster_basis(_roster_basis_payload(), "active")

    prediction = response["games"][0]["models"]["baseline"]
    assert response["roster_basis"] == "active"
    assert response["availability_adjustments_applied"] is True
    assert response["availability_adjustment_count"] == 1
    assert prediction["pred_margin"] == -5.0
    assert prediction["availability_adjusted"] is True


def test_upcoming_roster_basis_preserves_not_ready_status(monkeypatch):
    monkeypatch.setattr("nfl_predictor.upcoming_availability_adjustment_count", lambda season=None, week=None: 0)
    monkeypatch.setattr("nfl_predictor._availability_adjustments_signature", lambda: "adjustments")
    payload = {
        "season": 2026,
        "week": 3,
        "games": [],
        "ready": False,
        "status": "idle",
        "refresh_scheduled": False,
        "message": "Upcoming forecast cache is not ready. Admin refresh is required to rebuild it.",
    }

    response = upcoming_predictions_for_roster_basis(payload, "active")

    assert response["ready"] is False
    assert response["status"] == "idle"
    assert response["availability_adjustments_applied"] is False
    assert response["message"] == "Upcoming forecast cache is not ready. Admin refresh is required to rebuild it."


def test_upcoming_roster_basis_comparison_returns_deltas_and_pick_changes(monkeypatch):
    monkeypatch.setattr("nfl_predictor.upcoming_availability_adjustment_count", lambda season=None, week=None: 1)
    monkeypatch.setattr("nfl_predictor._availability_adjustments_signature", lambda: "adjustments")

    payload = _roster_basis_payload()
    residual_model = nfl_predictor.MARKET_RESIDUAL_PROFILE
    for basis in ("models", "static_models"):
        payload["games"][0][basis][residual_model] = {"pred_margin": -3.1, "pred_total": 44.2}
    response = upcoming_predictions_for_roster_basis(payload, "comparison")

    row = next(item for item in response["comparison_rows"] if item["model"] == "baseline")
    assert response["roster_basis"] == "comparison"
    assert row["static_margin"] == -1.0
    assert row["active_margin"] == -5.0
    assert row["margin_delta"] == -4.0
    assert row["static_total"] == 43.0
    assert row["active_total"] == 40.0
    assert row["total_delta"] == -3.0
    assert row["static_ats_pick"] == "home"
    assert row["active_ats_pick"] == "away"
    assert row["ats_pick_changed"] is True
    assert row["static_ou_pick"] == "over"
    assert row["active_ou_pick"] == "under"
    assert row["ou_pick_changed"] is True
    assert row["adjustments"][0]["label"] == "CHI QB downgrade confirmed."
    residual = next(item for item in response["comparison_rows"] if item["model"] == residual_model)
    assert residual["static_margin"] == residual["active_margin"] == -3.1
    assert residual["static_total"] == residual["active_total"] == 44.2
    assert residual["margin_delta"] == residual["total_delta"] == 0
    assert residual["static_ats_pick"] is residual["active_ats_pick"] is None
    assert residual["static_ou_pick"] is residual["active_ou_pick"] is None
    assert residual["adjustments"] == []


def test_valid_upcoming_cache_is_served_while_source_mismatch_refreshes(tmp_path, monkeypatch):
    cache_file = tmp_path / "nfl_upcoming_predictions.json"
    snapshot = {
        "generated_at": "2026-09-15T13:00:00+00:00",
        "prediction_schema_version": nfl_predictor.UPCOMING_PREDICTION_SCHEMA_VERSION,
        "games_source_signature": "old-source",
        "availability_adjustments_signature": "same-availability",
        "season": 2026,
        "week": 2,
        "models": list(MODEL_PROFILES),
        "games": [{
            "schedule": {"away_team": "CAR", "home_team": "ATL", "season": 2026, "week": 2},
            "models": {model: {"model": model} for model in MODEL_PROFILES},
        }],
    }
    cache_file.write_text(json.dumps(snapshot), encoding="utf-8")

    monkeypatch.setattr("nfl_predictor.upcoming_prediction_cache_path", lambda: str(cache_file))
    monkeypatch.setattr("nfl_predictor._games_source_signature", lambda: "new-source")
    monkeypatch.setattr("nfl_predictor._availability_adjustments_signature", lambda: "same-availability")
    monkeypatch.setattr("nfl_predictor._UPCOMING_REFRESH_RUNNING", False)
    started = {"value": False}

    class _NoopThread:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            started["value"] = True

    with monkeypatch.context() as nested:
        nested.setattr("nfl_predictor.threading.Thread", _NoopThread)
        nested.setattr("nfl_predictor._build_upcoming_prediction_cache", lambda *_args, **_kwargs: pytest.fail("request path should not rebuild synchronously"))
        result = cached_upcoming_predictions([], season=2026, week=2)

    assert result["ready"] is True
    assert result["cache_hit"] is True
    assert result["refresh_scheduled"] is True
    assert started["value"] is True
    assert result["games"][0]["schedule"]["away_team"] == "CAR"


def test_upcoming_cache_missing_new_model_still_renders_and_refreshes(tmp_path, monkeypatch):
    cache_file = tmp_path / "nfl_upcoming_predictions.json"
    old_models = [model for model in MODEL_PROFILES if model != "rsm_plus"]
    snapshot = {
        "generated_at": "2026-09-15T13:00:00+00:00",
        "prediction_schema_version": nfl_predictor.UPCOMING_PREDICTION_SCHEMA_VERSION,
        "games_source_signature": "source",
        "availability_adjustments_signature": "availability",
        "season": 2026,
        "week": 2,
        "models": old_models,
        "games": [{
            "schedule": {"away_team": "CAR", "home_team": "ATL", "season": 2026, "week": 2},
            "models": {model: {"model": model} for model in old_models},
        }],
    }
    cache_file.write_text(json.dumps(snapshot), encoding="utf-8")

    monkeypatch.setattr("nfl_predictor.upcoming_prediction_cache_path", lambda: str(cache_file))
    monkeypatch.setattr("nfl_predictor._games_source_signature", lambda: "source")
    monkeypatch.setattr("nfl_predictor._availability_adjustments_signature", lambda: "availability")
    monkeypatch.setattr("nfl_predictor._UPCOMING_REFRESH_RUNNING", False)
    started = {"value": False}

    class _NoopThread:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            started["value"] = True

    with monkeypatch.context() as nested:
        nested.setattr("nfl_predictor.threading.Thread", _NoopThread)
        nested.setattr("nfl_predictor._build_upcoming_prediction_cache", lambda *_args, **_kwargs: pytest.fail("request path should not rebuild synchronously"))
        result = cached_upcoming_predictions([], season=2026, week=2)

    assert result["ready"] is True
    assert result["cache_hit"] is True
    assert result["refresh_scheduled"] is True
    assert started["value"] is True
    assert result["games"][0]["schedule"]["away_team"] == "CAR"
    assert "rsm_plus" not in result["games"][0]["models"]


def test_upcoming_cache_target_mismatch_serves_last_valid_and_schedules_current_week(tmp_path, monkeypatch):
    cache_file = tmp_path / "nfl_upcoming_predictions.json"
    snapshot = {
        "generated_at": "2026-09-21T13:00:00+00:00",
        "prediction_schema_version": nfl_predictor.UPCOMING_PREDICTION_SCHEMA_VERSION,
        "games_source_signature": "source",
        "availability_adjustments_signature": "availability",
        "season": 2026,
        "week": 2,
        "models": list(MODEL_PROFILES),
        "games": [{
            "schedule": {"away_team": "PHI", "home_team": "TEN", "season": 2026, "week": 2},
            "models": {model: {"model": model} for model in MODEL_PROFILES},
        }],
    }
    cache_file.write_text(json.dumps(snapshot), encoding="utf-8")

    monkeypatch.setattr("nfl_predictor.upcoming_prediction_cache_path", lambda: str(cache_file))
    monkeypatch.setattr("nfl_predictor._games_source_signature", lambda: "source")
    monkeypatch.setattr("nfl_predictor._availability_adjustments_signature", lambda: "availability")
    monkeypatch.setattr("nfl_predictor.load_upcoming_games", lambda season=None, week=None: [{
        "game_id": "2026_03_ATL_GB",
        "season": 2026,
        "week": 3,
        "away_team": "ATL",
        "home_team": "GB",
    }])
    monkeypatch.setattr("nfl_predictor._UPCOMING_REFRESH_RUNNING", False)
    scheduled = {}

    def fake_schedule(_games, season, week):
        scheduled["season"] = season
        scheduled["week"] = week
        return True

    monkeypatch.setattr("nfl_predictor._schedule_upcoming_prediction_refresh", fake_schedule)
    _set_upcoming_progress(57, f"Scoring ATL at GB with market_blend (game 1/16, step 3/{16 * len(MODEL_PROFILES)}).", status="computing", ready=False)
    result = cached_upcoming_predictions([], allow_background_refresh=True)

    assert result["ready"] is True
    assert result["cache_hit"] is True
    assert result["cache_target_mismatch"] is True
    assert result["requested_season"] == 2026
    assert result["requested_week"] == 3
    assert result["week"] == 2
    assert result["games"][0]["schedule"]["away_team"] == "PHI"
    assert result["refresh_scheduled"] is True
    assert result["progress"] == 57
    assert result["message"] == f"Scoring ATL at GB with market_blend (game 1/16, step 3/{16 * len(MODEL_PROFILES)})."
    assert scheduled == {"season": 2026, "week": 3}


def test_upcoming_refresh_already_running_reports_active_refresh(monkeypatch):
    monkeypatch.setattr("nfl_predictor._UPCOMING_REFRESH_RUNNING", True)

    assert _schedule_upcoming_prediction_refresh([], 2026, 3) is True


def test_upcoming_progress_does_not_roll_back_for_lower_computing_update(tmp_path, monkeypatch):
    cache_file = tmp_path / "nfl_upcoming_predictions.json"
    monkeypatch.setattr("nfl_predictor.upcoming_prediction_cache_path", lambda: str(cache_file))

    _set_upcoming_progress(42, "Scoring ATL at GB with baseline.", status="computing", ready=False)
    rolled_back = _set_upcoming_progress(10, "Loading the next scheduled games.", status="computing", ready=False)
    snapshot = nfl_predictor.upcoming_prediction_status_snapshot()

    assert rolled_back["progress"] == 42
    assert snapshot["progress"] == 42
    assert snapshot["message"] == "Scoring ATL at GB with baseline."


def test_upcoming_failed_progress_overrides_computing_update(tmp_path, monkeypatch):
    cache_file = tmp_path / "nfl_upcoming_predictions.json"
    monkeypatch.setattr("nfl_predictor.upcoming_prediction_cache_path", lambda: str(cache_file))

    _set_upcoming_progress(42, "Scoring ATL at GB with baseline.", status="computing", ready=False)
    failed = _set_upcoming_progress(0, "The forecast refresh failed.", status="failed", ready=False)

    assert failed["status"] == "failed"
    assert failed["progress"] == 0


def test_upcoming_status_marks_stale_computing_progress_failed(tmp_path, monkeypatch):
    cache_file = tmp_path / "nfl_upcoming_predictions.json"
    monkeypatch.setattr("nfl_predictor.upcoming_prediction_cache_path", lambda: str(cache_file))
    stale_time = "2026-09-28T18:00:00+00:00"
    progress_path = tmp_path / "nfl_upcoming_predictions.json.progress.json"
    progress_path.write_text(json.dumps({
        "status": "computing",
        "ready": False,
        "progress": 42,
        "message": "Scoring ATL at GB with baseline.",
        "updated_at": stale_time,
    }), encoding="utf-8")

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            value = datetime(2026, 9, 28, 18, 15, tzinfo=ZoneInfo("UTC"))
            return value if tz else value.replace(tzinfo=None)

    monkeypatch.setattr("nfl_predictor.datetime", FixedDateTime)

    snapshot = nfl_predictor.upcoming_prediction_status_snapshot()

    assert snapshot["status"] == "failed"
    assert "stalled" in snapshot["message"]


def test_upcoming_build_uses_current_season_training_by_default(monkeypatch):
    games = [
        {"season": 2025, "week": 1, "game_id": "old", "away_team": "A", "home_team": "B", "away_score": 10.0, "home_score": 14.0, "spread_line": -1.0, "total_line": 40.0, "actual_margin": 4.0, "actual_total": 24.0, "away_rest": 7.0, "home_rest": 7.0, "div_game": False, "roof": "", "temp": None, "wind": None},
        {"season": 2026, "week": 1, "game_id": "new", "away_team": "A", "home_team": "B", "away_score": 17.0, "home_score": 20.0, "spread_line": -2.0, "total_line": 42.0, "actual_margin": 3.0, "actual_total": 37.0, "away_rest": 7.0, "home_rest": 7.0, "div_game": False, "roof": "", "temp": None, "wind": None},
    ]
    upcoming = [{"game_id": "upcoming", "season": 2026, "week": 2, "away_team": "A", "home_team": "B", "spread_line": -2.0, "total_line": 42.0, "home_rest": 7.0, "away_rest": 7.0, "div_game": False, "roof": "", "temp": None, "wind": None}]
    trained_lengths = []

    class DummyModel:
        def predict(self, _game):
            return 1.0, 42.0

        def update(self, *_args):
            return None

    def fake_train(rows, model_profile="baseline"):
        trained_lengths.append((model_profile, len(rows), {row["season"] for row in rows}))
        return DummyModel()

    monkeypatch.delenv("NFL_UPCOMING_FULL_HISTORY", raising=False)
    monkeypatch.setattr("nfl_predictor.load_upcoming_games", lambda season=None, week=None: upcoming)
    monkeypatch.setattr("nfl_predictor._load_or_train_historical_model", lambda *_args, **_kwargs: pytest.fail("default upcoming rebuild should not use historical model cache"))
    monkeypatch.setattr("nfl_predictor.train_model", fake_train)
    monkeypatch.setattr("nfl_predictor.create_model", lambda profile: DummyModel())
    monkeypatch.setattr("nfl_predictor._write_upcoming_checkpoint", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("nfl_predictor._clear_upcoming_checkpoint", lambda: None)
    monkeypatch.setattr("nfl_predictor._set_upcoming_progress", lambda *args, **kwargs: {})
    monkeypatch.setattr("nfl_predictor.attach_model_signals", lambda payload: payload)
    monkeypatch.setattr("nfl_predictor.predict_upcoming_with_trained_model", lambda scheduled, model, trained_model: {"model": model, "pred_margin": 1.0, "pred_total": 42.0})

    nfl_predictor._build_upcoming_prediction_cache(games, 2026, 2)

    assert trained_lengths
    assert all(length == 1 and seasons == {2026} for _profile, length, seasons in trained_lengths)


def test_matchup_history_warmup_keeps_unavailable_model_rows(monkeypatch):
    games = [{
        "season": 2026,
        "week": 1,
        "gameday": "2026-09-13",
        "game_id": "missing-rsm",
        "away_team": "ATL",
        "home_team": "GB",
        "away_score": 17.0,
        "home_score": 20.0,
        "spread_line": -2.5,
        "total_line": 44.0,
        "actual_margin": 3.0,
        "actual_total": 37.0,
    }]

    class MissingSnapshotModel:
        def predict(self, _game):
            raise ValueError("RSM snapshot ratings are unavailable for one or both teams")

        def update(self, *_args):
            raise AssertionError("unavailable model rows should not update model state")

    monkeypatch.setattr("nfl_predictor.create_model", lambda _profile: MissingSnapshotModel())

    pairs = nfl_predictor._build_all_matchup_history(games, "rsm_plus")
    rows = pairs[nfl_predictor._history_pair_key("ATL", "GB")]

    assert len(rows) == 1
    assert rows[0]["model_available"] is False
    assert rows[0]["pred_margin"] is None
    assert rows[0]["spread_pick"] is None


def test_historical_model_cache_write_failure_returns_trained_model(tmp_path, monkeypatch):
    games = [{"season": 2026, "week": 1, "game_id": "new", "away_score": 17.0, "home_score": 20.0}]
    trained = object()
    monkeypatch.setattr("nfl_predictor._historical_model_cache_path", lambda profile, rows: str(tmp_path / "nfl_baseline_historical_model_test.pkl"))
    monkeypatch.setattr("nfl_predictor.train_model", lambda rows, profile: trained)

    def fail_write(_path, _model):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("nfl_predictor._write_model_cache", fail_write)

    assert nfl_predictor._load_or_train_historical_model(games, "baseline") is trained


def test_write_model_cache_cleans_temp_file_on_failure(tmp_path, monkeypatch):
    cache_path = tmp_path / "nfl_baseline_historical_model_test.pkl"

    def fail_dump(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("nfl_predictor.pickle.dump", fail_dump)

    with pytest.raises(OSError):
        nfl_predictor._write_model_cache(str(cache_path), object())

    assert not list(tmp_path.glob("*.tmp"))


def test_upcoming_cache_write_retries_after_pruning_generated_cache(tmp_path, monkeypatch):
    cache_path = tmp_path / "nfl_upcoming_predictions.json"
    attempts = []
    prunes = []

    def fake_write(path, payload):
        attempts.append((path, payload))
        if len(attempts) == 1:
            raise OSError(errno.ENOSPC, "No space left on device")

    def fake_prune(root, keep=24, protected_paths=()):
        prunes.append((root, keep, tuple(protected_paths)))
        return 1

    monkeypatch.setattr("nfl_predictor._write_json_cache", fake_write)
    monkeypatch.setattr("nfl_predictor._prune_generated_nfl_cache", fake_prune)

    nfl_predictor._write_upcoming_prediction_cache(str(cache_path), {"games": []})

    assert len(attempts) == 2
    assert prunes == [
        (str(tmp_path), 24, (str(cache_path),)),
        (str(tmp_path), 0, (str(cache_path),)),
    ]


def test_prune_generated_nfl_cache_preserves_protected_main_cache(tmp_path):
    protected = tmp_path / "nfl_upcoming_predictions.json"
    protected.write_text("{}", encoding="utf-8")
    generated = tmp_path / "nfl_history_all_baseline_deadbeef.json"
    generated.write_text("{}", encoding="utf-8")
    temporary = tmp_path / "nfl_upcoming_predictions.json.123.456.tmp"
    temporary.write_text("{}", encoding="utf-8")
    source_like = tmp_path / "nfl_games.csv"
    source_like.write_text("source", encoding="utf-8")

    removed = nfl_predictor._prune_generated_nfl_cache(str(tmp_path), keep=0, protected_paths=(str(protected),))

    assert removed == 2
    assert protected.exists()
    assert source_like.exists()
    assert not generated.exists()
    assert not temporary.exists()


def test_upcoming_refresh_can_be_scheduled_while_cache_lock_is_held(monkeypatch):
    monkeypatch.setattr("nfl_predictor._UPCOMING_REFRESH_RUNNING", False)
    started = {"value": False}

    class _NoopThread:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            started["value"] = True

    monkeypatch.setattr("nfl_predictor.threading.Thread", _NoopThread)
    with _UPCOMING_PREDICTION_LOCK:
        assert _schedule_upcoming_prediction_refresh([], 2026, 3) is True

    assert started["value"] is True
    monkeypatch.setattr("nfl_predictor._UPCOMING_REFRESH_RUNNING", False)


def test_public_upcoming_cache_miss_does_not_schedule_rebuild(tmp_path, monkeypatch):
    cache_file = tmp_path / "nfl_upcoming_predictions.json"
    monkeypatch.setattr("nfl_predictor.upcoming_prediction_cache_path", lambda: str(cache_file))
    monkeypatch.setattr("nfl_predictor._games_source_signature", lambda: "source")
    monkeypatch.setattr("nfl_predictor._availability_adjustments_signature", lambda: "availability")
    monkeypatch.setattr("nfl_predictor._UPCOMING_REFRESH_RUNNING", False)

    with monkeypatch.context() as nested:
        nested.setattr("nfl_predictor._schedule_upcoming_prediction_refresh", lambda *_args, **_kwargs: pytest.fail("public cache read should not schedule rebuild"))
        result = cached_upcoming_predictions([], season=2026, week=2, allow_background_refresh=False)

    assert result["ready"] is False
    assert result["refresh_scheduled"] is False
    assert "Admin refresh" in result["message"]


def test_current_nfl_schedule_week_does_not_advance_after_early_week_final():
    rows = list(csv.DictReader(io.StringIO(_schedule_csv([
        "2026_02_LAC_KC,2026,2,REG,LAC,KC,20,24,-3.0,47.5,2026-09-17,20:15,7,7,1,outdoors,,",
        "2026_02_DAL_NYG,2026,2,REG,DAL,NYG,,,,,2026-09-20,13:00,7,7,1,outdoors,,",
        "2026_03_SF_SEA,2026,3,REG,SF,SEA,,,,,2026-09-24,20:15,7,7,1,outdoors,,",
    ]))))
    now = datetime(2026, 9, 19, 10, 0, tzinfo=ZoneInfo("America/Phoenix"))

    assert current_nfl_schedule_week(rows, season=2026, now=now) == 2


def test_current_nfl_schedule_week_advances_on_tuesday_evening(monkeypatch):
    monkeypatch.delenv("NFL_WEEK_ROLLOVER_TIMEZONE", raising=False)
    monkeypatch.delenv("NFL_WEEK_ROLLOVER_HOUR", raising=False)
    rows = list(csv.DictReader(io.StringIO(_schedule_csv([
        "2026_02_DAL_NYG,2026,2,REG,DAL,NYG,,,,,2026-09-20,13:00,7,7,1,outdoors,,",
        "2026_03_SF_SEA,2026,3,REG,SF,SEA,,,,,2026-09-24,20:15,7,7,1,outdoors,,",
    ]))))
    before_rollover = datetime(2026, 9, 22, 20, 59, tzinfo=ZoneInfo("America/Los_Angeles"))
    after_rollover = datetime(2026, 9, 22, 21, 0, tzinfo=ZoneInfo("America/Los_Angeles"))

    assert current_nfl_schedule_week(rows, season=2026, now=before_rollover) == 2
    assert current_nfl_schedule_week(rows, season=2026, now=after_rollover) == 3


def test_refresh_upcoming_final_scores_updates_cache_without_changing_models(tmp_path, monkeypatch):
    cache_file = tmp_path / "nfl_upcoming_predictions.json"
    source_file = tmp_path / "nfl_games.csv"
    source_file.write_text(_schedule_csv([
        "2026_02_CAR_ATL,2026,2,REG,CAR,ATL,21,17,-2.5,43.5,2026-09-20,13:00,7,7,1,dome,,",
    ]), encoding="utf-8")
    cached_model = {"model": "baseline", "pred_margin": 1.5, "pred_total": 42.0}
    snapshot = {
        "generated_at": "2026-09-19T13:00:00+00:00",
        "prediction_schema_version": 5,
        "games_source_signature": "old-source",
        "availability_adjustments_signature": _availability_adjustments_signature(),
        "season": 2026,
        "week": 2,
        "models": list(MODEL_PROFILES),
        "games": [{
            "schedule": {
                "game_id": "2026_02_CAR_ATL",
                "season": 2026,
                "week": 2,
                "gameday": "2026-09-20",
                "gametime": "13:00",
                "away_team": "CAR",
                "home_team": "ATL",
                "away_score": None,
                "home_score": None,
                "is_completed": False,
                "spread_line": -2.5,
                "total_line": 43.5,
                "away_rest": 7.0,
                "home_rest": 7.0,
                "div_game": True,
                "roof": "dome",
                "temp": None,
                "wind": None,
            },
            "models": {model: dict(cached_model, model=model) for model in MODEL_PROFILES},
        }],
    }
    cache_file.write_text(json.dumps(snapshot), encoding="utf-8")

    monkeypatch.setattr("nfl_predictor.upcoming_prediction_cache_path", lambda: str(cache_file))
    monkeypatch.setattr("nfl_predictor.download_games", lambda *args, **kwargs: str(source_file))
    monkeypatch.setattr("nfl_predictor._games_source_signature", lambda: "new-source")

    result = refresh_upcoming_final_scores_in_cache()
    refreshed = json.loads(cache_file.read_text(encoding="utf-8"))
    schedule = refreshed["games"][0]["schedule"]

    assert result["success"] is True
    assert result["updated_games"] == 1
    assert result["requires_full_rebuild"] is False
    assert schedule["away_score"] == 21.0
    assert schedule["home_score"] == 17.0
    assert schedule["is_completed"] is True
    assert refreshed["games"][0]["models"]["baseline"] == cached_model
    assert refreshed["games_source_signature"] == "new-source"


def test_load_upcoming_games_uses_schedule_week_not_completed_week(tmp_path, monkeypatch):
    schedule_path = tmp_path / "nfl_games.csv"
    schedule_path.write_text(_schedule_csv([
        "2026_02_LAC_KC,2026,2,REG,LAC,KC,20,24,-3.0,47.5,2026-09-17,20:15,7,7,1,outdoors,,",
        "2026_02_DAL_NYG,2026,2,REG,DAL,NYG,,,-2.5,45.5,2026-09-20,13:00,7,7,1,outdoors,,",
        "2026_03_SF_SEA,2026,3,REG,SF,SEA,,,-1.5,44.0,2026-09-24,20:15,7,7,1,outdoors,,",
    ]), encoding="utf-8")
    now = datetime(2026, 9, 19, 10, 0, tzinfo=ZoneInfo("America/Phoenix"))

    monkeypatch.setattr("nfl_predictor.download_games", lambda *args, **kwargs: str(schedule_path))
    monkeypatch.setattr("nfl_predictor.datetime", _FixedDateTime(now))

    upcoming = load_upcoming_games()

    assert [game["game_id"] for game in upcoming] == ["2026_02_LAC_KC", "2026_02_DAL_NYG"]
    assert upcoming[0]["is_completed"] is True
    assert upcoming[1]["is_completed"] is False


def test_load_upcoming_games_keeps_entire_active_week_after_games_complete_until_rollover(tmp_path, monkeypatch):
    schedule_path = tmp_path / "nfl_games.csv"
    schedule_path.write_text(_schedule_csv([
        "2026_02_LAC_KC,2026,2,REG,LAC,KC,20,24,-3.0,47.5,2026-09-17,20:15,7,7,1,outdoors,,",
        "2026_02_DAL_NYG,2026,2,REG,DAL,NYG,17,21,-2.5,45.5,2026-09-20,13:00,7,7,1,outdoors,,",
        "2026_02_PHI_TEN,2026,2,REG,PHI,TEN,,,-7.0,39.5,2026-09-21,20:15,7,7,0,outdoors,,",
        "2026_03_SF_SEA,2026,3,REG,SF,SEA,,,-1.5,44.0,2026-09-24,20:15,7,7,1,outdoors,,",
    ]), encoding="utf-8")
    now = datetime(2026, 9, 21, 9, 0, tzinfo=ZoneInfo("America/Phoenix"))

    monkeypatch.setattr("nfl_predictor.download_games", lambda *args, **kwargs: str(schedule_path))
    monkeypatch.setattr("nfl_predictor.datetime", _FixedDateTime(now))

    upcoming = load_upcoming_games()

    assert [game["game_id"] for game in upcoming] == ["2026_02_LAC_KC", "2026_02_DAL_NYG", "2026_02_PHI_TEN"]
    assert [game["is_completed"] for game in upcoming] == [True, True, False]


def test_find_upcoming_scheduled_match_returns_exact_scheduled_game(tmp_path, monkeypatch):
    schedule_path = tmp_path / "nfl_games.csv"
    schedule_path.write_text(_schedule_csv([
        "2026_02_CAR_ATL,2026,2,REG,CAR,ATL,,,-2.5,43.5,2026-09-20,13:00,7,7,1,dome,,",
        "2026_02_DAL_NYG,2026,2,REG,DAL,NYG,,,-2.5,45.5,2026-09-20,13:00,7,7,1,outdoors,,",
    ]), encoding="utf-8")
    now = datetime(2026, 9, 20, 8, 0, tzinfo=ZoneInfo("America/Phoenix"))

    monkeypatch.setattr("nfl_predictor.download_games", lambda *args, **kwargs: str(schedule_path))
    monkeypatch.setattr("nfl_predictor.datetime", _FixedDateTime(now))

    scheduled = find_upcoming_scheduled_match("CAR", "ATL")

    assert scheduled["game_id"] == "2026_02_CAR_ATL"
    assert scheduled["spread_line"] == -2.5
    assert find_upcoming_scheduled_match("ATL", "CAR") is None


def _game(season, away_team, home_team):
    return {
        "season": season,
        "away_team": away_team,
        "home_team": home_team,
    }


def _graded_game(season=2025, away_team="KC", home_team="PHI"):
    return {
        **_game(season, away_team, home_team),
        "week": 1,
        "away_score": 20.0,
        "home_score": 24.0,
        "actual_margin": 4.0,
        "actual_total": 44.0,
        "spread_line": 3.0,
        "total_line": 47.0,
        "away_rest": 7.0,
        "home_rest": 7.0,
        "div_game": False,
        "roof": "outdoors",
        "temp": 65.0,
        "wind": 5.0,
    }


def _history_game(game_id, season, week, away_team, home_team, away_score, home_score, spread_line=-3.0, total_line=44.5):
    actual_margin = float(home_score - away_score)
    actual_total = float(home_score + away_score)
    return {
        "game_id": game_id,
        "season": season,
        "week": week,
        "gameday": f"{season}-09-{week + 7:02d}",
        "away_team": away_team,
        "home_team": home_team,
        "away_score": float(away_score),
        "home_score": float(home_score),
        "actual_margin": actual_margin,
        "actual_total": actual_total,
        "spread_line": float(spread_line),
        "total_line": float(total_line),
        "away_rest": 7.0,
        "home_rest": 7.0,
        "div_game": False,
        "roof": "outdoors",
        "temp": 65.0,
        "wind": 5.0,
    }


def test_current_teams_retain_previous_season_during_partial_opening_week():
    games = [
        _game(2025, "ARI", "ATL"),
        _game(2025, "BUF", "CAR"),
        _game(2026, "NE", "SEA"),
    ]

    assert list_teams(games, current_only=True) == [
        "ARI",
        "ATL",
        "BUF",
        "CAR",
        "NE",
        "SEA",
    ]


def test_current_teams_use_latest_season_once_its_team_set_is_complete():
    games = [
        _game(2025, "OAK", "SD"),
        _game(2026, "LV", "LAC"),
    ]

    assert list_teams(games, current_only=True) == ["LAC", "LV"]


def test_market_blend_shrinks_baseline_projection_toward_market():
    model = MarketBlendNFLModel(model_weight=0.5)
    margin, total = model.predict(_graded_game())

    assert margin == pytest.approx(2.3)
    assert total == pytest.approx(45.5)


def test_matchup_api_uses_conventional_negative_home_favorite_line():
    prediction = predict_matchup(
        [_graded_game()],
        away_team="KC",
        home_team="PHI",
        spread_line=-3.0,
        model_profile="baseline",
    )

    assert prediction["spread_line"] == -3.0
    assert prediction["market_margin"] == 3.0
    assert prediction["spread_edge"] == pytest.approx(prediction["pred_margin"] - 3.0)


def test_upcoming_market_blend_converts_nflverse_home_margin_before_prediction():
    games = [_graded_game()]
    prediction = predict_matchup(
        games,
        away_team="KC",
        home_team="PHI",
        spread_line=-3.0,
        model_profile="market_blend",
    )

    assert prediction["market_margin"] == 3.0
    baseline = predict_matchup(
        games,
        away_team="KC",
        home_team="PHI",
        spread_line=-3.0,
        model_profile="baseline",
    )
    assert prediction["pred_margin"] == pytest.approx((baseline["pred_margin"] + prediction["market_margin"]) / 2)


def test_mean_reversion_early_season_low_sample_is_stable_and_market_independent():
    games = [
        _history_game("2024_01_MIN_CHI", 2024, 1, "MIN", "CHI", 21, 20, spread_line=1.5, total_line=42.0),
        _history_game("2024_02_CHI_MIN", 2024, 2, "CHI", "MIN", 17, 24, spread_line=-3.0, total_line=43.0),
        _history_game("2025_01_MIN_CHI", 2025, 1, "MIN", "CHI", 20, 19, spread_line=1.0, total_line=41.5),
        _history_game("2025_02_CHI_MIN", 2025, 2, "CHI", "MIN", 16, 23, spread_line=-2.5, total_line=42.5),
        _history_game("2026_01_MIN_GB", 2026, 1, "MIN", "GB", 70, 63, spread_line=-3.0, total_line=47.5),
        _history_game("2026_01_DET_CHI", 2026, 1, "DET", "CHI", 65, 70, spread_line=2.5, total_line=48.5),
    ]

    favorite_home = predict_matchup(
        games,
        away_team="MIN",
        home_team="CHI",
        spread_line=-2.5,
        total_line=48.5,
        model_profile="mean_reversion",
    )
    different_market = predict_matchup(
        games,
        away_team="MIN",
        home_team="CHI",
        spread_line=7.5,
        total_line=35.5,
        model_profile="mean_reversion",
    )

    assert favorite_home["model"] == "mean_reversion"
    assert favorite_home["pred_total"] < 70.0
    assert 30.0 <= favorite_home["pred_total"] <= 62.0
    assert favorite_home["pred_margin"] == pytest.approx(different_market["pred_margin"])
    assert favorite_home["pred_total"] == pytest.approx(different_market["pred_total"])


def test_mean_reversion_current_season_weight_increases_later_in_season():
    games = [
        _history_game("2024_01_MIN_CHI", 2024, 1, "MIN", "CHI", 20, 20),
        _history_game("2024_02_CHI_MIN", 2024, 2, "CHI", "MIN", 20, 20),
        _history_game("2025_01_MIN_CHI", 2025, 1, "MIN", "CHI", 20, 20),
        _history_game("2025_02_CHI_MIN", 2025, 2, "CHI", "MIN", 20, 20),
        _history_game("2026_01_MIN_GB", 2026, 1, "MIN", "GB", 50, 20),
        _history_game("2026_02_MIN_DET", 2026, 2, "MIN", "DET", 50, 20),
        _history_game("2026_03_MIN_BAL", 2026, 3, "MIN", "BAL", 50, 20),
        _history_game("2026_04_MIN_SEA", 2026, 4, "MIN", "SEA", 50, 20),
    ]
    model = train_model(games, "mean_reversion")

    early_margin, early_total = model.predict({
        "season": 2026, "week": 2, "away_team": "MIN", "home_team": "CHI",
    })
    late_margin, late_total = model.predict({
        "season": 2026, "week": 10, "away_team": "MIN", "home_team": "CHI",
    })

    assert late_total > early_total
    assert late_margin < early_margin


def test_mean_reversion_spread_and_total_sign_conventions():
    games = [
        _history_game("2024_01_KC_PHI", 2024, 1, "KC", "PHI", 21, 24),
        _history_game("2025_01_KC_PHI", 2025, 1, "KC", "PHI", 20, 24),
        _history_game("2026_01_KC_BUF", 2026, 1, "KC", "BUF", 27, 20),
        _history_game("2026_01_DAL_PHI", 2026, 1, "DAL", "PHI", 17, 24),
    ]

    prediction = predict_matchup(
        games,
        away_team="KC",
        home_team="PHI",
        spread_line=-3.0,
        total_line=47.5,
        model_profile="mean_reversion",
    )

    assert prediction["market_margin"] == 3.0
    assert prediction["spread_edge"] == pytest.approx(prediction["pred_margin"] - 3.0)
    assert prediction["total_edge"] == pytest.approx(prediction["pred_total"] - 47.5)


def test_current_season_matrix_profile_is_public_and_supports_standard_contract():
    assert "current_season_matrix" in MODEL_PROFILES
    assert nfl_predictor.MODEL_SIGNAL_STATUSES["current_season_matrix"] == "Experimental"
    assert nfl_predictor.model_supports_totals("current_season_matrix")

    games = [
        _history_game("2025_01_AAA_BBB", 2025, 1, "AAA", "BBB", 20, 24, spread_line=2.0, total_line=44.0),
        _history_game("2026_01_AAA_CCC", 2026, 1, "AAA", "CCC", 28, 17, spread_line=-1.0, total_line=43.0),
        _history_game("2026_01_BBB_DDD", 2026, 1, "BBB", "DDD", 14, 30, spread_line=1.0, total_line=44.0),
    ]

    prediction = predict_matchup(
        games,
        away_team="AAA",
        home_team="BBB",
        spread_line=-3.0,
        total_line=45.5,
        model_profile="current_season_matrix",
    )

    for key in ("pred_margin", "pred_total", "spread_edge", "spread_pick", "total_edge", "total_pick", "eligible"):
        assert key in prediction
    assert prediction["model"] == "current_season_matrix"
    assert prediction["market_margin"] == 3.0
    assert prediction["spread_edge"] == pytest.approx(prediction["pred_margin"] - 3.0)
    assert prediction["total_edge"] == pytest.approx(prediction["pred_total"] - 45.5)
    assert prediction["model_notes"]


def test_current_season_matrix_matchup_uses_bounded_training_window(monkeypatch):
    games = [
        _history_game("2019_01_CLE_PIT", 2019, 1, "CLE", "PIT", 3, 45, spread_line=-2.5, total_line=38.5),
        _history_game("2021_01_CLE_BAL", 2021, 1, "CLE", "BAL", 21, 17, spread_line=3.0, total_line=43.0),
        _history_game("2022_01_PIT_CIN", 2022, 1, "PIT", "CIN", 20, 24, spread_line=2.0, total_line=42.0),
        _history_game("2026_01_CLE_BAL", 2026, 1, "CLE", "BAL", 28, 20, spread_line=1.5, total_line=41.0),
        _history_game("2026_01_PIT_CIN", 2026, 1, "PIT", "CIN", 17, 14, spread_line=2.5, total_line=39.5),
    ]
    captured = {}
    real_train_model = nfl_predictor.train_model

    def capture_training(training_games, model_profile="baseline"):
        if model_profile == "current_season_matrix":
            captured["seasons"] = sorted({game["season"] for game in training_games})
        return real_train_model(training_games, model_profile)

    monkeypatch.setattr(nfl_predictor, "train_model", capture_training)

    prediction = nfl_predictor.predict_matchup(
        games,
        away_team="CLE",
        home_team="PIT",
        spread_line=-2.5,
        total_line=38.5,
        model_profile="current_season_matrix",
    )

    assert captured["seasons"] == [2021, 2022, 2026]
    assert prediction["model"] == "current_season_matrix"
    assert prediction["market_margin"] == 2.5
    assert prediction["spread_edge"] == pytest.approx(prediction["pred_margin"] - 2.5)
    assert prediction["total_edge"] == pytest.approx(prediction["pred_total"] - 38.5)
    assert prediction["model_notes"]


def test_current_season_matrix_records_and_opponents_shape_strength():
    games = [
        _history_game("2025_01_STR_AVG", 2025, 1, "STR", "AVG", 20, 24, spread_line=2.0, total_line=44.0),
        _history_game("2026_01_BAD_WIN", 2026, 1, "BAD", "WIN", 10, 31, spread_line=6.0, total_line=42.0),
        _history_game("2026_01_LOW_LOS", 2026, 1, "LOW", "LOS", 7, 27, spread_line=3.0, total_line=41.0),
        _history_game("2026_02_WIN_LOW", 2026, 2, "WIN", "LOW", 35, 14, spread_line=-7.0, total_line=43.0),
        _history_game("2026_02_BAD_LOS", 2026, 2, "BAD", "LOS", 13, 28, spread_line=5.5, total_line=42.0),
        _history_game("2026_03_LOS_WIN", 2026, 3, "LOS", "WIN", 17, 34, spread_line=8.0, total_line=44.0),
        _history_game("2026_03_BAD_LOW", 2026, 3, "BAD", "LOW", 10, 24, spread_line=4.0, total_line=40.0),
        _history_game("2026_01_AAA_STR", 2026, 1, "AAA", "STR", 21, 20, spread_line=3.0, total_line=44.0),
        _history_game("2026_01_BBB_LOW", 2026, 1, "BBB", "LOW", 31, 30, spread_line=0.0, total_line=45.0),
        _history_game("2026_02_WIN_AAA", 2026, 2, "WIN", "AAA", 27, 24, spread_line=6.0, total_line=45.0),
        _history_game("2026_02_BBB_LOS", 2026, 2, "BBB", "LOS", 20, 21, spread_line=-2.0, total_line=44.0),
    ]
    model = train_model(games, "current_season_matrix")

    assert model.team("WIN").margin_rating > model.team("BAD").margin_rating
    assert model.team("AAA").margin_rating > model.team("BBB").margin_rating


def test_current_season_matrix_close_losses_to_strong_teams_rate_above_bad_losses():
    games = [
        _history_game("2025_01_STR_AVG", 2025, 1, "STR", "AVG", 14, 35, spread_line=7.0, total_line=44.0),
        _history_game("2026_01_AVG_STR", 2026, 1, "AVG", "STR", 14, 34, spread_line=9.0, total_line=44.0),
        _history_game("2026_01_WEAK_BAD", 2026, 1, "WEAK", "BAD", 35, 10, spread_line=0.0, total_line=42.0),
        _history_game("2026_02_CLOSE_STR", 2026, 2, "CLOSE", "STR", 27, 28, spread_line=10.0, total_line=46.0),
        _history_game("2026_02_WEAK_BLOW", 2026, 2, "WEAK", "BLOW", 31, 7, spread_line=1.0, total_line=42.0),
    ]
    model = train_model(games, "current_season_matrix")

    assert model.team("CLOSE").margin_rating > model.team("BLOW").margin_rating


def test_current_season_matrix_market_lines_influence_but_do_not_determine_predictions():
    games = [
        _history_game("2026_01_KC_BUF", 2026, 1, "KC", "BUF", 24, 27, spread_line=2.5, total_line=47.0),
        _history_game("2026_01_PHI_DAL", 2026, 1, "PHI", "DAL", 30, 20, spread_line=-1.5, total_line=45.0),
        _history_game("2026_02_BUF_DAL", 2026, 2, "BUF", "DAL", 28, 17, spread_line=-3.5, total_line=46.0),
        _history_game("2026_02_KC_PHI", 2026, 2, "KC", "PHI", 20, 24, spread_line=2.0, total_line=48.0),
    ]
    model = train_model(games, "current_season_matrix")
    pickem_margin, pickem_total = model.predict({"season": 2026, "week": 3, "away_team": "KC", "home_team": "BUF", "spread_line": 0.0, "total_line": 44.0})
    market_margin, market_total = model.predict({"season": 2026, "week": 3, "away_team": "KC", "home_team": "BUF", "spread_line": 10.0, "total_line": 55.0})

    assert market_margin != pytest.approx(pickem_margin)
    assert market_total != pytest.approx(pickem_total)
    assert market_margin != pytest.approx(10.0)
    assert market_total != pytest.approx(55.0)


def test_current_season_matrix_converges_or_respects_iteration_limit_and_week_one_prior():
    model = nfl_predictor.create_model("current_season_matrix")
    week_one_margin, week_one_total = model.predict({
        "season": 2026,
        "week": 1,
        "away_team": "ARI",
        "home_team": "SEA",
        "spread_line": 2.5,
        "total_line": 44.0,
    })

    assert isinstance(week_one_margin, float)
    assert 30.0 <= week_one_total <= 62.0
    assert model.last_iterations == 0

    for game in [
        _history_game("2026_01_ARI_SEA", 2026, 1, "ARI", "SEA", 20, 24, spread_line=2.5, total_line=44.0),
        _history_game("2026_01_LA_SF", 2026, 1, "LA", "SF", 17, 27, spread_line=4.0, total_line=43.0),
    ]:
        pred_margin, pred_total = model.predict(game)
        model.update(game, pred_margin, pred_total)

    assert model.last_iterations <= model.max_iterations
    assert model.last_converged or model.last_iterations == model.max_iterations


def test_current_season_matrix_chronological_prediction_does_not_use_future_games():
    past = [
        _history_game("2026_01_KC_BUF", 2026, 1, "KC", "BUF", 20, 24, spread_line=3.0, total_line=45.0),
    ]
    future = _history_game("2026_03_KC_BUF", 2026, 3, "KC", "BUF", 49, 10, spread_line=-1.0, total_line=47.0)
    target = {"season": 2026, "week": 2, "away_team": "KC", "home_team": "BUF", "spread_line": 3.0, "total_line": 45.0}
    chronological = train_model(past, "current_season_matrix")
    baseline_margin, baseline_total = chronological.predict(target)

    leaked = train_model(past + [future], "current_season_matrix")
    leaked_margin, leaked_total = leaked.predict(target)

    assert leaked_margin != pytest.approx(baseline_margin)
    assert leaked_total != pytest.approx(baseline_total)


def test_current_season_matrix_dashboard_uses_cs_matrix_state():
    games = [
        _history_game("2025_01_AAA_BBB", 2025, 1, "AAA", "BBB", 17, 24, spread_line=3.0, total_line=42.0),
        _history_game("2025_01_CCC_DDD", 2025, 1, "CCC", "DDD", 28, 14, spread_line=-1.0, total_line=44.0),
        _history_game("2026_01_AAA_CCC", 2026, 1, "AAA", "CCC", 31, 17, spread_line=-2.0, total_line=45.0),
        _history_game("2026_01_BBB_DDD", 2026, 1, "BBB", "DDD", 13, 27, spread_line=2.5, total_line=43.0),
        _history_game("2026_02_CCC_BBB", 2026, 2, "CCC", "BBB", 20, 23, spread_line=1.5, total_line=44.0),
        _history_game("2026_02_DDD_AAA", 2026, 2, "DDD", "AAA", 10, 28, spread_line=4.5, total_line=42.0),
    ]

    snapshot = nfl_predictor.dashboard_snapshot(games, model_profile="current_season_matrix")

    assert snapshot["model"] == "current_season_matrix"
    assert snapshot["league"]["team_count"] == 4
    assert snapshot["teams"]
    assert snapshot["top_teams"][0]["rank"] == 1
    assert any("CS Matrix" in note for note in snapshot["mode_notes"])
    assert all(team["games"] >= 1 for team in snapshot["teams"])


def test_current_season_matrix_backtest_uses_fast_season_records():
    games = [
        _history_game("2024_01_AAA_BBB", 2024, 1, "AAA", "BBB", 17, 24, spread_line=3.0, total_line=42.0),
        _history_game("2024_01_CCC_DDD", 2024, 1, "CCC", "DDD", 28, 14, spread_line=-1.0, total_line=44.0),
        _history_game("2025_01_AAA_CCC", 2025, 1, "AAA", "CCC", 31, 17, spread_line=-2.0, total_line=45.0),
        _history_game("2025_01_BBB_DDD", 2025, 1, "BBB", "DDD", 13, 27, spread_line=2.5, total_line=43.0),
        _history_game("2026_01_CCC_BBB", 2026, 1, "CCC", "BBB", 20, 23, spread_line=1.5, total_line=44.0),
        _history_game("2026_01_DDD_AAA", 2026, 1, "DDD", "AAA", 10, 28, spread_line=4.5, total_line=42.0),
    ]

    summary, records = run_backtest(games, seasons_to_test=2, model_profile="current_season_matrix")

    assert summary["games"] == 4
    assert {row["model"] for row in records} == {"current_season_matrix"}
    assert all("spread_edge" in row and "total_edge" in row for row in records)


def test_current_season_matrix_matchup_history_returns_model_rows():
    games = [
        _history_game("2024_01_AAA_BBB", 2024, 1, "AAA", "BBB", 17, 24, spread_line=3.0, total_line=42.0),
        _history_game("2025_01_AAA_CCC", 2025, 1, "AAA", "CCC", 31, 17, spread_line=-2.0, total_line=45.0),
        _history_game("2025_01_BBB_DDD", 2025, 1, "BBB", "DDD", 13, 27, spread_line=2.5, total_line=43.0),
        _history_game("2026_01_BBB_AAA", 2026, 1, "BBB", "AAA", 20, 23, spread_line=-1.5, total_line=44.0),
    ]

    rows = nfl_predictor.matchup_history(games, "AAA", "BBB", "current_season_matrix")

    assert [row["season"] for row in rows] == [2024, 2026]
    assert all(row["model"] == "current_season_matrix" for row in rows)
    assert all(row["selected_home_spread"] is not None for row in rows)
    assert all(row["model_available"] for row in rows)


def test_upcoming_availability_adjustment_applies_team_downgrade_after_prediction():
    prediction = {
        "model": "baseline",
        "pred_margin": 5.0,
        "pred_total": 45.0,
        "market_margin": -2.5,
        "total_line": 43.5,
        "eligible": True,
        "spread_threshold": 6.0,
        "total_threshold": 1.5,
        "model_notes": [],
    }
    scheduled = {"season": 2026, "week": 2, "game_id": "2026_02_CAR_ATL", "away_team": "CAR", "home_team": "ATL"}
    adjustments = [{
        "season": 2026,
        "week": 2,
        "game_id": "2026_02_CAR_ATL",
        "team": "ATL",
        "margin_delta": -4.0,
        "total_delta": -2.5,
        "label": "ATL QB downgrade",
        "source": "unit-test",
    }]

    adjusted = apply_upcoming_availability_adjustments(prediction, scheduled, adjustments)

    assert adjusted["pred_margin"] == pytest.approx(1.0)
    assert adjusted["pred_total"] == pytest.approx(42.5)
    assert adjusted["spread_edge"] == pytest.approx(3.5)
    assert adjusted["total_edge"] == pytest.approx(-1.0)
    assert adjusted["spread_pick"] is None
    assert adjusted["total_pick"] is None
    assert adjusted["winner_pick"] == "home"
    assert adjusted["raw_pred_margin_before_availability"] == 5.0
    assert adjusted["availability_adjusted"] is True
    assert adjusted["availability_adjustments"][0]["team"] == "ATL"


def test_rsm_roster_context_overlay_applies_only_to_rsm_family():
    scheduled = {"away_team": "GB", "home_team": "TB", "spread_line": 2.5, "total_line": 43.5}
    roster_context = {
        "events": [{
            "event_type": "QB1_OUT",
            "team": "TB",
            "player": "Baker Mayfield",
            "position": "QB",
            "source_type": "official_injury_report",
            "confidence": "high",
        }]
    }
    rsm_prediction = {
        "model": "rsm_stage7c",
        "pred_margin": 2.0,
        "pred_total": 43.0,
        "market_margin": 2.5,
        "total_line": 43.5,
        "spread_threshold": 0.0,
        "total_threshold": 999.0,
        "model_notes": [],
    }
    market_prediction = dict(rsm_prediction, model="market_blend")

    adjusted = apply_rsm_roster_context_overlay(rsm_prediction, scheduled, roster_context)
    unchanged = apply_rsm_roster_context_overlay(market_prediction, scheduled, roster_context)

    assert adjusted["rsm_roster_overlay_applied"] is True
    assert adjusted["rsm_roster_margin_delta"] == pytest.approx(-4.0)
    assert adjusted["rsm_roster_total_delta"] == pytest.approx(-1.5)
    assert adjusted["pred_margin"] == pytest.approx(-2.0)
    assert adjusted["pred_total"] == pytest.approx(41.5)
    assert adjusted["spread_edge"] == pytest.approx(-4.5)
    assert adjusted["spread_pick"] == "away"
    assert adjusted["total_pick"] == "under"
    assert adjusted["lineup_confidence"] == "MEDIUM"
    assert unchanged == market_prediction


def test_rsm_roster_context_overlay_matches_alias_team_codes():
    scheduled = {"away_team": "SEA", "home_team": "LAR"}
    roster_context = {
        "events": [{
            "event_type": "QB1_OUT",
            "team": "LA",
            "player": "Starter",
            "position": "QB",
            "source_type": "official_injury_report",
            "confidence": "high",
        }],
    }
    prediction = {
        "model": "rsm_stage7c",
        "pred_margin": 3.0,
        "pred_total": 44.0,
        "market_margin": 2.5,
        "total_line": 43.5,
        "spread_threshold": 0.0,
        "total_threshold": 999.0,
        "model_notes": [],
    }

    adjusted = apply_rsm_roster_context_overlay(prediction, scheduled, roster_context)

    assert adjusted["rsm_roster_overlay_applied"] is True
    assert adjusted["pred_margin"] == pytest.approx(-1.0)


def test_upcoming_availability_adjustment_preserves_market_favorite_sign_convention():
    prediction = {
        "model": "mean_reversion",
        "pred_margin": 4.5,
        "pred_total": 49.5,
        "market_margin": -2.5,
        "total_line": 43.5,
        "eligible": True,
        "spread_threshold": 4.0,
        "total_threshold": 2.0,
        "model_notes": [],
    }
    scheduled = {"season": 2026, "week": 2, "game_id": "2026_02_CAR_ATL", "away_team": "CAR", "home_team": "ATL"}
    adjusted = apply_upcoming_availability_adjustments(prediction, scheduled, [{
        "season": 2026, "week": 2, "game_id": "2026_02_CAR_ATL", "team": "ATL",
        "margin_delta": -4.0, "total_delta": -2.5, "label": "ATL QB downgrade", "source": "unit-test",
    }])

    assert adjusted["market_margin"] == -2.5
    assert adjusted["pred_margin"] == pytest.approx(0.5)
    assert adjusted["spread_edge"] == pytest.approx(3.0)
    assert adjusted["spread_pick"] is None


def test_rothstein_upcoming_low_sample_total_is_stabilized():
    games = [
        _history_game("2026_01_MIN_GB", 2026, 1, "MIN", "GB", 60, 50, spread_line=-3.0, total_line=47.5),
        _history_game("2026_01_DET_CHI", 2026, 1, "DET", "CHI", 55, 60, spread_line=2.5, total_line=48.5),
    ]
    trained = train_model(games, "rothstein")

    raw = predict_matchup(
        games,
        away_team="MIN",
        home_team="CHI",
        spread_line=-2.5,
        total_line=48.5,
        model_profile="rothstein",
        trained_model=trained,
    )
    upcoming = predict_matchup(
        games,
        away_team="MIN",
        home_team="CHI",
        spread_line=-2.5,
        total_line=48.5,
        model_profile="rothstein",
        trained_model=trained,
        upcoming_context=True,
    )

    assert raw["pred_total"] > 70.0
    assert upcoming["pred_total"] <= 60.0
    assert upcoming["pred_total"] == pytest.approx(48.5)
    assert upcoming["raw_pred_total"] == pytest.approx(raw["pred_total"])
    assert upcoming["upcoming_stabilized"] is True
    assert upcoming["data_confidence"] == "LOW"


def test_rothstein_upcoming_spread_sign_convention_after_stabilization():
    games = [
        _history_game("2026_01_MIN_GB", 2026, 1, "MIN", "GB", 60, 50, spread_line=-3.0, total_line=47.5),
        _history_game("2026_01_DET_CHI", 2026, 1, "DET", "CHI", 55, 60, spread_line=2.5, total_line=48.5),
    ]
    trained = train_model(games, "rothstein")

    prediction = predict_matchup(
        games,
        away_team="MIN",
        home_team="CHI",
        spread_line=-2.5,
        total_line=48.5,
        model_profile="rothstein",
        trained_model=trained,
        upcoming_context=True,
    )

    assert prediction["spread_line"] == -2.5
    assert prediction["market_margin"] == 2.5
    assert prediction["pred_margin"] == pytest.approx(2.5)
    assert prediction["spread_edge"] == pytest.approx(0.0)
    assert prediction["spread_pick"] is None
    assert prediction["total_edge"] == pytest.approx(0.0)
    assert prediction["total_pick"] is None


def test_manual_matchup_can_apply_upcoming_rothstein_context_and_availability():
    games = [
        _history_game("2026_01_CAR_TB", 2026, 1, "CAR", "TB", 20, 17, spread_line=-1.5, total_line=43.5),
        _history_game("2026_01_NO_ATL", 2026, 1, "NO", "ATL", 17, 35, spread_line=2.5, total_line=44.5),
    ]
    scheduled = {"season": 2026, "week": 2, "game_id": "2026_02_CAR_ATL", "away_team": "CAR", "home_team": "ATL"}

    raw = predict_matchup(
        games,
        away_team="CAR",
        home_team="ATL",
        spread_line=2.5,
        total_line=43.5,
        model_profile="rothstein",
    )
    upcoming = predict_matchup(
        games,
        away_team="CAR",
        home_team="ATL",
        spread_line=2.5,
        total_line=43.5,
        model_profile="rothstein",
        upcoming_context=True,
    )
    adjusted = apply_upcoming_availability_adjustments(upcoming, scheduled, [{
        "season": 2026, "week": 2, "game_id": "2026_02_CAR_ATL", "team": "ATL",
        "margin_delta": -4.0, "total_delta": -2.5, "label": "ATL QB downgrade", "source": "unit-test",
    }])

    assert raw["pred_margin"] == pytest.approx(7.5)
    assert raw["pred_total"] == pytest.approx(44.5)
    assert upcoming["pred_margin"] == pytest.approx(-2.5)
    assert adjusted["pred_margin"] == pytest.approx(-6.5)
    assert adjusted["pred_total"] == pytest.approx(41.0)
    assert adjusted["availability_adjusted"] is True
    assert adjusted["winner_pick"] == "away"


def test_rothstein_plus_upcoming_low_confidence_is_visibly_ineligible():
    games = [
        _history_game("2026_01_MIN_GB", 2026, 1, "MIN", "GB", 60, 50, spread_line=-3.0, total_line=47.5),
        _history_game("2026_01_DET_CHI", 2026, 1, "DET", "CHI", 55, 60, spread_line=2.5, total_line=48.5),
    ]
    trained = train_model(games, "rothstein_plus")

    prediction = predict_matchup(
        games,
        away_team="MIN",
        home_team="CHI",
        spread_line=-2.5,
        total_line=48.5,
        model_profile="rothstein_plus",
        trained_model=trained,
        upcoming_context=True,
    )

    assert prediction["eligible"] is False
    assert prediction["display_suppressed"] is True
    assert prediction["spread_pick"] is None
    assert prediction["total_pick"] is None
    assert "hidden" in " ".join(prediction["model_notes"])


def test_rothstein_plus_upcoming_medium_confidence_is_visible_but_signal_filtered():
    games = [
        _history_game("2026_01_MIN_CHI", 2026, 1, "MIN", "CHI", 24, 20),
        _history_game("2026_01_GB_DET", 2026, 1, "GB", "DET", 17, 27),
        _history_game("2026_02_MIN_GB", 2026, 2, "MIN", "GB", 21, 14),
        _history_game("2026_02_CHI_DET", 2026, 2, "CHI", "DET", 13, 24),
        _history_game("2026_03_DET_MIN", 2026, 3, "DET", "MIN", 20, 23),
        _history_game("2026_03_CHI_GB", 2026, 3, "CHI", "GB", 16, 19),
        _history_game("2026_04_GB_MIN", 2026, 4, "GB", "MIN", 22, 28),
        _history_game("2026_04_DET_CHI", 2026, 4, "DET", "CHI", 31, 21),
    ]
    trained = train_model(games, "rothstein_plus")

    prediction = predict_matchup(
        games,
        away_team="MIN",
        home_team="CHI",
        spread_line=-2.5,
        total_line=48.5,
        model_profile="rothstein_plus",
        trained_model=trained,
        upcoming_context=True,
    )

    assert prediction["data_confidence"] == "MEDIUM"
    assert prediction["eligible"] is False
    assert prediction.get("display_suppressed") is not True
    assert prediction["pred_margin"] is not None
    assert "projection is active" in " ".join(prediction["model_notes"])


def test_upcoming_context_does_not_change_non_rothstein_models():
    games = [_graded_game(2025, "KC", "PHI"), _graded_game(2026, "KC", "PHI")]

    for model_profile in ("baseline", "enhanced", "market_blend", "rsm_stage7c"):
        normal = predict_matchup(
            games,
            away_team="KC",
            home_team="PHI",
            spread_line=-3.0,
            total_line=47.5,
            model_profile=model_profile,
        )
        upcoming = predict_matchup(
            games,
            away_team="KC",
            home_team="PHI",
            spread_line=-3.0,
            total_line=47.5,
            model_profile=model_profile,
            upcoming_context=True,
        )
        for key in ("pred_margin", "pred_total", "spread_edge", "total_edge", "spread_pick", "total_pick", "eligible"):
            assert upcoming[key] == normal[key]


def test_rsm_profile_maps_frozen_margin_to_experimental_winner_and_ats_projection():
    assert "rsm_stage7c" in MODEL_PROFILES
    games = [
        _graded_game(2025, "KC", "PHI"),
        _graded_game(2026, "KC", "PHI"),
    ]

    prediction = predict_matchup(
        games,
        away_team="KC",
        home_team="PHI",
        spread_line=-3.0,
        model_profile="rsm_stage7c",
        market_source="manual_test_source",
        market_observed_at="2026-09-13T12:00:00Z",
    )

    assert prediction["model"] == "rsm_stage7c"
    assert prediction["pred_total"] is not None
    assert prediction["total_pick"] in {"over", "under", None}
    assert prediction["total_line"] is None
    assert prediction["market_margin"] == 3.0
    assert prediction["spread_edge"] == pytest.approx(prediction["pred_margin"] - 3.0)
    assert prediction["spread_threshold"] == 0.0
    assert prediction["winner_pick"] == ("home" if prediction["pred_margin"] > 0 else "away")
    assert prediction["spread_pick"] == ("home" if prediction["spread_edge"] > 0 else "away")
    assert prediction["market_source"] == "manual_test_source"
    assert prediction["market_observed_at"] == "2026-09-13T12:00:00Z"
    assert prediction["lineup_confidence"] == "LOW"
    assert prediction["total_model_version"] == "RSM-v2 Stage7B Total diagnostic (experimental)"
    assert prediction["model_notes"]


def test_rsm_spread_sign_convention_and_exact_tie_abstention():
    # Conventional home -3 maps to a +3 expected home margin. A positive edge
    # chooses home; a negative edge chooses away; exact equality abstains.
    assert side_from_edge(2.0, threshold=0.0) == "home"
    assert side_from_edge(-2.0, threshold=0.0) == "away"
    assert side_from_edge(0.0, threshold=0.0) is None


def test_rsm_missing_market_line_has_no_ats_projection_or_total_pick():
    prediction = predict_matchup(
        [_graded_game(2025, "KC", "PHI"), _graded_game(2026, "KC", "PHI")],
        away_team="KC",
        home_team="PHI",
        spread_line=None,
        model_profile="rsm_stage7c",
    )
    assert prediction["market_margin"] is None
    assert prediction["spread_edge"] is None
    assert prediction["spread_pick"] is None
    assert prediction["pred_total"] is not None
    assert prediction["total_pick"] is None


def test_rsm_total_is_independent_of_market_total_and_grades_edge_at_zero():
    games = [_graded_game(2025, "KC", "PHI"), _graded_game(2026, "KC", "PHI")]
    without_line = predict_matchup(games, "KC", "PHI", model_profile="rsm_stage7c")
    with_line = predict_matchup(games, "KC", "PHI", total_line=without_line["pred_total"], model_profile="rsm_stage7c")

    assert without_line["pred_total"] == pytest.approx(with_line["pred_total"])
    assert without_line["total_edge"] is None
    assert without_line["total_pick"] is None
    assert with_line["total_edge"] == pytest.approx(0.0)
    assert with_line["total_pick"] is None


def test_rsm_plus_is_separate_experimental_profile_with_matchup_explanations():
    assert "rsm_stage7c" in MODEL_PROFILES
    assert "rsm_plus" in MODEL_PROFILES
    assert MODEL_PROFILES.index("rsm_plus") > MODEL_PROFILES.index("rsm_stage7c")
    games = [_graded_game(2025, "KC", "PHI"), _graded_game(2026, "KC", "PHI")]

    rsm_before = predict_matchup(
        games,
        away_team="KC",
        home_team="PHI",
        spread_line=-3.0,
        total_line=47.5,
        model_profile="rsm_stage7c",
    )
    rsm_plus = predict_matchup(
        games,
        away_team="KC",
        home_team="PHI",
        spread_line=-3.0,
        total_line=47.5,
        model_profile="rsm_plus",
    )
    rsm_after = predict_matchup(
        games,
        away_team="KC",
        home_team="PHI",
        spread_line=-3.0,
        total_line=47.5,
        model_profile="rsm_stage7c",
    )

    assert rsm_plus["model"] == "rsm_plus"
    assert rsm_before["pred_margin"] == pytest.approx(rsm_after["pred_margin"])
    assert rsm_before["pred_total"] == pytest.approx(rsm_after["pred_total"])
    assert rsm_plus["base_rsm_margin"] == pytest.approx(rsm_before["pred_margin"])
    assert rsm_plus["pred_margin"] == pytest.approx(rsm_plus["base_rsm_margin"] + rsm_plus["matchup_adjustment"])
    assert abs(rsm_plus["matchup_adjustment"]) <= 2.5
    assert rsm_plus["data_confidence"] == "LOW"
    assert rsm_plus["lineup_confidence"] == "LOW"
    assert rsm_plus["matchup_explanations"]
    assert rsm_plus["matchup_contributions"]
    assert rsm_plus["model_notes"]
    assert "player-vs-player" in " ".join(rsm_plus["model_notes"])


def test_rsm_plus_prediction_does_not_use_market_lines_as_inputs():
    games = [_graded_game(2025, "KC", "PHI"), _graded_game(2026, "KC", "PHI")]

    favorite_line = predict_matchup(
        games,
        away_team="KC",
        home_team="PHI",
        spread_line=-3.0,
        total_line=41.5,
        model_profile="rsm_plus",
    )
    underdog_line = predict_matchup(
        games,
        away_team="KC",
        home_team="PHI",
        spread_line=7.0,
        total_line=55.5,
        model_profile="rsm_plus",
    )

    assert favorite_line["pred_margin"] == pytest.approx(underdog_line["pred_margin"])
    assert favorite_line["pred_total"] == pytest.approx(underdog_line["pred_total"])
    assert favorite_line["spread_edge"] != pytest.approx(underdog_line["spread_edge"])
    assert favorite_line["total_edge"] != pytest.approx(underdog_line["total_edge"])


def test_rsm_plus_missing_market_line_and_coarse_data_notes_do_not_crash():
    prediction = predict_matchup(
        [_graded_game(2025, "KC", "PHI"), _graded_game(2026, "KC", "PHI")],
        away_team="KC",
        home_team="PHI",
        spread_line=None,
        total_line=None,
        model_profile="rsm_plus",
    )

    assert prediction["market_margin"] is None
    assert prediction["spread_edge"] is None
    assert prediction["spread_pick"] is None
    assert prediction["pred_margin"] is not None
    assert prediction["pred_total"] is not None
    assert prediction["total_pick"] is None
    assert prediction["data_confidence"] == "LOW"
    assert any("coarse" in note for note in prediction["model_notes"])


def test_rsm_missing_snapshot_team_fails_instead_of_fabricating_features():
    with pytest.raises(ValueError, match="snapshot ratings are unavailable"):
        RsmStage7CComparisonModel().predict({"home_team": "PHI", "away_team": "ZZZ"})


def test_historical_matchup_cache_reuses_all_pairs_cache(tmp_path, monkeypatch):
    games = [
        _history_game("2025_01_A_B", 2025, 1, "A", "B", 10, 20),
        _history_game("2025_02_C_D", 2025, 2, "C", "D", 17, 14),
    ]
    monkeypatch.setenv("NFL_HISTORY_CACHE_DIR", str(tmp_path))

    expected = matchup_history(games, "A", "B", "baseline")
    first_rows, first_hit = cached_matchup_history(games, "A", "B", "baseline")
    with monkeypatch.context() as nested:
        nested.setattr("nfl_predictor._build_all_matchup_history", lambda *_args, **_kwargs: pytest.fail("cache should be reused"))
        second_rows, second_hit = cached_matchup_history(games, "C", "D", "baseline")

    assert first_rows == expected
    assert first_hit is False
    assert second_hit is True
    assert [row["away_team"] for row in second_rows] == ["C"]


def test_historical_matchup_cache_invalidates_by_model_and_games(tmp_path, monkeypatch):
    games = [_history_game("2025_01_A_B", 2025, 1, "A", "B", 10, 20)]
    changed_games = [{**games[0], "home_score": 21.0, "actual_margin": 11.0, "actual_total": 31.0}]
    monkeypatch.setenv("NFL_HISTORY_CACHE_DIR", str(tmp_path))

    baseline_rows, baseline_hit = cached_matchup_history(games, "A", "B", "baseline")
    enhanced_rows, enhanced_hit = cached_matchup_history(games, "A", "B", "enhanced")
    changed_rows, changed_hit = cached_matchup_history(changed_games, "A", "B", "baseline")

    assert baseline_hit is False
    assert enhanced_hit is False
    assert changed_hit is False
    assert baseline_rows[0]["model"] == "baseline"
    assert enhanced_rows[0]["model"] == "enhanced"
    assert changed_rows[0]["home_score"] == 21.0


def test_historical_matchup_cache_rebuilds_malformed_cache(tmp_path, monkeypatch):
    games = [_history_game("2025_01_A_B", 2025, 1, "A", "B", 10, 20)]
    monkeypatch.setenv("NFL_HISTORY_CACHE_DIR", str(tmp_path))
    cache_path = tmp_path / "malformed.json"
    cache_path.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr("nfl_predictor._all_matchup_history_cache_path", lambda *_args: str(cache_path))

    rows, cache_hit = cached_matchup_history(games, "A", "B", "baseline")

    assert cache_hit is False
    assert rows == matchup_history(games, "A", "B", "baseline")


def test_historical_matchup_cache_preserves_response_shape_and_selected_spread(tmp_path, monkeypatch):
    games = [_history_game("2025_01_A_B", 2025, 1, "A", "B", 10, 20, spread_line=-3.0)]
    monkeypatch.setenv("NFL_HISTORY_CACHE_DIR", str(tmp_path))

    scheduled_rows, _ = cached_matchup_history(games, "A", "B", "baseline")
    reversed_rows, reversed_hit = cached_matchup_history(games, "B", "A", "baseline")

    assert set(scheduled_rows[0]) == set(matchup_history(games, "A", "B", "baseline")[0])
    assert scheduled_rows[0]["selected_home_spread"] == -3.0
    assert reversed_rows[0]["selected_home_spread"] == 3.0
    assert reversed_hit is True


def test_rsm_history_keeps_matchups_without_frozen_artifact_rows(tmp_path, monkeypatch):
    games = [
        _history_game("2021_04_KC_PHI", 2021, 4, "KC", "PHI", 42, 30, spread_line=-7.5),
        _history_game("2023_11_PHI_KC", 2023, 11, "PHI", "KC", 21, 17, spread_line=2.5),
    ]
    monkeypatch.setenv("NFL_HISTORY_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(
        "nfl_predictor._rsm_validation_rows",
        lambda: {"2023_11_PHI_KC": {"roster_fair_home_margin": "2.25"}},
    )

    rows, cache_hit = cached_matchup_history(games, "KC", "PHI", "rsm_stage7c")

    assert cache_hit is False
    assert [row["season"] for row in rows] == [2021, 2023]
    assert rows[0]["model_available"] is False
    assert rows[0]["pred_margin"] is None
    assert rows[1]["model_available"] is True
    assert rows[1]["pred_margin"] == 2.25
    assert rows[0]["selected_home_spread"] == -7.5
    assert rows[1]["selected_home_spread"] == -2.5


def test_rsm_manual_capture_details_preserve_the_exact_frozen_feature_vector():
    details = RsmStage7CComparisonModel().prediction_details({"home_team": "PHI", "away_team": "KC", "home_rest": 7, "away_rest": 7})

    assert len(details["features"]) == 18
    assert list(details["features"]) == list(_rsm_artifact()["feature_names"])
    assert details["lineup_confidence"] == "LOW"
    assert "no prospective lineup verification" in details["lineup_source"]


def test_rsm_backtest_uses_committed_validation_rows_without_picks():
    games = [
        {
            **_graded_game(2023, "ARI", "WAS"),
            "game_id": "2023_01_ARI_WAS",
        }
    ]

    summary, records = run_backtest(games, seasons_to_test=1, model_profile="rsm_stage7c")

    assert records
    assert records[0]["spread_pick"] is None
    assert summary["games"] == 1
    assert summary["spread_bets"] == 0
    assert summary["margin_mae"] is not None


def test_weekly_model_performance_grades_displayed_week_only():
    games = [
        _history_game("2026_01_CAR_ATL", 2026, 1, "CAR", "ATL", 17, 20, spread_line=-2.5, total_line=42.5),
        _history_game("2026_02_TB_ATL", 2026, 2, "TB", "ATL", 21, 24, spread_line=1.5, total_line=44.5),
    ]

    performance = weekly_model_performance(games, 2026, 2, model_profiles=("baseline",))

    assert performance["season"] == 2026
    assert performance["week"] == 2
    assert performance["completed_games"] == 1
    assert len(performance["models"]) == 1
    row = performance["models"][0]
    assert row["model"] == "baseline"
    assert row["completed_games"] == 1
    assert row["spread_bets"] >= 0
    assert row["total_bets"] >= 0
    assert row["margin_mae"] is not None
    assert row["total_mae"] is not None


def test_weekly_model_performance_cache_reuses_and_invalidates(tmp_path, monkeypatch):
    games = [
        _history_game("2026_01_CAR_ATL", 2026, 1, "CAR", "ATL", 17, 20, spread_line=-2.5, total_line=42.5),
        _history_game("2026_02_TB_ATL", 2026, 2, "TB", "ATL", 21, 24, spread_line=1.5, total_line=44.5),
    ]
    monkeypatch.setenv("NFL_PERFORMANCE_CACHE_DIR", str(tmp_path))

    first, first_hit = cached_weekly_model_performance(games, 2026, 2, model_profiles=("baseline",))
    second, second_hit = cached_weekly_model_performance(games, 2026, 2, model_profiles=("baseline",))
    changed, changed_hit = cached_weekly_model_performance([{**games[1], "home_score": 31.0, "actual_margin": 10.0, "actual_total": 52.0}], 2026, 2, model_profiles=("baseline",))

    assert first_hit is False
    assert second_hit is True
    assert first == second
    assert changed_hit is False
    assert changed != first


def test_weekly_model_performance_returns_when_cache_write_fails(tmp_path, monkeypatch):
    games = [
        _history_game("2026_01_CAR_ATL", 2026, 1, "CAR", "ATL", 17, 20, spread_line=-2.5, total_line=42.5),
    ]
    monkeypatch.setenv("NFL_PERFORMANCE_CACHE_DIR", str(tmp_path))

    def fail_write(_cache_path, _payload):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("nfl_predictor._write_json_cache", fail_write)

    performance, cache_hit = cached_weekly_model_performance(games, 2026, 1, model_profiles=("baseline",))

    assert cache_hit is False
    assert performance["season"] == 2026
    assert performance["week"] == 1
    assert performance["completed_games"] == 1
    assert performance["models"]


def test_weekly_performance_trend_cache_reuses_and_invalidates(tmp_path, monkeypatch):
    games = [
        _history_game("2026_01_CAR_ATL", 2026, 1, "CAR", "ATL", 17, 20, spread_line=-2.5, total_line=42.5),
        _history_game("2026_02_TB_ATL", 2026, 2, "TB", "ATL", 21, 24, spread_line=1.5, total_line=44.5),
    ]
    monkeypatch.setenv("NFL_PERFORMANCE_CACHE_DIR", str(tmp_path))

    first, first_hit = cached_weekly_model_performance_trend(games, 2026, "baseline")
    second, second_hit = cached_weekly_model_performance_trend(games, 2026, "baseline")
    changed, changed_hit = cached_weekly_model_performance_trend([{**games[0], "home_score": 31.0, "actual_margin": 14.0, "actual_total": 48.0}, games[1]], 2026, "baseline")

    assert first_hit is False
    assert second_hit is True
    assert first == second
    assert changed_hit is False
    assert changed != first


def test_weekly_performance_trend_returns_when_cache_write_fails(tmp_path, monkeypatch):
    games = [
        _history_game("2026_01_CAR_ATL", 2026, 1, "CAR", "ATL", 17, 20, spread_line=-2.5, total_line=42.5),
    ]
    monkeypatch.setenv("NFL_PERFORMANCE_CACHE_DIR", str(tmp_path))

    def fail_write(_cache_path, _payload):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("nfl_predictor._write_json_cache", fail_write)

    trend, cache_hit = cached_weekly_model_performance_trend(games, 2026, "baseline")

    assert cache_hit is False
    assert trend["season"] == 2026
    assert trend["model"] == "baseline"
    assert trend["weeks"]


def _signal_row(margins, totals=None, market_margin=-3.0, market_total=44.0, profiles=None):
    profiles = profiles or tuple(f"m{i}" for i in range(len(margins)))
    totals = totals if totals is not None else [market_total for _ in margins]
    return {
        "schedule": {
            "away_team": "CAR",
            "home_team": "ATL",
            "spread_line": market_margin,
            "total_line": market_total,
        },
        "models": {
            profile: {
                "model": profile,
                "away_team": "CAR",
                "home_team": "ATL",
                "pred_margin": margin,
                "pred_total": total,
            }
            for profile, margin, total in zip(profiles, margins, totals)
        },
    }


def test_model_signals_classify_strong_mixed_and_high_disagreement():
    strong = build_model_signals(_signal_row([-3.1, -3.4, -2.9]), ("m0", "m1", "m2"))
    mixed = build_model_signals(_signal_row([-5.0, -2.0, 3.0]), ("m0", "m1", "m2"))
    high = build_model_signals(_signal_row([-10.0, 8.0, 9.0, -7.0]), ("m0", "m1", "m2", "m3"))

    assert strong["agreement_label"] == "Strong agreement"
    assert mixed["agreement_label"] == "Mixed signals"
    assert high["agreement_label"] == "High disagreement"
    assert strong["opportunity_label"] == "Market-tracking profile"
    assert mixed["opportunity_label"] == "High market divergence"
    assert high["opportunity_label"] == "High market divergence"
    assert high["max_spread_market_gap"] == pytest.approx(12.0)


def test_model_signals_market_favorite_sign_convention_for_away_favorite():
    signals = build_model_signals(_signal_row([-4.0, -5.0, 2.0], market_margin=-2.5), ("m0", "m1", "m2"))

    assert signals["models_favoring_market_favorite"] == 2
    assert signals["models_favoring_market_underdog"] == 1
    assert signals["market_alignment_label"] == "Models align with market"
    assert signals["max_spread_market_gap"] == pytest.approx(4.5)
    assert "Market favors CAR by 2.5" in signals["story"]


def test_model_signals_surface_total_market_gap_as_opportunity():
    signals = build_model_signals(
        _signal_row([-3.0, -3.2, -2.8], totals=[51.5, 50.0, 52.0], market_total=44.0),
        ("m0", "m1", "m2"),
    )

    assert signals["agreement_label"] == "Strong agreement"
    assert signals["opportunity_tier"] == "high"
    assert signals["max_total_market_gap"] == pytest.approx(8.0)
    assert "largest total gap is 8.0" in signals["story"]


def _ats_shadow_row(picks_and_edges):
    profiles = [item[0] for item in picks_and_edges]
    row = _signal_row([0.0 for _ in picks_and_edges], profiles=profiles)
    for profile, pick, edge in picks_and_edges:
        row["models"][profile]["spread_pick"] = pick
        row["models"][profile]["spread_edge"] = edge
    return row


def test_model_signals_include_qualified_ats_consensus_shadow_signal():
    row = _ats_shadow_row([
        ("baseline", "away", -6.0),
        ("enhanced", "away", -5.5),
        ("market_blend", "away", -5.0),
        ("mean_reversion", "home", 4.0),
        ("current_season_matrix", "away", -7.0),
    ])

    signal = build_model_signals(row)["ats_consensus_shadow"]

    assert signal["name"] == "ATS Consensus Edge - Shadow"
    assert signal["status"] == "qualified_shadow"
    assert signal["qualified"] is True
    assert signal["side"] == "away"
    assert signal["participants"] == 5
    assert signal["agreement_count"] == 4
    assert signal["average_agreeing_edge"] == pytest.approx(5.875)


def test_model_signals_mark_ats_consensus_shadow_watch_when_edge_is_small():
    row = _ats_shadow_row([
        ("baseline", "home", 3.5),
        ("enhanced", "home", 4.0),
        ("market_blend", "home", 4.5),
        ("mean_reversion", "away", -3.5),
    ])

    signal = build_model_signals(row)["ats_consensus_shadow"]

    assert signal["status"] == "watch"
    assert signal["qualified"] is False
    assert signal["side"] == "home"
    assert signal["average_agreeing_edge"] == pytest.approx(4.0)


def test_model_signals_mark_ats_consensus_shadow_no_signal_without_four_participants():
    row = _ats_shadow_row([
        ("baseline", "home", 7.0),
        ("enhanced", "home", 6.0),
        ("market_blend", "home", 5.0),
    ])

    signal = build_model_signals(row)["ats_consensus_shadow"]

    assert signal["status"] == "no_signal"
    assert signal["qualified"] is False
    assert signal["participants"] == 3


def test_experimental_market_probabilities_report_favorite_and_total_sides(monkeypatch):
    monkeypatch.setattr(
        nfl_predictor,
        "model_residual_scales",
        lambda _games, model, _seasons_to_test=5: {
            "model": model,
            "seasons": 5,
            "games": 100,
            "margin_residual_sd": 10.0,
            "total_residual_sd": 10.0,
            "fallback_used": False,
        },
    )
    payload = {
        "season": 2026,
        "week": 3,
        "games": [{
            "schedule": {
                "game_id": "2026_03_ATL_GB",
                "season": 2026,
                "week": 3,
                "away_team": "ATL",
                "home_team": "GB",
                "spread_line": -4.0,
                "total_line": 45.0,
            },
            "models": {
                "rsm_plus": {
                    "model": "rsm_plus",
                    "pred_margin": -6.0,
                    "pred_total": 48.0,
                    "spread_edge": -2.0,
                    "total_edge": 3.0,
                },
            },
        }],
    }

    result = experimental_market_probabilities(payload, [], ("rsm_plus",))
    row = result["rows"][0]

    assert row["favorite_team"] == "ATL"
    assert row["favorite_spread"] == pytest.approx(-4.0)
    assert row["favorite_cover_probability"] > 0.5
    assert row["over_probability"] > 0.5
    assert row["under_probability"] == pytest.approx(1.0 - row["over_probability"])


def test_model_signals_handle_missing_outputs_and_research_status_labels():
    row = _signal_row([1.0, 2.0], profiles=("dsm", "prm"))
    row["models"]["prm"]["display_suppressed"] = True

    signals = build_model_signals(row, ("dsm", "prm", "missing_model"))

    assert signals["agreement_label"] == "Insufficient model coverage"
    assert signals["models_without_output"] == 2
    assert signals["model_statuses"]["dsm"] == "Research only"
    assert signals["model_statuses"]["prm"] == "Research only"
    assert signals["included_models"][0]["model"] == "dsm"


def test_summary_reports_uncertainty_and_minus_110_roi():
    records = [
        {"spread_pick": "home", "spread_result": "win", "total_pick": None,
         "pred_margin": 3.0, "actual_margin": 4.0, "pred_total": 44.0, "actual_total": 45.0},
        {"spread_pick": "away", "spread_result": "loss", "total_pick": None,
         "pred_margin": -2.0, "actual_margin": 1.0, "pred_total": 43.0, "actual_total": 42.0},
    ]

    summary = summarize(records)

    assert summary["spread_losses"] == 1
    assert summary["spread_win_rate_ci95"][0] < 0.5 < summary["spread_win_rate_ci95"][1]
    assert summary["spread_roi_at_minus_110"] == pytest.approx(-0.0454545, abs=1e-7)


def test_postgame_signal_thresholds():
    assert postgame_signal_label(0.58, 60) == "Positive"
    assert postgame_signal_label(0.56, 12) == "Positive"
    assert postgame_signal_label(0.55, 40) == "Neutral"
    assert postgame_signal_label(0.50, 80) == "Neutral"
    assert postgame_signal_label(0.45, 40) == "Neutral"
    assert postgame_signal_label(0.44, 40) == "Contrary Positive"
    assert postgame_signal_label(0.42, 60) == "Contrary Positive"
    assert postgame_signal_label(None, 60) == "Neutral"


def test_betting_record_roi_and_push_handling():
    record = betting_record(3, 2, 1)

    assert record["bets"] == 6
    assert record["graded_bets"] == 5
    assert record["win_rate"] == pytest.approx(0.6)
    assert record["roi_at_minus_110"] == pytest.approx(((3 * (100 / 110)) - 2) / 5)


def test_cs_matrix_operator_audit_can_invert_negative_walk_forward_bucket(monkeypatch):
    def row(season):
        return {
            "season": season,
            "week": 1,
            "game_id": f"{season}_01_A_B",
            "model": "current_season_matrix",
            "away_team": "A",
            "home_team": "B",
            "pred_margin": 4.0,
            "actual_margin": -1.0,
            "spread_line": 0.0,
            "spread_edge": 4.0,
            "spread_pick": "home",
            "spread_result": "loss",
            "pred_total": 48.0,
            "actual_total": 52.0,
            "total_line": 44.0,
            "total_edge": 4.0,
            "total_pick": "over",
            "total_result": "win",
        }

    def fake_records_by_season(_games, seasons):
        return {season: [row(season)] for season in seasons}

    games = [_history_game(f"{season}_01_A_B", season, 1, "A", "B", 20, 21) for season in (2024, 2025, 2026)]
    monkeypatch.setattr("nfl_predictor._cs_matrix_records_by_season", fake_records_by_season)

    audit = current_season_matrix_operator_audit(games, seasons_to_test=1, min_bucket_games=2)

    ats = audit["markets"]["ATS"]["modes"]
    totals = audit["markets"]["O/U"]["modes"]
    assert ats["raw"]["win_rate"] == 0.0
    assert ats["contrarian"]["win_rate"] == 1.0
    assert ats["thresholded"]["bets"] == 0
    assert totals["raw"]["win_rate"] == 1.0
    assert totals["contrarian"]["win_rate"] == 1.0
    assert audit["markets"]["ATS"]["rule_actions"]["invert"] == 1


def test_cs_matrix_operator_audit_keeps_untrained_contrarian_buckets_and_threshold_skips(monkeypatch):
    def row(season):
        return {
                "season": season,
                "week": 1,
                "game_id": f"{season}_01_A_B",
                "model": "current_season_matrix",
                "away_team": "A",
                "home_team": "B",
                "pred_margin": 4.0,
                "actual_margin": -1.0,
                "spread_line": 0.0,
                "spread_edge": 4.0,
                "spread_pick": "home",
                "spread_result": "loss",
                "pred_total": 48.0,
                "actual_total": 52.0,
                "total_line": 44.0,
                "total_edge": 4.0,
                "total_pick": "over",
                "total_result": "loss",
        }

    def fake_records_by_season(_games, seasons):
        return {season: [row(season)] for season in seasons}

    games = [_history_game(f"{season}_01_A_B", season, 1, "A", "B", 20, 21) for season in (2025, 2026)]
    monkeypatch.setattr("nfl_predictor._cs_matrix_records_by_season", fake_records_by_season)

    audit = current_season_matrix_operator_audit(games, seasons_to_test=1, min_bucket_games=5)

    ats = audit["markets"]["ATS"]["modes"]
    assert ats["raw"]["win_rate"] == 0.0
    assert ats["contrarian"]["win_rate"] == 0.0
    assert ats["thresholded"]["bets"] == 0
    assert audit["markets"]["ATS"]["rule_actions"]["untrained"] == 1


def test_postgame_grading_partial_week_does_not_fail(tmp_path, monkeypatch):
    games = [
        _history_game("2026_03_CAR_ATL", 2026, 3, "CAR", "ATL", 17, 20, spread_line=2.5, total_line=42.5),
    ]
    scheduled = [
        {"game_id": "2026_03_CAR_ATL", "season": 2026, "week": 3},
        {"game_id": "2026_03_TB_ATL", "season": 2026, "week": 3},
    ]
    monkeypatch.setenv("NFL_PERFORMANCE_CACHE_DIR", str(tmp_path))

    grading = postgame_grading_summary(games, 2026, 3, scheduled, model_profiles=("baseline",))

    assert grading["partial_week"] is True
    assert grading["completed_games"] == 1
    assert grading["scheduled_games"] == 2
    assert {row["market"] for row in grading["rows"]} == {"ATS", "O/U"}
    assert all("signal" in row for row in grading["rows"])
    assert grading["algorithms"][0]["model"] == "baseline"
    assert set(grading["algorithms"][0]["indicators"]) == {"ats", "over_under"}
    assert grading["algorithms"][0]["indicators"]["ats"]["market"] == "ATS"
    assert grading["algorithms"][0]["indicators"]["over_under"]["market"] == "O/U"
