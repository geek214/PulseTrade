# PulseTrade Historical Out-of-Sample Evaluation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a fail-closed historical daily-score evaluation path for the existing frozen 18-session model, prove a settled post-training probe, and publish internally consistent Top-50 and Top-5 research packages without live authorization.

**Architecture:** A dedicated window resolver separates feature-history input from immutable signal and settlement bounds, rejects any date overlapping the production-refit cutoff, and supplies exact benchmark sessions. A new date-wise scorer produces historical cross-sections, while a separate CLI command feeds only the bounded execution window into the existing portfolio engine and publishes the existing seven-artifact package shape. Each package has one authoritative Top-K and one immutable experiment identity.

**Tech Stack:** Python 3.10-3.12, pandas, NumPy, SciPy, joblib/LightGBM artifacts, PyArrow/Parquet, JSON/CSV/YAML, hashlib, pytest, existing code-review graph.

**Spec:** `docs/superpowers/specs/2026-08-23-historical-out-of-sample-evaluation-design.md`

## Global Constraints

- Reuse the existing manifest-selected 3,394-stock canonical catalog and current IVV/canonical intersection; do not rebuild or expand the stock pool.
- Reuse only the frozen 18-session LightGBM artifact; do not retrain, tune, mine features, or introduce another model.
- Reject `evaluation_start <= production_train_end`; the old `2025-06-27..2026-06-29` interval is not valid out-of-sample evidence for this artifact.
- Historical bounds are inclusive, explicit ISO dates and must be observed benchmark sessions; never infer them from price-file bounds or silently shift them.
- Signals use information available through close T and enter only at the next observed session open.
- The last signal must have a complete 18-session holding path inside the frozen price input.
- One package has one Top-K meaning across scores, snapshots, portfolio, costs, manifest, report, and diagnostics.
- Top 50 primary and Top 5 diagnostic are separate seven-artifact packages with distinct experiment IDs.
- Historical fixed-current-universe reports retain `point_in_time_membership=false` and `survivorship_bias_warning=true`.
- Keep 20/40/70 bps round-trip cost scenarios and the 40 bps primary scenario.
- Keep `project.execution_enabled=false` and `execution.live_enabled=false`; all emitted live-authorization fields remain false.
- No broker, account, credential, money, external order, scheduler, deployment, release, or production action.
- No Git repository is present. Do not initialize Git; use `.superpowers/sdd/2026-08-23-historical-out-of-sample-evaluation/` checkpoints instead of commits.
- Every worker owns only the files named in its task, must accommodate concurrent/user changes, must not revert other edits, and must not expand scope.

## Model-Routing Matrix

| Task | Work class | Assigned route | Reason |
|---|---|---|---|
| 1. Window and leakage boundary | Critical quantitative validity | `gpt-5.6-sol`, reasoning `high` | A false acceptance invalidates all historical evidence |
| 2. Date-wise scoring and interval ranking | Hard cross-cutting implementation | `gpt-5.6-sol`, reasoning `high` | Feature, target, per-date percentile, and look-ahead semantics interact |
| 3. Existing Top-K consistency repair | Standard bounded integration | `gpt-5.6-terra`, reasoning `high` | Multi-file CLI/config regression with clear behavior |
| 4. Historical CLI/package integration | Standard broad real-data integration | `gpt-5.6-terra`, reasoning `max` | Coordinates manifest, scoring, portfolio, metrics, gates, and publication |
| 5. Documentation and real-data runs | Bounded deterministic execution | `luna-worker`, fixed `max` | Commands, hashes, counts, and factual logging are clearly specified |
| 6. Independent final audit | Ambiguous research judgment | `gpt-5.6-sol`, reasoning `xhigh` | Must distinguish engineering success from quantitative sufficiency |

`ultra` is not justified: all work is local, reversible, research-only, and outside credentials, production, and irreversible financial actions. Simple lookups and orchestration stay in the primary process.

## File Map

- Create `pulsestock/historical_evaluation.py`: immutable date/window validation, settlement resolution, coverage checks, and execution-price slicing.
- Create `tests/test_historical_evaluation.py`: focused boundary, settlement, coverage, and immutability tests.
- Modify `pulsestock/model.py`: add per-date scoring without changing existing latest-row semantics.
- Modify `pulsestock/pipeline.py`: build the historical score/label panel for the fixed active universe.
- Modify `tests/test_model_validation.py`: prove per-date normalization and target exclusion.
- Modify `tests/test_pipeline.py`: prove historical date coverage, prefix invariance, universe authority, and input immutability.
- Modify `pulsestock/cli.py`: propagate authoritative Top-K, register the historical command, build interval evidence, and publish verified packages.
- Modify `tests/test_cli.py`: parser, Top-K, failure, identity, bounded NAV, package, and safety tests.
- Modify `README.md`: document the historical research command and its non-live limitations.
- Create `.superpowers/sdd/2026-08-23-historical-out-of-sample-evaluation/progress.md`: task status, routes, tests, timings, and acceptance evidence.
- Create `outputs/portfolio_validation/historical_probe/run-log.md`: immutable probe facts.
- Create `outputs/portfolio_validation/historical_frozen/run-log.md`: frozen Top-50/Top-5 facts.
- Create `.superpowers/sdd/2026-08-23-historical-out-of-sample-evaluation/final-audit.md`: independent acceptance and routing verdict.

---

### Task 1: Immutable Evaluation Window and Leakage Guard

**Routing:** `gpt-5.6-sol`, reasoning `high`.

**Ownership:**

- Create `pulsestock/historical_evaluation.py`.
- Create `tests/test_historical_evaluation.py`.
- Create/update only Task 1's section in the phase `progress.md`.
- Exclude scoring, CLI publication, metrics formulas, model changes, real-data runs, and all live behavior.

**Interfaces:**

```python
@dataclass(frozen=True)
class HistoricalEvaluationWindow:
    evaluation_start: pd.Timestamp
    evaluation_end: pd.Timestamp
    settlement_end: pd.Timestamp
    production_train_end: pd.Timestamp
    signal_dates: tuple[pd.Timestamp, ...]


def resolve_historical_evaluation_window(
    prices: pd.DataFrame,
    *,
    benchmark: str,
    artifact_metadata: Mapping[str, Any],
    evaluation_start: str,
    evaluation_end: str,
    horizon_days: int,
) -> HistoricalEvaluationWindow:
    ...


def validate_score_coverage(
    scores: pd.DataFrame,
    window: HistoricalEvaluationWindow,
    *,
    top_k: int,
    score_column: str = "model_score",
) -> dict[str, int]:
    ...


def slice_execution_prices(
    prices: pd.DataFrame,
    window: HistoricalEvaluationWindow,
) -> pd.DataFrame:
    ...
```

`resolve_historical_evaluation_window` must use the normalized benchmark calendar. If the final signal is at calendar index `i`, `settlement_end` is calendar index `i + horizon_days`, matching next-session entry and the existing entry-session-is-one convention.

- [ ] **Step 1: Write failing cutoff and date-contract tests**

```python
def test_rejects_training_overlap_and_accepts_first_strict_post_training_session():
    with pytest.raises(ValueError, match="overlaps model training"):
        resolve_historical_evaluation_window(
            PRICES,
            benchmark="SPY",
            artifact_metadata={"production_train_end": "2026-06-29"},
            evaluation_start="2026-06-29",
            evaluation_end="2026-06-30",
            horizon_days=18,
        )
    window = resolve_historical_evaluation_window(
        PRICES,
        benchmark="SPY",
        artifact_metadata={"production_train_end": "2026-06-29"},
        evaluation_start="2026-06-30",
        evaluation_end="2026-06-30",
        horizon_days=18,
    )
    assert window.evaluation_start == pd.Timestamp("2026-06-30")


@pytest.mark.parametrize("value", ["2026/06/30", "06-30-2026", "", None])
def test_rejects_non_iso_bounds(value):
    with pytest.raises((TypeError, ValueError), match="ISO date"):
        make_window(evaluation_start=value)
```

- [ ] **Step 2: Write failing session and settlement tests**

```python
def test_rejects_weekend_bound_instead_of_shifting_it():
    with pytest.raises(ValueError, match="observed benchmark session"):
        make_window(evaluation_start="2026-07-04")


def test_resolves_last_full_18_session_exit():
    window = make_window(
        evaluation_start="2026-06-30",
        evaluation_end="2026-07-28",
    )
    assert window.settlement_end == pd.Timestamp("2026-08-21")


def test_rejects_final_signal_without_complete_holding_path():
    with pytest.raises(ValueError, match="18-session settlement"):
        make_window(evaluation_end="2026-07-29")
```

- [ ] **Step 3: Run focused tests and confirm red state**

Run:

```powershell
.venv\Scripts\python.exe -m pytest tests/test_historical_evaluation.py -q
```

Expected: import or missing-symbol failures for the new module.

- [ ] **Step 4: Implement minimal fail-closed resolution**

Normalize copied input columns only; reject missing/duplicate benchmark dates, invalid price dates, missing or invalid `production_train_end`, horizons other than 18, absent bounds, reversed bounds, non-session bounds, training overlap, and insufficient settlement. Do not mutate `prices` or metadata.

- [ ] **Step 5: Add coverage and slicing tests**

```python
def test_coverage_requires_every_signal_date_and_at_least_top_k_finite_scores():
    with pytest.raises(ValueError, match="score coverage"):
        validate_score_coverage(SCORES_WITH_ONE_MISSING_DATE, WINDOW, top_k=5)
    with pytest.raises(ValueError, match="fewer than top_k"):
        validate_score_coverage(SCORES_WITH_FOUR_NAMES, WINDOW, top_k=5)


def test_execution_slice_has_no_pre_signal_or_post_settlement_rows():
    result = slice_execution_prices(PRICES, WINDOW)
    assert result["Date"].min() == WINDOW.evaluation_start
    assert result["Date"].max() == WINDOW.settlement_end
```

- [ ] **Step 6: Verify Task 1**

Run:

```powershell
.venv\Scripts\python.exe -m pytest tests/test_historical_evaluation.py -q
```

Expected: PASS. Record the command, test count, elapsed time, and route in `progress.md`.

### Task 2: Date-Wise Historical Scores and Interval Ranking Evidence

**Routing:** `gpt-5.6-sol`, reasoning `high`.

**Ownership:**

- Modify `pulsestock/model.py`.
- Modify `pulsestock/pipeline.py`.
- Modify `tests/test_model_validation.py`.
- Modify `tests/test_pipeline.py`.
- Update only Task 2's phase progress entry.
- Exclude CLI, package publication, portfolio accounting changes, model retraining, model artifact mutation, overlays, Chronos, and raw Binance historical inference.

**Interfaces:**

```python
def score_rows_by_date(
    rows: pd.DataFrame,
    artifact: ModelArtifact,
    regression_weight: float,
    probability_weight: float,
) -> pd.DataFrame:
    ...


def build_historical_ranking(
    settings: Settings,
    prices: pd.DataFrame,
    *,
    evaluation_start: str,
    evaluation_end: str,
    horizon_days: int = 18,
) -> pd.DataFrame:
    ...
```

`build_historical_ranking` returns one row per `(Date, Symbol)` with finite model features, restricted to inclusive requested dates and current IVV/canonical research members. It includes `model_score`, `model_rank`, `target_rank`, `target_excess_return`, `target_outperform`, and universe metadata needed by reports. Target columns may remain null when a caller deliberately supplies a feature-only price prefix; the historical CLI separately requires finite target columns before publication. The function does not apply current raw Binance status, overlays, Chronos, or sector reselection.

- [ ] **Step 1: Write failing per-date score tests**

```python
def test_score_rows_by_date_normalizes_each_cross_section_independently():
    scored = score_rows_by_date(TWO_DATE_ROWS, ARTIFACT, 0.7, 0.3)
    for _, group in scored.groupby("Date"):
        assert set(group["model_rank"]) == {1, 2, 3}
        assert group["regression_percentile"].max() == 1.0
        assert group["probability_percentile"].max() == 1.0


def test_second_date_does_not_change_first_date_scores():
    first = score_rows_by_date(FIRST_DATE_ROWS, ARTIFACT, 0.7, 0.3)
    both = score_rows_by_date(TWO_DATE_ROWS, ARTIFACT, 0.7, 0.3)
    pd.testing.assert_frame_equal(
        first[SCORE_COLUMNS].reset_index(drop=True),
        both.loc[both.Date.eq(FIRST_DATE), SCORE_COLUMNS].reset_index(drop=True),
    )
```

- [ ] **Step 2: Confirm red state**

Run:

```powershell
.venv\Scripts\python.exe -m pytest tests/test_model_validation.py -q
```

Expected: missing `score_rows_by_date` failure.

- [ ] **Step 3: Implement per-date scoring**

Predict regression and classifier outputs once. Use `groupby("Date", observed=True)` transforms for both percentiles and ranks. Validate that `Date`, `Symbol`, and every artifact feature exist; reject target-like names (`target_*`, `forward_return`, `benchmark_forward_return`) in `artifact.feature_columns`; reject duplicate `(Date, Symbol)` rows and nonfinite predictions; return a stable `Date`, descending-score, ascending-symbol order.

- [ ] **Step 4: Write failing historical pipeline tests**

```python
def test_historical_ranking_uses_exact_dates_and_canonical_ivv_members():
    result = build_historical_ranking(
        SETTINGS,
        PRICES,
        evaluation_start="2026-06-30",
        evaluation_end="2026-07-02",
        horizon_days=18,
    )
    assert set(result["Date"].dt.date) == EXPECTED_SESSIONS
    assert set(result["Symbol"]) <= EXPECTED_IVV_CANONICAL_INTERSECTION
    assert RAW_BINANCE_ONLY_SYMBOL not in set(result["Symbol"])
    assert result[["Date", "Symbol"]].duplicated().sum() == 0


def test_historical_score_is_prefix_invariant_at_a_signal_date():
    full = historical_scores(PRICES, start="2026-06-30", end="2026-06-30")
    prefix = historical_scores(
        PRICES.loc[PRICES.Date.le(pd.Timestamp("2026-06-30"))],
        start="2026-06-30",
        end="2026-06-30",
    )
    pd.testing.assert_frame_equal(
        full[PREFIX_COLUMNS].sort_values("Symbol").reset_index(drop=True),
        prefix[PREFIX_COLUMNS].sort_values("Symbol").reset_index(drop=True),
        check_exact=False,
        rtol=1e-12,
        atol=1e-12,
    )
```

- [ ] **Step 5: Implement the historical pipeline**

Reuse `_active_model_universe`, `_filter_active_model_prices`, `build_feature_frame(include_labels=True)`, `load_model`, and the configured 18-session weights. Require the artifact horizon to equal the requested horizon. Filter after feature construction, remove benchmark/excluded symbols, merge active-universe metadata, and preserve diagnostics in `DataFrame.attrs`. Keep score rows whose features are complete even when target columns are null, so prefix invariance is testable. Never call `latest_feature_rows`, raw Binance pool loading, overlays, Chronos, or `apply_primary_sector_cap`.

- [ ] **Step 6: Verify Task 2 and regress latest ranking**

Run:

```powershell
.venv\Scripts\python.exe -m pytest tests/test_model_validation.py tests/test_pipeline.py tests/test_features.py tests/test_metrics.py -q
```

Expected: PASS. Record test evidence and verify that existing `build_latest_ranking` output semantics remain unchanged.

### Task 3: Repair Existing Top-K Consistency

**Routing:** `gpt-5.6-terra`, reasoning `high`.

**Ownership:**

- Modify `pulsestock/cli.py` only in `_portfolio_configs_for_validation`, `command_portfolio_validate`, and directly related parser/validation helpers.
- Modify `tests/test_cli.py` only for Top-K regression tests.
- Update only Task 3's phase progress entry.
- Exclude the new historical command, artifact schema expansion, model/pipeline changes, real-data runs, and live behavior.

**Interface change:**

```python
def _portfolio_configs_for_validation(
    settings: Settings,
    horizon_days: int,
    *,
    top_k: int | None = None,
) -> tuple[list[PortfolioConfig], PortfolioConfig]:
    ...
```

When `top_k` is provided, every stress and primary configuration must use it. `command_portfolio_validate` resolves and validates `top_n` before building the manifest, passes it to this helper, and writes the effective Top-K into normalized research config.

- [ ] **Step 1: Write the failing mismatch regression**

```python
def test_portfolio_validate_top_is_authoritative_for_snapshot_backtest_and_manifest(monkeypatch):
    captured = capture_portfolio_validate(monkeypatch, top=5)
    assert captured.prepare_snapshot_top_n == 5
    assert captured.primary_config.top_k == 5
    assert {config.top_k for config in captured.stress_configs} == {5}
    assert captured.manifest_config["portfolio_backtest"]["effective_top_k"] == 5
```

Also assert `--top 0` and negative values fail before scoring or publication.

- [ ] **Step 2: Confirm red state**

Run:

```powershell
.venv\Scripts\python.exe -m pytest tests/test_cli.py -q -k "portfolio_validate and top"
```

Expected: observed primary/stress Top-K is 50 when the CLI requested 5.

- [ ] **Step 3: Implement one Top-K path**

Resolve `effective_top_k = args.top or model_config.top_primary`; require an actual positive integer and reject Boolean values. Pass it to snapshot creation and every portfolio configuration. Copy the portfolio config mapping before adding `effective_top_k`; never mutate loaded settings.

- [ ] **Step 4: Verify Task 3**

Run:

```powershell
.venv\Scripts\python.exe -m pytest tests/test_cli.py tests/test_portfolio_backtest.py tests/test_research_manifest.py -q
```

Expected: PASS, including idempotent seven-artifact publication and unchanged false live flags.

### Task 4: Historical Research CLI and Seven-Artifact Package

**Routing:** `gpt-5.6-terra`, reasoning `max`.

**Ownership:**

- Modify `pulsestock/cli.py`.
- Modify `tests/test_cli.py`.
- Update only Task 4's phase progress entry.
- Exclude portfolio-accounting formula changes, model/pipeline internals, package file-count expansion, paper-qualification relaxation, real-data runs, and all live behavior.

**CLI contract:**

```text
pulsestock portfolio-evaluate-history \
  --model PATH \
  --output DIRECTORY \
  --evaluation-start YYYY-MM-DD \
  --evaluation-end YYYY-MM-DD \
  --top INTEGER \
  --horizon 18
```

**Internal orchestration:**

1. Load settings, frozen model, catalog, validated prices, and active universe.
2. Resolve the strict historical window before scoring or publication.
3. Build historical rankings and validate exact date/Top-K coverage.
4. Require finite `target_rank`, `target_excess_return`, and `target_outperform` on every evaluation row before calculating predictive evidence.
5. Slice execution prices from signal start through settlement end.
6. Build interval `ranking_report(..., transaction_cost_bps=40)` from historical score/label rows.
7. Run the 40 bps primary portfolio and 20/40/70 bps stress portfolios with the same effective Top-K.
8. Require at least one filled entry, one filled exit, one settled cohort, and full reconciliation.
9. Build a manifest using exact requested bounds and an effective normalized configuration that includes the artifact's production cutoff.
10. Evaluate the research gate from interval ranking and realized reports.
11. Keep prospective paper evidence empty/fail-closed; historical reconstructed cohorts do not count toward six months or 90 observations.
12. Publish and immediately verify exactly seven artifacts atomically.

- [ ] **Step 1: Write failing parser and cutoff tests**

```python
def test_historical_parser_requires_explicit_bounds_and_top():
    args = parser().parse_args(HISTORICAL_ARGS)
    assert args.evaluation_start == "2026-06-30"
    assert args.evaluation_end == "2026-07-28"
    assert args.top == 5
    assert args.handler is cli.command_portfolio_evaluate_history


def test_historical_command_rejects_old_planned_interval_before_scoring(monkeypatch):
    scored = False
    monkeypatch.setattr(cli, "build_historical_ranking", mark_called(scored))
    with pytest.raises(ValueError, match="overlaps model training"):
        run_history(start="2025-06-27", end="2026-06-29", top=5)
    assert scored is False
```

- [ ] **Step 2: Write failing bounded-execution and evidence tests**

```python
def test_historical_command_uses_bounded_execution_prices_and_one_top_k(monkeypatch):
    captured = run_synthetic_history(monkeypatch, top=5)
    assert captured.execution_prices.Date.min() == pd.Timestamp("2026-06-30")
    assert captured.execution_prices.Date.max() == pd.Timestamp("2026-08-21")
    assert captured.primary_config.top_k == 5
    assert {item.top_k for item in captured.stress_configs} == {5}
    assert captured.ranking_report["top_k"] == 5.0


def test_historical_package_reports_interval_and_settled_execution(tmp_path, monkeypatch):
    package = run_synthetic_history(monkeypatch, top=5, output=tmp_path)
    report = read_json(package / "portfolio_report.json")
    assert report["evaluation_mode"] == "historical_out_of_sample"
    assert report["evaluation_start"] == "2026-06-30"
    assert report["evaluation_end"] == "2026-07-28"
    assert report["settlement_end"] == "2026-08-21"
    assert report["filled_entry_count"] > 0
    assert report["filled_exit_count"] > 0
    assert report["settled_cohort_count"] > 0
    assert len(list(package.iterdir())) == 7
```

- [ ] **Step 3: Write failing no-fill, coverage, identity, and safety tests**

```python
def test_historical_command_does_not_publish_valid_package_without_settled_cohort():
    with pytest.raises(ValueError, match="settled cohort"):
        run_synthetic_history(no_fills=True)


def test_top5_and_top50_have_distinct_experiment_ids_and_matching_diagnostics():
    top5 = run_synthetic_history(top=5)
    top50 = run_synthetic_history(top=50)
    assert top5.experiment_id != top50.experiment_id
    assert top5.report["backtest_diagnostics"]["top_k"] == 5
    assert top50.report["backtest_diagnostics"]["top_k"] == 50


def test_historical_package_never_authorizes_live_execution():
    package = run_synthetic_history(top=5)
    assert all(read_json(package / name)["live_execution_authorized"] is False for name in JSON_WITH_LIVE_FLAG)
```

- [ ] **Step 4: Confirm red state**

Run:

```powershell
.venv\Scripts\python.exe -m pytest tests/test_cli.py -q -k "historical or portfolio_evaluate_history"
```

Expected: parser/handler missing and integration tests fail.

- [ ] **Step 5: Implement command and package evidence**

Reuse existing manifest, portfolio, cost-stress, research-gate, package publication, strict verifier, and reconciliation helpers. Add `evaluation_mode`, exact window fields, coverage counts, filled/rejected/settled counts, and interval ranking evidence to `portfolio_report.json`. Preserve the seven filenames and existing strict JSON behavior (`allow_nan=False` through the publication path).

Calculate settled cohorts from factual executed entries and exits joined by `cohort_id`; do not count rejected-only, open-only, or forward-summary rows. Paper-gate input must contain no qualifying prospective snapshot from this historical command.

- [ ] **Step 6: Verify Task 4**

Run:

```powershell
.venv\Scripts\python.exe -m pytest tests/test_historical_evaluation.py tests/test_model_validation.py tests/test_pipeline.py tests/test_cli.py tests/test_portfolio_backtest.py tests/test_metrics.py tests/test_portfolio_metrics.py tests/test_research_manifest.py tests/test_model_promotion.py -q
```

Expected: PASS. Update the code-review graph, then run graph change detection, two-hop impact, affected flows, and `tests_for` queries for every new/changed public function. Record unresolved graph gaps rather than inventing coverage.

### Task 5: Documentation, Top-5 Probe, and Frozen Top-50/Top-5 Runs

**Routing:** `luna-worker` at fixed `max`.

**Ownership:**

- Modify `README.md`.
- Create/update `outputs/portfolio_validation/historical_probe/`.
- Create/update `outputs/portfolio_validation/historical_frozen/`.
- Update only Task 5's phase progress entry.
- Do not modify Python, tests, config, model, catalog, universe, raw prices, or any artifact outside the two output roots.
- Do not use network, refresh data, retrain, tune, call a broker, change live flags, or continue after a stop-loss condition.

**Required pre-run facts:**

- Hash `config.yaml`, model, active catalog manifest/artifact, IVV file, and raw price file before the probe.
- Record model `production_train_end`, price maximum date, resolved settlement end, and both false live flags.
- Run a parser/help check and the focused end-to-end test before real data.

- [ ] **Step 1: Document the research command**

Add exact examples for Top 5 and Top 50, explain strict post-training bounds, explain why the old interval is rejected, state the fixed-current-universe bias, and state that passing research gates never enables live execution.

- [ ] **Step 2: Run the rejected-overlap control**

Run:

```powershell
.venv\Scripts\python.exe -m pulsestock --config config.yaml portfolio-evaluate-history `
  --model artifacts/lightgbm_ranker.joblib `
  --output outputs/portfolio_validation/historical_probe/rejected-overlap `
  --evaluation-start 2025-06-27 `
  --evaluation-end 2026-06-29 `
  --top 5 `
  --horizon 18
```

Expected: nonzero exit with a training-overlap error and no valid seven-artifact package.

- [ ] **Step 3: Run and time the Top-5 probe**

Run:

```powershell
.venv\Scripts\python.exe -m pulsestock --config config.yaml portfolio-evaluate-history `
  --model artifacts/lightgbm_ranker.joblib `
  --output outputs/portfolio_validation/historical_probe/package `
  --evaluation-start 2026-06-30 `
  --evaluation-end 2026-07-28 `
  --top 5 `
  --horizon 18
```

Declare the measured baseline after completion. Stop and preserve evidence if no meaningful artifact appears for 10 minutes, a stage exceeds twice its calibrated baseline, or remaining time becomes unbounded.

- [ ] **Step 4: Verify the probe acceptance matrix**

Require all of the following before any Top-50 run:

- command exit code zero;
- exactly seven artifacts and strict verifier pass;
- manifest bounds exactly `2026-06-30..2026-07-28`;
- `settlement_end=2026-08-21`;
- `top_k=5` everywhere it appears;
- at least one filled entry, filled exit, and settled cohort;
- no position remains open after settlement;
- NAV is non-constant when fills exist;
- cash/trades/positions/NAV reconciliation all true;
- 20/40/70 bps scenarios exist and cost monotonicity passes;
- both project live flags and every package live flag remain false;
- frozen input hashes are unchanged after the run.

If any requirement fails, stop; do not run Stage B.

- [ ] **Step 5: Run frozen Top 50 and Top 5 packages only after probe acceptance**

Use separate output parents and otherwise identical arguments:

```powershell
.venv\Scripts\python.exe -m pulsestock --config config.yaml portfolio-evaluate-history `
  --model artifacts/lightgbm_ranker.joblib `
  --output outputs/portfolio_validation/historical_frozen/top50 `
  --evaluation-start 2026-06-30 `
  --evaluation-end 2026-07-28 `
  --top 50 `
  --horizon 18

.venv\Scripts\python.exe -m pulsestock --config config.yaml portfolio-evaluate-history `
  --model artifacts/lightgbm_ranker.joblib `
  --output outputs/portfolio_validation/historical_frozen/top5 `
  --evaluation-start 2026-06-30 `
  --evaluation-end 2026-07-28 `
  --top 5 `
  --horizon 18
```

Do not alter configuration or inputs between commands.

- [ ] **Step 6: Write factual logs**

For each command, record start/end timestamps, elapsed seconds, exit code, stdout/stderr summary, input hashes, experiment ID, package path, artifact hashes, row counts, date bounds, Top-K, signal/settled/rejected counts, reconciliation, cost scenarios, research/paper gate states, live flags, and any stop-loss event. Do not interpret research validity; Task 6 owns that judgment.

### Task 6: Consolidated Verification and Independent Quantitative Audit

**Routing:** `gpt-5.6-sol`, reasoning `xhigh`.

**Ownership:**

- Read all phase source, tests, plans, logs, and packages.
- Create `.superpowers/sdd/2026-08-23-historical-out-of-sample-evaluation/final-audit.md`.
- Do not modify production code, tests, config, input data, packages, model, or live flags.
- Do not rerun a full real-data evaluation unless a specific missing acceptance fact cannot be derived from the frozen packages; if needed, stop and report the gap instead of expanding scope.

- [ ] **Step 1: Run one consolidated test pass**

Run:

```powershell
.venv\Scripts\python.exe -m pytest tests/test_stock_catalog.py tests/test_stock_catalog_runtime.py tests/test_universe.py tests/test_pipeline.py tests/test_model_validation.py tests/test_historical_evaluation.py tests/test_binance_stocks.py tests/test_execution_prices.py tests/test_forward_validation.py tests/test_portfolio_backtest.py tests/test_metrics.py tests/test_portfolio_metrics.py tests/test_research_manifest.py tests/test_model_promotion.py tests/test_cli.py tests/test_automation.py -q
```

Expected: exit code zero. This is the sole final acceptance suite; do not repeat it without a concrete failure or unresolved risk.

- [ ] **Step 2: Perform graph-based change and impact review**

Update the graph, then use `detect_changes_tool`, `get_affected_flows_tool`, `get_impact_radius_tool(max_depth=2)`, and `query_graph_tool(pattern="tests_for")` for `resolve_historical_evaluation_window`, `score_rows_by_date`, `build_historical_ranking`, and `command_portfolio_evaluate_history`. Inspect source only where the graph cannot answer a specific review question.

- [ ] **Step 3: Reverify both frozen packages independently**

Require exact seven-file sets, strict JSON/CSV schemas, experiment/hash consistency, immutable inputs, bounded NAV dates, Top-K consistency, settlement facts, reconciliation, cost monotonicity, and all false live fields. Recompute rather than copying the run log.

- [ ] **Step 4: Apply the quantitative decision hierarchy**

Report separate verdicts for:

1. engineering acceptance;
2. out-of-sample/date-bound validity;
3. Top-50 primary research gates;
4. Top-5 diagnostic findings;
5. prospective paper gates;
6. live safety;
7. model-routing proportionality.

Do not treat historical reconstructed cohorts as prospective paper observations. Do not infer paper or live qualification from a research-candidate pass. If the sample's 20 signal sessions are too small for a durable conclusion, state that limitation explicitly even if thresholds pass.

- [ ] **Step 5: Audit actual routing**

For each task, compare the actual spawned model and reasoning effort to the matrix. Confirm that bounded execution/documentation used Luna, standard integration used Terra, complex leakage/scoring and final judgment used Sol, no task used unjustified `ultra`, and no architecture or research judgment was delegated to Luna.

- [ ] **Step 6: Publish the final audit and phase status**

The audit must name exact package paths, commands, hashes, counts, metrics, failed/unmet gates, exclusions, incomplete future evidence, and one final routing verdict: `routing_pass` or `routing_fail`. Mark the phase complete only when the requested verified artifacts and audit exist; logs or partial packages alone are not completion.

## Execution Order

```text
Task 1 strict window/leakage guard
              |
              v
Task 2 historical daily scores
              |
              v
Task 3 Top-K consistency repair
              |
              v
Task 4 historical CLI/package
              |
              v
Task 5 overlap control -> Top5 probe -> conditional Top50/Top5 frozen runs
              |
              v
Task 6 consolidated verification and independent audit
```

Tasks are sequential because later interfaces and evidence depend on earlier reviewed contracts. Do not parallelize production edits across shared files.

## Plan Self-Review

- Spec coverage: every allowed deliverable maps to Tasks 1-6; every explicit exclusion appears in global or task-level constraints.
- Type consistency: window, scoring, pipeline, Top-K, CLI, and output names are identical across tasks.
- Scope consistency: no task authorizes retraining, tuning, catalog rebuild, universe expansion, prospective-history fabrication, or live action.
- Evidence consistency: Top-50 and Top-5 are separate packages; the old interval is a rejection control; the only real-data evaluation interval is strictly after `production_train_end` and fully settled by current price data.
