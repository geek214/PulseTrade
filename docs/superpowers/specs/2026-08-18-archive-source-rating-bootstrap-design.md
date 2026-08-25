# Archive-backed source-rating bootstrap design

## Status and scope

This design connects the existing company-news archive to the news-source
rating module and runs one unattended preliminary evaluation for New York
period `2026-08`.

The first source universe is every distinct non-empty `publisher` found in
`data/research/companies/*/news/articles.jsonl`. The current probe found 6,173
archive rows and 125 publisher strings, with observations from 2026-06-27
through 2026-07-28. Every later preliminary refresh rescans the archive, so a
new publisher becomes a generated source profile without a code change.

This bootstrap is deliberately provisional. It is intended to test source
identity, evidence normalization, scoring separation, confidence, and review
queue behavior. It is not a final claim about a publisher's factual record.

### Allowed deliverables

- an archive publisher catalog/profile synchronizer;
- an archive-backed `SourceEvidenceProvider`;
- the minimum updater/runtime/config/CLI wiring required to use them;
- deterministic progress state and a one-shot unattended preliminary run;
- focused tests, a five-source end-to-end probe, and regression verification;
- a generated preliminary artifact and intervention queue for `2026-08`.

### Explicit exclusions

- no article, event, tag, stock, portfolio, selection, or trading behavior;
- no Terra/model intervention and no automatic final publication;
- no factual-reliability inference from article volume, sentiment, or price
  movement;
- no web crawling or third-party media-rating ingestion in this bootstrap;
- no permanently resident process. The one-shot process exits after the
  preliminary artifact succeeds or fails.

## Chosen approach

Use deterministic archive-derived proxies plus explicit publisher-category
priors. This is preferred over a web-first bootstrap, which would delay the
first result and introduce changing external pages, and over model-only
ratings, which would not be reproducible.

Influence is calculated from observable archive distribution. Reliability is
never derived from article counts. It starts from a visible category prior,
uses the existing `provisional_category_prior` basis, and is automatically
queued for later human/evidence intervention.

## Components

### `ArchivePublisherCatalog`

The catalog scans `*/news/articles.jsonl` as UTF-8 JSON Lines and produces a
stable source set. It:

1. ignores blank publisher names and records malformed rows as bounded
   failures;
2. normalizes Unicode with NFKC, trims whitespace, case-folds for identity,
   and collapses punctuation/spacing for lookup;
3. applies a small explicit alias table before generating an ID;
4. never removes corporate suffixes or merges merely similar names;
5. uses a stable `archive-<slug>-<hash8>` source ID so slug collisions cannot
   overwrite another publisher;
6. deduplicates articles globally by non-empty ID, then link, then a stable
   hash of publisher/title/published time;
7. writes one canonical generated profile file atomically under the rating
   repository's `profiles` directory.

Generated profiles are self-parented and contain identity, category, observed
months, aliases, and archive provenance. They do not embed evidence scores.
The synchronizer rewrites only its own generated file and does not edit manual
profile files. Before writing, it merges manual source IDs as reserved IDs and
fails on an identity collision instead of silently creating duplicates.

### Category classifier

Classification is deterministic and inspectable. Exact overrides win;
otherwise conservative name rules select one of:

- `editorial_major`: established general/financial editorial outlets;
- `news_wire`: editorial news-wire operations;
- `press_release_distribution`: PR Newswire, Business Wire,
  GlobeNewswire-style distribution services;
- `financial_analysis`: investment research/commentary publishers;
- `community_social`: community or social publishing;
- `financial_analysis_unverified`: fallback for an archive publisher that
  cannot be placed more specifically.

The override/rule table and prior values live in configuration, not hidden in
the scoring function. The fallback remains scored only so the user can inspect
the program end to end; its name, evidence basis, confidence, and queue reason
make the uncertainty explicit.

The initial configuration uses exact normalized publisher names, with no
fuzzy matching:

| Category | Initial exact publishers |
| --- | --- |
| `editorial_major` | Bloomberg; Yahoo Finance; Barrons.com; MarketWatch; The Wall Street Journal; Financial Times; CNBC; BBC |
| `news_wire` | MT Newswires; Reuters; Associated Press |
| `press_release_distribution` | PR Newswire; Business Wire; GlobeNewswire |
| `community_social` | Stocktwits |
| `financial_analysis` | Zacks; Simply Wall St.; Motley Fool; Trefis; 24/7 Wall St.; StockStory; GuruFocus.com; Barchart; Investor's Business Daily; Insider Monkey; MarketBeat; Investing.com; TheStreet; Benzinga |

Every other archive publisher uses `financial_analysis_unverified` until an
explicit override is added. Configuration validation rejects a publisher
listed in more than one category.

### `ArchiveSourceEvidenceProvider`

For every synchronized profile, the provider returns exactly two immutable
evidence records for the requested period:

1. a `provisional_category_prior` record containing all seven reliability
   dimensions and a neutral provisional value for `public_engagement`;
2. a `public_proxy` record containing the other five influence dimensions
   derived from the deduplicated archive.

The provider does not make network calls. Evidence metadata includes the
archive window, raw and deduplicated counts, classifier rule, formulas,
normalization maxima, staleness, and input file count. References use a local
archive provenance identifier rather than pretending to be an external
factual source.

## Provisional priors

The configured values below are starting hypotheses, not external facts.
Each vector follows the existing reliability dimension order: historical
factual accuracy, corrections transparency, sourcing quality, editorial
standards, ownership/funding disclosure, editorial independence, and
timeliness/update quality.

| Category | Reliability vector | Public engagement prior |
| --- | --- | --- |
| `editorial_major` | 82, 78, 82, 82, 75, 78, 82 | 70 |
| `news_wire` | 85, 80, 86, 84, 72, 80, 88 | 65 |
| `press_release_distribution` | 68, 55, 58, 55, 72, 35, 88 | 55 |
| `financial_analysis` | 65, 52, 62, 60, 58, 52, 72 | 58 |
| `community_social` | 45, 35, 40, 35, 45, 42, 68 | 65 |
| `financial_analysis_unverified` | 55, 45, 52, 48, 50, 48, 65 | 50 |

All these dimensions retain `provisional_category_prior`; none is promoted to
`public_exact` by the bootstrap.

## Influence proxy formulas

Metrics use the complete deduplicated publisher batch so relative scores are
reproducible for one input corpus. Decimal arithmetic and half-even rounding
remain owned by the existing rating scorer.

- `audience_reach`: `100 * log1p(unique_articles) / log1p(batch_max_articles)`.
- `distribution_breadth`: `100 * log1p(distinct_symbols) /
  log1p(batch_max_symbols)`; symbols include the archive row symbol and
  `related_symbols`.
- `citation_syndication`: normalized mean cross-symbol reuse of each unique
  article, capped before normalization so one malformed row cannot dominate.
- `agenda_setting_pickup`: normalized count of symbol/day buckets where the
  publisher has the earliest archived item; ties share credit.
- `availability_continuity`: `100 * active_calendar_days / corpus_window_days`.
- `public_engagement`: category prior only, because the archive has no audited
  engagement counts.

Empty denominators produce zero, not NaN. A publisher with no valid dated
articles remains in the catalog but receives zero archive proxies. Corpus
data older than configured `max_staleness_days` makes the provider fail the
proxy record rather than relabel stale evidence as current. Category evidence
may still be emitted and the run records the partial failure.

## Runtime integration and incremental discovery

Add a narrow `SourceProfileSynchronizer` protocol to the updater. On a
preliminary refresh, after the period lease is acquired and before profiles
are loaded, the updater calls the injected synchronizer. The default is no
synchronizer, preserving existing behavior. The archive runtime injects
`ArchivePublisherCatalog`, then loads the synchronized profiles and calls the
archive evidence provider.

`news_source_ratings.evidence_provider.kind: research_archive` selects this
runtime explicitly. Archive paths, aliases, category rules, priors, and
progress location are in a separate `news_source_rating_archive` section so
core rating weights remain independent of one evidence implementation.

Because every scheduled preliminary refresh invokes the synchronizer, new
publishers present in the news archive enter that same refresh, not the next
month. Existing profile IDs remain stable across rescans.

The CLI `source-ratings update` regards the archive provider as configured and
continues to run only the preliminary phase. `intervene` and `publish` retain
their existing explicit inputs and are not called by the bootstrap.

## Progress, unattended execution, and recovery

The provider writes an atomic progress JSON document under
`data/news/source_ratings/state/bootstrap/2026-08.json`. States are:

`starting -> scanning -> profiles_written -> evidence_built -> preliminary_written`

or `failed`. Each state includes timestamp, files scanned, rows read, source
count, evidence count, bounded failures, run ID when available, and the latest
message. Standard output/error are redirected to timestamped files under
`data/news/source_ratings/logs`.

Before the production run, a five-source end-to-end probe uses a temporary
rating repository and the real archive parser. It must exercise scan,
classification, profile serialization, evidence generation, scorer, and
preliminary persistence. The full run is not launched if the probe has no
bounded completion path or produces invalid records.

After the probe, launch the normal CLI as a hidden one-shot Windows process.
The launcher records the PID and command metadata, waits only until the first
meaningful progress state appears, then stops supervising. The process exits
on completion. A retry is safe because the existing period lease, input hash,
immutable preliminary artifact, and idempotent state checks remain
authoritative.

No phase advances `latest.json`; only a later explicit final publication can
do that.

## Error handling

- Malformed article lines are counted and recorded; exceeding 5% of scanned
  non-empty lines fails the run.
- Missing archive root, zero valid publishers, unsafe paths, duplicate source
  IDs, or profile collisions fail before a preliminary artifact is written.
- One publisher's malformed fields do not remove other valid publishers.
- Stale or partial evidence is explicit in provider failures and run state.
- Existing final manifests are never replaced by a bootstrap failure.
- Progress/log writes stay inside the configured rating root and use atomic
  replacement for mutable state.

## Testing and acceptance

Tests cover publisher normalization and collision resistance; alias and
category precedence; global article deduplication; each influence formula and
empty denominator; deterministic evidence IDs/order; stale and malformed
corpus behavior; atomic generated profiles; new-publisher incremental sync;
manual-ID collision rejection; progress transitions; runtime provider
selection; CLI phase isolation; and unchanged behavior when no synchronizer is
injected.

Acceptance requires:

1. focused archive-provider tests pass;
2. all existing source-rating tests and the full project suite pass;
3. compile checks pass;
4. the five-source temporary probe writes a valid preliminary snapshot;
5. the production background process starts and emits a meaningful progress
   checkpoint without starting Terra, a final publish, or trading code;
6. the eventual preliminary snapshot contains every valid synchronized
   publisher exactly once and labels category-derived ratings provisional.

## Operational result

The immediate deliverable is a background preliminary run for `2026-08`.
When it finishes, the user can inspect rankings, confidence, evidence basis,
and queue reasons. Later public-evidence enrichment can replace provisional
dimensions without changing the scoring, repository, registry, or scheduler
contracts established here.
