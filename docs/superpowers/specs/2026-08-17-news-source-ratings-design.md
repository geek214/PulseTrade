# News Source Ratings Module Design

Date: 2026-08-17  
Status: Draft for user review

## Purpose and hard boundary

This module rates news organizations and other identifiable news sources. It
is a public foundation layer for later consumers that may need source context;
it is not an article, event, tag, security-selection, portfolio, or trading
decision engine. The module produces auditable source-level reliability and
influence facts, versioned by period. It does not decide what an article means
for a company or market.

Every part of this document is limited to source profiles, source evidence,
source scoring, source snapshots, publication, intervention, and scheduling.
The following are deliberately outside this module: article-level scoring or
classification, event extraction, entity linking, sentiment, tag propagation,
stock selection, portfolio alerts, position sizing, trading behavior, changes
to the existing news collector, paid-rating APIs, paywalled scraping,
credential setup, and downstream consumer integration. A host may later read
the published source snapshot, but that host and its downstream behavior are
not implemented here.

## Design principles

1. **Source-only public contract.** A source rating is the only subject of the
   module. No API returns an article, event, tag, or trading recommendation.
2. **Two independent axes.** Reliability and influence remain separate. There
   is no weighted or otherwise combined score that could be mistaken for a
   single authority number.
3. **Deterministic and auditable.** A pure scoring function, immutable
   snapshots, input hashes, evidence references, and intervention records make
   each result reproducible.
4. **Immutable publication.** Consumers read only the final snapshot named by
   the latest manifest. Preliminary work is never exposed as the current
   rating.
5. **Explicit uncertainty.** Evidence coverage and assessment confidence guide
   a review queue; they never change a fact score or rating tier.
6. **Injected ownership.** State is owned by explicitly created objects. A
   thread can execute a scheduler, but it is not the source of truth and no
   implicit module-global singleton is allowed.

## Source identity and inheritance

The rating object has two stable identifiers:

- `parent_source_id` identifies the mother organization (for example, a
  publisher or broadcaster).
- `source_id` identifies the rated source variant. A variant may represent a
  language, geographic edition, channel, site, podcast, or other separately
  observable feed. For the mother organization itself,
  `source_id == parent_source_id`.

The base rating is calculated for the parent. A variant receives the parent
base plus explicit, dimension-level language/region/channel modifiers. Every
modifier has an evidence reference, sign, magnitude, and method version; the
pure function clamps each resulting axis and dimension to 0--100. A variant
with no channel-specific evidence inherits the parent values exactly and is
marked `inheritance_status: inherited_no_channel_evidence` (and
`evidence_basis: parent_inheritance`) in the profile and snapshot. This
marker is not silently inferred from a missing row and is visible to callers.

A profile therefore contains a stable identity, display name, domains and
aliases, parent linkage, language/region/channel scope, source category,
dimension observations, influence metrics, evidence references, evidence
cutoff, assessor, and methodology version. Renaming a display label does not
create a new `source_id`.

## Rating model

Scored dimension values are in the inclusive range 0--100. Internal arithmetic
keeps full precision; serialized scores use one documented rounding rule
(round half even to two decimal places). Missing or out-of-range supplied
values fail validation. A missing observation is handled only through the
explicit observation-basis policy below; no dimension is silently imputed.

### Reliability axis

`reliability_score_raw` is the weighted mean of these seven dimensions:

| Dimension | Weight |
| --- | ---: |
| Historical factual accuracy | 30% |
| Corrections and transparency | 15% |
| Sourcing quality | 15% |
| Editorial standards | 15% |
| Ownership and funding disclosure | 10% |
| Editorial independence | 10% |
| Timeliness and update quality | 5% |
| **Total** | **100%** |

The function computes `reliability_score_raw = sum(dimension * weight)` and
then applies only a separately recorded intervention adjustment, if any, to
produce `reliability_score` (the final reliability axis value). The A--E
`rating_tier` is derived solely from the final reliability value:

| Tier | Final reliability |
| --- | ---: |
| A | >= 90.00 |
| B | 80.00--89.99 |
| C | 70.00--79.99 |
| D | 60.00--69.99 |
| E | < 60.00 |

Influence never changes this tier.

### Observation basis and provisional values

Every dimension observation records an explicit `observation_basis`, source
reference, observation window, and method version. The updater chooses the
strongest lawful basis available in this order:

1. `public_exact`: an exact, reproducible public metric or independently
   auditable public evidence;
2. `public_proxy`: a versioned, explainable proxy or ordinal band derived from
   public observations (the mapping, band boundaries, and cohort are stored);
3. `provisional_category_prior`: a versioned source-category prior used only
   for the 2026-08 bootstrap or the first assessment of a genuinely new
   source; and
4. `unrated`: no lawful exact metric, proxy, or applicable prior exists.

The first two bases are preferred for both reliability and influence. A prior
is never presented as measured history: the dimension, source category, prior
table version, rationale, assessor, and `provisional: true` flag are serialized
in the profile, evidence record, and snapshot. A provisional dimension reduces
confidence through the basis factor below and always enters the intervention
queue. If no applicable prior exists, the axis is explicitly `unrated` rather
than assigned zero; an unrated reliability axis has no A--E tier and an unrated
influence axis has no influence value.

The reliability axis therefore permits the old bootstrap strategy of
`provisional_category_prior` values while still requiring measured evidence as
soon as it is available. The influence axis uses the same strategy, so a
source without a paid metric API can still be represented by a documented
public proxy, a bootstrap prior, or an explicit unrated state. No basis may be
silently substituted or inferred from a missing field.

### Influence axis

`influence_score_raw` is independently calculated from observable, period-
scoped metrics. Each metric records its unit, observation window, provenance,
and normalization reference. A versioned normalizer maps a raw value to
0--100 using `clip(100 * (x - p05) / (p95 - p05), 0, 100)`; the p05/p95
reference and cohort hash are stored in the snapshot so a later run is
reproducible. The influence weights are:

| Dimension | What is measured automatically | Weight |
| --- | --- | ---: |
| Audience reach | Normalized monthly unique audience, circulation, or equivalent disclosed reach | 30% |
| Distribution breadth | Count and normalized breadth of active languages, regions, and channels | 15% |
| Citation and syndication footprint | Independent references, licensed re-publication, and feed reuse, de-duplicated by outlet | 20% |
| Agenda-setting / secondary pickup | Weighted pickup by other outlets or public institutions, with source-level de-duplication | 20% |
| Availability and publishing continuity | Domain/feed availability and regular publishing continuity during the observation window | 10% |
| Public engagement signals | Normalized subscribers, followers, and interactions from declared public channels | 5% |
| **Total** |  | **100%** |

The weighted mean is `influence_score_raw`; a separately recorded intervention
produces `influence_score`. Influence has no A--E tier and is never combined
with reliability. A missing exact influence metric is not by itself a failed
profile: the updater tries a documented public proxy, then an allowed
`provisional_category_prior`. If none is available, the axis is explicitly
`unrated` and queued rather than fabricated as zero.

### Assessment confidence and evidence coverage

For each reliability dimension `i`,
`coverage_i = min(1, independent_evidence_count_i / target_i)`, where the
versioned configuration supplies `target_i` (the default target is three
independent records). `evidence_coverage` is the reliability-weighted mean of
the seven `coverage_i` values. `profile_completeness` is the proportion of
required identity, provenance, and method fields present and valid.

Before rounding, the basis factor is 1.00 when all observations are exact,
0.85 when a public proxy is used, 0.60 when any provisional prior is used, and
0.30 when any axis is unrated. The deterministic confidence is
`assessment_confidence = round((0.70 * evidence_coverage + 0.30 *
profile_completeness) * basis_factor, 4)` and is in 0--1. These values are
metadata for the intervention queue only. They do not enter either weighted
score, do not alter the A--E tier, and are not a hidden third score.

## Pure scoring function

The pure function has no I/O, clock, repository access, network calls, or
module-global state. Conceptually:

```python
compute_source_rating(profile, evidence, config, *, parent_rating=None) -> RatingComputation
```

It validates identity and dimension bounds/statuses, computes the parent base,
applies evidenced variant modifiers (or explicit parent inheritance), computes
both axes and their metadata, and returns the full provenance needed for a
snapshot. An explicit `unrated` status is valid but has no numeric axis value;
it is never converted to zero. A computation includes raw values,
intervention fields initialized to zero, final values, tier (reliability only),
evidence coverage, assessment confidence, and the input/method hashes. It never
writes a file or publishes a result. There is no composite score field or
alias.

## Components and ownership

The module is split into the following components:

### `SourceEvidenceProvider`

`SourceEvidenceProvider` is an injected dependency that refreshes institution-
level public evidence and influence metrics before scoring. It is deliberately
separate from the existing global-news collector: it observes source profiles,
public corrections/transparency pages, ownership disclosures, public audience
or citation metrics, and other source-level records, and it does not change or
consume the article acquisition pipeline.

Its conceptual contract is:

```python
evidence_provider.refresh_public_evidence(
    period, source_profiles, *, deadline, timeout, rate_limit, cache_policy
) -> EvidenceRefreshResult
```

The provider appends successful observations to the repository's evidence
store. Each record includes source and parent IDs, observation basis, exact or
proxy value (or prior reference), URL/local reference, observation window,
retrieval time, provider name, and method version. The provider contract does
not name a particular website and does not permit paid APIs or credentials.

Operational behavior is bounded and reproducible: use a versioned cache with a
configured TTL and maximum staleness, per-host rate limits, request timeouts,
bounded retries with exponential backoff, and a deadline supplied by the
scheduler. A cache hit is itself recorded with its age and original
provenance; an expired or failed fetch never becomes a fabricated zero. A
provider may return partial results, but every failure, timeout, rate-limit
response, and exhausted retry is recorded in run state. The updater may use a
still-valid cached public observation, then an explicitly allowed provisional
prior, and otherwise marks the affected axis `unrated`; it never invents a
metric to make a run look complete.

### Repository

`SourceRatingRepository` reads profiles and append-only evidence, validates
and hashes inputs, reads immutable preliminary/final artifacts and the latest
manifest, and writes artifacts through the atomic publication protocol. It
does not cache a mutable "current rating" and does not perform scoring.

### Immutable `RatingSnapshot`

A snapshot is an immutable value containing `period` (`YYYY-MM`), timezone,
status, generation, methodology and weight versions, run ID, evaluation and
publication timestamps, input hash, source records, and an artifact hash. A
preliminary snapshot has status `preliminary` and is an internal work product;
a complete published artifact has status `final`. Once written, neither kind
is edited in place. New work creates a new run ID and artifact.

Each source record contains the stable IDs and inheritance marker, all seven
reliability dimensions, raw/adjustment/system/final reliability values,
reliability tier, all six influence dimensions, raw/adjustment/system/final
influence values (or an explicit axis status of `unrated`), evidence coverage,
assessment confidence, evidence references, and audit metadata. The explicit
adjustment object is present even when its magnitude is zero.

### `SourceRatingRegistry`

The registry owns an in-memory atomic reference to one validated snapshot and
exposes:

```python
registry.snapshot() -> RatingSnapshot
registry.reload_if_changed() -> bool
```

`reload_if_changed` compares the latest manifest's generation/hash (and, as a
fallback, mtime subject to a configured TTL), validates the pointed-to final
artifact, then swaps the reference atomically. The old immutable object stays
valid for readers that already captured it.

In a single process, the application entry point creates exactly one registry
and one service and injects them into callers. In a multi-process deployment,
each process has its own registry; all processes share immutable files and the
latest manifest. A publish takes a cross-process lock, writes a same-directory
temporary file, fsyncs as configured, and uses atomic rename/replace for the
final artifact and then the manifest. A second due check after lock acquisition
prevents duplicate publication. There is no implicit module singleton.

### `SourceRatingService`

The read service is injected with a registry and repository. It exposes:

```python
service.get(source_id, *, snapshot=None) -> SourceRatingRecord
service.get_many(source_ids, *, snapshot=None) -> list[SourceRatingRecord]
```

If no snapshot is supplied, the service captures `registry.snapshot()` once at
the start of the business operation and uses that same immutable reference for
all reads. A caller cannot observe a mixed-period result. The service reads
the final snapshot named by the latest manifest; preliminary artifacts are
available only to updater/scheduler internals.

### `SourceRatingUpdater`

The updater is constructed with an injected repository, pure scoring function,
and `SourceEvidenceProvider`; it coordinates evidence refresh, computation,
intervention records, and publication. It exposes:

```python
updater.refresh_preliminary(period, *, now=None, force=False) -> RunResult
updater.publish_final(period, *, now=None, intervention_result=None) -> RunResult
```

`refresh_preliminary` first asks the injected evidence provider to refresh
public institution-level evidence under the configured timeout/rate-limit/
retry policy, appends the successful observations, and only then invokes the
pure scoring function. It computes every required source, validates the
complete set (including explicit provisional or unrated states), and writes a
preliminary artifact. It never changes the latest manifest. A provider
failure is not converted into a guessed metric: valid cache, an explicitly
allowed provisional prior, or `unrated` is recorded with the failure and queue
reason; if the configured completeness policy rejects that state, the phase
fails and remains unpublished.
`publish_final` accepts a complete preliminary artifact plus a complete
intervention result, validates every record and audit field, writes an
immutable final artifact, and atomically advances the manifest. If either
phase is incomplete, it returns failure and leaves the previous final
manifest untouched.

An explicit `unrated` axis is a valid, auditable terminal status rather than a
numeric zero. It may appear in a final snapshot only when the provider phase
completed its bounded attempts, the reason and provenance are recorded, and
the queued intervention was handled; a transport failure that prevented the
refresh or a missing audit record still blocks publication.

### `MonthlyRatingScheduler` and worker entry point

The scheduler owns due-period decisions and delegates evidence/preliminary
execution; durable run/intervention state transitions remain owned by the
updater/repository, not the scheduler. It exposes:

```python
scheduler.tick(*, now=None) -> SchedulerResult
scheduler.run_forever(stop_event, *, clock=None) -> None
start_source_rating_worker(settings, stop_event, *, registry, service, updater,
                           scheduler=None, clock=None) -> Thread
```

The worker thread is only an execution mechanism. It performs an immediate
`tick`, waits with `stop_event.wait(...)` for the next boundary or retry, and
retains exceptions in its `SchedulerResult`/last-result state instead of
terminating its host. The caller owns the stop event, joins the thread, and
supplies the injected objects.
Repeated starts must be rejected or return the already registered worker in
that explicit host context; the module does not use a hidden global to enforce
this.

The in-process scheduler and the monthly Codex Terra automation have one
coordination contract. For the current deployment, the scheduler performs the
due check and delegates evidence refresh/preliminary execution; the
updater/repository durably record the period as `intervention_pending` and
expose the same period/method lease for the external automation. The external
automation then calls `intervene` and `publish`; the worker does not
independently intervene or publish that period. Both calls use the same
cross-process period lock and an
intervention claim in run state (`period`, methodology, input hash, owner,
phase, and lease). A second caller sees `in_progress` or `complete` and
returns an idempotent result rather than running a duplicate intervention or
publication. In short, the external job and any in-process caller acquire the
same period lock, not separate scheduler and automation locks.

If a future resident process injects an `InterventionProvider`, configuration
selects that in-process coordinator for the period and disables the external
Terra invocation; the lock, claim, and `intervene`/`publish` interfaces remain
unchanged. Exactly one coordinator is active for a period, and a provider
choice never creates a second state owner.

## Intervention policy

The system retains raw, adjustment, system, and final values for each axis. The
serialized fields are `reliability_score_raw`, `reliability_adjustment`,
`reliability_score_system`, `reliability_score`, and the corresponding
`influence_score_raw`, `influence_adjustment`, `influence_score_system`, and
`influence_score`:

- `*_score_raw`: deterministic result of the pure function;
- `*_adjustment`: a separately auditable system/manual intervention;
- `*_score_system`: `clamp(raw + adjustment, 0, 100)`, the post-intervention
  system value;
- `*_score`: the canonical published final value, equal to
  `*_score_system`, used for the reliability tier and returned to callers.

The raw/system distinction is preserved even when the adjustment is zero; no
consumer has to reconstruct it from a single overwritten number.

Only anomaly or low-confidence queue items are reviewed; ordinary sources are
not silently rescored. Every non-zero adjustment records the reason, evidence
references, event time, executor (person or automation), model/provider name
when applicable, intervention method version, previous value, new value, and
the exact magnitude. The default absolute adjustment limit is 10 points per
axis per run. A larger change requires an explicit override record and reason.

Severe events use an explicit `frozen` or `isolated` state with scope,
start/end (or review) time, and evidence. They are not represented by a
silent score rewrite. A frozen/isolated record can be published as a complete
final snapshot only when the intervention phase itself completed and all audit
fields are present; a failed intervention phase never publishes a partial
snapshot.

The current monthly automation assigns the intervention step to Codex Terra
with high reasoning effort. The updater accepts a generic
`InterventionProvider` interface and records provider metadata; no component
or serialized contract is coupled to that model, so a future provider can be
substituted without changing source-rating semantics.

### Intervention queue triggers

Queue construction is deterministic and records every trigger that matched.
At minimum, a source enters the queue when any of these rules is true (the
thresholds are configurable and the listed defaults are used for v1):

- `assessment_confidence < 0.60` or `evidence_coverage < 0.50`;
- any dimension or axis uses `provisional_category_prior` or is `unrated`;
- the source is new (no prior final snapshot, or fewer than two completed
  periods) or the record is a channel inheriting a parent because channel
  evidence is absent;
- absolute reliability change from the prior final is at least 5 points, or
  the reliability tier changes (any tier crossing is queued);
- absolute influence change from the prior final is at least 15 points;
- the reliability/influence separation is at least 50 points (an axis-conflict
  review signal, not a composite score);
- independent evidence for the same dimension conflicts by at least 30 points
  or has contradictory dispositions;
- evidence records a retraction, severe factual failure, ownership/funding
  change, or another configured severe-event type.

Queue decisions are based on raw/system deltas and evidence metadata before
the intervention adjustment. The queue does not itself change a score. A
severe-event trigger may request an explicit `frozen` or `isolated` state;
ordinary triggers request review and a bounded adjustment only when the
reviewer supplies the required audit fields.

## Scheduling semantics (America/New_York)

All period calculations use `ZoneInfo("America/New_York")`, including DST,
weekends, and holidays. A natural calendar month is never skipped because a
day is non-business.

For a normal period `YYYY-MM`:

1. At 23:00 local time on the last day of the preceding month, the scheduler
   starts preliminary evaluation for the upcoming period. It has a one-hour
   budget and must have a complete preliminary artifact durably written by
   00:00 local time on day 1.
2. At 00:00 local time on day 1, the scheduler records
   `intervention_pending` and the external Terra-high automation starts the
   anomaly/low-confidence phase through `intervene`, using the same period
   lock and a 30-minute budget. Under an explicitly configured future
   in-process coordinator, the injected provider performs this same call
   instead; both modes are mutually exclusive.
3. By 00:30 local time, the active coordinator calls `publish`. A complete
   final snapshot is atomically written and the latest manifest is advanced in
   one publication transaction. The scheduler thread does not perform a
   second intervention or publication.

If either nominal boundary was missed, the next scheduler tick performs a
catch-up for that period using the same phases and budgets and re-emits the
single coordinator lease; it does not publish an incomplete or stale phase
merely because the clock is late. If a phase fails or its budget expires, the
run state is failed/pending-retry, the previous successful final snapshot
remains the latest, and a later tick or the active coordinator may retry
idempotently. Duplicate ticks, worker restarts, external Terra calls, and a
forced CLI retry are safe because the period, methodology version, input hash,
coordinator claim, and run state are checked under the shared lock.

The one-time bootstrap is an exception to the boundary: period `2026-08` is
run on 2026-08-17, including preliminary and intervention phases, with the
actual evaluation timestamps recorded. Normal scheduling resumes with period
`2026-09` at the New York-local boundaries above.

## Persistence layout

The root defaults to `data/news/source_ratings/`:

```text
data/news/source_ratings/
  profiles/                       # stable parent/variant source profiles
  evidence/                       # append-only evidence records
    evidence.jsonl
  cache/                          # bounded provider cache; not authoritative
  preliminary/                    # complete but non-consumer snapshots
    YYYY-MM-v1-<run_id>.json
  final/                          # immutable, complete consumer snapshots
    YYYY-MM-v1-<generation>.json
  latest.json                     # manifest; points to exactly one final file
  state/
    run/                          # attempts, phase, errors, retry times
    intervention/                 # queue and adjustment audit records
```

`latest.json` contains period, methodology version, generation, final artifact
path, artifact hash, and publication time. Consumers must resolve that pointer
and read only the pointed-to final artifact; they must never select a
preliminary file by globbing the directory. Files are content-addressed or
hash-checked in the manifest, and final artifacts are never overwritten.

The run/intervention state directories are explicitly `state/run/` and
`state/intervention/`; neither is a source of truth for published ratings.

### Evidence record

Evidence is append-only JSONL. Each record identifies `source_id` and
`parent_source_id`, observation type, explicit observation basis
(`public_exact`, `public_proxy`, `provisional_category_prior`, or `unrated`),
observed time and window, supporting URL or local reference, affected
dimension/axis, value or ordinal band, independence/corroboration metadata,
cache age when applicable, and provider/method version. Retractions, visible
corrections, independent confirmations, misleading headlines, and
unattributed circular syndication are distinct observation types. A prior
record also stores its category and prior-table version; an unrated record
stores the failed/absent basis reason rather than a numeric zero.

### Run and intervention state

Run state records period, phase (`preliminary`, `intervention`, `publish`),
methodology version, attempt count, start/deadline/end timestamps, input and
artifact hashes, status, next retry, and a bounded error summary. Intervention
state records queue reason, evidence coverage/confidence at enqueue time,
executor/provider, method version, adjustments, freeze/isolation state, and
decision time. Errors never include credentials or raw response bodies.

## Configuration

`config.yaml` contains a `news_source_ratings` section. The implementation
validates the timezone and every weight before a run:

```yaml
news_source_ratings:
  enabled: true
  root: data/news/source_ratings
  timezone: America/New_York
  methodology_version: v1
  reliability_weights:
    historical_factual_accuracy: 0.30
    corrections_transparency: 0.15
    sourcing_quality: 0.15
    editorial_standards: 0.15
    ownership_funding_disclosure: 0.10
    editorial_independence: 0.10
    timeliness_update_quality: 0.05
  influence_weights:
    audience_reach: 0.30
    distribution_breadth: 0.15
    citation_syndication: 0.20
    agenda_setting_pickup: 0.20
    availability_continuity: 0.10
    public_engagement: 0.05
  evidence_provider:
    request_timeout_seconds: 10
    cache_ttl_hours: 168
    max_staleness_days: 31
    per_host_requests_per_minute: 30
    max_retries: 2
    retry_backoff_seconds: [1, 4]
  allow_unrated_final: true
  evidence_targets: {default: 3}
  intervention_coordinator: external_codex_terra
  intervention:
    default_max_adjustment: 10
    low_confidence_threshold: 0.60
    evidence_coverage_threshold: 0.50
    provisional_always_queue: true
    unrated_always_queue: true
    new_source_periods: 2
    inherited_channel_always_queue: true
    reliability_delta_threshold: 5
    influence_delta_threshold: 15
    axis_conflict_gap: 50
    evidence_conflict_gap: 30
    retry_interval_minutes: 15
  budgets:
    preliminary_minutes: 60
    intervention_minutes: 30
  registry_reload_ttl_seconds: 30
```

The two weight maps must each total exactly 1.0 (within a documented decimal
tolerance). The provider is selected through the injected
`InterventionProvider`; configuration may identify a provider for operations,
but it must not require a particular model name in the rating schema. The
`external_codex_terra` coordinator value means that the scheduler marks
`intervention_pending` and an external Terra-high job owns `intervene` and
`publish`; an `in_process_provider` value transfers both phases to the
injected provider and disables the external job. The coordinator value is
operational routing, not part of a rating score. With
`allow_unrated_final: true`, an explicitly audited unrated axis may be
published as described above; setting it to false keeps such a period pending
without inventing a value.

## Failure and recovery rules

- Invalid profiles, incomplete required dimensions, invalid influence inputs,
  corrupt evidence, invalid weights, or a hash mismatch fail the phase before
  publication. No fabricated default is written.
- Evidence-provider timeout, rate-limit, or exhausted-retry failures are
  recorded per source and period. A still-valid cached public observation may
  be reused with its provenance and age; otherwise the updater uses an
  explicitly permitted provisional prior or records `unrated`. No failed
  fetch becomes a numeric zero, and a completeness policy that disallows the
  resulting state blocks final publication while retaining the prior final
  snapshot.
- A preliminary failure or intervention failure never creates a final file and
  never changes `latest.json`. The last successful final snapshot remains
  readable.
- A process crash during publication leaves at most an unreferenced temporary
  file; recovery ignores it and uses the prior manifest. A manifest is advanced
  only after the complete final artifact is durable and hash-validated.
- Lock acquisition, file replacement, or reload errors are recorded with a
  bounded summary and retried according to configuration. A stale run can be
  resumed by a new attempt without mutating an old artifact.
- A worker exception is contained in run state. It must not take down the
  future resident news host.
- `force` may create a new run for the same period, but it cannot overwrite an
  immutable final artifact or bypass validation. It is still idempotent with
  respect to the input/methodology hash.

## Conceptual public operations and CLI

The minimum public surface is:

```python
evidence_provider.refresh_public_evidence(period, source_profiles, ...)
registry.snapshot()
registry.reload_if_changed()
service.get(source_id, snapshot=None)
service.get_many(source_ids, snapshot=None)
updater.refresh_preliminary(period, now=None, force=False)
updater.publish_final(period, now=None, intervention_result=None)
scheduler.tick(now=None)
scheduler.run_forever(stop_event, clock=None)
start_source_rating_worker(settings, stop_event, registry=..., service=...,
                           updater=..., scheduler=..., clock=None)
```

`SourceRatingUpdater` is created with `evidence_provider=...`; the provider
refresh is therefore part of every preliminary update rather than an implicit
module global. `intervene` and `publish` acquire the same period/methodology
lock and honor the coordinator claim, so a CLI call, external Terra job, and
in-process worker cannot each publish the same period.

Conceptual CLI commands cover the same lifecycle:

```text
pulsestock source-ratings update [--period YYYY-MM] [--force]
pulsestock source-ratings status [--period YYYY-MM]
pulsestock source-ratings intervene [--period YYYY-MM] [--source SOURCE_ID]
pulsestock source-ratings publish [--period YYYY-MM]
```

`update` runs or catches up due evidence/preliminary phases, `status` reads run
state and the latest manifest, `intervene` operates only on the queued
anomalies/low-confidence records and writes audit state under the period lock,
and `publish` validates and atomically publishes a complete final snapshot
under the same lock. These are conceptual interfaces; they do not authorize
downstream scoring or trading actions.

## Verification and acceptance

Focused tests must cover:

- the reliability formula, exact seven weights summing to 100%, boundary
  values, missing/out-of-range validation, deterministic rounding, and tier
  thresholds;
- the six influence dimensions and weights summing to 100%, normalization,
  exact/proxy/provisional/unrated handling, and proof that no composite score
  is emitted;
- reliability bootstrap and new-source use of the versioned
  `provisional_category_prior`, reduced confidence, visible provisional flags,
  and explicit unrated behavior when no lawful prior exists;
- parent/variant identity, evidenced modifiers, and explicit no-channel-
  evidence inheritance;
- assessment confidence/evidence coverage calculations and proof that changing
  them cannot change either axis or the reliability tier;
- injected `SourceEvidenceProvider` ordering (refresh before scoring), append-
  only evidence, cache TTL/max-staleness, timeout, rate-limit, bounded retry,
  provenance, and failed-fetch non-fabrication behavior;
- immutable snapshot schema, input/method hashes, manifest-only consumer reads,
  atomic replacement, lock behavior, and registry reload by generation/hash/
  mtime/TTL;
- single-process injected ownership, multi-process local registries, and
  fixed-snapshot `get_many` behavior;
- New York month/year boundaries, DST, 23:00/00:00/00:30 phase deadlines,
  weekends/holidays, missed-run catch-up, idempotent retries, and concurrent
  due checks;
- intervention queue selection, default +/-10 limit, explicit override,
  freeze/isolation states, complete audit records, generic provider
  substitution, and every default trigger (confidence/coverage, provisional,
  unrated, new/inherited channel, score deltas, tier crossing, axis conflict,
  evidence conflict, and severe events);
- scheduler preliminary ownership versus the external Terra coordinator,
  shared period lock/claim, duplicate `intervene`/`publish` idempotence, and
  the mutually exclusive future in-process provider mode;
- preliminary/intervention failure preservation of the previous final
  snapshot, worker stop/wait behavior, and CLI exit/status output;
- the one-time 2026-08-17 bootstrap and the first normal 2026-09 period.

Acceptance requires a complete immutable `2026-08-v1` final artifact (with a
matching `latest.json` manifest), a recorded bootstrap run and intervention
audit, passing focused tests, and no changes to article, event, tag, ranking,
selection, portfolio, or trading behavior. A static review also scans this
document and the implementation for unresolved work markers or reserved
filler language.

## Decisions for review

**Decided in this draft:** source-only public foundation; stable parent/variant
IDs with explicit inheritance; independent reliability and influence axes;
seven reliability weights and six influence weights shown above; confidence
and evidence coverage as queue metadata; exact/proxy/versioned provisional
observation bases with explicit unrated state; an injected
`SourceEvidenceProvider` with bounded cache/fetch behavior; pure function plus
repository, immutable snapshots, registry, service, updater, scheduler, and
injected worker; atomic single-/multi-process publication; deterministic queue
triggers and thresholds; scheduler-owned due/preliminary work with one shared
period lock for the external Terra coordinator; America/New_York monthly
23:00/00:00/00:30 timing; idempotent catch-up and failure preservation;
audited, bounded interventions with explicit freeze/isolation; generic
provider interface with current Terra-high monthly automation; 2026-08-17
bootstrap followed by normal 2026-09 scheduling.

**Explicitly not included:** article or event scoring, sentiment or tags,
entity linking, stock/portfolio/trading decisions, changes to news
acquisition, paid or paywalled rating sources, credential management,
downstream integration, a hidden module singleton, a single composite score,
or a thread as the state owner.
