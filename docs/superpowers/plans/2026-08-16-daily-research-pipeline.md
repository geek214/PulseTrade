# Daily After-Close Research Pipeline Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Produce a point-in-time, evidence-traceable daily research packet after the U.S. close by combining filings, earnings, permitted news metadata, formal labels, and bounded knowledge-graph propagation.

**Architecture:** Reuse the existing research archive for raw SEC/Yahoo collection, normalize source records into a common event schema, link events to issuer and graph nodes, then generate direct/one-hop/two-hop impacts. The daily packet is a machine-readable JSON artifact; a Markdown audit summary explains sources, data gaps, and non-directional uncertainty.

**Tech Stack:** Python 3.10–3.12, pandas, PyArrow/Parquet, JSON/JSONL, zoneinfo, pytest.

## Global Constraints

- The pipeline consumes completed stock-master and knowledge-graph artifacts; it does not reclassify companies from daily news.
- Processing uses New York market dates and handles daylight-saving transitions with `zoneinfo.ZoneInfo("America/New_York")`.
- Every event stores `published_at`, `known_at`, `observed_at`, source identity, issuer identity, and evidence confidence.
- Historical joins require `known_at <= as_of`; current labels and relationships are never backfilled into prior dates.
- SEC and official company materials outrank news summaries. Licensed text is not assumed.
- Unknown direction is reportable but produces no directional model score.
- The command is research-only and cannot call execution, order, transfer, or account endpoints.
- Local scheduling is outside this plan; scheduling requires a separately reviewed automation action after the command is verified.
- The repository is not a Git repository; use verification checkpoints and do not initialize Git.

---

## File Structure

- Create `pulsestock/research_events.py`: common event schema, source reliability, point-in-time validation.
- Create `pulsestock/earnings_events.py`: filing/earnings normalization and segment metrics.
- Create `pulsestock/news_events.py`: permitted news-metadata normalization and conservative entity linking.
- Create `pulsestock/daily_research.py`: daily orchestration and research-packet construction.
- Modify `pulsestock/research_archive.py`: expose collected source records without changing raw archive semantics.
- Modify `pulsestock/fundamentals.py`: reuse filing-availability logic for event metrics.
- Modify `pulsestock/reporting.py`: atomic JSON packet and Markdown audit output.
- Modify `pulsestock/cli.py`: add `research-daily` command.
- Modify `config.yaml`: after-close, confidence, and output settings.
- Create `tests/test_research_events.py`, `tests/test_earnings_events.py`, `tests/test_news_events.py`, `tests/test_daily_research.py`.

### Task 1: Common Point-in-Time Event Schema

**Files:**
- Create: `pulsestock/research_events.py`
- Test: `tests/test_research_events.py`

**Interfaces:**
- Produces frozen `ResearchEvent` with `event_id`, `event_type`, `issuer_id`, `security_ids`, `published_at`, `known_at`, `observed_at`, `source_type`, `source_uri`, `relevance`, `source_reliability`, `direction`, `confidence`, `summary`, and `evidence_ids`.
- Produces `events_as_of(events: pd.DataFrame, as_of: pd.Timestamp) -> pd.DataFrame`.
- Produces `validate_events(events: pd.DataFrame) -> None`.

- [ ] **Step 1: Write failing time-invariant tests**

```python
def test_events_as_of_excludes_future_known_event():
    visible = events_as_of(EVENTS, pd.Timestamp("2026-08-16T20:00:00Z"))
    assert "FUTURE_EVENT" not in set(visible["EventId"])


def test_event_rejects_known_before_published_without_reason():
    with pytest.raises(EventValidationError, match="known_at"):
        validate_events(INVALID_EVENT_FRAME)
```

- [ ] **Step 2: Run tests and confirm failure**

Run: `python -m pytest tests/test_research_events.py -q`  
Expected: FAIL because the event module is absent.

- [ ] **Step 3: Implement schemas and source reliability**

Use explicit source reliability defaults: SEC/company filing `1.0`, company IR release `0.95`, exchange/regulator notice `0.95`, reputable news metadata `0.75`, model-only inference `0.50`. A model-only event remains candidate regardless of numerical score.

- [ ] **Step 4: Run tests and checkpoint**

Run: `python -m pytest tests/test_research_events.py -q`  
Expected: PASS with timezone-aware timestamps and future-data exclusion.

### Task 2: Earnings and Filing Events

**Files:**
- Create: `pulsestock/earnings_events.py`
- Modify: `pulsestock/fundamentals.py`
- Test: `tests/test_earnings_events.py`

**Interfaces:**
- Produces `build_earnings_events(filings: pd.DataFrame, facts: pd.DataFrame, issuer_id: str, as_of: pd.Timestamp) -> tuple[pd.DataFrame, pd.DataFrame]` returning events and segment metrics.
- Segment metrics include `Revenue`, `OperatingIncome`, `Capex`, `PeriodEnd`, `FiledAt`, `KnownAt`, `SourceDocumentId` when available.

- [ ] **Step 1: Write failing availability and metric tests**

```python
def test_earnings_event_uses_filing_availability_not_period_end():
    events, metrics = build_earnings_events(FILINGS, FACTS, "CIK:0000320193", AS_OF)
    assert events.loc[0, "KnownAt"] == pd.Timestamp("2026-08-01T00:00:00Z")
    assert metrics["KnownAt"].min() >= events.loc[0, "KnownAt"]


def test_missing_segment_data_is_explicit():
    events, metrics = build_earnings_events(FILINGS_WITHOUT_SEGMENTS, FACTS, ISSUER_ID, AS_OF)
    assert events.loc[0, "DataQualityFlags"] == "MISSING_SEGMENT_DATA"
```

- [ ] **Step 2: Run tests and confirm failure**

Run: `python -m pytest tests/test_earnings_events.py tests/test_fundamentals.py -q`  
Expected: FAIL because the event builder is absent.

- [ ] **Step 3: Implement event construction by accession number**

Join facts to 10-K, 10-Q, and earnings-related 8-K records by accession number and filing availability. Calculate changes only when comparable prior periods and units exist. Never substitute calendar date for filing availability.

- [ ] **Step 4: Run tests and checkpoint**

Run: `python -m pytest tests/test_earnings_events.py tests/test_fundamentals.py -q`  
Expected: PASS and all computed metrics trace to an accession number.

### Task 3: Conservative News Metadata Events

**Files:**
- Create: `pulsestock/news_events.py`
- Modify: `pulsestock/research_archive.py`
- Test: `tests/test_news_events.py`

**Interfaces:**
- Produces `build_news_events(news: pd.DataFrame, securities: pd.DataFrame, themes: pd.DataFrame, observed_at: pd.Timestamp) -> pd.DataFrame`.
- Produces `link_news_entities(title: str, publisher: str, candidate_symbols: set[str]) -> tuple[str, ...]`.

- [ ] **Step 1: Write failing entity-link and ambiguity tests**

```python
def test_explicit_ticker_links_to_issuer():
    events = build_news_events(AAPL_NEWS, SECURITIES, THEMES, OBSERVED_AT)
    assert events.loc[0, "IssuerId"] == "CIK:0000320193"


def test_ambiguous_common_word_does_not_link_symbol():
    assert link_news_entities("Apple harvest forecast rises", "Farm News", {"AAPL"}) == ()
```

- [ ] **Step 2: Run tests and confirm failure**

Run: `python -m pytest tests/test_news_events.py tests/test_research_archive.py -q`  
Expected: FAIL because news event normalization is absent.

- [ ] **Step 3: Implement conservative linking**

Prefer explicit ticker metadata and exact issuer names. Company-name-only matches require disambiguation against publisher category and known aliases. Title keyword matches may propose themes but remain candidate and cannot create active company relations.

- [ ] **Step 4: Run tests and checkpoint**

Run: `python -m pytest tests/test_news_events.py tests/test_research_archive.py -q`  
Expected: PASS with ambiguous matches excluded.

### Task 4: Daily Research Packet Builder

**Files:**
- Create: `pulsestock/daily_research.py`
- Test: `tests/test_daily_research.py`

**Interfaces:**
- Produces `build_daily_research_packet(market_date: date, as_of: pd.Timestamp, events: pd.DataFrame, graph: GraphBundle, classifications: pd.DataFrame, pools: dict[str, pd.DataFrame]) -> dict[str, Any]`.
- Packet keys are `schema_version`, `market_date`, `as_of`, `data_quality`, `direct_impacts`, `first_order_impacts`, `second_order_impacts`, `earnings`, `conflicting_evidence`, `unresolved`, and `sources`.

- [ ] **Step 1: Write failing packet-structure tests**

```python
def test_packet_separates_direct_first_and_second_order_impacts():
    packet = build_daily_research_packet(MARKET_DATE, AS_OF, EVENTS, GRAPH, CLASSIFICATIONS, POOLS)
    assert packet["direct_impacts"][0]["hops"] == 0
    assert packet["first_order_impacts"][0]["hops"] == 1
    assert packet["second_order_impacts"][0]["hops"] == 2


def test_unknown_direction_is_present_without_directional_score():
    packet = build_daily_research_packet(MARKET_DATE, AS_OF, UNKNOWN_EVENTS, GRAPH, CLASSIFICATIONS, POOLS)
    assert packet["direct_impacts"][0]["directional_score"] is None
```

- [ ] **Step 2: Run tests and confirm failure**

Run: `python -m pytest tests/test_daily_research.py -q`  
Expected: FAIL because the packet builder is absent.

- [ ] **Step 3: Implement graph propagation and audit paths**

Call `propagate_event` from the graph plan. Every impact includes event ID, issuer/security identifiers, industry, themes, score inputs, graph path, source URI, confidence, and data-quality flags. Candidate or stale edges may appear under `unresolved` but not in scored impacts.

- [ ] **Step 4: Run tests and checkpoint**

Run: `python -m pytest tests/test_daily_research.py tests/test_impact_propagation.py -q`  
Expected: PASS with no path beyond two hops.

### Task 5: Atomic Reporting and CLI

**Files:**
- Modify: `pulsestock/reporting.py`
- Modify: `pulsestock/cli.py`
- Modify: `config.yaml`
- Create: `tests/test_daily_research_command.py`

**Interfaces:**
- Produces CLI command `pulsestock research-daily --market-date YYYY-MM-DD --as-of <ISO-8601> --offline`.
- Writes `data/reports/daily/<market-date>/research_packet.json` and `audit_summary.md`.

- [ ] **Step 1: Write failing offline command test**

```python
def test_research_daily_offline_writes_packet_and_audit(tmp_path):
    exit_code = main([
        "--config", str(FIXTURE_CONFIG), "research-daily",
        "--market-date", "2026-08-14", "--as-of", "2026-08-14T22:30:00Z", "--offline",
    ])
    assert exit_code == 0
    root = tmp_path / "data/reports/daily/2026-08-14"
    assert (root / "research_packet.json").exists()
    assert (root / "audit_summary.md").exists()
```

- [ ] **Step 2: Run command test and confirm failure**

Run: `python -m pytest tests/test_daily_research_command.py -q`  
Expected: FAIL because the command is absent.

- [ ] **Step 3: Implement offline-first orchestration**

Offline mode reads cached research, stock-master, and graph artifacts and lists every missing input in one error. Network mode performs research-only collection, never trading. Use atomic writes and include input file hashes in the packet.

- [ ] **Step 4: Generate concise audit Markdown**

The audit includes run time, market date, source counts, filing/news counts, direct/one-hop/two-hop counts, unresolved classifications, stale relations, conflicting evidence, and omitted directional scores. It must not include credentials or copyrighted full article text.

- [ ] **Step 5: Run focused and full tests**

Run: `python -m pytest tests/test_research_events.py tests/test_earnings_events.py tests/test_news_events.py tests/test_daily_research.py tests/test_daily_research_command.py -q`  
Expected: PASS.

Run: `python -m pytest -q`  
Expected: all tests PASS.

- [ ] **Step 6: Verification checkpoint**

Run the command twice from identical fixtures, compare packet hashes, inspect the audit, and hand the exact paths and test output to the primary agent. Do not create a scheduled task during this plan.
