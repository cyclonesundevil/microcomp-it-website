# Pregame Edge Ledger

Experimental research surface only. The pregame ledger does not alter production picks, model math, Market Blend, CS Matrix, RSM, or RSM+.

## What It Records

The ledger stores durable snapshots of what the predictor knew before kickoff:

- game, season, week, teams, and scheduled time
- model name
- market type: `ATS` or `OU`
- captured market line
- model projection
- model edge versus the captured market line
- model pick
- threshold
- roster overlay/context metadata
- optional Kalshi context when available
- source view and observed timestamp

Snapshots are deduplicated by season, week, game, model, market type, and observation timestamp. They are stored locally under the experimental cache/data directory.

## Grading

ATS grading is market-actionable. The model pick is created by comparing model margin expectation against the captured market spread, and the final score grades whether that pick beat the captured market spread.

Example:

- model says favorite by 5.5
- market says favorite by 9
- final margin is favorite by 7

The model side is the underdog against the market, and that pick wins because the underdog covered +9. This is separate from projection accuracy.

O/U grading works the same way: the model total pick is graded against the captured market total, using the final total score.

## Projection Error

Projection error is stored separately:

- `margin_error`: final margin minus model margin projection
- `total_error`: final total minus model total projection

These fields measure forecast accuracy, not betting-result grading.

## Edge Buckets

The analysis groups rows into edge-size buckets:

- `0 to 1`
- `1 to 2`
- `2 to 3`
- `3+`

For each model, market, and bucket, the report returns bets, wins, losses, pushes, win rate, estimated ROI at -110, average edge, average projection error, and average minutes to kickoff.

## Agreement Groups

The report also analyzes model-agreement groups:

- CS Matrix + RSM
- RSM + RSM+
- CS Matrix + RSM + RSM+

Agreement is counted only when all models in the group produce the same side for the same game and market.

## Closing Line Value

If later snapshots exist for the same game and market, the latest captured line is treated as the closing-line proxy. CLV is computed relative to the model pick. If no later line exists, CLV fields remain null.

Do not interpret CLV as complete until a true pre-kickoff close line feed is available.

## API

```text
GET /api/nfl/experimental/pregame-ledger
GET /api/nfl/experimental/edge-quality
POST /api/nfl/experimental/pregame-ledger/snapshot
```

All endpoints require the existing admin secret. The snapshot endpoint creates ledger rows from the current Upcoming Week board.

## Market Residual live comparison

Publishing the weekly board archives Market Residual, the published Market Blend projection, and the raw market at the same forecast timestamp. The comparison stores both exact lines and their source, the source cache timestamp, each model version, and the kickoff converted from Eastern time. It records a complete set only when the board and its lines were captured before kickoff. Retrying the same build preserves its original records. Configure `NFL_PREGAME_LEDGER_DATA_DIR` on persistent storage to retain captures across deploys.

If the nightly refresh finds that previously missing pregame inputs have arrived, it schedules a board rebuild for capture. Routine final-score updates use the lightweight path.

`GET /api/v1/nfl/market-residual/performance` returns the public aggregate used on the weekly board. It grades the first complete capture for each game against the final score, with margin and total MAE and paired 95% intervals based on resampling weeks. The status becomes `sample_ready` at 100 matched finals. Market Residual provides score projections with empty ATS and O/U picks. The pick trial provides the evidence for any pick-model replacement.

From `backend`, run `python -m experimental.market_residual --games <frozen-games.csv> --season 2026 --through-week 11 --refit` to reproduce the archived coefficients and 2026 replay. The reference replay has 163 games, 9.425 margin MAE, and 10.428 total MAE.

## ATS and over/under pick trial

The weekly board archives Enhanced ATS, Rothstein+ ATS, and Totals Price Calibration. Each model uses its first priced pregame capture for each game, including a pass. A capture requires both sides' American odds for the market. The ledger retains the line, both prices, the selected side and its price, kickoff, and the feed cache and forecast timestamps. nflverse supplies feed prices without identifying an executable sportsbook quote. The nightly job schedules a rebuild if previously missing prices become available for a pregame matchup.

Totals Price Calibration fits a regularized logistic correction to the no-vig market probability, conditional on a game finishing off the posted total. Its frozen fit uses only 2016–2025. It passes unless a side clears a modeled 2% return at the quoted price. A December 1, 2026 closing-line replay produced 179 priced games and zero qualifying totals picks. From `backend`, run `python -m experimental.pick_trial --games <frozen-games.csv> --season 2026 --through-week 12`.

`GET /api/v1/nfl/pick-trial/performance` reports wins, losses, pushes, win rate, and return on one unit risked per pick. It computes a 95% interval by resampling weeks, with pushes refunded. A model is flagged for approval review after 100 graded picks and a 95% return interval above zero. Trial results never trigger a board replacement automatically.

## Limitations

Small samples are noisy. Edge buckets and agreement groups should be treated as research diagnostics until they accumulate enough graded rows across multiple weeks and line conditions.
