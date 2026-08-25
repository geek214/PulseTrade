# First Source-Rating Intervention Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Repair the two remaining archive rerun defects, generate a clean `2026-08` preliminary snapshot, run one bounded Terra intervention, and give the user an auditable before/after comparison without publishing a final rating.

**Architecture:** The archive provider must first produce one deterministic current evidence batch and correct per-publisher statistics. A new pure intervention-review module then packages the immutable preliminary snapshot, queue, profiles, archive statistics, and evidence references into a bounded Terra review contract. Terra returns the existing generic `InterventionResult`; the CLI validates and persists it through `intervene`, while `publish` remains out of scope.

**Tech Stack:** Python 3.11+, immutable dataclasses, `Decimal`, canonical JSON, pytest, existing `SourceRatingUpdater`/`SourceRatingRepository`, PowerShell on Windows, external Codex Terra reviewer.

**Spec:** `docs/superpowers/specs/2026-08-17-news-source-ratings-design.md`; archive input semantics from `docs/superpowers/specs/2026-08-18-archive-source-rating-bootstrap-design.md`.

## Global Constraints

- Allowed deliverables: the two remaining archive fixes, deterministic intervention review artifacts, one regenerated preliminary snapshot, one Terra intervention, and a before/after comparison.
- Explicit exclusions: monthly scheduling/automation, final publication, `latest.json`, stock selection, portfolio monitoring, trading execution, article-archive edits, and unrelated refactors.
- `source-ratings intervene` may run only after a temporary-repository validation; `source-ratings publish` must never run in this plan.
- The first Terra pass uses `provider="codex-terra"`, `executor="codex-terra"`, and `method_version="source-rating-intervention-v1"`.
- Although the configured default adjustment limit is 10 points per axis, this first pass imposes a stricter absolute limit of 5 points per axis and always sets `override_limit=false`.
- No source is frozen or isolated in the first pass; every decision uses `source_state="active"`. A severe event is reported to the user instead of silently escalating state.
- A non-zero adjustment requires at least one directly relevant local archive evidence reference plus either two independent public references or one authoritative primary correction/retraction reference. Otherwise the adjustment is zero.
- Sources outside the deterministic priority set still receive a complete zero-adjustment decision because updater validation requires decisions to match the full queue.
- Preserve all previous preliminary artifacts; a regenerated run creates a new immutable path and must not delete or overwrite the earlier run.
- The repository has no Git metadata. Do not create worktrees or commits; record exact commands, changed files, and reviews under `.superpowers/sdd/2026-08-18-first-source-rating-intervention/`.

---

## File Structure

- Modify `pulsestock/news/source_rating_updater.py`: construct the prospective current archive evidence batch before idempotency and score the returned records rather than stale same-ID persisted objects.
- Modify `pulsestock/news/source_rating_archive_catalog.py`: separate global article identity from per-publisher article membership and attribution.
- Create `pulsestock/news/source_rating_intervention_review.py`: pure review-packet, zero-template, validation-summary, and before/after comparison functions.
- Modify `pulsestock/news/source_rating_cli.py`: inert `prepare-intervention` and `compare-intervention` command handlers.
- Modify `pulsestock/news/__init__.py`: export the new review interfaces.
- Modify `pulsestock/cli.py`: register the two non-publishing CLI commands.
- Modify `tests/test_source_rating_updater.py`: changed-corpus and stable-id idempotency regression coverage.
- Modify `tests/test_source_rating_archive_catalog.py`: shared-key per-publisher membership/reuse/credit tests.
- Create `tests/test_source_rating_intervention_review.py`: packet, template, priority, constraint, and comparison tests.
- Modify `tests/test_source_rating_cli.py`: parser, no-side-effect, packet, and comparison command tests.
- Runtime workspace `.superpowers/sdd/2026-08-18-first-source-rating-intervention/`: reports, Terra packet/result, audit output, and comparison; never a source of published ratings.

---

### Task 1: Current archive evidence batch and idempotency

**Files:**
- Modify: `pulsestock/news/source_rating_updater.py`
- Modify: `tests/test_source_rating_updater.py`
- Create: `.superpowers/sdd/2026-08-18-first-source-rating-intervention/task-1-report.md`

**Interfaces:**
- Consumes: `EvidenceRefreshResult.records`, persisted `EvidenceRecord.provider`, archive provider name `research_archive`.
- Changes: `_archive_current_batch_evidence(evidence, current) -> Sequence[EvidenceRecord]` so current returned records replace persisted archive records with the same ID.
- Guarantees: archive refresh/freshness happens before idempotency; current returned archive records replace every persisted archive record for scoring/hash purposes; unrelated providers remain untouched.

- [ ] **Step 1: Add a failing same-ID replacement test**

```python
def test_archive_refresh_uses_returned_same_id_record_not_persisted_object(tmp_path):
    old = _archive_evidence("source-a", "archive-prior-stable", value="55", reference="archive://old")
    new = _archive_evidence("source-a", "archive-prior-stable", value="82", reference="archive://new")
    updater, repository = _archive_updater(tmp_path, persisted=(old,), refreshed=(new,))
    result = updater.refresh_preliminary("2026-08", force=True)
    snapshot = repository.read_preliminary("2026-08", result.run_id)
    assert snapshot.records["source-a"].reliability_score_raw != Decimal("55.00")
    assert "archive://new" in _snapshot_references(repository, snapshot)
    assert "archive://old" not in _snapshot_references(repository, snapshot)
```

- [ ] **Step 2: Add a failing post-change idempotency test**

```python
def test_archive_changed_corpus_then_unchanged_refresh_is_idempotent(tmp_path):
    updater, repository, provider = _mutable_archive_updater(tmp_path)
    first = updater.refresh_preliminary("2026-08", force=True)
    provider.set_corpus("corpus-b")
    second = updater.refresh_preliminary("2026-08", force=True)
    third = updater.refresh_preliminary("2026-08")
    assert first.run_id != second.run_id
    assert third.status == "success"
    assert third.idempotent is True
    assert third.run_id == second.run_id
    assert len(tuple(repository.preliminary_dir.glob("2026-08-*.json"))) == 2
```

- [ ] **Step 3: Run the two tests and confirm RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_source_rating_updater.py -k "returned_same_id or changed_corpus_then_unchanged" -q
```

Expected: the old same-ID record survives or the third refresh is non-idempotent.

- [ ] **Step 4: Implement current-batch reconstruction before input hashing**

```python
def _archive_current_batch_evidence(
    persisted: Sequence[EvidenceRecord],
    refreshed: Sequence[EvidenceRecord],
) -> Sequence[EvidenceRecord]:
    def is_archive(record: EvidenceRecord) -> bool:
        provider = record.metadata.get("provider") if isinstance(record.metadata, Mapping) else None
        return provider == "research_archive" or (record.evidence_type or "").startswith("archive_")

    unrelated = [record for record in persisted if not is_archive(record)]
    returned = [record for record in refreshed if is_archive(record)]
    by_id = {record.evidence_id: record for record in (*unrelated, *returned)}
    return tuple(by_id[key] for key in sorted(by_id))
```

For `research_archive`, refresh and validate first, construct the prospective batch from unrelated persisted evidence plus the returned archive records, then calculate the input hash and perform idempotency. Do not hash the entire append-only archive evidence store. Keep the existing order for non-archive providers.

- [ ] **Step 5: Test stale, changed, and legacy behavior together**

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_source_rating_updater.py -k "archive or idempotent or evidence_provider" -q
```

Expected: all selected tests pass; stale archive refresh still fails and legacy providers retain existing behavior.

- [ ] **Step 6: Write task evidence**

Write the exact RED/GREEN commands, results, and changed-file inventory to `.superpowers/sdd/2026-08-18-first-source-rating-intervention/task-1-report.md`.

---

### Task 2: Per-publisher membership for shared article identities

**Files:**
- Modify: `pulsestock/news/source_rating_archive_catalog.py`
- Modify: `tests/test_source_rating_archive_catalog.py`
- Create: `.superpowers/sdd/2026-08-18-first-source-rating-intervention/task-2-report.md`

**Interfaces:**
- Consumes: canonical global `article_key`, normalized publisher identity, archive row symbols/dates.
- Produces: deterministic `publisher_articles[publisher][article_key]` membership alongside global article identity.
- Guarantees: every publisher that carries a shared article receives one unique-article membership and its own occurrence reuse/symbol/date attribution; global unique corpus counts remain deduplicated.

- [ ] **Step 1: Strengthen the shared-key test**

```python
def test_shared_article_key_counts_membership_for_each_publisher(tmp_path):
    archive = _archive(tmp_path, [
        _row("Publisher A", article_id="shared", symbol="AAA"),
        _row("Publisher B", article_id="shared", symbol="BBB"),
        _row("Publisher B", article_id="shared", symbol="BBB"),
    ])
    snapshot = _sync_snapshot(tmp_path, archive)
    left = _stats_named(snapshot, "Publisher A")
    right = _stats_named(snapshot, "Publisher B")
    assert left.unique_articles == 1
    assert right.unique_articles == 1
    assert left.article_reuse_counts == (1,)
    assert right.article_reuse_counts == (2,)
    assert left.distinct_symbols == 1
    assert right.distinct_symbols == 1
```

- [ ] **Step 2: Add deterministic earliest-credit attribution coverage**

```python
def test_shared_article_earliest_credit_uses_each_publishers_own_rows(tmp_path):
    snapshot = _shared_article_snapshot(
        tmp_path,
        publisher_a_at="2026-07-01T12:00:00Z",
        publisher_b_at="2026-07-01T12:05:00Z",
    )
    assert _stats_named(snapshot, "Publisher A").earliest_symbol_day_credit == Decimal("1")
    assert _stats_named(snapshot, "Publisher B").earliest_symbol_day_credit == Decimal("0")
```

- [ ] **Step 3: Run the tests and confirm RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_source_rating_archive_catalog.py -k "shared_article" -q
```

Expected: Publisher B exists but has zero unique articles/reuse under the current owner-only logic.

- [ ] **Step 4: Split global identity from publisher membership**

During the one-pass scan, retain:

```python
global_articles: dict[str, GlobalArticleAggregate] = {}
publisher_articles: dict[str, dict[str, PublisherArticleAggregate]] = {}

global_item = global_articles.setdefault(article_key, GlobalArticleAggregate(article_key))
global_item.observe(row)
publisher_item = publisher_articles.setdefault(publisher, {}).setdefault(
    article_key,
    PublisherArticleAggregate(article_key),
)
publisher_item.observe(row)
```

Use `global_articles` for corpus hashes/global maxima and `publisher_articles` for `unique_articles`, `article_reuse_counts`, symbols, active dates, first/last timestamps, and publisher credit candidates. Sort publishers and article keys before constructing public tuples.

- [ ] **Step 5: Run catalog/provider regressions**

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_source_rating_archive_catalog.py tests/test_source_rating_archive_provider.py -q
```

Expected: all pass, except the documented Windows symlink privilege skip.

- [ ] **Step 6: Write task evidence**

Write `.superpowers/sdd/2026-08-18-first-source-rating-intervention/task-2-report.md`.

---

### Task 3: Deterministic Terra review packet and comparison

**Files:**
- Create: `pulsestock/news/source_rating_intervention_review.py`
- Modify: `pulsestock/news/source_rating_cli.py`
- Modify: `pulsestock/news/__init__.py`
- Modify: `pulsestock/cli.py`
- Create: `tests/test_source_rating_intervention_review.py`
- Modify: `tests/test_source_rating_cli.py`
- Create: `.superpowers/sdd/2026-08-18-first-source-rating-intervention/task-3-report.md`

**Interfaces:**
- Produces: `build_intervention_review_packet(repository, period) -> Mapping[str, Any]`.
- Produces: `build_zero_adjustment_template(packet, completed_at) -> InterventionResult`.
- Produces: `compare_intervention(preliminary, result) -> Mapping[str, Any]`.
- Produces CLI commands:
  - `source-ratings prepare-intervention --period YYYY-MM --output DIR`
  - `source-ratings compare-intervention --period YYYY-MM --input FILE --output FILE`

- [ ] **Step 1: Write a failing packet-binding test**

```python
def test_review_packet_binds_preliminary_queue_profiles_and_evidence(tmp_path):
    repository = _populated_repository(tmp_path, source_count=3)
    packet = build_intervention_review_packet(repository, "2026-08")
    assert packet["period"] == "2026-08"
    assert packet["preliminary_run_id"] == "run-a"
    assert packet["preliminary_input_hash"] == "hash-a"
    assert packet["methodology_version"] == "v1"
    assert set(packet["items"]) == set(packet["queue"])
    assert all(packet["items"][key]["evidence_references"] for key in packet["items"])
```

- [ ] **Step 2: Write failing priority and zero-template tests**

```python
def test_priority_is_deterministic_and_template_covers_full_queue(tmp_path):
    packet = build_intervention_review_packet(_priority_repository(tmp_path), "2026-08")
    result = build_zero_adjustment_template(packet, completed_at=NOW)
    assert packet["priority_policy"]["top_influence_count"] == 30
    assert len(result.decisions) == len(packet["queue"])
    assert all(decision.reliability_adjustment == 0 for decision in result.decisions.values())
    assert all(decision.influence_adjustment == 0 for decision in result.decisions.values())
    assert all(decision.source_state == "active" for decision in result.decisions.values())
```

Priority set is the deterministic union of: top 30 by influence score, every tier-B source, every fallback-category source with influence at least 40, every axis separation of at least 50, and every severe/conflict queue reason. Stable sorting is by descending priority count, descending influence, then `source_id`.

- [ ] **Step 3: Write a failing comparison test**

```python
def test_comparison_reports_only_bounded_audited_changes(tmp_path):
    preliminary, result = _comparison_fixture(tmp_path, reliability_adjustment="-3", influence_adjustment="2")
    comparison = compare_intervention(preliminary, result)
    row = comparison["changed"][0]
    assert row["reliability_before"] == "80.30"
    assert row["reliability_after"] == "77.30"
    assert row["influence_before"] == "44.36"
    assert row["influence_after"] == "46.36"
    assert comparison["max_absolute_adjustment"] == "3.00"
```

- [ ] **Step 4: Run the new tests and confirm RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_source_rating_intervention_review.py tests/test_source_rating_cli.py -k "intervention or review_packet or comparison" -q
```

Expected: imports/commands do not exist.

- [ ] **Step 5: Implement canonical review artifacts**

Each packet item contains exact fields:

```python
{
    "source_id": source_id,
    "display_name": profile.display_name,
    "category": profile.source_category,
    "queue_reasons": list(queue[source_id]),
    "priority_reasons": priority_reasons,
    "reliability_score_raw": record.reliability_score_raw,
    "influence_score_raw": record.influence_score_raw,
    "tier": record.tier,
    "confidence": record.confidence,
    "coverage": record.coverage,
    "reliability_dimensions": record.reliability_dimensions,
    "influence_dimensions": record.influence_dimensions,
    "evidence_basis": record.evidence_basis,
    "evidence_references": evidence_references,
    "archive_statistics": profile.metadata.get("archive", {}),
}
```

Canonical output uses sorted keys, sorted source IDs, UTF-8, a same-directory temporary file, `fsync`, and `os.replace`. Preparing/comparing never invokes a provider, changes intervention state, publishes, starts a thread, or scans the article archive.

- [ ] **Step 6: Implement strict first-pass result constraints**

`compare_intervention` rejects period/run/hash/methodology mismatches, incomplete source sets, empty evidence references, `override_limit=true`, non-active states, and any absolute adjustment over 5. It reports changed/unchanged counts, before/after values, tier changes, reasons, and evidence references without writing repository state.

- [ ] **Step 7: Register and test inert CLI commands**

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_source_rating_intervention_review.py tests/test_source_rating_cli.py -q
```

Expected: all pass; parser/import/construction creates no rating files and neither handler modifies intervention/final state.

- [ ] **Step 8: Write task evidence**

Write `.superpowers/sdd/2026-08-18-first-source-rating-intervention/task-3-report.md`.

---

### Task 4: Regenerate a clean preliminary snapshot

**Files:**
- Runtime only: a system-temporary five-source probe repository.
- Runtime only: a new immutable file under `data/news/source_ratings/preliminary/`.
- Runtime only: updated generated profiles/evidence/run/intervention/bootstrap state.
- Create: `.superpowers/sdd/2026-08-18-first-source-rating-intervention/task-4-report.md`

**Interfaces:**
- Consumes: repaired Tasks 1–3 and `source-ratings update`.
- Produces: one current `2026-08` preliminary snapshot bound to the latest exact classifier and archive evidence batch.

- [ ] **Step 1: Run consolidated verification**

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_source_rating_updater.py tests/test_source_rating_archive_catalog.py tests/test_source_rating_archive_provider.py tests/test_source_rating_intervention_review.py tests/test_source_rating_cli.py
$sourceRatingTests = Get-ChildItem tests\test_source_rating_*.py | ForEach-Object { $_.FullName }
.\.venv\Scripts\python.exe -m pytest -q $sourceRatingTests
.\.venv\Scripts\python.exe -m compileall -q pulsestock\news pulsestock\config.py pulsestock\cli.py
```

Expected: exit 0, except documented Windows symlink privilege skips.

- [ ] **Step 2: Run a five-source temporary probe**

Use `source_limit=5`, a temporary rating root and progress root, and assert success, five provisional records, no final manifest, current-batch idempotency on an immediate second refresh, and a changed-corpus fixture that supersedes rather than averages old evidence.

- [ ] **Step 3: Validate production targets**

Print and validate absolute project/config/rating/archive/progress/log paths, `project.execution_enabled=false`, no live same-period CLI process, and `data/news/source_ratings/latest.json` absent. Record the check in the task report before launch.

- [ ] **Step 4: Launch one hidden forced preliminary run**

```powershell
$python = 'D:\PulseTrade\.venv\Scripts\python.exe'
$stdout = 'D:\PulseTrade\data\news\source_ratings\logs\intervention-prep-2026-08.stdout.log'
$stderr = 'D:\PulseTrade\data\news\source_ratings\logs\intervention-prep-2026-08.stderr.log'
$process = Start-Process -FilePath $python `
  -ArgumentList '-m','pulsestock.cli','--config','config.yaml','source-ratings','update','--period','2026-08','--force' `
  -WorkingDirectory 'D:\PulseTrade' -WindowStyle Hidden `
  -RedirectStandardOutput $stdout -RedirectStandardError $stderr -PassThru
```

Wait at most 60 seconds for `preliminary_written` or `failed`. If no checkpoint appears, stop only the process just launched and preserve evidence.

- [ ] **Step 5: Validate the new artifact**

Assert period/run/input hash agreement, 125 source records, every record provisional, exactly two archive evidence records per source, exact-classifier fallback for `Reuters Videos` and `Yahoo Finance Video`, and no final manifest. Preserve the old preliminary artifact.

- [ ] **Step 6: Write task evidence**

Record PID/exit evidence, paths, counts, hashes, old/new artifact paths, category changes, and timing in `.superpowers/sdd/2026-08-18-first-source-rating-intervention/task-4-report.md`.

---

### Task 5: Prepare and execute the bounded Terra review

**Files:**
- Create: `.superpowers/sdd/2026-08-18-first-source-rating-intervention/review-packet.json`
- Create: `.superpowers/sdd/2026-08-18-first-source-rating-intervention/intervention-template.json`
- Create: `.superpowers/sdd/2026-08-18-first-source-rating-intervention/terra-intervention.json`
- Create: `.superpowers/sdd/2026-08-18-first-source-rating-intervention/task-5-report.md`

**Interfaces:**
- Consumes: the new immutable preliminary binding and full intervention queue.
- Produces: one complete `InterventionResult` for provider/executor `codex-terra`, method `source-rating-intervention-v1`.

- [ ] **Step 1: Generate the packet and zero template**

```powershell
.\.venv\Scripts\python.exe -m pulsestock.cli --config config.yaml source-ratings prepare-intervention --period 2026-08 --output .superpowers\sdd\2026-08-18-first-source-rating-intervention
```

Assert packet/template bindings match the new preliminary run/input hash/methodology and decisions cover all 125 queued sources.

- [ ] **Step 2: Give Terra the bounded decision policy**

Terra reads the packet first. It deeply reviews only `priority=true` items. Non-priority decisions remain zero with reason `No evidence-backed adjustment; retained provisional baseline`. A non-zero adjustment must state the anomaly or reliability evidence, cite required references, remain within ±5, keep `override_limit=false`, and use `source_state=active`.

- [ ] **Step 3: Apply first-pass scoring rules**

- Reliability: do not change a category prior merely because the outlet is famous. Adjust only for directly relevant correction/retraction, sourcing, editorial-independence, or ownership evidence.
- Influence: adjust only for demonstrated archive distortion not already represented by the five proxy formulas. Do not reward brand recognition.
- Confidence remains metadata and is not directly overridden by intervention.
- If public evidence is insufficient or contradictory, use a zero adjustment and explain the uncertainty.

- [ ] **Step 4: Validate Terra output structurally without repository writes**

```powershell
.\.venv\Scripts\python.exe -m pulsestock.cli --config config.yaml source-ratings compare-intervention --period 2026-08 --input .superpowers\sdd\2026-08-18-first-source-rating-intervention\terra-intervention.json --output .superpowers\sdd\2026-08-18-first-source-rating-intervention\comparison-draft.json
```

Expected: source set 125, binding exact, maximum absolute adjustment at most 5, no overrides, no frozen/isolated states, and every non-zero decision has the required evidence references.

- [ ] **Step 5: Write task evidence**

Record Terra model/effort, review start/end, priority count, changed/unchanged count, maximum adjustment, evidence domains, and validation output in `task-5-report.md`. Do not invoke `intervene` or `publish` yet.

---

### Task 6: Validate in isolation, persist intervention, and compare

**Files:**
- Runtime only: a system-temporary copy of the current rating repository for dry-run validation.
- Modify at runtime: `data/news/source_ratings/state/intervention/2026-08.json` and `state/run/2026-08.json` through the existing updater.
- Create: `.superpowers/sdd/2026-08-18-first-source-rating-intervention/comparison.json`
- Create: `.superpowers/sdd/2026-08-18-first-source-rating-intervention/comparison.md`
- Create: `.superpowers/sdd/2026-08-18-first-source-rating-intervention/final-report.md`

**Interfaces:**
- Consumes: validated `terra-intervention.json`.
- Produces: durable `intervention_complete` state and an auditable before/after report; no final rating artifact.

- [ ] **Step 1: Test the exact result against a temporary repository copy**

Copy the rating repository to a system temporary directory, override only the rating/progress roots, and run:

```powershell
.\.venv\Scripts\python.exe -m pulsestock.cli --config $tempConfig source-ratings intervene --period 2026-08 --input .superpowers\sdd\2026-08-18-first-source-rating-intervention\terra-intervention.json
```

Assert exit 0, `intervention_complete`, exact run/hash/provider binding, complete 125-decision source set, and no temporary final manifest.

- [ ] **Step 2: Revalidate production safety gates**

Assert no live same-period rating CLI, the new preliminary remains current, intervention state is still pending and bound to it, trading execution is disabled, and `latest.json` remains absent.

- [ ] **Step 3: Persist the production intervention**

```powershell
.\.venv\Scripts\python.exe -m pulsestock.cli --config config.yaml source-ratings intervene --period 2026-08 --input .superpowers\sdd\2026-08-18-first-source-rating-intervention\terra-intervention.json
```

Do not run `source-ratings publish`.

- [ ] **Step 4: Verify durable state**

Assert command exit 0, phase `intervention_complete`, provider `codex-terra`, 125 decisions, exact preliminary binding, every adjustment within ±5, no override/frozen/isolated decisions, and publication status remains `not_published`. Confirm `latest.json` is absent.

- [ ] **Step 5: Generate the final comparison**

```powershell
.\.venv\Scripts\python.exe -m pulsestock.cli --config config.yaml source-ratings compare-intervention --period 2026-08 --input .superpowers\sdd\2026-08-18-first-source-rating-intervention\terra-intervention.json --output .superpowers\sdd\2026-08-18-first-source-rating-intervention\comparison.json
```

Render `comparison.md` from the same canonical object. It contains changed sources sorted by absolute adjustment, unchanged count, before/after reliability and influence, tier changes, reason, evidence references, priority reasons, and explicit `not_published` status.

- [ ] **Step 6: Run final read-only acceptance**

Check that the old and new preliminary artifacts still exist, no final artifact/manifest was created, and a second `intervene` call with the same result returns idempotent success without changing the persisted result.

- [ ] **Step 7: Write final evidence**

Write `.superpowers/sdd/2026-08-18-first-source-rating-intervention/final-report.md` with exact commands/results, changed/generated file inventory, Terra audit metadata, dry-run and production intervention evidence, comparison summary, and any incomplete stage.

---

## Acceptance Criteria

- Both residual archive defects have focused regression tests and pass the full source-rating suite.
- A new `2026-08` preliminary artifact reflects the exact classifier and current evidence batch; the earlier preliminary artifact is preserved.
- Terra returns exactly 125 decisions, with non-zero changes only for evidence-backed priority sources and every absolute adjustment at most 5.
- The intervention is validated in a temporary repository before production persistence.
- Production state reaches `intervention_complete`, while `latest.json` and final artifacts remain absent.
- The user receives a deterministic before/after comparison and can approve, reject, or request another bounded adjustment pass before any final publication or monthly automation is planned.
