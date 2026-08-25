# Bilingual Stock and Tag Labels Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Publish lossless English/Chinese company display names and English/Chinese sector, industry, theme, and value-chain labels for the existing 3,394-stock Binance U.S. company catalog.

**Architecture:** Keep network acquisition and name-resolution policy in a focused `bilingual_names` module, then pass a point-in-time name table into the pure stock-catalog builder. Join canonical ontology labels by code; never infer classification from Chinese names. Cache every external response before republishing model artifacts.

**Tech Stack:** Python 3.10, pandas, requests, PyYAML, pytest, Parquet/CSV, Wikidata SPARQL P5531, Binance zh-CN stock pages, candidate machine translation.

## Global Constraints

- Scope is limited to stock information, tags, and stock-to-tag associations; do not add news, prediction, trading, scheduling, or UI behavior.
- Preserve all 3,394 stock symbols and current buyability, operating-equity, identity, and tag-status semantics.
- Preserve the legacy `Name` column; add `NameEN`, `NameCN`, `NameCNStatus`, `NameCNSourceUri`, and `NameCNConfidence`.
- Source priority is `binance_official`, then `public_verified`, then `candidate_translation`.
- Chinese names never modify sector/industry codes or accepted/candidate/pending status.
- Parquet remains canonical. CSV readers require `keep_default_na=False`.
- This directory is not a Git work tree, so commit steps are unavailable; record progress in the existing SDD progress file instead.

---

### Task 1: Chinese company-name acquisition and deterministic resolution

**Files:**
- Create: `pulsestock/bilingual_names.py`
- Create: `tests/test_bilingual_names.py`
- Create: `data/stocks/company_name_overrides_zh.yaml`

**Interfaces:**
- Produces: `normalise_wikidata_labels(payload: dict, observed_at: datetime) -> pd.DataFrame`.
- Produces: `resolve_bilingual_names(stock_pool: pd.DataFrame, binance_names: pd.DataFrame, public_names: pd.DataFrame, candidate_names: pd.DataFrame) -> pd.DataFrame`.
- Produces: `fetch_wikidata_labels(ciks: list[str], session: requests.Session) -> dict` using P5531 and `zh-hans,zh,en` labels.
- Produces: `fetch_candidate_translations(names: list[str], session: requests.Session) -> dict[str, str]` with bounded batches and retries.

- [ ] **Step 1: Write failing resolver tests**

```python
def test_resolution_uses_strict_source_priority_and_identity():
    stock_pool = pd.DataFrame([{"Symbol": "AAPL", "CIK": "0000320193", "Name": "Apple Inc. Common Stock"}])
    binance = pd.DataFrame([{"Symbol": "AAPL", "CIK": "0000320193", "NameCN": "苹果", "NameCNSourceUri": "https://www.binance.com/zh-CN/stocks/EQ_AAPL"}])
    public = pd.DataFrame([{"Symbol": "AAPL", "CIK": "0000320193", "NameCN": "苹果公司", "NameCNSourceUri": "https://www.wikidata.org/wiki/Q312"}])
    candidate = pd.DataFrame([{"Symbol": "AAPL", "NameCN": "苹果公司普通股"}])
    result = resolve_bilingual_names(stock_pool, binance, public, candidate)
    assert result.loc[0, "NameCN"] == "苹果"
    assert result.loc[0, "NameCNStatus"] == "binance_official"
    assert result.loc[0, "NameCNConfidence"] == 1.0
```

Also cover rejected CIK conflicts, Wikidata fallback, translation fallback, valid Chinese-character validation, stable ordering, and non-empty provenance.

- [ ] **Step 2: Run tests and confirm RED**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_bilingual_names.py -q`

Expected: collection fails because `pulsestock.bilingual_names` does not exist.

- [ ] **Step 3: Implement the pure normalizer and resolver**

Implement fixed output columns:

```python
NAME_COLUMNS = [
    "Symbol", "CIK", "NameEN", "NameCN", "NameCNStatus",
    "NameCNSourceUri", "NameCNConfidence", "NameCNObservedAtUtc",
]
```

Reject a verified source when its non-empty CIK differs from the stock-pool CIK. Require at least one CJK code point in `NameCN`. Candidate translations use confidence `0.55`; Wikidata matches use `0.90`; Binance overrides use `1.00`.

- [ ] **Step 4: Implement bounded network adapters**

Use Wikidata property `P5531` in batches of at most 150 CIKs and return the entity URI as provenance. Translate only unresolved public English names, grouping requests below 3,000 input characters. Retry HTTP 429/5xx at most three times with deterministic backoff; fail closed without silently marking a name verified.

- [ ] **Step 5: Seed the reviewed Binance override**

Add AAPL with CIK `0000320193`, Chinese name `苹果`, direct Binance zh-CN URL, status `binance_official`, observation time, and confidence `1.0`. Do not invent other Binance-official names.

- [ ] **Step 6: Run Task 1 tests and record result**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_bilingual_names.py -q`

Expected: all Task 1 tests pass.

### Task 2: Attach bilingual stock and canonical tag labels

**Files:**
- Modify: `pulsestock/stock_catalog.py:449-551`
- Modify: `tests/test_stock_catalog.py:180-290`

**Interfaces:**
- Consumes: the Task 1 name table with `NAME_COLUMNS`.
- Produces: `build_stock_catalog_artifacts(..., bilingual_names: pd.DataFrame | None = None)`.
- Produces: stock pool/tag columns `NameEN`, `NameCN`, `NameCNStatus`, `NameCNSourceUri`, `NameCNConfidence`.
- Produces: tag columns `SectorLabelEN`, `SectorLabelCN`, `IndustryLabelEN`, `IndustryLabelCN`.
- Produces: edge columns `TargetLabelEN`, `TargetLabelCN`.

- [ ] **Step 1: Extend artifact tests and confirm RED**

Add assertions equivalent to:

```python
assert set(["NameEN", "NameCN", "SectorLabelEN", "SectorLabelCN",
            "IndustryLabelEN", "IndustryLabelCN"]) <= set(artifacts["stock_tags"].columns)
assert artifacts["stock_tag_edges"][["TargetLabelEN", "TargetLabelCN"]].notna().all().all()
```

Include a pending classification fixture and require `Unclassified` / `待分类` display values without adding a fake ontology code.

- [ ] **Step 2: Run focused tests and confirm RED**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_stock_catalog.py -q`

Expected: assertions fail because bilingual artifact columns are absent.

- [ ] **Step 3: Add explicit joins by canonical code**

Join stock names one-to-one by `Symbol`; join sector/industry labels from ontology nodes by exact `Code`; join edge target labels many-to-one by exact `Target`. Raise `ValueError` on duplicate name symbols, duplicate ontology codes, missing non-pending labels, or unknown edge targets.

- [ ] **Step 4: Preserve compatibility and pending semantics**

Keep `Name` unchanged. Populate pending display labels with `Unclassified` / `待分类`, while leaving `SectorCode`/`IndustryCode`, `TagStatus`, `NeedsReview`, and `ReviewReason` untouched.

- [ ] **Step 5: Run Task 2 tests and record result**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_stock_catalog.py tests/test_bilingual_names.py -q`

Expected: all focused tests pass.

### Task 3: Point-in-time bilingual materialization

**Files:**
- Create: `scripts/materialize_bilingual_stock_catalog.py`
- Modify: `pulsestock/stock_catalog.py:597-699`
- Modify: `tests/test_stock_catalog.py:211-290`
- Create at runtime: `data/research/public/company_names_zh/<timestamp>.parquet`
- Regenerate: `data/stocks/binance_us_stock_pool.{parquet,csv}`
- Regenerate: `data/stocks/binance_us_stock_tags.{parquet,csv}`
- Regenerate: `data/stocks/binance_us_stock_tag_edges.parquet`
- Regenerate: `data/stocks/binance_us_stock_review_queue.{parquet,csv}`
- Regenerate: `data/stocks/binance_us_stock_manifest.json`

**Interfaces:**
- Consumes: immutable Binance/Nasdaq/SEC snapshots and canonical ontology artifacts.
- Produces: a cached bilingual-name snapshot and republished canonical model artifacts.

- [ ] **Step 1: Add manifest and persistence tests and confirm RED**

Require manifest counts for `binance_official`, `public_verified`, and `candidate_translation`; require name-source snapshot URI/hash; require all canonical output Parquets to preserve `NA` as a string.

- [ ] **Step 2: Implement a resumable materializer**

The script must load existing name snapshots first, query only missing CIKs/names, archive raw Wikidata/translation responses, resolve names, call the pure artifact builder, and atomically publish outputs. Network failure must preserve the prior complete snapshot rather than publish partial bilingual artifacts.

- [ ] **Step 3: Run the actual materialization**

Run: `.\.venv\Scripts\python.exe scripts\materialize_bilingual_stock_catalog.py`

Expected: 3,394 bilingual stock rows, every `NameCN` non-empty, and a manifest containing name-source coverage counts and hashes.

- [ ] **Step 4: Run focused persistence tests**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_stock_catalog.py tests/test_bilingual_names.py -q`

Expected: all focused tests pass.

### Task 4: Documentation, invariants, and independent review

**Files:**
- Modify: `data/stocks/README.md`
- Modify: `README.md`
- Modify: `.superpowers/sdd/2026-08-16-stock-master-taxonomy/progress.md`

**Interfaces:**
- Consumes: final canonical artifacts and manifest.
- Produces: documented bilingual field/status contract and verification evidence.

- [ ] **Step 1: Document bilingual semantics**

Document every new field, the three-level source priority, confidence values, canonical Parquet use, CSV `keep_default_na=False`, and the rule that Chinese names never affect classification.

- [ ] **Step 2: Run full test suite**

Run: `.\.venv\Scripts\python.exe -m pytest -q`

Expected: exit code 0 and zero failures.

- [ ] **Step 3: Run artifact invariants**

Check exactly 3,394 unique symbols; non-empty `NameEN`/`NameCN`; valid status/source/confidence on every row; full bilingual labels for every coded tag and edge target; zero unknown targets; unchanged buyability/operating-equity constraints; matching raw hashes and manifest counts; and exact `NA` ticker preservation in Parquet.

- [ ] **Step 4: Perform stratified name review**

Verify AAPL, NVDA, MSFT, TSLA, and TSM explicitly. Sample at least 20 rows from each name status and at least 20 candidate translations across market-cap deciles; reject publication if identity is wrong or the Chinese field contains no CJK characters.

- [ ] **Step 5: Request independent read-only review**

The reviewer must return `APPROVED` or evidence-backed `CHANGES_REQUESTED` for identity matching, provenance, bilingual label completeness, preserved counts/hashes, and scope compliance. The primary process independently reruns every blocking reproduction before accepting completion.
