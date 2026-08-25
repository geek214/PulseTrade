# Archive Source-Rating Bootstrap Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Connect the existing company-news archive to the source-rating module, automatically synchronize publisher profiles, and launch one unattended provisional preliminary evaluation for New York period `2026-08`.

**Architecture:** A generic optional profile-synchronizer hook runs inside the existing updater's period lease. An archive catalog implements that hook and shares one deterministic corpus snapshot with an archive evidence provider. Runtime configuration selects the provider explicitly; the unchanged updater/scorer writes a preliminary artifact while an atomic progress reporter exposes unattended status.

**Tech Stack:** Python 3.10-3.12, standard-library JSON/Decimal/pathlib/hashlib/unicodedata/statistics/datetime, existing PulseStock source-rating models/repository/updater/CLI, pytest 8, PowerShell `Start-Process` for the one-shot hidden Windows process.

**Spec:** `docs/superpowers/specs/2026-08-18-archive-source-rating-bootstrap-design.md`

## Global Constraints

- Scope is only source discovery, provisional source evidence, preliminary rating, progress, and tests.
- Do not implement article/event/tag/stock/portfolio/selection/trading behavior.
- Do not call Terra or another model, crawl the web, or publish a final snapshot.
- Reliability is never inferred from article volume, sentiment, or market movement.
- Category-derived values use `provisional_category_prior`; archive distribution values use `public_proxy`.
- All mutable state writes are atomic and remain inside `data/news/source_ratings`.
- The five-source temporary probe must pass before the full background run starts.
- The production process must be one-shot, hidden, checkpointed, and self-terminating.
- `D:\PulseTrade` is not a Git repository. Do not create a worktree or run commit commands; finish tasks with explicit changed-file inventories and verification evidence.
- Existing user files and unrelated work must not be reverted.

## File Structure

- Create `pulsestock/news/source_rating_archive_catalog.py`: archive-specific configuration, publisher normalization/classification, corpus scanning, profile synchronization, cached corpus snapshot, and atomic bootstrap progress.
- Create `pulsestock/news/source_rating_archive_provider.py`: deterministic influence formulas and the archive-backed evidence provider.
- Modify `pulsestock/news/source_rating_updater.py`: generic optional `SourceProfileSynchronizer` protocol and lease-scoped pre-profile hook.
- Modify `pulsestock/news/source_rating_models.py`: explicit provider-kind configuration field.
- Modify `pulsestock/news/source_rating_cli.py`: runtime selection/wiring and progress lifecycle.
- Modify `pulsestock/news/__init__.py`: stable archive integration exports.
- Modify `pulsestock/config.py`: directory-only bootstrap/log layout.
- Modify `config.yaml`: select `research_archive` and add archive provider configuration.
- Create `tests/test_source_rating_archive_catalog.py` and `tests/test_source_rating_archive_provider.py`.
- Modify `tests/test_source_rating_updater.py` and `tests/test_source_rating_cli.py` for generic hook/runtime integration.

---

### Task 1: Generic profile synchronization hook

**Files:**
- Modify: `pulsestock/news/source_rating_updater.py`
- Modify: `pulsestock/news/__init__.py`
- Test: `tests/test_source_rating_updater.py`

**Interfaces:**
- Produces: `ProfileSyncResult`, `SourceProfileSynchronizer`.
- Changes: `SourceRatingUpdater(config, repository, registry, evidence_provider=None, intervention_provider=None, clock=None, aware_clock=None, owner="source-rating-updater", source_evidence_provider=None, profile_synchronizer=None)`.
- Guarantees: the hook runs under the acquired period lease, before `repository.load_profiles()`, and existing behavior is unchanged when the hook is absent.

- [ ] **Step 1: Add failing hook-order and failure tests**

```python
def test_profile_synchronizer_runs_under_lease_before_profiles_are_loaded(tmp_path, monkeypatch):
    events = []
    synchronizer = FakeSynchronizer(lambda: events.append("sync"))
    updater = _updater(tmp_path, profiles=(), profile_synchronizer=synchronizer)
    monkeypatch.setattr(updater._repository, "load_profiles", lambda: events.append("load") or (_profile("a"),))
    result = updater.refresh_preliminary("2026-08", now=NOW)
    assert result.status == "success"
    assert events[:2] == ["sync", "load"]

def test_profile_synchronizer_failure_writes_failed_state_and_releases_lease(tmp_path):
    updater = _updater(tmp_path, profiles=(), profile_synchronizer=FailedSynchronizer())
    result = updater.refresh_preliminary("2026-08", now=NOW)
    assert result.status == "failed"
    assert updater._repository.read_run_state("2026-08")["phase"] == "preliminary"
    assert updater._repository.acquire_period_lease("2026-08", "next", ttl_seconds=60)
```

- [ ] **Step 2: Run the focused tests and confirm RED**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_source_rating_updater.py -q
```

Expected: failure because the synchronizer types/constructor hook do not exist.

- [ ] **Step 3: Add immutable public hook types**

```python
@dataclass(frozen=True)
class ProfileSyncResult:
    complete: bool
    profile_count: int
    failures: Sequence[Mapping[str, Any]] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)

class SourceProfileSynchronizer(Protocol):
    def sync_profiles(self, period: str, *, deadline: datetime) -> ProfileSyncResult:
        raise NotImplementedError
```

Validate booleans/counts, deep-freeze failures/metadata, and export both types.

- [ ] **Step 4: Invoke the hook inside `refresh_preliminary`**

After acquiring the period lease and before loading profiles:

```python
if self._profile_synchronizer is not None:
    sync = self._profile_synchronizer.sync_profiles(
        period,
        deadline=self._deadline(current, self._config.preliminary_minutes),
    )
    if not isinstance(sync, ProfileSyncResult) or not sync.complete:
        raise ValueError("source profile synchronization did not complete")
profiles = self._repository.load_profiles()
```

Include sync failures/metadata in preliminary run state. Preserve the existing
outer failure/release path; do not add a second lock or state owner.

- [ ] **Step 5: Run updater and source-rating regression tests**

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_source_rating_updater.py tests/test_source_rating_scheduler.py tests/test_source_rating_cli.py -q
```

Expected: all pass.

- [ ] **Step 6: Record task evidence**

Append the exact command/results and changed-file inventory to
`.superpowers/sdd/2026-08-18-archive-source-rating-bootstrap/task-1-report.md`.

---

### Task 2: Archive publisher catalog and progress state

**Files:**
- Create: `pulsestock/news/source_rating_archive_catalog.py`
- Create: `tests/test_source_rating_archive_catalog.py`
- Modify: `pulsestock/news/__init__.py`

**Interfaces:**
- Consumes: `ProfileSyncResult`, `SourceProfileSynchronizer`, `SourceProfile`, `SourceRatingRepository`.
- Produces:

```python
@dataclass(frozen=True)
class ArchiveRatingConfig:
    archive_root: Path
    generated_profile_filename: str
    progress_root: Path
    malformed_failure_ratio: Decimal
    source_limit: int | None
    aliases: Mapping[str, str]
    category_publishers: Mapping[str, Sequence[str]]
    category_priors: Mapping[str, Sequence[Decimal]]
    engagement_priors: Mapping[str, Decimal]

@dataclass(frozen=True)
class PublisherStats:
    source_id: str
    publisher: str
    category: str
    unique_articles: int
    distinct_symbols: int
    active_dates: Sequence[date]
    article_reuse_counts: Sequence[int]
    earliest_symbol_day_credit: Decimal
    observed_months: Sequence[str]
    first_published_at: datetime | None
    last_published_at: datetime | None

@dataclass(frozen=True)
class ArchiveCatalogSnapshot:
    period: str
    profiles: Sequence[SourceProfile]
    publishers: Mapping[str, PublisherStats]
    corpus_started_at: datetime
    corpus_ended_at: datetime
    files_scanned: int
    rows_read: int
    malformed_rows: int

class ArchiveBootstrapProgress:
    def write(self, state: str, **fields: Any) -> None:
        raise NotImplementedError
    def read(self) -> Mapping[str, Any] | None:
        raise NotImplementedError

class ArchivePublisherCatalog(SourceProfileSynchronizer):
    def sync_profiles(self, period: str, *, deadline: datetime) -> ProfileSyncResult:
        raise NotImplementedError
    def snapshot(self) -> ArchiveCatalogSnapshot:
        raise NotImplementedError
```

- [ ] **Step 1: Write failing normalization/config tests**

Cover NFKC/case/spacing normalization, aliases before ID generation, stable
hash suffixes, slug collision resistance, exact-category precedence, duplicate
category rejection, path containment, dimension/prior lengths, and 0..100
bounds.

```python
def test_alias_precedes_stable_source_id(tmp_path):
    config = _config(tmp_path, aliases={"barron's": "Barrons.com"})
    catalog = ArchivePublisherCatalog(config, _repository(tmp_path), _progress(tmp_path))
    left = catalog.identity_for("Barron's")
    right = catalog.identity_for("Barrons.com")
    assert left.source_id == right.source_id
    assert left.display_name == "Barrons.com"
```

- [ ] **Step 2: Run catalog tests and confirm RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_source_rating_archive_catalog.py -q
```

Expected: import failure.

- [ ] **Step 3: Implement strict archive configuration and progress writes**

Parse `news_source_rating_archive` with exact allowed keys. Resolve archive
paths against `Settings.root`; require the archive root inside the project and
the progress root inside the rating repository. Progress writes use canonical
JSON, a same-directory temporary file, `fsync`, and `os.replace`. Include
`pid=os.getpid()` and timezone-aware timestamps in every state.

- [ ] **Step 4: Implement one-pass corpus scanning and global deduplication**

For every non-empty JSONL row:

```python
publisher = normalise_publisher(row.get("publisher"))
article_key = (
    str(row.get("id") or "").strip()
    or str(row.get("link") or "").strip()
    or sha256(canonical_json({
        "publisher": publisher,
        "title": row.get("title"),
        "published_at_utc": row.get("published_at_utc"),
    })).hexdigest()
)
```

Accumulate unique articles, symbols, active dates, per-article archive reuse,
and earliest publisher credits per symbol/day. Record malformed rows; fail if
`malformed / non_empty > 0.05`. Sort every public collection deterministically.

- [ ] **Step 5: Implement atomic generated profiles and cached snapshot**

Write only `profiles/archive_publishers.generated.json`. Load other profile
JSON files as manual/reserved identities. Fail on a generated/manual source-ID
collision. Profiles are self-parented and contain no score dimensions; include
category, aliases, observed periods, and archive statistics in metadata.

Use `source_limit` only after stable publisher sorting so the five-source probe
is reproducible. Cache the exact `ArchiveCatalogSnapshot` used for the sync.

- [ ] **Step 6: Test malformed rows, deduplication, incremental discovery, and atomicity**

```python
def test_new_publisher_is_added_on_next_sync(tmp_path):
    archive = _archive(tmp_path, [_row("Publisher A")])
    catalog = _catalog(tmp_path, archive)
    assert catalog.sync_profiles("2026-08", deadline=DEADLINE).profile_count == 1
    _append_row(archive, _row("Publisher B"))
    assert catalog.sync_profiles("2026-08", deadline=DEADLINE).profile_count == 2
```

Also assert failed scans leave the previous generated profile bytes unchanged.

- [ ] **Step 7: Run catalog and repository tests**

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_source_rating_archive_catalog.py tests/test_source_rating_repository.py -q
```

Expected: all pass, with only the existing Windows symlink privilege skip.

- [ ] **Step 8: Record task evidence**

Write `.superpowers/sdd/2026-08-18-archive-source-rating-bootstrap/task-2-report.md`.

---

### Task 3: Deterministic archive evidence provider

**Files:**
- Create: `pulsestock/news/source_rating_archive_provider.py`
- Create: `tests/test_source_rating_archive_provider.py`
- Modify: `pulsestock/news/__init__.py`

**Interfaces:**
- Consumes: `ArchiveRatingConfig`, `ArchiveCatalogSnapshot`, `ArchivePublisherCatalog`, `SourceProfile`.
- Produces:

```python
class ArchiveSourceEvidenceProvider(SourceEvidenceProvider):
    provider = "research_archive"
    def refresh_public_evidence(
        self,
        period: str,
        source_profiles: Sequence[SourceProfile],
        *,
        deadline: datetime,
        timeout: float,
        rate_limit: int,
        cache_policy: Mapping[str, Any],
    ) -> EvidenceRefreshResult:
        raise NotImplementedError
```

- [ ] **Step 1: Write failing formula tests**

Test each formula independently with hand-calculated fixtures, including max=0,
ties in earliest symbol/day credit, article reuse cap, stale corpus, source set
mismatch, deterministic evidence IDs/order, and exactly two records per valid
profile.

```python
def test_archive_provider_keeps_reliability_provisional_and_volume_out_of_it():
    low = _stats(unique_articles=1)
    high = _stats(unique_articles=1000)
    first = _evidence_for(low, category="financial_analysis")
    second = _evidence_for(high, category="financial_analysis")
    assert _reliability_vector(first) == _reliability_vector(second)
    assert _influence_value(second, "audience_reach") > _influence_value(first, "audience_reach")
    assert first[0].observation_base == "provisional_category_prior"
```

- [ ] **Step 2: Run provider tests and confirm RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_source_rating_archive_provider.py -q
```

Expected: import failure.

- [ ] **Step 3: Implement Decimal proxy formulas**

Implement named pure functions for the five archive proxy dimensions. Convert
integer inputs to `Decimal`; use `Decimal(str(math.log1p(n)))` only at the
logarithm boundary; clamp to `[0, 100]`; leave final half-even quantization to
the existing models/scorer.

Earliest credit groups by `(symbol, UTC calendar date)` and divides one point
equally among tied earliest publishers. Reuse is capped at 20 symbol/archive
occurrences per unique article before batch normalization.

- [ ] **Step 4: Build two evidence records per source**

Use stable IDs:

```python
prior_id = f"archive-prior-{period}-{source_id}-{method_hash[:12]}"
proxy_id = f"archive-proxy-{period}-{source_id}-{corpus_hash[:12]}"
```

The prior record contains all reliability dimensions and
`public_engagement`; the proxy record contains audience reach, distribution
breadth, citation syndication, agenda-setting pickup, and availability
continuity. Metadata contains formulas, raw counts, maxima, category rule,
corpus hash/window/staleness, and archive file count.

- [ ] **Step 5: Enforce source set, deadline, and staleness**

Reject a missing cached catalog snapshot, a profile not present in the
snapshot, a passed deadline, or a corpus whose newest dated article is older
than `cache_policy["max_staleness_days"]`. Return bounded per-source failures
for missing/invalid publisher stats; never fabricate an evidence zero for a
missing source.

- [ ] **Step 6: Update progress and run provider/scoring tests**

Write `evidence_built` only after every result validates as `EvidenceRecord`.

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_source_rating_archive_provider.py tests/test_source_rating_scoring.py -q
```

Expected: all pass.

- [ ] **Step 7: Record task evidence**

Write `.superpowers/sdd/2026-08-18-archive-source-rating-bootstrap/task-3-report.md`.

---

### Task 4: Runtime, configuration, CLI, and progress lifecycle

**Files:**
- Modify: `pulsestock/news/source_rating_models.py`
- Modify: `pulsestock/news/source_rating_cli.py`
- Modify: `pulsestock/news/__init__.py`
- Modify: `pulsestock/config.py`
- Modify: `config.yaml`
- Modify: `tests/test_source_rating_cli.py`

**Interfaces:**
- Adds `RatingConfig.evidence_provider_kind: str` from/to
  `news_source_ratings.evidence_provider.kind`.
- Extends `SourceRatingRuntime` with optional `archive_catalog` and
  `bootstrap_progress` references.
- `build_source_rating_runtime` constructs one shared catalog, provider, and
  progress reporter when kind is `research_archive`.

- [ ] **Step 1: Add failing configuration/runtime tests**

```python
def test_archive_runtime_injects_same_catalog_into_sync_and_provider(tmp_path):
    settings = _archive_settings(tmp_path)
    runtime = build_source_rating_runtime(settings)
    assert runtime.config.evidence_provider_kind == "research_archive"
    assert runtime.updater._profile_synchronizer is runtime.archive_catalog
    assert runtime.updater._evidence_provider._catalog is runtime.archive_catalog
    assert runtime.evidence_provider_configured is True
```

Also test unknown provider kind, unsafe archive/progress paths, import/factory
inertness, and unchanged explicit provider injection precedence.

- [ ] **Step 2: Run CLI tests and confirm RED**

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_source_rating_cli.py -q
```

Expected: missing kind/runtime wiring assertions fail.

- [ ] **Step 3: Add strict provider-kind configuration**

Allow only `not_configured` and `research_archive`. Keep existing provider
bounds in the same nested mapping and canonical round-trip. Reject unknown
keys and conflicting legacy top-level values exactly as current config does.

- [ ] **Step 4: Wire archive runtime without import-time I/O**

Inside `build_source_rating_runtime`, parse `news_source_rating_archive` only
when `research_archive` is selected. Construct repository -> progress ->
catalog -> evidence provider -> updater -> registry/service/scheduler. Do not
scan, create directories, load profiles, call providers, tick, or start a
thread during factory construction.

Explicit `evidence_provider=` and `profile_synchronizer=` test injections win
over configured defaults, with a clear error if only one half of an
incompatible archive pair is replaced.

- [ ] **Step 5: Add progress lifecycle to `command_source_ratings_update`**

For archive runtime only:

```python
progress.write("starting", period=period, phase="preliminary")
result = runtime.updater.refresh_preliminary(period, force=args.force)
if result.status == "success":
    progress.write("preliminary_written", period=period, run_id=result.run_id,
                   artifact_path=result.artifact_path)
else:
    progress.write("failed", period=period, message=result.message)
```

Wrap unexpected exceptions to write `failed` and re-raise for the existing CLI
error path. Never mark `preliminary_written` without a readable preliminary
artifact bound to the same period/run/input hash.

- [ ] **Step 6: Update directory layout and configuration**

Add directory-only `state/bootstrap` and `logs` creation when ratings are
enabled. Configure:

```yaml
news_source_ratings:
  evidence_provider:
    kind: research_archive

news_source_rating_archive:
  archive_root: data/research/companies
  generated_profile_filename: archive_publishers.generated.json
  progress_root: data/news/source_ratings/state/bootstrap
  malformed_failure_ratio: 0.05
  aliases:
    "barron's": Barrons.com
    "the motley fool": Motley Fool
    "simply wall st": Simply Wall St.
  category_publishers:
    editorial_major: [Bloomberg, Yahoo Finance, Barrons.com, MarketWatch, The Wall Street Journal, Financial Times, CNBC, BBC]
    news_wire: [MT Newswires, Reuters, Associated Press]
    press_release_distribution: [PR Newswire, Business Wire, GlobeNewswire]
    financial_analysis: [Zacks, Simply Wall St., Motley Fool, Trefis, 24/7 Wall St., StockStory, GuruFocus.com, Barchart, Investor's Business Daily, Insider Monkey, MarketBeat, Investing.com, TheStreet, Benzinga]
    community_social: [Stocktwits]
  category_priors:
    editorial_major: [82, 78, 82, 82, 75, 78, 82]
    news_wire: [85, 80, 86, 84, 72, 80, 88]
    press_release_distribution: [68, 55, 58, 55, 72, 35, 88]
    financial_analysis: [65, 52, 62, 60, 58, 52, 72]
    community_social: [45, 35, 40, 35, 45, 42, 68]
    financial_analysis_unverified: [55, 45, 52, 48, 50, 48, 65]
  engagement_priors:
    editorial_major: 70
    news_wire: 65
    press_release_distribution: 55
    financial_analysis: 58
    community_social: 65
    financial_analysis_unverified: 50
```

Do not add `source_limit` to production YAML.

- [ ] **Step 7: Run integration and no-side-effect tests**

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_source_rating_cli.py tests/test_source_rating_updater.py tests/test_source_rating_archive_catalog.py tests/test_source_rating_archive_provider.py -q
```

Expected: all pass; runtime construction/import creates no rating files,
threads, network calls, or provider calls.

- [ ] **Step 8: Record task evidence**

Write `.superpowers/sdd/2026-08-18-archive-source-rating-bootstrap/task-4-report.md`.

---

### Task 5: Probe, full verification, and unattended preliminary launch

**Files:**
- Create at runtime: temporary probe repository under a system temporary directory.
- Create at runtime: `data/news/source_ratings/state/bootstrap/2026-08.json`.
- Create at runtime: timestamped stdout/stderr logs under `data/news/source_ratings/logs`.
- Create at runtime: generated profiles/evidence/preliminary/run/intervention state under the configured rating root.
- Do not modify production code unless a probe/test exposes a reproducible defect; route any defect through one consolidated fix-and-test round.

**Interfaces:**
- Consumes: completed Tasks 1-4 and existing `pulsestock.cli` entry point.
- Produces: a started or completed one-shot background preliminary run for `2026-08`, with PID/progress/log evidence.

- [ ] **Step 1: Run all focused source-rating tests**

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_source_rating_scoring.py tests/test_source_rating_repository.py tests/test_source_rating_service.py tests/test_source_rating_updater.py tests/test_source_rating_scheduler.py tests/test_source_rating_cli.py tests/test_source_rating_archive_catalog.py tests/test_source_rating_archive_provider.py -ra
```

Expected: all pass except the documented Windows symlink privilege skip.

- [ ] **Step 2: Run compile and full-project regression checks**

```powershell
.\.venv\Scripts\python.exe -m compileall -q pulsestock\news pulsestock\config.py pulsestock\cli.py
.\.venv\Scripts\python.exe -m pytest -q
```

Expected: both exit 0.

- [ ] **Step 3: Run a five-source end-to-end temporary probe**

Use a temporary settings copy with:

```python
values["news_source_ratings"]["root"] = str(temp_root / "ratings")
values["news_source_rating_archive"]["source_limit"] = 5
runtime = build_source_rating_runtime(Settings(root=PROJECT_ROOT, values=values))
result = runtime.updater.refresh_preliminary("2026-08", force=True)
assert result.status == "success"
snapshot = runtime.repository.read_preliminary("2026-08", result.run_id)
assert len(snapshot.records) == 5
assert all(record.provisional for record in snapshot.records.values())
assert runtime.repository.read_latest_manifest() is None
```

Record elapsed time for scan, profile sync, evidence, scoring, and persistence.
Set the full-run upper bound to the larger of five minutes or ten times the
probe elapsed time. Do not launch if progress cannot be measured.

- [ ] **Step 4: Validate exact production targets before launch**

Resolve and print the absolute project root, Python executable, config path,
rating root, progress file, log files, and archive root. Assert the rating and
log/progress paths remain inside `D:\PulseTrade`; assert trading execution is
disabled. Do not delete or overwrite an existing final manifest.

- [ ] **Step 5: Launch the hidden one-shot process**

```powershell
$python = 'D:\PulseTrade\.venv\Scripts\python.exe'
$stdout = 'D:\PulseTrade\data\news\source_ratings\logs\bootstrap-2026-08.stdout.log'
$stderr = 'D:\PulseTrade\data\news\source_ratings\logs\bootstrap-2026-08.stderr.log'
$process = Start-Process -FilePath $python `
  -ArgumentList '-m','pulsestock.cli','--config','config.yaml','source-ratings','update','--period','2026-08','--force' `
  -WorkingDirectory 'D:\PulseTrade' -WindowStyle Hidden `
  -RedirectStandardOutput $stdout -RedirectStandardError $stderr -PassThru
$process.Id
```

Do not use a visible window. Do not launch a second live process for the same
period.

- [ ] **Step 6: Wait only for the first meaningful checkpoint**

Poll the progress file for at most 60 seconds, stopping as soon as state is
`scanning`, `profiles_written`, `evidence_built`, `preliminary_written`, or
`failed`. Confirm the PID is the launched process or the process has already
exited successfully. Then stop supervising; do not repeatedly poll the full
run.

If no progress artifact appears within 60 seconds, stop the launched process,
preserve logs/state, and report the blocker instead of leaving unbounded work.

- [ ] **Step 7: Report the unattended handoff**

Give the user the PID (or completed exit), progress file, stdout/stderr logs,
source count at the latest checkpoint, full-run upper bound, and the command to
read status. State explicitly that no Terra intervention or final publication
was started.

- [ ] **Step 8: Record final verification evidence**

Write `.superpowers/sdd/2026-08-18-archive-source-rating-bootstrap/final-report.md`
with exact commands, outputs, probe timing, launch metadata, changed/generated
file inventory, completed stages, and any incomplete stage.
