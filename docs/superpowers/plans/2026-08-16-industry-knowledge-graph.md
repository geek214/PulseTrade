# Industry Knowledge Graph Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a versioned, evidence-backed issuer/industry/theme/value-chain graph and conservative two-hop event-impact propagation for research-model consumption.

**Architecture:** Represent nodes, edges, and evidence as append-only normalized Parquet tables with YAML definitions for human-reviewed themes and industry-chain relations. Company classifications from the stock-master plan seed issuer-to-industry edges. Model-extracted relations remain candidates until evidence and confidence rules promote them.

**Tech Stack:** Python 3.10–3.12, dataclasses, pandas, PyArrow/Parquet, PyYAML, pytest.

## Global Constraints

- This plan consumes the completed stock-master interfaces and does not reimplement issuer identity or primary-industry logic.
- `IssuerId`, `IndustryCode`, and taxonomy codes are stable keys; ticker is display data only.
- Facts, candidates, and statistical correlations are separate. Correlation never creates a causal or supply-chain edge.
- All edges store `known_at`, validity interval, source, confidence, status, and model/extractor version.
- Maximum signal propagation is two hops with weights 1.0, 0.6, and 0.3 for direct, one-hop, and two-hop paths.
- Direction-unknown events may appear in research output but cannot create a directional score.
- No paid/vendor relationship data is assumed. Only public, permitted evidence is used.
- The repository is not a Git repository; use verification checkpoints and do not initialize Git.

---

## File Structure

- Create `pulsestock/knowledge_graph.py`: graph schemas, validation, persistence, point-in-time views.
- Create `pulsestock/relationship_taxonomy.py`: theme/value-chain YAML loaders and validators.
- Create `pulsestock/graph_builder.py`: build issuer/security/industry/theme/value-chain nodes and edges.
- Create `pulsestock/relation_evidence.py`: normalize evidence-backed company relations and lifecycle states.
- Create `pulsestock/impact_propagation.py`: bounded path expansion and impact scoring.
- Create `data/taxonomy/theme_taxonomy.yaml`: reviewed theme definitions and role constraints.
- Create `data/taxonomy/industry_relationships.yaml`: reviewed industry/theme/value-chain network.
- Create `tests/test_knowledge_graph.py`, `tests/test_relationship_taxonomy.py`, `tests/test_graph_builder.py`, `tests/test_relation_evidence.py`, `tests/test_impact_propagation.py`.
- Modify `pulsestock/cli.py`: graph build and validation commands.
- Modify `config.yaml`: graph paths and confidence thresholds.

### Task 1: Graph Record Schemas and Point-in-Time Store

**Files:**
- Create: `pulsestock/knowledge_graph.py`
- Test: `tests/test_knowledge_graph.py`

**Interfaces:**
- Produces frozen dataclasses `NodeRecord`, `EdgeRecord`, and `EvidenceRecord`.
- Produces `GraphBundle(nodes: pd.DataFrame, edges: pd.DataFrame, evidence: pd.DataFrame)`.
- Produces `validate_graph(bundle: GraphBundle) -> None`.
- Produces `graph_as_of(bundle: GraphBundle, as_of: pd.Timestamp) -> GraphBundle`.
- Produces `write_graph(bundle: GraphBundle, root: Path) -> None` and `load_graph(root: Path) -> GraphBundle`.

- [ ] **Step 1: Write failing graph-invariant tests**

```python
def test_graph_rejects_dangling_edge():
    bundle = GraphBundle(nodes=NODES, edges=DANGLING_EDGES, evidence=EVIDENCE)
    with pytest.raises(GraphValidationError, match="dangling"):
        validate_graph(bundle)


def test_graph_as_of_excludes_future_known_edges():
    visible = graph_as_of(BUNDLE, pd.Timestamp("2026-08-16T20:00:00Z"))
    assert "EDGE_FUTURE" not in set(visible.edges["EdgeId"])
```

- [ ] **Step 2: Run tests and confirm missing-module failure**

Run: `python -m pytest tests/test_knowledge_graph.py -q`  
Expected: FAIL because graph types do not exist.

- [ ] **Step 3: Implement exact schemas**

Node columns are `NodeId`, `NodeType`, `Name`, `AttributesJson`, `ValidFrom`, `ValidTo`, `KnownAt`, `Status`. Edge columns are `EdgeId`, `SourceNodeId`, `TargetNodeId`, `RelationType`, `Strength`, `EconomicMateriality`, `Direction`, `Confidence`, `LagDaysMin`, `LagDaysMax`, `DirectOrInferred`, `ValidFrom`, `ValidTo`, `KnownAt`, `LastVerifiedAt`, `Status`, `ExtractorVersion`. Evidence columns are `EvidenceId`, `EdgeId`, `SourceType`, `SourceUri`, `SourceDocumentId`, `PublishedAt`, `KnownAt`, `ExcerptHash`, `ReviewStatus`.

- [ ] **Step 4: Implement atomic Parquet persistence and as-of filtering**

Write each table to a temporary sibling file and replace only after a successful Parquet write. `graph_as_of` includes rows with `KnownAt <= as_of`, `ValidFrom <= as_of`, and either null `ValidTo` or `ValidTo > as_of`.

- [ ] **Step 5: Run focused tests and checkpoint**

Run: `python -m pytest tests/test_knowledge_graph.py -q`  
Expected: PASS. Report a read-after-write equality check for all three tables.

### Task 2: Theme and Industry-Relationship Taxonomies

**Files:**
- Create: `pulsestock/relationship_taxonomy.py`
- Create: `data/taxonomy/theme_taxonomy.yaml`
- Create: `data/taxonomy/industry_relationships.yaml`
- Test: `tests/test_relationship_taxonomy.py`

**Interfaces:**
- Produces `load_theme_taxonomy(path: Path) -> pd.DataFrame`.
- Produces `load_industry_relationships(path: Path, industry_codes: set[str], theme_codes: set[str]) -> pd.DataFrame`.
- Theme roles are exactly `ENABLER`, `PRODUCER`, `OPERATOR`, `ADOPTER`, `BENEFICIARY`, `RISK_EXPOSED`.

- [ ] **Step 1: Write failing taxonomy-reference tests**

```python
def test_relationships_reference_known_nodes_only():
    themes = load_theme_taxonomy(Path("data/taxonomy/theme_taxonomy.yaml"))
    relationships = load_industry_relationships(
        Path("data/taxonomy/industry_relationships.yaml"),
        industry_codes=set(INDUSTRY_TAXONOMY["IndustryCode"]),
        theme_codes=set(themes["ThemeCode"]),
    )
    assert relationships["SourceCode"].notna().all()
    assert relationships["TargetCode"].notna().all()


def test_ai_adopter_edge_cannot_claim_revenue_exposure_without_evidence():
    with pytest.raises(RelationshipTaxonomyError, match="revenue exposure"):
        load_theme_taxonomy(INVALID_AI_ADOPTER_PATH)
```

- [ ] **Step 2: Run tests and confirm failure**

Run: `python -m pytest tests/test_relationship_taxonomy.py -q`  
Expected: FAIL because taxonomy loaders and YAML files are absent.

- [ ] **Step 3: Create initial reviewed themes**

Include stable codes and definitions for AI/Generative AI, cloud computing, data-center expansion, cybersecurity, robotics/automation, autonomous driving, electric vehicles, quantum computing, commercial space, energy transition, nuclear energy, GLP-1, digital assets, defense modernization, and interest-rate sensitivity. Each theme defines in-scope evidence, out-of-scope ordinary adoption, allowed roles, and default decay horizon.

- [ ] **Step 4: Create the initial cross-industry network**

Encode reviewed `DRIVES_DEMAND_FOR` and `SENSITIVE_TO` relations for at least these chains: AI compute, cloud/data center, semiconductor manufacturing, oil and gas, payments/consumer credit, grid/electricity, GLP-1/health care, digital assets, defense/aerospace, and EV/battery. Each relation has direction, strength, materiality, lag range, rationale, and version.

- [ ] **Step 5: Run focused tests and checkpoint**

Run: `python -m pytest tests/test_relationship_taxonomy.py -q`  
Expected: PASS with no unknown codes and no duplicate relation identity.

### Task 3: Evidence-Backed Company Relationship Lifecycle

**Files:**
- Create: `pulsestock/relation_evidence.py`
- Test: `tests/test_relation_evidence.py`

**Interfaces:**
- Produces `normalise_relation_candidate(record: Mapping[str, Any], issuer_ids: set[str]) -> tuple[pd.Series, pd.Series]` for edge and evidence.
- Produces `promote_relation(edge: pd.Series, evidence: pd.DataFrame, as_of: pd.Timestamp) -> pd.Series`.
- Produces `expire_stale_relations(edges: pd.DataFrame, as_of: pd.Timestamp) -> pd.DataFrame`.

- [ ] **Step 1: Write failing promotion tests**

```python
def test_primary_source_can_promote_high_confidence_relation():
    promoted = promote_relation(CANDIDATE_EDGE, PRIMARY_SOURCE_EVIDENCE, AS_OF)
    assert promoted["Status"] == "active"


def test_news_only_relation_stays_candidate():
    result = promote_relation(CANDIDATE_EDGE, NEWS_ONLY_EVIDENCE, AS_OF)
    assert result["Status"] == "candidate"


def test_news_candidate_becomes_stale_after_ninety_days():
    result = expire_stale_relations(NEWS_EDGE_FRAME, pd.Timestamp("2026-08-16T00:00:00Z"))
    assert result.loc[0, "Status"] == "stale"
```

- [ ] **Step 2: Run tests and confirm failure**

Run: `python -m pytest tests/test_relation_evidence.py -q`  
Expected: FAIL because relation lifecycle code is absent.

- [ ] **Step 3: Implement promotion and expiry rules**

A-grade formal disclosure with confidence at least 0.90 may promote an ordinary relation. Confidence 0.75–0.89 remains reviewable and cannot become a directional model feature. News-only candidates expire after 90 days without confirmation; verified persistent company relations become stale 450 days after last verification.

- [ ] **Step 4: Test reverse disclosure without duplicate facts**

`SUPPLIES_TO` is the stored fact. `CUSTOMER_OF` is returned by a query helper and is never separately persisted. Tests must prove the reverse query has swapped source/target while retaining the same edge/evidence identity.

- [ ] **Step 5: Run focused tests and checkpoint**

Run: `python -m pytest tests/test_relation_evidence.py -q`  
Expected: PASS with deterministic status transitions.

### Task 4: Build the Issuer/Industry/Theme Graph

**Files:**
- Create: `pulsestock/graph_builder.py`
- Test: `tests/test_graph_builder.py`

**Interfaces:**
- Consumes stock-master issuer, security, classification, and taxonomy frames.
- Consumes reviewed theme and relationship frames.
- Produces `build_knowledge_graph(issuers: pd.DataFrame, securities: pd.DataFrame, classifications: pd.DataFrame, industries: pd.DataFrame, themes: pd.DataFrame, reviewed_relationships: pd.DataFrame, company_relations: pd.DataFrame, evidence: pd.DataFrame, as_of: pd.Timestamp) -> GraphBundle`.

- [ ] **Step 1: Write failing graph-builder tests**

```python
def test_builder_assigns_one_primary_industry_per_issuer():
    graph = build_knowledge_graph_from_fixtures()
    primary = graph.edges.loc[graph.edges["RelationType"].eq("PRIMARY_INDUSTRY")]
    assert primary.groupby("SourceNodeId").size().max() == 1


def test_share_classes_do_not_duplicate_issuer_theme_edges():
    graph = build_knowledge_graph_from_fixtures()
    alphabet_ai = graph.edges.loc[graph.edges["EdgeId"].eq("EDGE:CIK:0001652044:THEME:AI")]
    assert len(alphabet_ai) == 1
```

- [ ] **Step 2: Run tests and confirm failure**

Run: `python -m pytest tests/test_graph_builder.py -q`  
Expected: FAIL because the builder is absent.

- [ ] **Step 3: Implement deterministic node and edge IDs**

Use IDs such as `ISSUER:<IssuerId>`, `SECURITY:<SecurityId>`, `INDUSTRY:<IndustryCode>`, `THEME:<ThemeCode>`, and `STAGE:<StageCode>`. Edge IDs hash the relation type, source, target, valid-from date, and evidence identity; repeated builds from identical inputs must be byte-stable after sorting.

- [ ] **Step 4: Enforce classification and evidence invariants**

Pending classifications do not create `PRIMARY_INDUSTRY` edges. Candidate company relations remain in the graph with `Status=candidate` but are excluded from the active view. Reviewed taxonomy relationships have `DirectOrInferred=direct` only when manually declared; model expansion uses `inferred`.

- [ ] **Step 5: Run focused tests and checkpoint**

Run: `python -m pytest tests/test_graph_builder.py tests/test_knowledge_graph.py -q`  
Expected: PASS and repeated builds produce identical sorted tables.

### Task 5: Conservative Two-Hop Impact Propagation

**Files:**
- Create: `pulsestock/impact_propagation.py`
- Test: `tests/test_impact_propagation.py`

**Interfaces:**
- Produces `EventImpact(event_id: str, target_node_id: str, path: tuple[str, ...], hops: int, score: float, direction: float, confidence: float)`.
- Produces `propagate_event(event_edges: pd.DataFrame, graph: GraphBundle, as_of: pd.Timestamp, max_hops: int = 2) -> pd.DataFrame`.

- [ ] **Step 1: Write failing propagation tests**

```python
def test_propagation_stops_after_two_hops():
    impacts = propagate_event(EVENT_EDGES, CHAIN_GRAPH, AS_OF, max_hops=2)
    assert impacts["Hops"].max() == 2
    assert "FOURTH_NODE" not in set(impacts["TargetNodeId"])


def test_unknown_direction_never_emits_directional_score():
    impacts = propagate_event(UNKNOWN_DIRECTION_EVENT, CHAIN_GRAPH, AS_OF)
    assert impacts["DirectionalScore"].isna().all()
```

- [ ] **Step 2: Run tests and confirm failure**

Run: `python -m pytest tests/test_impact_propagation.py -q`  
Expected: FAIL because propagation code is absent.

- [ ] **Step 3: Implement path scoring**

For each traversed edge multiply event relevance, source reliability, edge strength, economic materiality, edge confidence, time decay, hop weight, and direction. Use hop weights `{0: 1.0, 1: 0.6, 2: 0.3}`. Reject inactive, stale, rejected, future-known, or out-of-validity edges. Deduplicate target results by keeping the strongest path while preserving alternate-path audit rows separately.

- [ ] **Step 4: Add cycle and correlation guards**

Track visited edge IDs per path so cycles terminate. Exclude any `CORRELATES_WITH` relation from causal propagation. Tests include a two-node cycle and a high-correlation edge that must not transmit an event.

- [ ] **Step 5: Run focused tests and checkpoint**

Run: `python -m pytest tests/test_impact_propagation.py -q`  
Expected: PASS with exact direct/one-hop/two-hop weights.

### Task 6: Graph CLI and Integrated Verification

**Files:**
- Modify: `pulsestock/cli.py`
- Modify: `config.yaml`
- Create: `tests/test_graph_command.py`

**Interfaces:**
- Produces CLI command `pulsestock build-knowledge-graph --as-of <ISO-8601>`.
- Writes `data/knowledge_graph/nodes.parquet`, `edges.parquet`, `evidence.parquet`, and `validation_summary.json`.

- [ ] **Step 1: Write failing offline graph command test**

```python
def test_graph_command_writes_validated_artifacts(tmp_path):
    exit_code = main(["--config", str(FIXTURE_CONFIG), "build-knowledge-graph", "--as-of", "2026-08-16T20:00:00Z"])
    assert exit_code == 0
    assert (tmp_path / "data/knowledge_graph/nodes.parquet").exists()
    assert (tmp_path / "data/knowledge_graph/validation_summary.json").exists()
```

- [ ] **Step 2: Run command test and confirm failure**

Run: `python -m pytest tests/test_graph_command.py -q`  
Expected: FAIL because the command is absent.

- [ ] **Step 3: Implement command and validation summary**

The summary includes node/edge/evidence counts, counts by status and relation type, dangling-node count, future-known exclusion count, primary-industry cardinality failures, and unresolved issuer count. The command exits nonzero on structural validation failure.

- [ ] **Step 4: Run focused and full tests**

Run: `python -m pytest tests/test_knowledge_graph.py tests/test_relationship_taxonomy.py tests/test_relation_evidence.py tests/test_graph_builder.py tests/test_impact_propagation.py tests/test_graph_command.py -q`  
Expected: PASS.

Run: `python -m pytest -q`  
Expected: all tests PASS.

- [ ] **Step 5: Verification checkpoint**

Build the graph from deterministic fixtures twice, compare file-level hashes, inspect validation summary, and hand the exact artifacts and test output to the primary agent.
