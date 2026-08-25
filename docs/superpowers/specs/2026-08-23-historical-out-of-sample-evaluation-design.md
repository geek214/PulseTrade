# PulseTrade Historical Out-of-Sample Evaluation Design

## Objective

Add a research-only, date-bounded historical evaluation path for the existing frozen 18-session LightGBM model. The path must generate daily cross-sectional scores, next-session-open portfolio cohorts, interval-specific predictive and realized evidence, and immutable seven-artifact packages without enabling live execution or mislabeling training-overlap results as blind evidence.

## Verified Baseline and Blocking Finding

- The current artifact is `artifacts/lightgbm_ranker.joblib`.
- Its metadata states `production_refit=true` and `production_train_end=2026-06-29`.
- The previously proposed interval `2025-06-27..2026-06-29` overlaps the artifact's production training data and therefore cannot be evaluated as blind or out-of-sample with this artifact.
- The artifact contains aggregate validation/test reports but no persisted per-date out-of-sample predictions or fold models. A valid historical portfolio path for the old interval cannot be reconstructed from the artifact alone.
- The validated price input currently ends on `2026-08-21`. With an 18-session holding convention, the latest signal date that can fully settle is `2026-07-28`.
- The valid post-training, fully settled probe interval is therefore `2026-06-30..2026-07-28`, containing 20 signal sessions under the current SPY calendar.
- `portfolio-validate --top 5` currently applies five names to the forward snapshot but retains `PortfolioConfig.top_k=50` for the realized portfolio. This produces contradictory evidence and must fail until corrected.

## Classification

This is a Deep, single-objective extension. It adds a new research interface and touches model scoring, the CLI evidence pipeline, immutable experiment identity, quantitative reports, and real-data execution. The work remains local, reversible, paper-only, and outside accounts, credentials, production, deployment, or money movement.

## Allowed Deliverables

1. A strict historical evaluation-window resolver with immutable date bounds and model-cutoff checks.
2. Historical daily scoring for the existing frozen 18-session artifact and existing IVV/canonical universe.
3. Date-wise score normalization and ranking without cross-date percentile mixing.
4. A separate research-only historical evaluation CLI command.
5. A single authoritative Top-K value per package, applied consistently to snapshots, portfolio simulation, cost stress, manifest identity, reports, and diagnostics.
6. A small Top-5 post-training probe followed, only if the probe passes, by frozen Top-50 primary and Top-5 diagnostic packages.
7. Interval-specific predictive ranking evidence and realized portfolio evidence in the existing seven-artifact package shape.
8. Focused tests, a real-data run log, package verification, and an independent quantitative acceptance audit.

## Explicit Exclusions

- No stock-pool, catalog, taxonomy, security-master, or universe expansion.
- No model retraining, walk-forward refitting, hyperparameter tuning, feature mining, new features, new model families, Chronos, or news/market overlays.
- No reconstruction or fabrication of historical catalog or Binance tradability snapshots.
- No claim that `2025-06-27..2026-06-29` is blind evidence for the current production-refit artifact.
- No broker calls, credentials, external accounts, orders, transfers, scheduling, deployment, release, or live authorization.
- No change to `project.execution_enabled=false` or `execution.live_enabled=false`.
- No automatic promotion beyond `research_candidate`; prospective paper qualification remains future evidence collection.

## Chosen Architecture

### Separate historical command

Keep `portfolio-validate` as the current latest-snapshot/forward-fact path. Add `portfolio-evaluate-history` for immutable, settled, out-of-sample historical evidence. Required arguments are:

```text
--model PATH
--output DIRECTORY
--evaluation-start YYYY-MM-DD
--evaluation-end YYYY-MM-DD
--top INTEGER
--horizon 18
```

The command is research-only and always emits `live_execution_authorized=false` and `research_only=true`.

### Evaluation-window contract

`resolve_historical_evaluation_window(...)` returns an immutable window containing:

- requested `evaluation_start` and `evaluation_end`;
- ordered benchmark signal sessions inside the inclusive bounds;
- `settlement_end`, defined as the 18th benchmark session after the final signal under the existing next-open/18-session convention;
- the artifact's normalized `production_train_end`.

It fails closed unless all of the following are true:

1. Both bounds are strict ISO dates and `evaluation_end >= evaluation_start`.
2. `horizon_days == 18`.
3. Artifact metadata contains a valid `production_train_end`.
4. `evaluation_start > production_train_end`.
5. Both bounds are observed benchmark sessions; dates are never silently shifted.
6. Every signal has a next benchmark session and a full 18-session holding window within the immutable price input.
7. The resolved signal-session count is positive.

The broad price-file bounds remain input metadata only. They never replace requested evaluation bounds.

### Feature and score flow

The full validated price history remains available solely to construct trailing features. The scoring frame is then filtered to requested signal sessions and the fixed current IVV/canonical intersection.

Historical scores use the existing frozen artifact, feature order, regression/probability weights, and no overlays. Raw current Binance status cannot add or retrospectively remove historical research members.

`score_rows_by_date(...)` predicts all rows once, but computes regression percentiles, probability percentiles, `model_score`, and `model_rank` independently inside each `Date`. It must not reuse the existing global-percentile behavior over a multi-date frame.

The evaluation frame contains forward labels for interval-specific ranking metrics, but target columns are prohibited from the model feature list. Score construction does not require labels to be finite so a prefix-invariance test can prove that a date's feature values and scores do not change when price rows after that date are removed. Publication separately requires finite realized labels for every scored evaluation row.

### Coverage and settlement

The command fails closed when any requested benchmark signal session is absent from the score panel, contains fewer than `top_k` finite eligible scores, or lacks finite realized 18-session target labels. This prevents a nominal Top-50 package from silently becoming a smaller or partially unsettled evaluation.

Execution prices passed to the portfolio simulator are sliced from `evaluation_start` through the resolved `settlement_end`. Earlier rows are used only for feature warm-up. Later rows are excluded from NAV and metrics, preventing long pre-signal or post-settlement cash periods from diluting annualization.

At least one cohort must have both filled entries and filled exits. Otherwise publication stops with a failure diagnostic and no valid package.

### One Top-K meaning

`--top` is authoritative for the whole command:

- latest forward snapshot size;
- `PortfolioConfig.top_k` for the primary portfolio;
- all 20/40/70 bps stress configurations;
- coverage validation;
- ranking report `top_k`;
- normalized research configuration and experiment ID;
- portfolio diagnostics and operator output.

A Top-50 primary evaluation and Top-5 diagnostic evaluation are published as two separate seven-artifact packages with distinct experiment IDs. This keeps CSV trades/positions/NAV and every metric internally unambiguous.

### Evidence and package contract

Each historical package keeps exactly these seven artifacts:

1. `trades.csv`
2. `positions.csv`
3. `nav.csv`
4. `portfolio_report.json`
5. `cost_stress.json`
6. `promotion_decision.json`
7. `research_manifest.json`

`portfolio_report.json` gains interval-specific evidence:

- `evaluation_mode=historical_out_of_sample`;
- exact requested and resolved dates;
- signal-session count;
- minimum and maximum scored-name counts;
- filled-entry, filled-exit, rejected-order, and settled-cohort counts;
- interval-specific predictive `ranking_report` calculated from historical daily scores and realized 18-session labels;
- realized portfolio metrics calculated only over the evaluation/settlement NAV path;
- fixed-current-universe and survivorship disclosures.

The historical command does not reclassify reconstructed cohorts as prospective snapshots. Its paper gate remains fail-closed because six months and 90 prospectively observed settled cohorts are still unavailable.

The manifest identity binds exact evaluation bounds, effective Top-K, horizon, costs, entry convention, model cutoff, universe method, model artifact, price file, IVV membership, and canonical catalog release.

## Probe and Frozen Run

### Stage A: synthetic and small end-to-end probe

1. Run focused synthetic tests.
2. Run Top 5 on `2026-06-30..2026-07-28` with 18 sessions and 20/40/70 bps.
3. Require at least one filled entry, one filled exit, one settled cohort, non-constant NAV when fills exist, all reconciliation checks true, exact Top-K consistency, verified hashes, exactly seven artifacts, and both live flags false.
4. Record elapsed time, per-stage progress, hashes, counts, and stop-loss observations.

### Stage B: frozen evaluations

Only after Stage A passes:

- Top-50 primary package: `2026-06-30..2026-07-28`, 18 sessions, 20/40/70 bps.
- Top-5 diagnostic package: same bounds, model, inputs, holding period, and costs; only Top-K differs.
- No tuning, reranking rule changes, feature changes, or input refresh between the two runs.

The original `2025-06-27..2026-06-29` interval must be demonstrated as rejected by the cutoff guard and documented as unavailable for the current artifact.

## Stop-Loss

- Before a full real-data run, complete a synthetic end-to-end test and the Top-5 probe.
- Each stage records a durable artifact or count-based milestone.
- Stop if no meaningful artifact appears for 10 minutes, a stage exceeds twice its measured probe baseline, progress cannot be estimated, or continuation is unlikely to produce proportionate evidence.
- Preserve partial logs and exact completed/incomplete stages; do not substitute liveness or repeated polling for results.

## Verification

1. Unit tests cover invalid dates, training overlap, non-session bounds, insufficient settlement, missing artifact cutoff, per-date ranking, prefix invariance, incomplete Top-K coverage, and input immutability.
2. CLI tests prove exact argument requirements, Top-K propagation, distinct experiment identities, bounded NAV, fail-closed no-fill behavior, seven-artifact strictness, and unchanged live flags.
3. Existing latest-snapshot tests remain green and gain a regression assertion that `--top` matches snapshot and backtest Top-K.
4. The code-review graph is updated after changes, then used for change detection, impact, affected flows, and test mapping.
5. The final verifier recomputes hashes and cash/trades/positions/NAV reconciliation for both packages.
6. An independent quantitative audit distinguishes engineering validity, out-of-sample validity, candidate gates, paper gates, and model-routing proportionality.

## Model Routing

| Task | Route | Reason |
|---|---|---|
| Evaluation-window and leakage guard | `gpt-5.6-sol/high` | Financial validity boundary; a false pass would invalidate all evidence |
| Date-wise scoring and predictive evidence | `gpt-5.6-sol/high` | Cross-cutting model/feature/label semantics and look-ahead risk |
| CLI, Top-K, package integration | `gpt-5.6-terra/max` | Broad but bounded multi-file real-data integration |
| Documentation and deterministic fixtures | `luna-worker/max` | Clearly specified reversible documentation/fixture work |
| Real-data probe and frozen batch | `luna-worker/max` | Bounded execution, hashing, counting, and factual logging |
| Independent quantitative acceptance | `gpt-5.6-sol/xhigh` | Ambiguous cross-cutting research judgment |

The primary agent retains architecture, scope, source authority, model-cutoff interpretation, stop-loss decisions, and final acceptance. Delegated agents may modify only their assigned files, must preserve other changes, and may not expand scope.

## Acceptance

The phase is accepted only when the new command rejects training-overlap intervals, the Top-5 probe contains genuinely settled next-session-open cohorts, Top-K has one meaning inside every package, the Top-50 and Top-5 frozen packages verify with exact interval identity and reconciliation, live execution remains disabled, and an independent audit determines whether the evidence supports `research_candidate`. Passing does not satisfy prospective paper qualification and never authorizes live trading.
