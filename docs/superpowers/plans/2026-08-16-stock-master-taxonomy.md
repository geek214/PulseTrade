# Stock Master and Taxonomy Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a point-in-time Binance Stocks security master, validated PulseTrade industry taxonomy, deterministic issuer classifications, and core/satellite/watch/excluded research pools.

**Architecture:** Keep immutable source snapshots separate from normalized issuer, security, classification, and pool tables. Industry definitions are human-reviewable YAML; Python loaders validate them and create stable tabular interfaces. Initial classification is deterministic and evidence-aware: verified overrides win, SEC SIC mappings provide candidates, IVV sector is a fallback signal, and unresolved issuers remain explicitly pending.

**Tech Stack:** Python 3.10–3.12, pandas, PyArrow/Parquet, PyYAML, requests, pytest.

## Global Constraints

- Only U.S.-listed common stocks and equity REITs are eligible; exclude ETF, ETN, fund, ADR, preferred, warrant, unit, derivative, shell, and unresolved security types.
- SPY and QQQ are benchmark-only and never enter candidate trading pools.
- All 118 candidate industries start with taxonomy status `reserve`. A later evidence-backed company classification may be `active`; that does not mutate the initial taxonomy dictionary or activate an industry by name alone.
- Every active issuer has exactly one sector and one primary industry; unresolved issuers use `UNCLASSIFIED_PENDING_REVIEW`, never `Other`.
- Every normalized fact stores `observed_at` or `known_at`; historical rows are append-only and current rows are derived views.
- Binance credentials are read from the environment, never logged or persisted; this plan uses no order, account, transfer, or signed trading endpoint.
- Actual Binance API access requires separate confirmation of the read-only credential scope.
- The repository has no `.git` directory. Do not initialize Git or run commits without user authorization; each task ends with a verification checkpoint instead.
- Preserve unrelated existing files and outputs.

---

## File Structure

- Create `pulsestock/taxonomy.py`: taxonomy schema, loading, validation, and lookup.
- Create `pulsestock/security_master.py`: issuer/security normalization and point-in-time master builder.
- Create `pulsestock/classification.py`: evidence-aware primary-industry classification.
- Create `pulsestock/universe_builder.py`: core/satellite/watch/benchmark/excluded pool construction.
- Create `data/taxonomy/industry_taxonomy.yaml`: versioned 118-entry candidate industry dictionary.
- Create `data/taxonomy/sic_industry_mapping.yaml`: explicit SEC SIC-to-PulseTrade candidate mappings.
- Create `data/taxonomy/issuer_overrides.yaml`: reviewed issuer overrides with evidence metadata.
- Modify `pulsestock/binance_stocks.py`: immutable exchangeInfo snapshots and append-only product history.
- Modify `pulsestock/company_metadata.py`: consume classification tables instead of symbol-only industry prose when available.
- Modify `pulsestock/config.py`: create new stable data directories.
- Modify `config.yaml`: add taxonomy, security-master, and pool paths.
- Modify `pulsestock/cli.py`: add a guarded stock-master refresh command.
- Create `tests/test_taxonomy.py`, `tests/test_security_master.py`, `tests/test_classification.py`, `tests/test_universe_builder.py`.
- Modify `tests/test_binance_stocks.py`, `tests/test_company_metadata.py`, and `tests/test_universe.py`.

### Task 1: Versioned Industry Taxonomy

**Files:**
- Create: `pulsestock/taxonomy.py`
- Create: `data/taxonomy/industry_taxonomy.yaml`
- Test: `tests/test_taxonomy.py`

**Interfaces:**
- Produces: `TaxonomyValidationError(ValueError)`.
- Produces: `load_industry_taxonomy(path: Path) -> pd.DataFrame`.
- Produces columns: `TaxonomyVersion`, `SectorCode`, `SectorEN`, `SectorCN`, `IndustryCode`, `IndustryCN`, `Definition`, `Status`.
- Produces: `industry_lookup(frame: pd.DataFrame) -> dict[str, dict[str, str]]` keyed by `IndustryCode`.

- [ ] **Step 1: Write failing taxonomy schema tests**

```python
def test_taxonomy_has_unique_codes_and_exactly_eleven_sectors(tmp_path):
    frame = load_industry_taxonomy(Path("data/taxonomy/industry_taxonomy.yaml"))
    assert frame["SectorCode"].nunique() == 11
    assert frame["IndustryCode"].is_unique
    assert len(frame) == 118
    assert set(frame["Status"]) == {"reserve"}


def test_taxonomy_rejects_duplicate_industry_code(tmp_path):
    path = tmp_path / "taxonomy.yaml"
    path.write_text(DUPLICATE_CODE_YAML, encoding="utf-8")
    with pytest.raises(TaxonomyValidationError, match="duplicate industry code"):
        load_industry_taxonomy(path)
```

- [ ] **Step 2: Run the tests and confirm the missing-module failure**

Run: `python -m pytest tests/test_taxonomy.py -q`  
Expected: FAIL because `pulsestock.taxonomy` and the taxonomy YAML do not exist.

- [ ] **Step 3: Implement the validator and loader**

```python
class TaxonomyValidationError(ValueError):
    pass


def load_industry_taxonomy(path: Path) -> pd.DataFrame:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    version = str(document["version"])
    rows: list[dict[str, str]] = []
    for sector in document["sectors"]:
        for industry in sector["industries"]:
            rows.append(
                {
                    "TaxonomyVersion": version,
                    "SectorCode": str(sector["code"]),
                    "SectorEN": str(sector["name_en"]),
                    "SectorCN": str(sector["name_cn"]),
                    "IndustryCode": str(industry["code"]),
                    "IndustryCN": str(industry["name_cn"]),
                    "Definition": str(industry["definition"]),
                    "Status": str(industry["status"]),
                }
            )
    frame = pd.DataFrame(rows)
    _validate_taxonomy_frame(frame)
    return frame.sort_values(["SectorCode", "IndustryCode"]).reset_index(drop=True)
```

The YAML must use `version: 1.0.0`, the exact 11 permanent sector codes and exact 118 candidate industry code/name pairs from section 6.2 of the approved design. Each definition states the principal revenue activity; ambiguous marketing terms such as “AI company” are excluded from definitions. All 118 entries initially use `status: reserve`; activation is a later company-evidence decision, not a taxonomy-seeding default.

- [ ] **Step 4: Run taxonomy tests**

Run: `python -m pytest tests/test_taxonomy.py -q`  
Expected: PASS with 118 unique industries and 11 sectors.

- [ ] **Step 5: Verification checkpoint**

Record `Get-FileHash data/taxonomy/industry_taxonomy.yaml` and the passing pytest summary in the task handoff. Do not create a Git repository.

### Task 2: Immutable Binance Product Snapshots

**Files:**
- Modify: `pulsestock/binance_stocks.py`
- Modify: `tests/test_binance_stocks.py`

**Interfaces:**
- Produces: `archive_exchange_info_snapshot(settings: Settings, payload: dict[str, Any], observed_at: datetime) -> Path`.
- Produces: `update_binance_product_history(existing: pd.DataFrame, current: pd.DataFrame) -> pd.DataFrame`.
- Modifies: `refresh_binance_stock_pool` to archive raw JSON before normalization and write current CSV plus history Parquet.

- [ ] **Step 1: Add failing snapshot and history tests**

```python
def test_refresh_pool_archives_raw_payload_and_history(tmp_path):
    settings = binance_settings(tmp_path)
    client = FakeClient(EXCHANGE_INFO_PAYLOAD)
    current = refresh_binance_stock_pool(
        settings,
        client=client,
        observed_at=datetime(2026, 8, 16, 20, 30, tzinfo=timezone.utc),
    )
    snapshots = list((tmp_path / "data/binance/stocks/raw/exchange_info").glob("*.json.gz"))
    assert len(snapshots) == 1
    assert (tmp_path / "data/binance/binance_products_history.parquet").exists()
    assert current.loc[0, "Symbol"] == "AAPL"


def test_product_history_preserves_changed_tradability():
    history = update_binance_product_history(OLD_POOL, NEW_POOL)
    assert history.loc[history["Symbol"].eq("AAPL"), "CanBuy"].tolist() == [True, False]
```

- [ ] **Step 2: Run focused tests and confirm failure**

Run: `python -m pytest tests/test_binance_stocks.py -q`  
Expected: FAIL because snapshot/history interfaces and `observed_at` are absent.

- [ ] **Step 3: Implement atomic snapshot and append-only history writes**

Use `gzip.open` and `json.dump` for raw payloads. Write to a sibling `.tmp` file and replace the destination only after the compressed JSON closes successfully. History rows use `ObservedAtUtc`; deduplicate only exact `(Symbol, ObservedAtUtc)` duplicates and never collapse state changes.

- [ ] **Step 4: Run focused tests**

Run: `python -m pytest tests/test_binance_stocks.py -q`  
Expected: PASS, including existing live-order guard tests.

- [ ] **Step 5: Verification checkpoint**

Inspect the raw gzip JSON by reading it back in the test and report that no `api_key`, `api_secret`, or request header appears in any artifact.

### Task 3: Issuer and Security Master

**Files:**
- Create: `pulsestock/security_master.py`
- Test: `tests/test_security_master.py`

**Interfaces:**
- Produces: `normalise_sec_company_tickers(payload: dict[str, Any], observed_at: datetime) -> tuple[pd.DataFrame, pd.DataFrame]`.
- Produces: `build_security_master(ivv: pd.DataFrame, sec_issuers: pd.DataFrame, sec_securities: pd.DataFrame, binance: pd.DataFrame, observed_at: datetime) -> tuple[pd.DataFrame, pd.DataFrame]`.
- Issuer columns: `IssuerId`, `CIK`, `IssuerName`, `ObservedAtUtc`, `KnownAtUtc`, `SourceUri`.
- Security columns: `SecurityId`, `IssuerId`, `Symbol`, `Exchange`, `SecurityType`, `SecurityTypeConfidence`, `IsADR`, `IsBenchmark`, `ObservedAtUtc`.

- [ ] **Step 1: Add failing normalization and share-class tests**

```python
def test_share_classes_map_to_one_issuer():
    issuers, securities = normalise_sec_company_tickers(ALPHABET_SEC_PAYLOAD, OBSERVED_AT)
    assert securities.loc[securities["Symbol"].isin(["GOOG", "GOOGL"]), "IssuerId"].nunique() == 1
    assert issuers.loc[0, "IssuerId"] == "CIK:0001652044"


def test_unknown_security_type_fails_closed():
    issuers, securities = build_security_master(IVV, SEC_ISSUERS, SEC_SECURITIES, BINANCE, OBSERVED_AT)
    row = securities.loc[securities["Symbol"].eq("MYSTERY")].iloc[0]
    assert row["SecurityType"] == "UNKNOWN"
    assert row["SecurityTypeConfidence"] == 0.0
```

- [ ] **Step 2: Run focused tests and confirm failure**

Run: `python -m pytest tests/test_security_master.py -q`  
Expected: FAIL because `pulsestock.security_master` is absent.

- [ ] **Step 3: Implement stable identity normalization**

CIK is padded to ten digits and issuer ID is `CIK:<CIK>`. Security ID is `US:<EXCHANGE>:<SYMBOL>` when exchange is known and `US:UNKNOWN:<SYMBOL>` otherwise. Do not infer ADR/common-stock status from company name alone; IVV `Asset Class=Equity` and `Location=United States` may set a high-confidence common-equity candidate, while unresolved satellite securities remain `UNKNOWN`.

- [ ] **Step 4: Run focused tests**

Run: `python -m pytest tests/test_security_master.py -q`  
Expected: PASS with deterministic IDs and conservative unknown handling.

- [ ] **Step 5: Verification checkpoint**

Run the builder twice with identical fixtures and assert `pd.testing.assert_frame_equal` for both issuer and security outputs.

### Task 4: Evidence-Aware Primary Industry Classification

**Files:**
- Create: `pulsestock/classification.py`
- Create: `data/taxonomy/sic_industry_mapping.yaml`
- Create: `data/taxonomy/issuer_overrides.yaml`
- Test: `tests/test_classification.py`

**Interfaces:**
- Produces immutable `ClassificationDecision` with `issuer_id`, `sector_code`, `industry_code`, `confidence`, `status`, `source_type`, `source_uri`, `known_at`, `effective_from`, and `reason`.
- Produces: `classify_issuers(issuers: pd.DataFrame, securities: pd.DataFrame, taxonomy: pd.DataFrame, sic_map: dict[str, str], overrides: dict[str, Any], as_of: pd.Timestamp) -> pd.DataFrame`.
- Produces: `classification_review_queue(classifications: pd.DataFrame) -> pd.DataFrame`.

- [ ] **Step 1: Add failing precedence and unresolved tests**

```python
def test_reviewed_override_precedes_sic_candidate():
    result = classify_issuers(ISSUERS, SECURITIES, TAXONOMY, SIC_MAP, OVERRIDES, AS_OF)
    nvda = result.loc[result["Symbol"].eq("NVDA")].iloc[0]
    assert nvda["IndustryCode"] == "PT.IND.SEMI_DESIGN"
    assert nvda["Status"] == "active"
    assert nvda["SourceType"] == "reviewed_override"


def test_unresolved_company_is_queued_not_other():
    result = classify_issuers(UNKNOWN_ISSUER, UNKNOWN_SECURITY, TAXONOMY, {}, {}, AS_OF)
    assert result.loc[0, "Status"] == "UNCLASSIFIED_PENDING_REVIEW"
    assert result.loc[0, "IndustryCode"] == ""
```

- [ ] **Step 2: Run focused tests and confirm failure**

Run: `python -m pytest tests/test_classification.py -q`  
Expected: FAIL because the classifier does not exist.

- [ ] **Step 3: Implement explicit precedence and audit fields**

Precedence is reviewed issuer override, audited segment rule, SEC SIC candidate, IVV sector-only fallback, unresolved. SIC and sector-only results remain `candidate` unless a reviewed mapping explicitly marks them active. The override YAML keys by `IssuerId`, not ticker, so ticker changes and share classes do not duplicate classifications.

- [ ] **Step 4: Seed reviewed high-priority issuers**

Convert the existing curated symbols in `pulsestock/company_metadata.py` into issuer-level override entries only when the issuer identity is known. Each entry must include `industry_code`, `confidence`, `source_type`, `source_uri`, `known_at`, `effective_from`, and `reason`. Do not fabricate URLs; unresolved evidence stays in the review queue.

- [ ] **Step 5: Run focused tests**

Run: `python -m pytest tests/test_classification.py tests/test_company_metadata.py -q`  
Expected: PASS; no active output contains `Other`.

- [ ] **Step 6: Verification checkpoint**

Generate a fixture review queue and report counts by `Status`, `SectorCode`, `SourceType`, and confidence band.

### Task 5: Deterministic Research Pools

**Files:**
- Create: `pulsestock/universe_builder.py`
- Test: `tests/test_universe_builder.py`

**Interfaces:**
- Produces: `build_research_pools(ivv: pd.DataFrame, binance: pd.DataFrame, securities: pd.DataFrame, classifications: pd.DataFrame, benchmarks: set[str]) -> dict[str, pd.DataFrame]`.
- Returns exact keys: `core`, `satellite`, `watch`, `benchmark`, `excluded`.
- Every result row includes `Pool`, `EligibilityStatus`, and `ExclusionReasons`.

- [ ] **Step 1: Add failing pool-membership tests**

```python
def test_core_requires_ivv_common_equity_and_binance_buyable():
    pools = build_research_pools(IVV, BINANCE, SECURITIES, CLASSIFICATIONS, {"SPY", "QQQ"})
    assert pools["core"]["Symbol"].tolist() == ["AAPL"]
    assert "SPY" in pools["benchmark"]["Symbol"].tolist()


def test_unknown_and_adr_fail_closed_with_reasons():
    pools = build_research_pools(IVV, BINANCE, SECURITIES_WITH_ADR, CLASSIFICATIONS, {"SPY", "QQQ"})
    excluded = pools["excluded"].set_index("Symbol")
    assert "ADR" in excluded.loc["ADR1", "ExclusionReasons"]
    assert "UNRESOLVED_SECURITY_TYPE" in excluded.loc["MYSTERY", "ExclusionReasons"]
```

- [ ] **Step 2: Run focused tests and confirm failure**

Run: `python -m pytest tests/test_universe_builder.py -q`  
Expected: FAIL because the pool builder is absent.

- [ ] **Step 3: Implement fail-closed eligibility**

Core is IVV membership plus Binance `CanBuy=True`, eligible security type, and active classification. Satellite is non-IVV plus the same constraints. Watch contains previously known products that cannot currently be bought or have candidate classifications. Excluded contains hard asset-type failures with pipe-delimited reason codes. Benchmark membership takes precedence over all candidate pools.

- [ ] **Step 4: Run focused tests**

Run: `python -m pytest tests/test_universe_builder.py tests/test_universe.py -q`  
Expected: PASS and every input symbol appears in exactly one returned pool.

- [ ] **Step 5: Verification checkpoint**

Assert pool partitions are pairwise disjoint and their union equals the normalized input symbol set.

### Task 6: Stock-Master Orchestration and CLI

**Files:**
- Modify: `pulsestock/config.py`
- Modify: `config.yaml`
- Modify: `pulsestock/company_metadata.py`
- Modify: `pulsestock/cli.py`
- Create: `tests/test_stock_master_command.py`

**Interfaces:**
- Produces CLI command: `pulsestock stock-master --offline`.
- `--offline` consumes cached Binance/SEC inputs and never performs network calls.
- Network mode refreshes Binance only after credentials are explicitly authorized; SEC collection requires a valid configured SEC User-Agent.
- Writes the paths defined in section 15 of the approved design.

- [ ] **Step 1: Add a failing offline command test**

```python
def test_stock_master_offline_writes_all_partition_files(tmp_path, monkeypatch):
    exit_code = main(["--config", str(FIXTURE_CONFIG), "stock-master", "--offline"])
    assert exit_code == 0
    for name in ["core_pool.csv", "satellite_pool.csv", "watch_pool.csv", "excluded_pool.csv"]:
        assert (tmp_path / "data/universe" / name).exists()
```

- [ ] **Step 2: Run command test and confirm failure**

Run: `python -m pytest tests/test_stock_master_command.py -q`  
Expected: FAIL because the command and orchestration do not exist.

- [ ] **Step 3: Implement orchestration with explicit network gates**

Add an orchestration function that loads taxonomy, normalizes cached sources, builds classifications and pools, then writes Parquet/CSV outputs atomically. Offline mode raises a clear error listing missing cache files. Network mode must not silently fall back from a failed Binance refresh to an old pool while claiming freshness.

- [ ] **Step 4: Replace symbol prose fallback with formal classification data**

`enrich_company_metadata` accepts an optional classification frame. When a formal `IndustryCN` exists it wins; the existing hard-coded mapping remains a compatibility fallback only and returns `UNCLASSIFIED_PENDING_REVIEW` instead of `其他` for unknown industries.

- [ ] **Step 5: Run focused and full tests**

Run: `python -m pytest tests/test_taxonomy.py tests/test_security_master.py tests/test_classification.py tests/test_universe_builder.py tests/test_stock_master_command.py tests/test_binance_stocks.py tests/test_company_metadata.py tests/test_universe.py -q`  
Expected: PASS.

Run: `python -m pytest -q`  
Expected: all existing and new tests PASS.

- [ ] **Step 6: Verification checkpoint**

Run `pulsestock stock-master --offline` against deterministic fixtures, inspect row counts and exclusion reasons, and provide the exact artifact paths and test summary to the primary agent.
