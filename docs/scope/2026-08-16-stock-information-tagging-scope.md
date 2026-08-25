# Stock Information and Tagging Scope

## Authorized Deliverables

1. An official-source inventory of U.S. stocks available through Binance Stocks, including product/tradability fields and observation time.
2. A normalized issuer/security table sufficient to distinguish companies, share classes, benchmarks, and unresolved or ineligible security types.
3. One stable level-1 sector and one level-2 primary-industry label per resolved eligible issuer, with evidence, confidence, status, and a review queue for unresolved cases.
4. A machine-readable relationship network connecting sectors, industries, themes, and value-chain concepts; relationships must be explicit and validated.
5. Final stock-pool, classification, relationship, and exception/review artifacts with focused validation results.

## Explicit Exclusions

- News collection, daily news automation, or news-model execution.
- Earnings/filing research pipelines beyond the minimum issuer/industry evidence needed for classification.
- Price prediction, forecasting models, backtests, portfolio construction, or trading signals.
- Scheduling, recurring jobs, deployment, dashboards, and reporting systems.
- Binance order, account, balance, transfer, deposit, withdrawal, or other trading/account operations.
- Company-to-company event propagation or daily research-packet generation.

## Authorization Rule

Only work directly traceable to an authorized deliverable may be implemented. Any material addition requires a new explicit user instruction. Public/read-only source inspection may proceed; use of credentials or account sessions requires separate explicit confirmation.
