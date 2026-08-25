# News Source Ratings Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the source-only news-organization rating core, persistence, shared read service, monthly scheduler, and inert CLI entry points without starting a worker or producing live ratings.

**Architecture:** Pure functions compute independent reliability and influence axes from validated immutable inputs. A repository atomically persists preliminary/final snapshots, a registry/service exposes one immutable final snapshot to readers, an updater coordinates injected evidence/intervention providers, and an optional scheduler/worker provides New York monthly timing without owning rating state.

**Tech Stack:** Python 3.10-3.12, standard-library dataclasses/typing/json/hashlib/threading/zoneinfo/pathlib, PyYAML through the existing settings loader, pytest 8.

## Global Constraints

- Scope is only news-source identity, evidence, scoring, snapshots, intervention, scheduling, configuration, and CLI lifecycle.
- Do not implement article/event/tag/entity/stock/portfolio/trading behavior or modify the existing global-news collector.
- Do not start the worker, make live network requests, generate the 2026-08 bootstrap artifact, or invoke Terra during implementation or tests.
- `reliability_score` and `influence_score` remain independent; no overall/composite field is permitted. A-E tier is derived only from final reliability.
- Use `America/New_York`; normal monthly phases are preliminary 23:00-00:00, intervention 00:00-00:30, then final publication.
- Failed/incomplete phases never advance `latest.json`; published final artifacts are immutable.
- No implicit module singleton. The host creates and injects registry/service/updater/scheduler instances.
- The workspace is not a Git repository, so tasks end with verified file inventories rather than commit commands.

---

## File Structure

- `pulsestock/news/__init__.py`: stable public imports only.
- `pulsestock/news/source_rating_models.py`: frozen value objects, enums, result types, configuration validation, JSON conversion.
- `pulsestock/news/source_rating_scoring.py`: pure rating, tier, confidence, parent/variant, and queue-trigger functions.
- `pulsestock/news/source_rating_repository.py`: profile/evidence loading, immutable JSON artifacts, hashes, run state, period lock, and atomic manifest publication.
- `pulsestock/news/source_rating_service.py`: process-local registry and consistent read service.
- `pulsestock/news/source_rating_updater.py`: evidence-provider/intervention-provider protocols and preliminary/intervention/final orchestration.
- `pulsestock/news/source_rating_scheduler.py`: New York phase calculation, due checks, retry state, interruptible worker entry point.
- `pulsestock/news/source_rating_cli.py`: inert command handlers/factory; no module import starts work.
- `pulsestock/config.py`: create the configured ratings root when general project directories are ensured.
- `pulsestock/cli.py`: add the nested `source-ratings` command and dispatch only.
- `config.yaml`: add the accepted `news_source_ratings` section.
- `tests/test_source_rating_scoring.py`: formula, validation, inheritance, confidence, and anomaly tests.
- `tests/test_source_rating_repository.py`: immutable artifact, manifest, lock, corruption, and recovery tests.
- `tests/test_source_rating_service.py`: registry reload and fixed-snapshot reads.
- `tests/test_source_rating_updater.py`: fake providers, phase ordering, audit, limits, and failure preservation.
- `tests/test_source_rating_scheduler.py`: New York boundaries, catch-up/idempotence, thread start/stop without waiting in real time.
- `tests/test_source_rating_cli.py`: parser and command lifecycle using only temporary data.

### Task 1: Models, configuration, and pure scoring

**Files:**
- Create: `pulsestock/news/__init__.py`
- Create: `pulsestock/news/source_rating_models.py`
- Create: `pulsestock/news/source_rating_scoring.py`
- Test: `tests/test_source_rating_scoring.py`

**Interfaces:**
- Produces: `RatingConfig.from_mapping`, `SourceProfile.from_mapping`, `EvidenceRecord.from_mapping`, `RatingRecord`, `RatingSnapshot`, `InterventionAdjustment`, `compute_source_rating`, `build_intervention_reasons`, `tier_for_reliability`.
- All public records are frozen dataclasses or immutable mappings/tuples.

- [ ] **Step 1: Write failing model/config tests**

```python
def test_rating_config_rejects_non_unit_weights():
    raw = valid_config_mapping()
    raw["reliability_weights"]["historical_factual_accuracy"] = 0.31
    with pytest.raises(ValueError, match="sum to 1"):
        RatingConfig.from_mapping(raw)

def test_source_profile_requires_stable_parent_identity():
    raw = valid_profile_mapping()
    raw["parent_source_id"] = ""
    with pytest.raises(ValueError, match="parent_source_id"):
        SourceProfile.from_mapping(raw)
```

- [ ] **Step 2: Run the model tests and verify they fail because the package does not exist**

Run: `python -m pytest tests/test_source_rating_scoring.py -q`
Expected: collection failure for `pulsestock.news`.

- [ ] **Step 3: Implement immutable contracts and validation**

Use these exact core signatures:

```python
@dataclass(frozen=True)
class RatingConfig:
    root: Path
    timezone: str
    methodology_version: str
    reliability_weights: Mapping[str, Decimal]
    influence_weights: Mapping[str, Decimal]
    evidence_target: int
    default_max_adjustment: Decimal
    low_confidence_threshold: Decimal
    evidence_coverage_threshold: Decimal
    reliability_delta_threshold: Decimal
    influence_delta_threshold: Decimal
    axis_conflict_gap: Decimal
    evidence_conflict_gap: Decimal
    preliminary_minutes: int
    intervention_minutes: int
    registry_reload_ttl_seconds: int

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any], *, project_root: Path) -> "RatingConfig": ...

@dataclass(frozen=True)
class SourceProfile:
    source_id: str
    parent_source_id: str
    display_name: str
    source_category: str
    language: str | None
    region: str | None
    channel: str | None
    reliability_dimensions: Mapping[str, Decimal | None]
    influence_dimensions: Mapping[str, Decimal | None]
    observation_basis: Mapping[str, str]
    inheritance_status: str | None

@dataclass(frozen=True)
class EvidenceRecord:
    evidence_id: str
    source_id: str
    parent_source_id: str
    dimension: str
    value: Decimal | None
    observation_basis: str
    observed_at: datetime
    reference: str
    method_version: str

@dataclass(frozen=True)
class RatingRecord: ...

@dataclass(frozen=True)
class RatingSnapshot:
    period: str
    status: Literal["preliminary", "final"]
    generation: str
    methodology_version: str
    run_id: str
    evaluated_at: datetime
    published_at: datetime | None
    input_hash: str
    sources: Mapping[str, RatingRecord]
```

Validation must reject unknown/missing required dimensions, values outside 0-100, invalid observation bases, invalid inheritance, non-unit weights, non-positive budgets/TTL, and unsupported timezone names. JSON conversion must serialize `Decimal` deterministically as two-decimal strings for scores and ISO-8601 aware timestamps.

- [ ] **Step 4: Write failing scoring tests**

```python
def test_axes_are_independent_and_tier_uses_reliability_only():
    result = compute_source_rating(valid_parent_profile(reliability=90, influence=10), [], config())
    assert result.reliability_score == Decimal("90.00")
    assert result.influence_score == Decimal("10.00")
    assert result.rating_tier == "A"
    assert "overall_score" not in result.to_mapping()

def test_variant_without_evidence_inherits_parent_explicitly():
    parent = compute_source_rating(valid_parent_profile(), [], config())
    child = compute_source_rating(valid_child_profile(no_channel_evidence=True), [], config(), parent_rating=parent)
    assert child.reliability_score_raw == parent.reliability_score_raw
    assert child.inheritance_status == "inherited_no_channel_evidence"

def test_provisional_basis_reduces_confidence_and_queues_review():
    result = compute_source_rating(provisional_profile(), [], config())
    assert result.assessment_confidence <= Decimal("0.6000")
    assert "provisional_basis" in build_intervention_reasons(result, previous=None, config=config())
```

- [ ] **Step 5: Implement pure scoring and deterministic queue triggers**

`compute_source_rating(profile, evidence, config, *, parent_rating=None)` must compute the seven/ six weighted axes, explicit `unrated` values as `None`, half-even two-decimal rounding, parent inheritance/modifiers, evidence coverage, confidence basis factor, and tier thresholds A >=90, B >=80, C >=70, D >=60, E below 60. `build_intervention_reasons` must implement all configured low-confidence, provisional/unrated, new/inherited, delta, tier-crossing, axis-gap, evidence-conflict, and severe-event rules without mutating scores.

- [ ] **Step 6: Run focused tests**

Run: `python -m pytest tests/test_source_rating_scoring.py -q`
Expected: PASS.

### Task 2: Atomic repository and immutable snapshots

**Files:**
- Create: `pulsestock/news/source_rating_repository.py`
- Test: `tests/test_source_rating_repository.py`

**Interfaces:**
- Consumes: model JSON converters from Task 1.
- Produces: `SourceRatingRepository`, `PeriodLease`, `Manifest`, `RepositoryError`.

- [ ] **Step 1: Write failing repository tests**

```python
def test_preliminary_write_does_not_create_latest(tmp_path):
    repo = SourceRatingRepository(tmp_path)
    path = repo.write_preliminary(snapshot(status="preliminary"))
    assert path.exists()
    assert repo.read_latest_manifest() is None

def test_publish_final_advances_manifest_only_after_valid_artifact(tmp_path):
    repo = SourceRatingRepository(tmp_path)
    published = repo.publish_final(snapshot(status="final"))
    manifest = repo.read_latest_manifest()
    assert manifest.artifact_hash == published.artifact_hash
    assert repo.read_snapshot(manifest.artifact_path).status == "final"

def test_corrupt_target_never_replaces_previous_manifest(tmp_path): ...
def test_period_lease_is_exclusive_and_reentrant_for_same_owner(tmp_path): ...
```

- [ ] **Step 2: Run repository tests and verify missing implementation failure**

Run: `python -m pytest tests/test_source_rating_repository.py -q`
Expected: import/attribute failure.

- [ ] **Step 3: Implement layout, hashing, atomic writes, and lease**

Use exact methods:

```python
class SourceRatingRepository:
    def __init__(self, root: Path): ...
    def ensure_layout(self) -> None: ...
    def load_profiles(self) -> tuple[SourceProfile, ...]: ...
    def load_evidence(self, period: str) -> tuple[EvidenceRecord, ...]: ...
    def append_evidence(self, records: Iterable[EvidenceRecord]) -> None: ...
    def write_preliminary(self, snapshot: RatingSnapshot) -> Path: ...
    def read_preliminary(self, period: str, run_id: str | None = None) -> RatingSnapshot: ...
    def publish_final(self, snapshot: RatingSnapshot) -> Manifest: ...
    def read_latest_manifest(self) -> Manifest | None: ...
    def read_snapshot(self, path: Path) -> RatingSnapshot: ...
    def read_run_state(self, period: str) -> Mapping[str, Any] | None: ...
    def write_run_state(self, period: str, state: Mapping[str, Any]) -> None: ...
    def acquire_period_lease(self, period: str, owner: str, *, ttl_seconds: int) -> PeriodLease: ...
```

Write same-directory temporary files with exclusive random names, flush and `os.fsync`, then `os.replace`. Hash canonical UTF-8 JSON with sorted keys and compact separators. Final filenames include period, methodology version, and generation; refuse overwrite. Implement a portable cross-process lease using exclusive lock-file creation, owner/token/expiry metadata, stale-lock recovery under a second guard file, and token-checked release. Tests must not rely on sleeps.

- [ ] **Step 4: Run repository tests**

Run: `python -m pytest tests/test_source_rating_repository.py -q`
Expected: PASS.

### Task 3: Registry and shared read service

**Files:**
- Create: `pulsestock/news/source_rating_service.py`
- Test: `tests/test_source_rating_service.py`

**Interfaces:**
- Consumes: repository `Manifest` and immutable `RatingSnapshot`.
- Produces: `SourceRatingRegistry`, `SourceRatingService`, `RatingNotAvailableError`.

- [ ] **Step 1: Write failing consistency tests**

```python
def test_registry_keeps_old_snapshot_when_new_manifest_is_corrupt(tmp_path): ...

def test_get_many_uses_one_snapshot_even_when_registry_reloads(tmp_path, monkeypatch):
    captured = []
    service = service_with_two_generations(tmp_path, captured)
    rows = service.get_many(["reuters", "bbc"])
    assert {row.period for row in rows} == {"2026-08"}
    assert captured.count("snapshot") == 1
```

- [ ] **Step 2: Run tests and verify missing implementation failure**

Run: `python -m pytest tests/test_source_rating_service.py -q`
Expected: import/attribute failure.

- [ ] **Step 3: Implement atomic process-local snapshot reads**

```python
class SourceRatingRegistry:
    def __init__(self, repository: SourceRatingRepository, *, reload_ttl_seconds: int = 30): ...
    def snapshot(self) -> RatingSnapshot: ...
    def reload_if_changed(self, *, force: bool = False) -> bool: ...

class SourceRatingService:
    def __init__(self, registry: SourceRatingRegistry): ...
    def get(self, source_id: str, *, snapshot: RatingSnapshot | None = None) -> RatingRecord | None: ...
    def get_many(self, source_ids: Iterable[str], *, snapshot: RatingSnapshot | None = None) -> list[RatingRecord]: ...
```

Build and validate outside the swap lock; use a short `threading.RLock` assignment. A failed reload preserves the prior object. `get_many` captures one snapshot and never calls `snapshot()` per ID.

- [ ] **Step 4: Run service tests**

Run: `python -m pytest tests/test_source_rating_service.py -q`
Expected: PASS.

### Task 4: Updater, evidence refresh, intervention, and final publication

**Files:**
- Create: `pulsestock/news/source_rating_updater.py`
- Test: `tests/test_source_rating_updater.py`

**Interfaces:**
- Consumes: repository, scoring, models, registry.
- Produces: `SourceEvidenceProvider` protocol, `InterventionProvider` protocol, `EvidenceRefreshResult`, `InterventionResult`, `RunResult`, `SourceRatingUpdater`.

- [ ] **Step 1: Write failing orchestration tests with fakes**

```python
class FakeEvidenceProvider:
    def refresh_public_evidence(self, period, source_profiles, **kwargs):
        self.called = True
        return EvidenceRefreshResult(records=tuple(), failures=tuple())

def test_preliminary_refreshes_evidence_before_scoring(tmp_path): ...
def test_partial_profile_failure_writes_run_state_but_no_preliminary(tmp_path): ...
def test_intervention_over_limit_requires_explicit_override(tmp_path): ...
def test_failed_intervention_keeps_previous_latest(tmp_path): ...
def test_publish_is_idempotent_for_same_period_input_and_method(tmp_path): ...
```

- [ ] **Step 2: Run updater tests and verify missing implementation failure**

Run: `python -m pytest tests/test_source_rating_updater.py -q`
Expected: import/attribute failure.

- [ ] **Step 3: Implement provider contracts and preliminary orchestration**

```python
class SourceEvidenceProvider(Protocol):
    def refresh_public_evidence(self, period: str, source_profiles: Sequence[SourceProfile], *, deadline: datetime, timeout: float, rate_limit: int, cache_policy: Mapping[str, Any]) -> EvidenceRefreshResult: ...

class InterventionProvider(Protocol):
    def intervene(self, period: str, snapshot: RatingSnapshot, queue: Mapping[str, tuple[str, ...]], *, deadline: datetime) -> InterventionResult: ...

class SourceRatingUpdater:
    def refresh_preliminary(self, period: str, *, now: datetime | None = None, force: bool = False) -> RunResult: ...
    def intervene(self, period: str, provider: InterventionProvider, *, now: datetime | None = None) -> RunResult: ...
    def publish_final(self, period: str, *, now: datetime | None = None, intervention_result: InterventionResult | None = None) -> RunResult: ...
```

`refresh_preliminary` must acquire the period lease, refresh evidence through the injected provider, append successful evidence, compute parents before variants, validate the full source set, write one preliminary artifact, persist the queue, and move state to `intervention_pending`. Provider failure may use valid cached/profile evidence; it must never fabricate observations.

- [ ] **Step 4: Implement audited intervention and publication**

Validate executor/provider, evidence references, reason, method version, timestamps, before/after values, default +/-10 limit, explicit override, and frozen/isolated state. Apply adjustments to a new final snapshot only; never mutate preliminary data. `publish_final` requires a complete intervention decision for every queued source, validates source-set equality and hashes, writes immutable final, advances manifest, reloads registry, and returns an idempotent success for the same completed input.

- [ ] **Step 5: Run updater tests**

Run: `python -m pytest tests/test_source_rating_updater.py -q`
Expected: PASS.

### Task 5: New York scheduler and dormant worker interface

**Files:**
- Create: `pulsestock/news/source_rating_scheduler.py`
- Test: `tests/test_source_rating_scheduler.py`

**Interfaces:**
- Consumes: updater and repository run state.
- Produces: `MonthlyRatingScheduler`, `SchedulerResult`, `start_source_rating_worker`.

- [ ] **Step 1: Write failing time/state tests**

```python
def test_last_day_2300_new_york_starts_next_month_preliminary(): ...
def test_day_one_midnight_marks_external_intervention_pending_without_running_it(): ...
def test_missed_boundary_catches_up_same_period(): ...
def test_dst_conversion_uses_zoneinfo_not_fixed_offset(): ...
def test_duplicate_tick_is_noop_after_final(): ...
def test_worker_stops_via_event_without_uninterruptible_sleep(): ...
```

- [ ] **Step 2: Run scheduler tests and verify missing implementation failure**

Run: `python -m pytest tests/test_source_rating_scheduler.py -q`
Expected: import/attribute failure.

- [ ] **Step 3: Implement deterministic scheduling state machine**

```python
class MonthlyRatingScheduler:
    def tick(self, *, now: datetime | None = None) -> SchedulerResult: ...
    def run_forever(self, stop_event: threading.Event, *, clock: Callable[[], datetime] | None = None) -> None: ...

def start_source_rating_worker(settings, stop_event, *, registry, service, updater, scheduler=None, clock=None) -> threading.Thread: ...
```

`tick` uses `ZoneInfo("America/New_York")`, derives the next period at last-day 23:00, performs catch-up for missing current-period phases, never calls external Terra itself, and coordinates `external_codex_terra` versus `in_process_provider` mutually exclusively. `run_forever` computes the next boundary/retry and waits with `stop_event.wait(seconds)`. `start_source_rating_worker` returns a named daemon thread and rejects duplicate live starts within an explicit scheduler instance; importing the module must have no side effects.

- [ ] **Step 4: Run scheduler tests**

Run: `python -m pytest tests/test_source_rating_scheduler.py -q`
Expected: PASS in under five seconds without real clock sleeps.

### Task 6: Configuration and inert CLI integration

**Files:**
- Create: `pulsestock/news/source_rating_cli.py`
- Modify: `pulsestock/config.py`
- Modify: `pulsestock/cli.py`
- Modify: `config.yaml`
- Modify: `pulsestock/news/__init__.py`
- Test: `tests/test_source_rating_cli.py`

**Interfaces:**
- Consumes: all previous public components.
- Produces: `build_source_rating_runtime(settings, *, evidence_provider=None, intervention_provider=None)`, command handlers, nested parser.

- [ ] **Step 1: Write failing parser/config tests**

```python
def test_source_ratings_status_parser_is_inert():
    parser = build_parser()
    args = parser.parse_args(["source-ratings", "status"])
    assert args.source_ratings_command == "status"

def test_general_directory_setup_creates_rating_root(tmp_path): ...
def test_status_with_no_snapshot_returns_structured_not_available(tmp_path, capsys): ...
def test_importing_news_package_does_not_start_thread(monkeypatch): ...
```

- [ ] **Step 2: Run CLI tests and verify failure**

Run: `python -m pytest tests/test_source_rating_cli.py -q`
Expected: parser/config assertion failure.

- [ ] **Step 3: Add accepted configuration and runtime factory**

Add the complete `news_source_ratings` map from the design to `config.yaml`, including both exact weight maps, thresholds, budgets, provider bounds, `intervention_coordinator: external_codex_terra`, and `enabled: true`. `ensure_project_directories` creates only the configured root/layout; it must not instantiate a scheduler or contact a provider.

`build_source_rating_runtime` validates config and constructs repository -> registry -> service -> updater -> scheduler. A missing production evidence/intervention provider must be represented by explicit inert providers that return a failed/not-configured result when a mutating command is invoked; they must not silently succeed.

- [ ] **Step 4: Add nested CLI commands without executing them on import**

Parser shape:

```text
pulsestock source-ratings update [--period YYYY-MM] [--force]
pulsestock source-ratings status [--period YYYY-MM]
pulsestock source-ratings intervene --period YYYY-MM --input FILE
pulsestock source-ratings publish --period YYYY-MM --input FILE
```

`status` is read-only. `update` creates a preliminary run only. `intervene` validates and persists an external provider result but never publishes. `publish` validates a complete persisted/input intervention and atomically publishes. All output is UTF-8 JSON with explicit phase/status; command failure returns nonzero. No command starts `run_forever`.

- [ ] **Step 5: Run focused and regression tests**

Run: `python -m pytest tests/test_source_rating_scoring.py tests/test_source_rating_repository.py tests/test_source_rating_service.py tests/test_source_rating_updater.py tests/test_source_rating_scheduler.py tests/test_source_rating_cli.py -q`
Expected: PASS.

Run: `python -m pytest -q`
Expected: PASS, or record only reproducible pre-existing failures outside changed files without modifying unrelated behavior.

- [ ] **Step 6: Compile and inspect the final change inventory**

Run: `python -m compileall -q pulsestock/news pulsestock/config.py pulsestock/cli.py`
Expected: exit 0.

Run: `rg -n "overall_score|composite_score|TODO|TBD|pass$|NotImplementedError" pulsestock/news tests/test_source_rating_*.py`
Expected: no unresolved implementation markers or forbidden combined-score fields (test assertions may contain forbidden names intentionally and must be reviewed rather than deleted).

Confirm no process named for the source-rating worker was started and no files were created under `data/news/source_ratings/` except temporary test directories managed by pytest.
