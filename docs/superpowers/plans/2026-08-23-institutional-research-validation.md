# PulseTrade Existing-Pool Quant Validation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Reuse the completed 3,394-stock canonical catalog and turn the existing 18-day IVV large-cap ranker into a manifest-verified, portfolio-level paper research candidate without rebuilding the stock pool or enabling live trading.

**Architecture:** The active catalog manifest becomes the research membership and identity authority; current IVV top 400 intersected with that catalog remains the model universe. The raw Binance cache is retained only for current execution-status blocking. Around the unchanged ranker, add next-session entries, staggered portfolio accounting, cost/risk reporting, reproducibility manifests, promotion gates, and prospective forward evidence.

**Tech Stack:** Python 3.10-3.12, pandas, NumPy, PyArrow/Parquet, YAML/JSON/JSONL, hashlib, pytest, existing LightGBM artifacts.

**Spec:** `docs/superpowers/specs/2026-08-23-institutional-research-validation-design.md`

## Global Constraints

- Reuse `data/stocks/binance_us_stock_manifest.json` and its active immutable release; do not rebuild the stock pool.
- Keep the predictive universe at current IVV top 400 intersected with canonical catalog membership; do not expand to all 3,394 stocks.
- Keep the existing 18-day LightGBM model as the only primary candidate; freeze the 1-day track.
- Treat historical evaluation as fixed-current-universe research with an explicit survivorship warning.
- Start prospective tradability history; do not fabricate historical snapshots.
- Keep raw Binance data only as a latest execution-status check; it cannot add research members.
- A close-derived signal cannot fill at the same close.
- Portfolio is long-only, unlevered, cash-preserving, and paper-only.
- Evaluate 20, 40, and 70 bps round-trip cost scenarios.
- News/global-market overlays, Chronos, new features, and new model families are outside scope.
- `project.execution_enabled: false` and `execution.live_enabled: false` remain unchanged.
- No broker calls, real orders, credentials, scheduling, deployment, or external account actions.
- Delegated agents own only the files/data named in their task, must not revert others' work, and must not expand scope.
- The primary agent selects authoritative sources, resolves ambiguity, supervises execution, and performs final acceptance.

## Mandatory Model-Routing Matrix

This routing applies when implementation is explicitly authorized. The current planning turn does not spawn agents.

| Task | Work class | Assigned model | Reasoning | Why this tier |
|---|---|---|---|---|
| 1. Canonical catalog loader | Standard multi-file, real data | `gpt-5.6-terra` | `high` | Hash/path/schema correctness without architectural ambiguity |
| 2. Active model-universe integration | Standard multi-file integration | `gpt-5.6-terra` | `high` | Configuration and pipeline changes with focused blast radius |
| 3. Prospective product-history activation | Bounded data persistence | `luna-worker` | fixed `max` | Deterministic history/fixture work covered by the Luna rule |
| 4. Executable-price convention | Standard financial-data behavior | `gpt-5.6-terra` | `high` | Timing correctness needs careful edge-case reasoning |
| 5. Staggered portfolio accounting | Hard cross-cutting accounting | `gpt-5.6-sol` | `high` | Cash, cohorts, exits, constraints, and costs have broad correctness risk |
| 6. Portfolio metrics and cost stress | Standard quantitative implementation | `gpt-5.6-terra` | `high` | Bounded statistical calculations with real data |
| 7. Reproducibility and promotion governance | Hard cross-cutting policy | `gpt-5.6-sol` | `high` | Prevents invalid promotion and joins multiple evidence sources |
| 8. Forward validation and research CLI | Standard cross-file workflow | `gpt-5.6-terra` | `max` | Integrates artifacts, compatibility, and operator-facing output |
| 9. Probe and frozen batch evaluation | Bounded batch/data execution | `luna-worker` | fixed `max` | Repeatable data processing with explicit stop-loss and outputs |
| 10. Final acceptance audit | Ambiguous research judgment | `gpt-5.6-sol` | `xhigh` | Requires reconciling methodology, evidence, and financial interpretation |

`ultra` is intentionally not assigned: the work is local, reversible, paper-only, and does not cross production, credential, money, or irreversible boundaries. Simple lookups stay with the primary agent rather than paying delegation overhead.

## Execution Order

```text
Existing canonical catalog
        |
        v
Task 1 loader/hash verification
        |
        v
Task 2 IVV intersection integration ----> Task 3 prospective history
        |                                      |
        +------------------+-------------------+
                           v
                    Task 4 entry timing
                           |
                           v
                    Task 5 portfolio path
                           |
                           v
                    Task 6 metrics/stress
                           |
                           v
                    Task 7 promotion gate
                           |
                           v
                    Task 8 forward/CLI
                           |
                           v
                    Task 9 frozen run
                           |
                           v
                    Task 10 acceptance
```

---

### Task 1: Manifest-Verified Canonical Catalog Loader

**Routing:** `gpt-5.6-terra`, reasoning `high`.

**Ownership:**
- Create: `pulsestock/stock_catalog_runtime.py`
- Create: `tests/test_stock_catalog_runtime.py`
- Modify: `config.yaml` only for canonical manifest path.
- Excludes: catalog materialization, taxonomy, security-master, bilingual-name, and release-generation changes.

**Interfaces:**
- `ActiveStockCatalog` dataclass with `release_id`, `observed_at_utc`, `stock_pool`, `artifact_path`, `artifact_sha256`, and `manifest_path`.
- `load_active_stock_catalog(settings: Settings) -> ActiveStockCatalog`.
- Required stock-pool columns: `Symbol`, `CanBuy`, `SecurityType`, `IsOperatingEquity`, `IssuerId`, `CIK`, `IdentityStatus`, `NasdaqSector`, and `NasdaqIndustry`.

- [ ] **Step 1: Write failing active-manifest tests**

```python
def test_loader_resolves_manifest_selected_release_and_verifies_hash(settings):
    catalog = load_active_stock_catalog(settings)
    assert catalog.release_id == "release-a"
    assert catalog.artifact_path.name == "binance_us_stock_pool.parquet"
    assert catalog.stock_pool["Symbol"].is_unique


def test_loader_rejects_tampered_canonical_parquet(settings):
    tamper_with_manifest_selected_pool(settings.root)
    with pytest.raises(ValueError, match="sha256"):
        load_active_stock_catalog(settings)
```

- [ ] **Step 2: Confirm red state**

Run: `python -m pytest tests/test_stock_catalog_runtime.py -q`  
Expected: FAIL because the runtime loader does not exist.

- [ ] **Step 3: Implement fail-closed loading**

Resolve only `canonical_artifacts.stock_pool`; require that it stays under `data/stocks/releases/<release-id>/`; compare the file hash with `canonical_artifact_sha256.stock_pool`; load Parquet without converting valid ticker `NA` to null; normalize symbols to uppercase; reject duplicates, missing columns, mismatched row counts, non-operating equities, and non-buyable canonical rows.

- [ ] **Step 4: Add configuration**

```yaml
stock_catalog:
  active_manifest_path: data/stocks/binance_us_stock_manifest.json
  verify_canonical_hashes: true
  require_operating_equity: true
```

- [ ] **Step 5: Verify focused behavior**

Run: `python -m pytest tests/test_stock_catalog.py tests/test_stock_catalog_runtime.py -q`  
Expected: PASS; existing catalog-generation tests remain unchanged.

### Task 2: Integrate the Existing Catalog into the Model Universe

**Routing:** `gpt-5.6-terra`, reasoning `high`.

**Ownership:**
- Modify: `pulsestock/universe.py`
- Modify: `pulsestock/pipeline.py`
- Modify: `tests/test_universe.py`
- Create: `tests/test_pipeline.py`
- Excludes: model retraining, full-catalog expansion, and stock-catalog generation.

**Interfaces:**
- `build_active_model_universe(ivv: pd.DataFrame, catalog: ActiveStockCatalog) -> tuple[pd.DataFrame, dict[str, Any]]`.
- `research_symbols(settings)` consumes the canonical intersection.
- `build_latest_ranking(...)` attaches canonical release/identity metadata and then applies the raw Binance latest-status block.

- [ ] **Step 1: Write failing intersection tests**

```python
def test_model_universe_is_ivv_intersect_canonical_catalog():
    universe, diagnostics = build_active_model_universe(IVV, CATALOG)
    assert set(universe["Symbol"]) == set(IVV["Symbol"]) & set(CATALOG.stock_pool["Symbol"])
    assert diagnostics["canonical_release_id"] == CATALOG.release_id
    assert diagnostics["excluded_ivv_symbols"] == ["NOT_CANONICAL"]


def test_raw_binance_cache_can_block_but_cannot_add_research_symbol(settings):
    symbols = research_symbols(settings)
    assert "RAW_ONLY" not in symbols
```

- [ ] **Step 2: Confirm red state**

Run: `python -m pytest tests/test_universe.py tests/test_pipeline.py -q`  
Expected: FAIL because research membership still uses the raw Binance cache.

- [ ] **Step 3: Implement the two-authority rule**

Canonical catalog determines research membership and identity. Current raw Binance cache determines only whether an already-canonical ranked symbol is currently buyable. Preserve IVV rank/name/sector/weight and attach canonical `IssuerId`, `CIK`, catalog sector/industry, release ID, and observation timestamp.

- [ ] **Step 4: Add baseline diagnostics**

Emit current IVV count, canonical count, intersection count, excluded IVV symbols, raw-current-buyable count, and final ranked count. The present expected observation is 400 IVV rows and 397 canonical intersections, but tests calculate the intersection rather than hard-coding a permanent count.

- [ ] **Step 5: Verify pipeline isolation**

Run: `python -m pytest tests/test_universe.py tests/test_pipeline.py tests/test_binance_stocks.py -q`  
Expected: PASS; raw-only products cannot enter research and non-buyable current products can still be blocked.

### Task 3: Activate Prospective Tradability History

**Routing:** `luna-worker` at fixed `max`.

**Ownership:**
- Modify: `pulsestock/binance_stocks.py`
- Modify: `tests/test_binance_stocks.py`
- Create only synthetic artifacts inside pytest temporary directories.
- Excludes: real network calls, current catalog mutation, and historical reconstruction.

**Luna brief requirements:** Own only `pulsestock/binance_stocks.py`, `tests/test_binance_stocks.py`, and synthetic files under the test temporary directory. Do not call Binance, modify current real catalog data, revert other edits, reconstruct old observations, or expand scope. Deliver deterministic persistence and focused passing tests.

**Interfaces:**
- Reuse `update_binance_product_history(existing, current) -> pd.DataFrame`.
- Add `load_binance_product_history(settings: Settings) -> pd.DataFrame`.
- Add a configured history path and diagnostics for first observation, latest observation, observation count, and symbol count.

- [ ] **Step 1: Write failing prospective-history tests**

```python
def test_refresh_appends_distinct_observation_without_erasing_transition(tmp_path):
    first = refresh_with_fixture(tmp_path, "2026-08-23T00:00:00Z", can_buy=True)
    second = refresh_with_fixture(tmp_path, "2026-08-24T00:00:00Z", can_buy=False)
    history = load_binance_product_history(second.settings)
    rows = history.loc[history["Symbol"] == "AAA"]
    assert rows["ObservedAtUtc"].nunique() == 2
    assert rows["CanBuy"].tolist() == [True, False]
```

- [ ] **Step 2: Confirm red or incomplete state**

Run: `python -m pytest tests/test_binance_stocks.py -q`  
Expected: the new loader/diagnostics test fails while existing update tests remain green.

- [ ] **Step 3: Implement configurable prospective persistence**

Add `binance_stocks.history_path: data/binance/binance_products_history.parquet`. Preserve immutable raw snapshots and append only observed states. A missing history file returns an empty typed frame plus `history_available: false`; it never synthesizes prior rows.

- [ ] **Step 4: Verify without network access**

Run: `python -m pytest tests/test_binance_stocks.py -q`  
Expected: PASS using fake clients and temporary files only.

### Task 4: Enforce Next-Session Executable Entry Prices

**Routing:** `gpt-5.6-terra`, reasoning `high`.

**Ownership:**
- Create: `pulsestock/execution_prices.py`
- Modify: `pulsestock/forward_validation.py`
- Create: `tests/test_execution_prices.py`
- Modify: `tests/test_forward_validation.py`
- Excludes: broker execution and intraday fill models.

**Interfaces:**
- `resolve_next_session_entries(signals: pd.DataFrame, prices: pd.DataFrame) -> pd.DataFrame`.
- Output fields: `signal_date`, `entry_date`, `entry_price`, `entry_price_source`, and `rejection_reason`.

- [ ] **Step 1: Write failing timing tests**

```python
def test_close_signal_uses_next_available_session_open():
    row = resolve_next_session_entries(SIGNALS, PRICES).iloc[0]
    assert row["entry_date"] > row["signal_date"]
    assert row["entry_price_source"] == "next_session_open"


def test_missing_next_open_is_rejected_not_forward_filled():
    row = resolve_next_session_entries(MISSING_OPEN_SIGNAL, PRICES).iloc[0]
    assert pd.isna(row["entry_price"])
    assert row["rejection_reason"] == "missing_next_session_open"
```

- [ ] **Step 2: Confirm red state**

Run: `python -m pytest tests/test_execution_prices.py tests/test_forward_validation.py -q`  
Expected: FAIL because current snapshots use the signal-date adjusted close.

- [ ] **Step 3: Implement strict next-session resolution**

Use the first observed symbol trading date strictly after `signal_date`. Never substitute the signal close or a stale price. Mark existing snapshots `legacy_same_close`; keep them readable but non-qualifying.

- [ ] **Step 4: Verify timing compatibility**

Run: `python -m pytest tests/test_execution_prices.py tests/test_forward_validation.py -q`  
Expected: PASS across weekends, holidays, missing opens, and legacy snapshots.

### Task 5: Build the 18-Day Staggered Portfolio Simulator

**Routing:** `gpt-5.6-sol`, reasoning `high`.

**Ownership:**
- Create: `pulsestock/portfolio_backtest.py`
- Create: `tests/test_portfolio_backtest.py`
- Modify: `config.yaml` only under `portfolio_backtest`.
- Excludes: model scoring changes, leverage, shorts, live execution, and alpha expansion.

**Interfaces:**
- `PortfolioConfig` with initial cash, horizon, top-k, sector cap, cost, slippage, and ADV participation.
- `PortfolioBacktestResult` with `trades`, `positions`, `nav`, and `diagnostics`.
- `run_portfolio_backtest(scores, prices, universe, config) -> PortfolioBacktestResult`.

- [ ] **Step 1: Write failing accounting tests**

```python
def test_nav_reconciles_cash_and_positions_without_leverage():
    result = run_portfolio_backtest(SCORES, PRICES, UNIVERSE, CONFIG)
    assert np.allclose(result.nav["cash"] + result.nav["market_value"], result.nav["nav"])
    assert result.nav["gross_exposure"].max() <= 1.0 + 1e-9
    assert result.nav["cash"].min() >= -1e-9


def test_eighteen_daily_cohorts_exit_after_observed_sessions():
    result = run_portfolio_backtest(SCORES, PRICES, UNIVERSE, CONFIG)
    held = result.trades.query("event == 'exit'")["holding_sessions"]
    assert set(held) == {18}
```

- [ ] **Step 2: Confirm red state**

Run: `python -m pytest tests/test_portfolio_backtest.py -q`  
Expected: FAIL because only cross-sectional top-k diagnostics exist.

- [ ] **Step 3: Implement deterministic cohort accounting**

Allocate one-eighteenth of initial capital to each daily cohort, select primary Top 50, enforce 40% sector weight, cap ADV participation, leave constrained capital as cash, charge costs on entry and exit, and close after 18 observed sessions. Store intended, filled, rejected, and exit events.

- [ ] **Step 4: Add configuration**

```yaml
portfolio_backtest:
  initial_cash: 1000000.0
  horizon_days: 18
  primary_top_k: 50
  diagnostic_top_k: 5
  max_sector_weight: 0.40
  max_adv_participation: 0.01
  cost_scenarios_bps: [20.0, 40.0, 70.0]
  entry_price: next_session_open
```

- [ ] **Step 5: Verify all accounting identities**

Run: `python -m pytest tests/test_portfolio_backtest.py -q`  
Expected: PASS; cash, positions, trade costs, exits, and NAV reconcile for every date.

### Task 6: Portfolio Metrics and Cost Stress

**Routing:** `gpt-5.6-terra`, reasoning `high`.

**Ownership:**
- Create: `pulsestock/portfolio_metrics.py`
- Modify: `pulsestock/metrics.py`
- Create: `tests/test_portfolio_metrics.py`
- Modify: `tests/test_metrics.py`
- Excludes: promotion-policy decisions.

**Interfaces:**
- `portfolio_report(result, benchmark, universe_metadata) -> dict[str, Any]`.
- `cost_stress_report(scores, prices, universe, configs) -> dict[str, Any]`.
- Existing `ranking_report` gains `metric_scope: predictive_cross_section` and a non-portfolio warning.

- [ ] **Step 1: Write failing portfolio-path tests**

```python
def test_report_calculates_drawdown_from_nav_path():
    report = portfolio_report(RESULT, BENCHMARK, UNIVERSE)
    assert report["metric_scope"] == "realized_portfolio_path"
    assert report["maximum_drawdown"] == pytest.approx(-0.10)


def test_cost_stress_return_is_monotonic():
    report = cost_stress_report(SCORES, PRICES, UNIVERSE, CONFIGS)
    returns = [row["annualized_return"] for row in report["scenarios"]]
    assert returns[0] >= returns[1] >= returns[2]
```

- [ ] **Step 2: Confirm red state**

Run: `python -m pytest tests/test_metrics.py tests/test_portfolio_metrics.py -q`  
Expected: FAIL because NAV-path metrics do not exist.

- [ ] **Step 3: Implement required metrics**

Report annualized return/volatility, Sharpe, maximum drawdown, Calmar, benchmark excess, beta, tracking error, information ratio, daily/annual turnover, total costs, exposure, sector/name concentration, participation percentiles, rejection rate, and catalog/model-universe diagnostics.

- [ ] **Step 4: Add fixed-universe disclosure**

Every historical report includes `universe_method`, `point_in_time_membership: false`, and `survivorship_bias_warning: true`. Preserve old ranking fields for compatibility but label them as predictive diagnostics.

- [ ] **Step 5: Verify metrics and warnings**

Run: `python -m pytest tests/test_metrics.py tests/test_portfolio_metrics.py tests/test_portfolio_backtest.py -q`  
Expected: PASS; higher cost never improves results and the historical warning is mandatory.

### Task 7: Reproducibility Manifest and Promotion Governance

**Routing:** `gpt-5.6-sol`, reasoning `high`.

**Ownership:**
- Create: `pulsestock/research_manifest.py`
- Create: `pulsestock/model_promotion.py`
- Create: `tests/test_research_manifest.py`
- Create: `tests/test_model_promotion.py`
- Modify: `pulsestock/pipeline.py` only after rebasing on Task 2.
- Excludes: execution-engine changes and live eligibility.

**Interfaces:**
- `build_research_manifest(...) -> ResearchManifest`.
- `verify_research_manifest(manifest) -> dict[str, bool]`.
- `evaluate_research_gate(report, manifest_status, config) -> PromotionDecision`.
- `evaluate_paper_gate(forward_report, config) -> PromotionDecision`.
- States: `research_candidate`, `paper_validating`, `paper_qualified`; no live state.

- [ ] **Step 1: Write failing reproducibility and gate tests**

```python
def test_same_inputs_produce_same_experiment_id():
    assert build_research_manifest(INPUTS).experiment_id == build_research_manifest(INPUTS).experiment_id


def test_predictive_rank_ic_alone_cannot_promote_model():
    decision = evaluate_research_gate(PREDICTIVE_ONLY, VALID_MANIFEST, GATES)
    assert decision.passed is False
    assert "portfolio_report_missing" in decision.failed_checks
```

- [ ] **Step 2: Confirm red state**

Run: `python -m pytest tests/test_research_manifest.py tests/test_model_promotion.py -q`  
Expected: FAIL because reproducibility identity and portfolio evidence gates do not exist.

- [ ] **Step 3: Implement canonical experiment identity**

Hash the active catalog manifest/release/artifact, IVV file, prices, model artifact, ordered feature columns, config, and evaluation bounds. Exclude report creation time from the experiment ID.

- [ ] **Step 4: Replace the zero-only promotion rule**

Require verified hashes, next-session entries, reconciled NAV, Rank IC >=0.03, positive excess after 40 bps, Sharpe >=0.80, drawdown >=-20%, sector weight <=40%, and mandatory fixed-universe disclosure. Legacy snapshots cannot satisfy paper qualification.

- [ ] **Step 5: Verify promotion isolation**

Run: `python -m pytest tests/test_research_manifest.py tests/test_model_promotion.py tests/test_pipeline.py tests/test_automation.py -q`  
Expected: PASS; no promotion function imports or calls `AutomatedExecutionEngine`.

### Task 8: Portfolio-Aware Forward Validation and Research CLI

**Routing:** `gpt-5.6-terra`, reasoning `max`.

**Ownership:**
- Modify: `pulsestock/forward_validation.py`
- Modify: `tests/test_forward_validation.py`
- Modify: `pulsestock/cli.py`
- Create: `tests/test_cli.py`
- Modify: `README.md`
- Excludes: scheduler changes and automatic execution.

**Interfaces:**
- Forward snapshots include experiment ID, catalog release ID, signal/entry dates, price source, cohort, costs, and rejection reason.
- Adds `pulsestock --config config.yaml portfolio-validate --model artifacts/lightgbm_ranker.joblib --output outputs/portfolio_validation`.
- Atomically writes trades, positions, NAV, portfolio report, cost stress, promotion decision, and research manifest.

- [ ] **Step 1: Write failing compatibility and CLI tests**

```python
def test_legacy_same_close_snapshots_do_not_count_toward_paper_gate():
    status = aggregate_status(pd.concat([LEGACY, QUALIFYING]))
    assert status["qualifying_snapshot_count"] == len(QUALIFYING)


def test_portfolio_validate_never_changes_execution_flags(tmp_path):
    exit_code = main(["--config", str(CONFIG), "portfolio-validate", "--model", str(MODEL), "--output", str(tmp_path)])
    assert exit_code == 0
    assert read_yaml(CONFIG)["project"]["execution_enabled"] is False
    assert read_yaml(CONFIG)["execution"]["live_enabled"] is False
```

- [ ] **Step 2: Confirm red state**

Run: `python -m pytest tests/test_forward_validation.py tests/test_cli.py -q`  
Expected: FAIL because the new snapshot contract and command do not exist.

- [ ] **Step 3: Implement portfolio-aware forward evidence**

Build forward NAV from filled cohort trades, separate predictive metrics from realized portfolio results, report catalog releases and prospective history coverage, and require six calendar months plus 90 settled 18-day snapshots for `paper_qualified`.

- [ ] **Step 4: Implement atomic research artifacts**

Write into a temporary experiment directory, verify schemas/hashes, then rename to the final experiment ID. Preserve failure diagnostics without publishing partial qualifying artifacts.

- [ ] **Step 5: Verify the operator workflow**

Run: `python -m pytest tests/test_forward_validation.py tests/test_cli.py tests/test_automation.py -q`  
Expected: PASS; research validation has no scheduler or execution side effects.

### Task 9: Small Probe and Frozen Evaluation

**Routing:** `luna-worker` at fixed `max`.

**Ownership:**
- Create: generated artifacts under `outputs/portfolio_validation/`.
- Create: factual run log under `outputs/portfolio_validation/probe/`.
- Excludes: source/config edits, model tuning, network trading calls, and research judgment.

**Luna brief requirements:** Own only generated artifacts under `outputs/portfolio_validation/` and a factual run log under `outputs/portfolio_validation/probe/`. Do not edit source/config, call brokers, retrain/tune models, replace catalog data, infer historical membership, revert other work, or expand scope. Stop on the project stop-loss conditions and preserve partial diagnostics.

- [ ] **Step 1: Run a one-quarter end-to-end probe**

Verify all seven artifacts, catalog hashes, next-session entries, accounting identities, cost monotonicity, runtime progress, and bounded completion before the full run.

- [ ] **Step 2: Apply stop-loss rules**

Stop if no meaningful artifact appears for 10 minutes, any stage exceeds twice the probe baseline, completion time becomes unbounded, NAV fails reconciliation, or an input hash changes.

- [ ] **Step 3: Freeze qualifying inputs**

Record model, active catalog release, IVV snapshot, prices, features, config, and date bounds. Any change creates a new experiment ID.

- [ ] **Step 4: Run the existing blind interval**

Evaluate 2025-06-27 through 2026-06-29 for Top 50 primary and Top 5 diagnostic portfolios under 20/40/70 bps. Do not tune in response to the result.

- [ ] **Step 5: Publish the factual batch package**

Emit artifacts and exact observed gate values. The Luna worker reports facts only and does not decide whether the strategy is institutionally credible.

### Task 10: Independent Final Acceptance Audit

**Routing:** `gpt-5.6-sol`, reasoning `xhigh`.

**Ownership:** Read-only review of Tasks 1-9 outputs. No source/config/data edits and no new experiments.

**Excludes:** Source, configuration, data, model, and generated-artifact changes; live-trading authorization; new experiments.

- [ ] **Step 1: Verify project-scope compliance**

Confirm the existing stock pool was reused, model scope remained IVV/canonical intersection, historical membership was not fabricated, and live flags remained false.

- [ ] **Step 2: Verify code and test evidence**

Review changed-file impact, affected flows, focused tests, full relevant suite, artifact schemas, hashes, and accounting reconciliation.

- [ ] **Step 3: Verify quantitative interpretation**

Confirm ranking diagnostics are not represented as portfolio returns, fixed-universe survivorship limitations are explicit, cost stress is monotonic, and promotion checks use frozen values.

- [ ] **Step 4: Issue one decision**

Return exactly one of `research_candidate_pass`, `research_candidate_fail`, or `evidence_invalid`, with every failed gate and supporting artifact path. This audit cannot authorize live trading.

## Milestones

| Milestone | Engineering estimate | Completion evidence |
|---|---:|---|
| M1: Existing-pool integration | 3-5 working days | Manifest hashes verify; IVV/canonical intersection drives research |
| M2: Executable portfolio evaluation | 5-8 working days | Next-session entries and reconciled 18-day portfolio NAV |
| M3: Governance and frozen blind run | 4-6 working days | Reproducible artifacts and explicit pass/fail gate |
| M4: Prospective paper evidence | Minimum 6 calendar months | >=90 settled snapshots and paper gates evaluated |
| M5: Live-design decision | Separate user authorization | New design/spec/plan; never implicit |

## Consolidated Verification

After Tasks 1-8, run once:

```powershell
python -m pytest tests/test_stock_catalog.py tests/test_stock_catalog_runtime.py tests/test_universe.py tests/test_pipeline.py tests/test_binance_stocks.py tests/test_execution_prices.py tests/test_forward_validation.py tests/test_portfolio_backtest.py tests/test_metrics.py tests/test_portfolio_metrics.py tests/test_research_manifest.py tests/test_model_promotion.py tests/test_cli.py tests/test_automation.py -q
```

Expected: all selected tests pass; no network, broker, scheduler, or live-execution action occurs.

## Explicitly Deferred to Separate Plans

- Expanding from 397 current large-cap names to the full 3,394-stock catalog.
- Historical IVV/Binance membership reconstruction.
- Fundamental/news/knowledge-graph alpha ablations.
- Industry/style optimizer beyond the 40% sector constraint.
- Broker integration, reconciliation, capital rollout, and live kill switches.
- Shorting, leverage, intraday models, high-frequency infrastructure, and new model families.

## Plan Self-Review Checklist

- [ ] Existing stock-pool construction is never duplicated.
- [ ] Every task declares model, reasoning, ownership, exclusions, and verification.
- [ ] Luna tasks are bounded, reversible, deterministic, and contain the mandatory no-revert/no-expansion brief.
- [ ] Primary-agent responsibilities are not delegated.
- [ ] Current canonical catalog and current raw Binance status have separate authority.
- [ ] Model scope stays at IVV intersect canonical catalog.
- [ ] Historical reports disclose fixed-universe survivorship limitations.
- [ ] Live execution remains outside every task.
