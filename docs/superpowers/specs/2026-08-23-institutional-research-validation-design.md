# PulseTrade Existing-Pool Quant Validation Design

## Objective

Reuse the completed canonical U.S. stock catalog and convert the existing 18-trading-day IVV large-cap ranker into a reproducible, portfolio-level paper research candidate. This design integrates existing assets; it does not rebuild the stock pool.

## Verified Project Baseline

### Existing assets to reuse

- `data/stocks/binance_us_stock_manifest.json` is the sole active catalog pointer.
- The active immutable release contains 3,394 currently order-supported and buyable U.S.-listed operating-company securities.
- Catalog rows already contain Binance constraints, Nasdaq identity and classification, SEC CIK/issuer identity, bilingual names, taxonomy tags, review status, and exclusions.
- Canonical Parquet files are hash-verified by `canonical_artifact_sha256`.
- Three release directories already exist under `data/stocks/releases/`.
- Raw Binance and Nasdaq source envelopes are retained immutably.
- The active predictive universe is the current IVV top 400; 397 current IVV symbols overlap the canonical 3,394-stock catalog.
- The primary predictive model is the existing 18-day LightGBM cross-sectional ranker.
- Paper execution exists; `project.execution_enabled` and `execution.live_enabled` are both false.

### Confirmed integration gaps

- `pulsestock.universe.research_symbols` currently intersects IVV with `data/binance/stocks_universe.csv`, the raw current Binance product cache, rather than loading the canonical manifest-selected stock catalog.
- `pulsestock.pipeline.build_latest_ranking` also merges the raw current Binance cache directly.
- No reusable runtime loader currently resolves and verifies `canonical_artifacts.stock_pool` from the active catalog manifest.
- `update_binance_product_history` can append observed product states, but `data/binance/binance_products_history.parquet` is not currently present and only one raw Binance exchange-info snapshot is available.
- Existing historical backtests therefore use a fixed current universe and cannot claim historical point-in-time membership.
- Existing top-k cost-adjusted horizon metrics are predictive diagnostics, not a portfolio NAV simulation.

## Chosen Approach

Use the existing canonical catalog as the research membership and identity authority, retain the latest raw Binance cache only as a current execution-status check, and keep the model universe at the current IVV top 400 intersected with the canonical catalog. Label historical evaluation explicitly as fixed-universe research. Start accumulating future tradability observations rather than reconstructing unavailable historical states. Build next-session execution, staggered 18-day portfolio accounting, reproducibility manifests, and evidence-based paper promotion around the unchanged ranker.

## Rejected Alternatives

### Rebuild the stock pool

Rejected because the 3,394-stock catalog, taxonomy, identity, releases, manifests, and review artifacts already exist.

### Expand the model immediately to all 3,394 stocks

Rejected because the current data, model, blind tests, and forward snapshots were built around the IVV large-cap universe. Expansion changes liquidity, missing-data, corporate-action, and model-distribution assumptions and requires a separate research design.

### Reconstruct 2021-present historical membership now

Rejected as a current blocking requirement because the repository does not contain the required historical daily snapshots. The existing backtest will instead disclose fixed-universe survivorship limitations, while future observations accumulate prospectively.

## Data Authority and Flow

1. The active stock manifest resolves the immutable canonical stock-pool Parquet and verifies its SHA-256.
2. Current IVV top 400 is intersected with canonical eligible symbols to form the model universe.
3. The current raw Binance cache may further block execution when a canonical symbol is no longer buyable, but it cannot add a non-canonical security to research.
4. Price data and point-in-time fundamental events feed the unchanged 18-day feature/model pipeline.
5. Signals produced after the close of `T` enter no earlier than the next available trading-session open.
6. Daily signals form unlevered long-only cohorts held for 18 trading sessions.
7. Portfolio reports, cost stress, manifests, and promotion decisions are emitted separately from ranking diagnostics.
8. Forward snapshots accumulate under a frozen experiment ID; legacy same-close snapshots remain readable but cannot qualify promotion.

## Allowed Deliverables

1. Canonical catalog runtime loading and hash verification.
2. IVV/canonical intersection and coverage diagnostics in training and ranking paths.
3. Prospective Binance product-history persistence using the existing history contract.
4. Next-session executable-price resolution.
5. Long-only staggered-cohort portfolio simulation for the current 18-day model.
6. Portfolio return, risk, turnover, exposure, liquidity, and cost-stress reports.
7. Reproducible experiment manifests and research/paper promotion gates.
8. Portfolio-aware forward validation and a research-only CLI.
9. A frozen qualifying evaluation and a six-month paper observation period.

## Explicit Exclusions

- Rebuilding the stock catalog, taxonomy, security master, bilingual names, review queue, or release system.
- Expanding the predictive model from the current IVV universe to all 3,394 stocks.
- Fabricating or silently inferring historical catalog snapshots.
- New model families, feature mining, Chronos, or deep learning.
- High-frequency data, market making, short selling, leverage, options, or intraday alpha.
- News/global-market overlays as promotion evidence.
- Broker integrations, real orders, transfers, credentials, scheduling, deployment, or live enablement.

## Runtime Contracts

### Canonical catalog loader

`load_active_stock_catalog(settings: Settings) -> ActiveStockCatalog`

`ActiveStockCatalog` contains:

- `release_id: str`
- `observed_at_utc: pd.Timestamp`
- `stock_pool: pd.DataFrame`
- `artifact_path: Path`
- `artifact_sha256: str`
- `manifest_path: Path`

The loader fails closed when the manifest, release path, expected hash, required columns, unique symbols, or row count is invalid.

### Active model universe

`build_active_model_universe(ivv: pd.DataFrame, catalog: ActiveStockCatalog) -> tuple[pd.DataFrame, dict[str, Any]]`

The output retains IVV rank, name, sector, and weight plus catalog identity and trading metadata. Diagnostics report IVV count, canonical count, intersection count, excluded IVV symbols, release ID, and observation timestamp.

### Portfolio result

`PortfolioBacktestResult` contains `trades`, `positions`, `nav`, and `diagnostics`.

- Signals use close-available information through `T`.
- Entry is the next valid session open plus adverse configured slippage.
- Missing next-session prices are rejected rather than forward-filled.
- Portfolio is long-only, unlevered, and cash-preserving.
- Base and stress scenarios use 20, 40, and 70 basis points round trip.
- Top 50 is the primary portfolio; Top 5 is a concentration diagnostic.
- Sector limits apply to portfolio value.

## Historical-Evidence Label

Every historical report must include:

```json
{
  "universe_method": "fixed_current_ivv_intersect_canonical_catalog",
  "point_in_time_membership": false,
  "survivorship_bias_warning": true
}
```

This warning is not waived by good performance. Only future prospectively recorded observations may claim point-in-time tradability evidence.

## Provisional Research Gates

- Catalog manifest and canonical artifact hashes verify successfully.
- Model-universe construction equals IVV intersect canonical membership; the current baseline is 397 symbols.
- No close-derived signal is filled at the same close.
- Blind-period Rank IC is at least 0.03.
- Portfolio excess return is positive after the 40 bps round-trip scenario.
- Annualized after-cost portfolio Sharpe is at least 0.80.
- Maximum drawdown is no worse than 20%.
- Maximum sector weight is no greater than 40%.
- Portfolio cash, trades, positions, and NAV reconcile exactly.
- The same immutable inputs reproduce the same experiment ID and report values.

Passing these gates produces `research_candidate`, not live authorization.

## Paper-Qualification Gates

- At least six calendar months of prospective shadow operation.
- At least 90 settled 18-day snapshots using the new entry convention.
- Forward portfolio excess return remains positive after realized costs.
- Forward Sharpe is at least 0.50 and maximum drawdown is no worse than 20%.
- No unresolved catalog-hash, price-integrity, reconciliation, drift, or slippage alert.

Passing produces `paper_qualified` only. Any live system requires a separately approved design and plan.

## Model-Routing Policy for Execution

The primary agent owns scope, architecture, source authority, ambiguous financial judgment, and final acceptance. Delegation is used only after the user authorizes execution.

- `gpt-5.6-sol` with `high` or `xhigh`: cross-cutting accounting, promotion governance, and final research judgment.
- `gpt-5.6-terra` with `high` or `max`: standard multi-file integration involving configuration and real catalog/market data.
- `luna-worker` at fixed `max`: bounded data checks, snapshot persistence, deterministic batch runs, fixtures, and documentation.
- Simple lookups remain in the primary process because delegation overhead exceeds benefit.
- No task uses `ultra`; the work remains local, reversible, paper-only, and outside security/production boundaries.

Every delegated brief must name owned files/data, permitted outputs, exclusions, verification, and the requirement not to revert or expand other work.

## Acceptance

The implementation is accepted when the current 18-day model can be evaluated through a manifest-verified canonical catalog intersection, next-session executable prices, a reconciled portfolio path, frozen research artifacts, and prospective forward evidence while leaving all live execution disabled. No acceptance claim may describe the fixed-universe historical test as point-in-time membership validation.
