"""Deterministic, review-gated event-rule catalog contracts for U03."""

from __future__ import annotations

import csv
import hashlib
import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

import yaml

from .event_types import ActorRole, EventDirection
from .workflow_primitives import (
    NoClobberRenameError,
    canonical_json_bytes,
    canonical_sha256,
    file_sha256,
    rename_directory_without_overwrite,
    validate_exact_keys,
)


class CatalogValidationError(ValueError):
    """Raised when catalog input, generated output, or provenance is invalid."""


CATALOG_VERSION = "event-tag-catalog-v1"
SYNTHETIC_CATALOG_VERSION = "event-tag-catalog-v1-synthetic-test"
QUERY_SCHEMA_VERSION = "event-discovery-query-catalog-v1"
SYNTHETIC_QUERY_SCHEMA_VERSION = "event-discovery-query-catalog-v1-synthetic-test"
SYNTHETIC_CONTENT_MARKER = "SYNTHETIC_TEST"

RESEARCH_BASIS_RELATIVE = (
    "exa-results/cross-sector-event-tag-research-2026-08-24/research.md",
    "exa-results/cross-sector-event-tag-research-2026-08-24/event-sector-matrix.csv",
    "exa-results/cross-sector-event-tag-research-2026-08-24/source-catalog.csv",
    "exa-results/cross-sector-event-tag-gap-audit-v2-2026-08-24/research.md",
    "exa-results/cross-sector-event-tag-gap-audit-v2-2026-08-24/event-sector-gap-rules-v2.csv",
    "exa-results/cross-sector-event-tag-gap-audit-v2-2026-08-24/source-catalog-v2.csv",
    "exa-results/cross-sector-event-tag-gap-audit-v2-2026-08-24/coverage-audit.csv",
)
TAXONOMY_RELATIVE = (
    "data/taxonomy/industry_taxonomy.yaml",
    "data/taxonomy/theme_taxonomy.yaml",
    "data/taxonomy/value_chain_taxonomy.yaml",
)

RULE_COLUMNS = (
    "rule_id",
    "event_class",
    "event_family",
    "event_subtype",
    "trigger_example",
    "research_direction_prior",
    "direction_prior",
    "economic_mechanism",
    "event_modifiers",
    "stock_exposure_predicates",
    "actor_selectors",
    "object_selectors",
    "research_propagation_scope",
    "direct_scope",
    "relationship_scope",
    "default_horizon",
    "evidence_ids",
    "evidence_grade",
    "implementation_status",
    "source_dataset",
)
EFFECT_COLUMNS = (
    "effect_id",
    "rule_id",
    "tag_code",
    "effect_role",
    "direction_prior",
    "direction_basis",
    "activation_policy",
    "event_required_modifiers",
    "stock_exposure_predicates",
    "modifier_basis",
    "direct_scope",
    "relationship_scope",
    "evidence_ids",
    "evidence_grade",
    "automation_policy",
    "implementation_status",
)
ACTOR_COLUMNS = (
    "actor_effect_id",
    "rule_id",
    "selector",
    "actor_role",
    "direction_prior",
    "direction_basis",
    "activation_policy",
    "event_required_modifiers",
    "stock_exposure_predicates",
    "selector_group_id",
    "selector_cardinality",
    "relationship_requirement",
    "evidence_ids",
    "evidence_grade",
    "automation_policy",
    "implementation_status",
)
SOURCE_COLUMNS = (
    "source_id",
    "title",
    "publisher_or_venue",
    "url",
    "source_type",
    "coverage",
    "evidence_grade",
)
MODIFIER_REVIEW_COLUMNS = (
    "rule_id",
    "effect_id_or_rule",
    "modifier",
    "research_sentence",
    "economic_mechanism",
    "effect_tag",
    "evidence_ids",
    "source_dataset",
    "scope",
    "basis",
    "reviewer_id",
    "reviewed_at_utc",
    "review_status",
    "rubric_hash",
    "evidence_hash",
)
# The formal accepted modifier artifact is deliberately narrower than the
# candidate queue.  Context columns remain in the separately identified queue
# and are not allowed to leak into the release input schema.
FORMAL_MODIFIER_REVIEW_COLUMNS = (
    "rule_id",
    "effect_id_or_rule",
    "modifier",
    "scope",
    "basis",
    "evidence_ids",
    "reviewer_id",
    "reviewed_at_utc",
    "review_status",
    "rubric_hash",
    "evidence_hash",
)
ACTOR_REVIEW_COLUMNS = (
    "occurrence_id",
    "rule_id",
    "selector",
    "source_kind",
    "source_dataset",
    "event_family",
    "event_subtype",
    "trigger_example",
    "economic_mechanism",
    "research_propagation_scope",
    "evidence_ids",
    "evidence_grade",
    "actor_role",
    "direction_prior",
    "direction_basis",
    "activation_policy",
    "event_required_modifiers",
    "stock_exposure_predicates",
    "selector_group_id",
    "selector_cardinality",
    "relationship_requirement",
    "automation_policy",
    "implementation_status",
    "review_status",
    "reviewer_id",
    "reviewed_at_utc",
    "rubric_hash",
    "evidence_hash",
)
# Explicit names make it impossible to confuse candidate/review-queue context
# with the formal accepted modifier artifact.
CANDIDATE_MODIFIER_REVIEW_COLUMNS = MODIFIER_REVIEW_COLUMNS
CANDIDATE_ACTOR_REVIEW_COLUMNS = ACTOR_REVIEW_COLUMNS
MANIFEST_KEYS = (
    "catalog_version",
    "catalog_release_id",
    "rule_count",
    "effect_count",
    "actor_effect_count",
    "source_count",
    "referenced_source_count",
    "discovery_query_count",
    "sector_count",
    "industry_count",
    "theme_count",
    "value_chain_stage_count",
    "rules_sha256",
    "effects_sha256",
    "actor_effects_sha256",
    "sources_sha256",
    "modifier_scope_sha256",
    "actor_effect_review_sha256",
    "discovery_queries_sha256",
    "industry_taxonomy_sha256",
    "theme_taxonomy_sha256",
    "value_chain_taxonomy_sha256",
    "research_inputs",
    "taxonomy_inputs",
)
QUERY_KEYS = (
    "schema_version",
    "definitions",
    "rule_query_mapping",
    "rule_clauses",
    "recall_corpus_sha256",
    "catalog_hash",
)

MODIFIER_REVIEW_RUBRIC = {
    "schema": "event-modifier-scope-review-v1",
    "version": 1,
    "required_fields": [
        "rule_id",
        "effect_id_or_rule",
        "modifier",
        "scope",
        "basis",
        "evidence_ids",
    ],
    "scope_values": ["event", "stock"],
}
ACTOR_REVIEW_RUBRIC = {
    "schema": "event-actor-effect-review-v1",
    "version": 1,
    "required_fields": [
        "occurrence_id",
        "actor_role",
        "direction_prior",
        "activation_policy",
        "selector_group_id",
        "selector_cardinality",
        "relationship_requirement",
    ],
}
NEAR_NEGATIVE_EXPECTED_OUTCOME = "REVIEW_ONLY"
RECALL_REVIEW_RUBRIC = {
    "schema": "event-discovery-recall-review-v1",
    "version": 1,
    "positive_required": True,
    "near_negative_required": True,
    "rule_clause_coverage_required": True,
    "near_negative_contract": {
        "required_fields": ["text", "expected_outcome"],
        "expected_outcome": NEAR_NEGATIVE_EXPECTED_OUTCOME,
    },
}
INPUT_ORIGINS = frozenset({"REAL_PROVIDER", "SYNTHETIC_TEST"})
HUMAN_REVIEWER_ID_RE = re.compile(r"^human:[a-z0-9][a-z0-9._-]{0,127}$")
DISALLOWED_REVIEWER_TOKEN_RE = re.compile(
    r"(?:codex|claude|gemini|llama|mistral|copilot|chatgpt|openai|anthropic|google|"
    r"gpt|model|llm|external|\bai\b)",
    flags=re.IGNORECASE,
)
DISCOVERY_MAPPED_RULE_IDS = frozenset(
    {*(f"R{i:03d}" for i in range(1, 71)), *(f"G{i:03d}" for i in range(28, 71))}
)

CONTEXT_ACTOR_SELECTORS = frozenset(
    {"STATE_CONTEXT", "GOVERNMENT_CONTEXT", "REGULATOR_CONTEXT"}
)
ACTOR_SELECTOR_TO_ROLES: Mapping[str, tuple[str, ...]] = {
    "ISSUER_ONLY": ("ISSUER",),
    "ACQUIRER": ("ACQUIRER",),
    "TARGET": ("TARGET",),
    "DEFENDANT": ("DEFENDANT",),
    "PLAINTIFF": ("PLAINTIFF",),
    "DIRECT_IMPORTERS": ("IMPORTER",),
    "DIRECT_SUPPLIERS": ("SUPPLIER",),
    "DOMESTIC_SUBSTITUTES": ("SUBSTITUTE",),
    "NAMED_COUNTERPARTY": ("COUNTERPARTY",),
    "NAMED_PAYERS": ("PAYER",),
    "NAMED_SUPPLIER": ("SUPPLIER",),
    "PROVIDERS": ("PROVIDER",),
    "VERIFIED_CUSTOMERS": ("CUSTOMER",),
    "VERIFIED_SUPPLIERS_CUSTOMERS": ("CUSTOMER", "SUPPLIER"),
    "VICTIM_STOCK": ("VICTIM",),
    "GENERIC_COMPETITOR": ("COMPETITOR",),
    "AFFECTED_OPERATOR": ("OPERATOR",),
    "COMPETITOR_WITH_SPARE_CAPACITY": ("COMPETITOR",),
}
OBJECT_SELECTORS = {
    "PRODUCTS",
    "EXPORT_ORIENTED_EXPOSURE",
    "REGULATED_SECTOR_EXPOSURE",
    "LOCATION_EXPOSURE",
    "RELEVANT_REIT_INDUSTRY",
}
OLD_SELECTOR_MAP = {
    "export_oriented_tags": ("object", "EXPORT_ORIENTED_EXPOSURE"),
    "regulated_sector_tags": ("object", "REGULATED_SECTOR_EXPOSURE"),
    "victim_stock_tag": ("actor", "VICTIM_STOCK"),
    "generic_competitor_negative": ("actor", "GENERIC_COMPETITOR"),
    "affected_operator_tag": ("actor", "AFFECTED_OPERATOR"),
    "competitor_with_spare_capacity": ("actor", "COMPETITOR_WITH_SPARE_CAPACITY"),
    "location_exposed_stock_tags": ("object", "LOCATION_EXPOSURE"),
    "relevant_REIT_industry_tag": ("object", "RELEVANT_REIT_INDUSTRY"),
}
CORPORATE_OVERRIDE_RULES = frozenset(
    {
        "R005",
        "R010",
        "R041",
        "R043",
        "R046",
        "R047",
        "R050",
        "R051",
        "R052",
        "R053",
        "R056",
        "R060",
        "R062",
        "R064",
        "R071",
        "R074",
        "R078",
        "R080",
        "R081",
        "R082",
    }
)
SCOPE_MAP: Mapping[str, tuple[str, str]] = {
    "direct_counterparties": ("named_actors", "none"),
    "direct_only": ("named_actors", "none"),
    "direct_only_no_sector_propagation": ("named_actors", "none"),
    "direct_only_no_vendor_basket": ("named_actors", "none"),
    "direct_only_then_verified_vendor": ("named_actors", "verified_network_only"),
    "direct_sector": ("sector_conditioned", "none"),
    "direct_sector_then_verified_chain": ("sector_conditioned", "verified_chain_only"),
    "direct_then_hr_bpo": ("named_actors", "verified_network_only"),
    "direct_then_lender": ("named_actors", "verified_network_only"),
    "direct_then_payment_chain": ("named_actors", "verified_network_only"),
    "direct_then_selective_peer": ("named_actors", "verified_network_only"),
    "direct_then_tenant": ("named_actors", "verified_network_only"),
    "direct_then_verified_chain": ("named_actors", "verified_chain_only"),
    "direct_then_verified_supplier": ("named_actors", "verified_network_only"),
    "named_actor_then_verified_chain": ("named_actors", "verified_chain_only"),
    "named_actor_then_verified_supplier": ("named_actors", "verified_network_only"),
    "sector_conditioned": ("sector_conditioned", "none"),
    "verified_chain_only": ("none", "verified_chain_only"),
    "verified_direct_and_network": ("named_actors", "verified_network_only"),
    "verified_network_only": ("none", "verified_network_only"),
}

QUERY_DEFINITIONS = (
    (
        "Q01_GEOPOLITICAL_CONFLICT",
        ("geopolitical",),
        '(war OR invasion OR "military strike" OR "armed conflict" OR mobilization OR "missile attack")',
        ("war", "invasion", "military strike", "armed conflict", "mobilization", "missile attack"),
    ),
    (
        "Q02_GEOPOLITICAL_DEESCALATION",
        ("geopolitical",),
        '(ceasefire OR "peace talks" OR armistice OR "peace agreement" OR "sanctions relief")',
        ("ceasefire", "peace talks", "armistice", "peace agreement", "sanctions relief"),
    ),
    (
        "Q03_MONETARY_CREDIT",
        ("monetary_credit",),
        '("Federal Reserve" OR FOMC OR "interest rate" OR CPI OR PCE OR payroll OR wages OR employment OR "credit conditions")',
        ("Federal Reserve", "FOMC", "interest rate", "CPI", "PCE", "payroll", "wages", "employment", "credit conditions"),
    ),
    (
        "Q04_FISCAL_REGULATORY",
        ("macro_trade", "fiscal_regulatory", "legal_regulatory", "labor_cost"),
        '(tariff OR subsidy OR regulation OR antitrust OR strike OR "labor action" OR "government spending" OR "industrial policy")',
        ("tariff", "subsidy", "regulation", "antitrust", "strike", "labor action", "government spending", "industrial policy"),
    ),
    (
        "Q05_ENERGY_COMMODITIES",
        ("energy_materials", "energy_activity", "coal_policy"),
        '(oil OR natural gas OR OPEC OR pipeline OR refinery OR "energy supply")',
        ("oil", "natural gas", "OPEC", "pipeline", "refinery", "energy supply"),
    ),
    (
        "Q06_SEMICONDUCTORS",
        ("semiconductor_ai_cyber",),
        '(semiconductor OR chip OR foundry OR lithography OR HBM OR DRAM OR "advanced packaging" OR "AI accelerator" OR quantum)',
        ("semiconductor", "chip", "foundry", "lithography", "HBM", "DRAM", "advanced packaging", "AI accelerator", "quantum"),
    ),
    (
        "Q07_COMMUNICATIONS",
        ("communication_media",),
        '(telecom OR 5G OR broadband OR spectrum OR satellite OR "network equipment" OR "data center" OR "network bandwidth")',
        ("telecom", "5G", "broadband", "spectrum", "satellite", "network equipment", "data center", "network bandwidth"),
    ),
    (
        "Q08_FINANCIALS",
        ("financials", "health_payment", "digital_assets"),
        '(bank OR banking OR insurer OR credit OR liquidity OR payments OR bitcoin OR crypto OR hashrate)',
        ("bank", "banking", "insurer", "credit", "liquidity", "payments", "bitcoin", "crypto", "hashrate"),
    ),
    (
        "Q09_CYBERSECURITY",
        ("cyber_operational",),
        '(cyberattack OR ransomware OR "data breach" OR cybersecurity OR "critical infrastructure")',
        ("cyberattack", "ransomware", "data breach", "cybersecurity", "critical infrastructure"),
    ),
    (
        "Q10_HEALTHCARE",
        ("healthcare",),
        '(FDA OR drug approval OR clinical trial OR Medicare OR healthcare regulation OR biotech)',
        ("FDA", "drug approval", "clinical trial", "Medicare", "healthcare regulation", "biotech"),
    ),
    (
        "Q11_CONSUMER_TRANSPORT",
        ("consumer", "mobility", "consumer_transport"),
        '(airline OR travel OR hotel OR shipping OR logistics OR "consumer demand" OR advertising OR media OR content)',
        ("airline", "travel", "hotel", "shipping", "logistics", "consumer demand", "advertising", "media", "content"),
    ),
    (
        "Q12_CLIMATE_DISASTER",
        ("climate_disaster",),
        '(hurricane OR earthquake OR wildfire OR flood OR drought OR "extreme weather")',
        ("hurricane", "earthquake", "wildfire", "flood", "drought", "extreme weather"),
    ),
)


@dataclass(frozen=True)
class EventRule:
    rule_id: str
    event_class: str
    event_family: str
    event_subtype: str
    trigger_example: str
    research_direction_prior: str
    direction_prior: EventDirection
    economic_mechanism: str
    event_modifiers: tuple[str, ...]
    stock_exposure_predicates: tuple[str, ...]
    actor_selectors: tuple[str, ...]
    object_selectors: tuple[str, ...]
    research_propagation_scope: str
    direct_scope: str
    relationship_scope: str
    default_horizon: str
    evidence_ids: tuple[str, ...]
    evidence_grade: str
    implementation_status: str
    source_dataset: str


@dataclass(frozen=True)
class EventTagEffect:
    effect_id: str
    rule_id: str
    tag_code: str
    effect_role: str
    direction_prior: EventDirection
    direction_basis: str
    activation_policy: str
    event_required_modifiers: tuple[str, ...]
    stock_exposure_predicates: tuple[str, ...]
    modifier_basis: str
    direct_scope: str
    relationship_scope: str
    evidence_ids: tuple[str, ...]
    evidence_grade: str
    automation_policy: Literal["AUTO_ELIGIBILITY", "REVIEW_ONLY"]
    implementation_status: str


@dataclass(frozen=True)
class EventActorEffect:
    actor_effect_id: str
    rule_id: str
    selector: str
    actor_role: ActorRole
    direction_prior: EventDirection
    direction_basis: str
    activation_policy: str
    event_required_modifiers: tuple[str, ...]
    stock_exposure_predicates: tuple[str, ...]
    selector_group_id: str
    selector_cardinality: str
    relationship_requirement: str
    evidence_ids: tuple[str, ...]
    evidence_grade: str
    automation_policy: Literal["AUTO_ELIGIBILITY", "REVIEW_ONLY"]
    implementation_status: str


@dataclass(frozen=True)
class EventSource:
    source_id: str
    title: str
    publisher_or_venue: str
    url: str
    source_type: str
    coverage: str
    evidence_grade: str


@dataclass(frozen=True)
class EventDiscoveryQueryDefinitionV1:
    query_id: str
    rule_families: tuple[str, ...]
    query_text: str
    language: Literal["en"]
    sort_by: Literal["publishedAt"]
    page_size: Literal[100]


@dataclass(frozen=True)
class EventDiscoveryQueryCatalogV1:
    schema_version: str
    definitions: tuple[EventDiscoveryQueryDefinitionV1, ...]
    rule_query_mapping: Mapping[str, tuple[str, ...]]
    rule_clauses: Mapping[str, tuple[str, ...]]
    recall_corpus_sha256: str
    catalog_hash: str


@dataclass(frozen=True)
class EventRuleCatalog:
    version: str
    rules: Mapping[str, EventRule]
    effects: Mapping[str, EventTagEffect]
    actor_effects: Mapping[str, EventActorEffect]
    sources: Mapping[str, EventSource]
    discovery_queries: EventDiscoveryQueryCatalogV1
    context_actor_selectors: frozenset[str]
    known_sectors: frozenset[str]
    known_industries: frozenset[str]
    known_themes: frozenset[str]
    known_value_chain_stages: frozenset[str]
    event_rule_catalog_hash: str
    event_tag_effect_catalog_hash: str
    event_actor_effect_catalog_hash: str
    event_source_catalog_hash: str
    modifier_scope_sha256: str
    actor_effect_review_sha256: str
    discovery_queries_sha256: str
    event_discovery_query_catalog_hash: str
    event_tag_manifest_sha256: str


def _rows(path: str | Path, expected: Sequence[str]) -> list[dict[str, str]]:
    source = Path(path)
    if not source.is_file():
        raise CatalogValidationError(f"missing input file: {source}")
    with source.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if tuple(reader.fieldnames or ()) != tuple(expected):
            raise CatalogValidationError(
                f"{source.name} columns must be exact; got {reader.fieldnames!r}"
            )
        result = [dict(row) for row in reader]
    if any(any(value is None for value in row.values()) for row in result):
        raise CatalogValidationError(f"{source.name} contains malformed rows")
    return result


def _split(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    return tuple(token.strip() for token in value.split(";") if token.strip())


def _join(value: Iterable[str]) -> str:
    return ";".join(value)


def _natural_rule_id(rule_id: str) -> tuple[str, int]:
    match = re.fullmatch(r"([RG])(\d{3})", rule_id)
    if not match:
        raise CatalogValidationError(f"invalid rule ID: {rule_id}")
    return match.group(1), int(match.group(2))


def _natural_rows(rows: Iterable[Mapping[str, str]], key: str) -> list[dict[str, str]]:
    return sorted((dict(row) for row in rows), key=lambda row: (_natural_rule_id(row[key]), tuple(row.values())))


def _direction(value: str) -> EventDirection:
    normalized = value.strip().lower()
    if normalized in {"mixed_positive", "mixed_negative"}:
        return EventDirection.MIXED
    if normalized == "unknown":
        return EventDirection.UNRESOLVED
    try:
        return EventDirection(normalized.upper())
    except ValueError as exc:
        raise CatalogValidationError(f"unknown direction prior: {value!r}") from exc


def _scope_pair(scope: str) -> tuple[str, str]:
    try:
        return SCOPE_MAP[scope]
    except KeyError as exc:
        raise CatalogValidationError(f"unknown propagation scope: {scope}") from exc


def _conservative_grade(rule_grade: str, evidence_ids: Iterable[str], sources: Mapping[str, Mapping[str, str]]) -> str:
    grades = [rule_grade]
    grades.extend(sources[source_id]["evidence_grade"] for source_id in evidence_ids if source_id in sources)
    order = {"A": 0, "B": 1, "C": 2, "UNSPECIFIED": 3}
    return max(grades, key=lambda grade: order.get(grade, 99))


def _taxonomy_sets(project_root: str | Path) -> tuple[set[str], set[str], set[str], set[str]]:
    root = Path(project_root)
    expected: list[tuple[Path, str]] = [
        (root / TAXONOMY_RELATIVE[0], "industry"),
        (root / TAXONOMY_RELATIVE[1], "theme"),
        (root / TAXONOMY_RELATIVE[2], "value_chain"),
    ]
    industries: set[str] = set()
    sectors: set[str] = set()
    themes: set[str] = set()
    stages: set[str] = set()
    for path, kind in expected:
        if not path.is_file():
            raise CatalogValidationError(f"missing taxonomy: {path}")
        try:
            payload = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise CatalogValidationError(f"invalid taxonomy YAML: {path}") from exc
        if kind == "industry":
            for sector in payload.get("sectors", []):
                sectors.add(sector["code"])
                industries.update(item["code"] for item in sector.get("industries", []))
        elif kind == "theme":
            themes.update(item["code"] for item in payload.get("themes", []))
        else:
            for chain in payload.get("value_chains", []):
                stages.update(item["code"] for item in chain.get("stages", []))
    if (len(sectors), len(industries), len(themes), len(stages)) != (11, 118, 14, 43):
        raise CatalogValidationError("taxonomy counts must be 11/118/14/43")
    return sectors, industries, themes, stages


def _research_paths(project_root: str | Path) -> dict[str, Path]:
    root = Path(project_root)
    return {relative: root / relative for relative in RESEARCH_BASIS_RELATIVE}


def _research_rows(project_root: str | Path) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    paths = _research_paths(project_root)
    old = _rows(paths[RESEARCH_BASIS_RELATIVE[1]], (
        "rule_id", "event_family", "event_subtype", "trigger_example", "primary_tags",
        "direction_prior", "secondary_tags", "economic_mechanism", "required_modifiers",
        "default_horizon", "evidence_ids", "evidence_grade",
    ))
    new = _rows(paths[RESEARCH_BASIS_RELATIVE[4]], (
        "rule_id", "event_class", "event_family", "event_subtype", "trigger_example", "direct_tags",
        "value_chain_stages", "direction_prior", "economic_mechanism", "mandatory_modifiers",
        "propagation_scope", "default_horizon", "evidence_ids", "evidence_grade", "implementation_status",
    ))
    if [_natural_rule_id(row["rule_id"]) for row in old] != [("R", i) for i in range(1, 83)]:
        raise CatalogValidationError("R rules must be continuous R001-R082")
    if [_natural_rule_id(row["rule_id"]) for row in new] != [("G", i) for i in range(1, 71)]:
        raise CatalogValidationError("G rules must be continuous G001-G070")
    return old, new


def _source_rows(project_root: str | Path) -> list[dict[str, str]]:
    paths = _research_paths(project_root)
    old = _rows(paths[RESEARCH_BASIS_RELATIVE[2]], (
        "source_id", "title", "publisher_or_venue", "url", "source_type", "used_for"
    ))
    new = _rows(paths[RESEARCH_BASIS_RELATIVE[5]], SOURCE_COLUMNS)
    result: dict[str, dict[str, str]] = {}
    for row in old:
        result[row["source_id"]] = {
            "source_id": row["source_id"],
            "title": row["title"],
            "publisher_or_venue": row["publisher_or_venue"],
            "url": row["url"],
            "source_type": row["source_type"],
            "coverage": row["used_for"],
            "evidence_grade": "UNSPECIFIED",
        }
    for row in new:
        if row["source_id"] in result:
            raise CatalogValidationError(f"duplicate source ID: {row['source_id']}")
        result[row["source_id"]] = row
    if set(result) != {f"S{i:02d}" for i in range(1, 23)} | {f"N{i:02d}" for i in range(1, 63)}:
        raise CatalogValidationError("source IDs must be exactly S01-S22 and N01-N62")
    return [result[key] for key in sorted(result, key=lambda value: (value[0], int(value[1:])))]


def _old_selector_tokens(row: Mapping[str, str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    actors: list[str] = []
    objects: list[str] = []
    for field in ("primary_tags", "secondary_tags"):
        for token in _split(row[field]):
            if token.startswith("PT."):
                continue
            try:
                kind, normalized = OLD_SELECTOR_MAP[token]
            except KeyError as exc:
                raise CatalogValidationError(f"unknown R selector: {token}") from exc
            (actors if kind == "actor" else objects).append(normalized)
    return tuple(actors), tuple(objects)


def _rule_row_from_old(row: Mapping[str, str], modifier_map: Mapping[tuple[str, str], list[Mapping[str, str]]]) -> dict[str, str]:
    actors, objects = _old_selector_tokens(row)
    propagation = "direct_only" if row["rule_id"] in CORPORATE_OVERRIDE_RULES else "sector_conditioned"
    direct_scope, relationship_scope = _scope_pair(propagation)
    event_modifiers, stock_predicates, _ = _modifier_values(row["rule_id"], row["rule_id"], modifier_map)
    return {
        "rule_id": row["rule_id"],
        "event_class": "corporate" if row["rule_id"] in CORPORATE_OVERRIDE_RULES else (
            "macro" if row["event_family"] in {"monetary_credit", "macro_trade", "geopolitical"} else "sector"
        ),
        "event_family": row["event_family"],
        "event_subtype": row["event_subtype"],
        "trigger_example": row["trigger_example"],
        "research_direction_prior": row["direction_prior"],
        "direction_prior": _direction(row["direction_prior"]).value,
        "economic_mechanism": row["economic_mechanism"],
        "event_modifiers": _join(event_modifiers),
        "stock_exposure_predicates": _join(stock_predicates),
        "actor_selectors": _join(actors),
        "object_selectors": _join(objects),
        "research_propagation_scope": propagation,
        "direct_scope": direct_scope,
        "relationship_scope": relationship_scope,
        "default_horizon": row["default_horizon"],
        "evidence_ids": _join(_split(row["evidence_ids"])),
        "evidence_grade": row["evidence_grade"],
        "implementation_status": "research_prior_only",
        "source_dataset": "R",
    }


def _new_selector_tokens(row: Mapping[str, str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    actors: list[str] = []
    objects: list[str] = []
    for token in _split(row["direct_tags"]):
        if token.startswith("PT."):
            continue
        if token in OBJECT_SELECTORS:
            objects.append(token)
        elif token in ACTOR_SELECTOR_TO_ROLES:
            actors.append(token)
        else:
            raise CatalogValidationError(f"unknown G selector: {token}")
    return tuple(actors), tuple(objects)


def _rule_row_from_new(row: Mapping[str, str], modifier_map: Mapping[tuple[str, str], list[Mapping[str, str]]]) -> dict[str, str]:
    actors, objects = _new_selector_tokens(row)
    direct_scope, relationship_scope = _scope_pair(row["propagation_scope"])
    event_modifiers, stock_predicates, _ = _modifier_values(row["rule_id"], row["rule_id"], modifier_map)
    return {
        "rule_id": row["rule_id"],
        "event_class": row["event_class"],
        "event_family": row["event_family"],
        "event_subtype": row["event_subtype"],
        "trigger_example": row["trigger_example"],
        "research_direction_prior": row["direction_prior"],
        "direction_prior": _direction(row["direction_prior"]).value,
        "economic_mechanism": row["economic_mechanism"],
        "event_modifiers": _join(event_modifiers),
        "stock_exposure_predicates": _join(stock_predicates),
        "actor_selectors": _join(actors),
        "object_selectors": _join(objects),
        "research_propagation_scope": row["propagation_scope"],
        "direct_scope": direct_scope,
        "relationship_scope": relationship_scope,
        "default_horizon": row["default_horizon"],
        "evidence_ids": _join(_split(row["evidence_ids"])),
        "evidence_grade": row["evidence_grade"],
        "implementation_status": row["implementation_status"],
        "source_dataset": "G",
    }


def _modifier_values(
    rule_id: str,
    effect_id: str,
    modifier_map: Mapping[tuple[str, str], list[Mapping[str, str]]],
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    rule_level = modifier_map.get((rule_id, rule_id), [])
    effect_level = modifier_map.get((rule_id, effect_id), [])
    # Rule-level event conditions remain in force for every effect.  An
    # effect-level stock predicate augments them; it must never replace the
    # rule-level event gate (notably R020 aerospace/energy).
    selected = rule_level if effect_id == rule_id else [*rule_level, *effect_level]
    event = tuple(row["modifier"] for row in selected if row.get("scope") == "event")
    stock = tuple(row["modifier"] for row in selected if row.get("scope") == "stock")
    basis = tuple(dict.fromkeys(row.get("basis", "") for row in selected if row.get("basis")))
    return event, stock, basis


def _modifier_map(rows: Sequence[Mapping[str, str]]) -> dict[tuple[str, str], list[Mapping[str, str]]]:
    result: dict[tuple[str, str], list[Mapping[str, str]]] = defaultdict(list)
    for row in rows:
        result[(row["rule_id"], row["effect_id_or_rule"])].append(row)
    return result


def _mark_generated_rows_for_origin(
    rows: list[dict[str, str]], input_origin: str
) -> list[dict[str, str]]:
    if input_origin not in INPUT_ORIGINS:
        raise CatalogValidationError("catalog generation input origin is unknown")
    if input_origin == "SYNTHETIC_TEST":
        for row in rows:
            row["implementation_status"] = SYNTHETIC_CONTENT_MARKER
            if "source_dataset" in row:
                row["source_dataset"] = SYNTHETIC_CONTENT_MARKER
    return rows


def build_rule_rows(
    project_root: str | Path,
    *,
    modifier_scope_rows: Sequence[Mapping[str, str]] = (),
    input_origin: str = "REAL_PROVIDER",
) -> list[dict[str, str]]:
    old, new = _research_rows(project_root)
    modifier_map = _modifier_map(modifier_scope_rows)
    result = [_rule_row_from_old(row, modifier_map) for row in old]
    result.extend(_rule_row_from_new(row, modifier_map) for row in new)
    return _mark_generated_rows_for_origin(
        sorted(result, key=lambda row: _natural_rule_id(row["rule_id"])),
        input_origin,
    )


def build_effect_rows(
    project_root: str | Path,
    *,
    modifier_scope_rows: Sequence[Mapping[str, str]] = (),
    input_origin: str = "REAL_PROVIDER",
) -> list[dict[str, str]]:
    old, new = _research_rows(project_root)
    sources = {row["source_id"]: row for row in _source_rows(project_root)}
    modifier_map = _modifier_map(modifier_scope_rows)
    rule_rows = {
        row["rule_id"]: row
        for row in build_rule_rows(
            project_root,
            modifier_scope_rows=modifier_scope_rows,
            input_origin=input_origin,
        )
    }
    result: list[dict[str, str]] = []

    def add(row: Mapping[str, str], tag: str, role: str) -> None:
        rule_id = row["rule_id"]
        rule = rule_rows[rule_id]
        effect_id = f"{rule_id}::{role}::{tag}"
        event_modifiers, stock_predicates, bases = _modifier_values(rule_id, effect_id, modifier_map)
        direction = _direction(row["direction_prior"])
        direction_basis = "research_text"
        r020_special = rule_id == "R020" and tag in {
            "PT.IND.AEROSPACE_DEFENSE",
            "PT.SEC.ENERGY",
        }
        if r020_special:
            direction = EventDirection.NEGATIVE
            direction_basis = "research_text_override"
        if role != "direct" and not r020_special:
            direction = EventDirection.UNRESOLVED
            direction_basis = "propagation_requires_review"
        grade = _conservative_grade(row["evidence_grade"], _split(row["evidence_ids"]), sources)
        policy: Literal["AUTO_ELIGIBILITY", "REVIEW_ONLY"] = (
            "AUTO_ELIGIBILITY" if role == "direct" and grade in {"A", "B"} else "REVIEW_ONLY"
        )
        activation = "modifier_confirmed" if r020_special else ("review_only" if role != "direct" else (
            "modifier_confirmed" if event_modifiers or stock_predicates else "direct_confirmed"
        ))
        modifier_basis = _join(bases) or "none"
        if r020_special:
            modifier_basis = "effect_specific_reviewed_mapping"
        result.append({
            "effect_id": effect_id,
            "rule_id": rule_id,
            "tag_code": tag,
            "effect_role": role,
            "direction_prior": direction.value,
            "direction_basis": direction_basis,
            "activation_policy": activation,
            "event_required_modifiers": _join(event_modifiers),
            "stock_exposure_predicates": _join(stock_predicates),
            "modifier_basis": modifier_basis,
            "direct_scope": rule["direct_scope"],
            "relationship_scope": rule["relationship_scope"],
            "evidence_ids": _join(_split(row["evidence_ids"])),
            "evidence_grade": grade,
            "automation_policy": policy,
            "implementation_status": row.get("implementation_status", "research_prior_only"),
        })

    for row in old:
        for tag in _split(row["primary_tags"]):
            if tag.startswith("PT."):
                add(row, tag, "direct")
        for tag in _split(row["secondary_tags"]):
            if tag.startswith("PT."):
                add(row, tag, "propagated")
    for row in new:
        for tag in _split(row["direct_tags"]):
            if tag.startswith("PT."):
                add(row, tag, "direct")
        for tag in _split(row["value_chain_stages"]):
            if tag.startswith("PT."):
                add(row, tag, "value_chain")
    return _mark_generated_rows_for_origin(
        sorted(result, key=lambda row: (row["rule_id"], row["effect_role"], row["tag_code"])),
        input_origin,
    )


def count_research_occurrences(r_matrix: str | Path, g_matrix: str | Path) -> dict[str, int]:
    old = _rows(r_matrix, (
        "rule_id", "event_family", "event_subtype", "trigger_example", "primary_tags",
        "direction_prior", "secondary_tags", "economic_mechanism", "required_modifiers",
        "default_horizon", "evidence_ids", "evidence_grade",
    ))
    new = _rows(g_matrix, (
        "rule_id", "event_class", "event_family", "event_subtype", "trigger_example", "direct_tags",
        "value_chain_stages", "direction_prior", "economic_mechanism", "mandatory_modifiers",
        "propagation_scope", "default_horizon", "evidence_ids", "evidence_grade", "implementation_status",
    ))
    primary = [token for row in old for token in _split(row["primary_tags"])]
    secondary = [token for row in old for token in _split(row["secondary_tags"])]
    direct = [token for row in new for token in _split(row["direct_tags"])]
    value_chain = [token for row in new for token in _split(row["value_chain_stages"])]
    non_pt = [token for token in primary + secondary + direct + value_chain if not token.startswith("PT.")]
    actor = [
        token
        for token in non_pt
        if token != "NONE"
        and (
            token in ACTOR_SELECTOR_TO_ROLES
            or (token in OLD_SELECTOR_MAP and OLD_SELECTOR_MAP[token][0] == "actor")
        )
    ]
    objects = [
        token
        for token in non_pt
        if token != "NONE"
        and (
            token in OBJECT_SELECTORS
            or (token in OLD_SELECTOR_MAP and OLD_SELECTOR_MAP[token][0] == "object")
        )
    ]
    modifiers = [token for row in old for token in _split(row["required_modifiers"])] + [token for row in new for token in _split(row["mandatory_modifiers"])]
    return {
        "rules": len(old) + len(new),
        "effects": sum(token.startswith("PT.") for token in primary + secondary + direct + value_chain),
        "direct_effects": sum(token.startswith("PT.") for token in primary + direct),
        "propagated_effects": sum(token.startswith("PT.") for token in secondary),
        "value_chain_effects": sum(token.startswith("PT.") for token in value_chain),
        "mapped_selectors": len(actor) + len(objects),
        "actor_selectors": len(actor),
        "object_selectors": len(objects),
        "structural_none": value_chain.count("NONE"),
        "source_occurrences": sum(map(len, (primary, secondary, direct, value_chain))),
        "modifier_occurrences": len(modifiers),
    }


def build_source_rows(project_root: str | Path) -> list[dict[str, str]]:
    return _source_rows(project_root)


def expected_actor_occurrences(project_root: str | Path) -> list[dict[str, str]]:
    old, new = _research_rows(project_root)
    result: list[dict[str, str]] = []
    for row in old:
        actors, _ = _old_selector_tokens(row)
        source_tokens = [token for field in ("primary_tags", "secondary_tags") for token in _split(row[field]) if token in OLD_SELECTOR_MAP and OLD_SELECTOR_MAP[token][0] == "actor"]
        for selector, source_token in zip(actors, source_tokens, strict=True):
            result.append(_actor_context_row(row, selector, "research_actor_selector", source_token))
    for row in new:
        actors, _ = _new_selector_tokens(row)
        for selector in actors:
            result.append(_actor_context_row(row, selector, "research_actor_selector", selector))
            if selector == "VERIFIED_SUPPLIERS_CUSTOMERS":
                result.append(_actor_context_row(row, selector, "expanded_role", selector))
    old_by_id = {row["rule_id"]: row for row in old}
    for rule_id in sorted(CORPORATE_OVERRIDE_RULES, key=_natural_rule_id):
        row = old_by_id[rule_id]
        existing = set(_old_selector_tokens(row)[0])
        if "VICTIM_STOCK" in existing or "AFFECTED_OPERATOR" in existing:
            continue
        result.append(_actor_context_row(row, "ISSUER_ONLY", "corporate_override_issuer_leg", "ISSUER_ONLY"))
    if len(result) != 63:
        raise CatalogValidationError(f"actor occurrence expansion must produce 63 rows, got {len(result)}")
    for index, row in enumerate(result, 1):
        row["occurrence_id"] = f"{row['rule_id']}::actor-occurrence::{index:03d}"
    return result


def _actor_context_row(row: Mapping[str, str], selector: str, source_kind: str, source_token: str) -> dict[str, str]:
    if row["rule_id"].startswith("R"):
        propagation_scope = "direct_only" if row["rule_id"] in CORPORATE_OVERRIDE_RULES else "sector_conditioned"
    else:
        propagation_scope = row.get("propagation_scope", "direct_only")
    return {
        "occurrence_id": "",
        "rule_id": row["rule_id"],
        "selector": selector,
        "source_kind": source_kind,
        "source_dataset": "R" if row["rule_id"].startswith("R") else "G",
        "event_family": row["event_family"],
        "event_subtype": row["event_subtype"],
        "trigger_example": row["trigger_example"],
        "economic_mechanism": row["economic_mechanism"],
        "research_propagation_scope": propagation_scope,
        "evidence_ids": _join(_split(row["evidence_ids"])),
        "evidence_grade": row["evidence_grade"],
        "actor_role": "",
        "direction_prior": "",
        "direction_basis": "",
        "activation_policy": "",
        "event_required_modifiers": "",
        "stock_exposure_predicates": "",
        "selector_group_id": "",
        "selector_cardinality": "",
        "relationship_requirement": "",
        "automation_policy": "",
        "implementation_status": "",
        "reviewer_id": "",
        "reviewed_at_utc": "",
        "review_status": "",
        "rubric_hash": "",
        "evidence_hash": "",
        "source_token": source_token,
    }


def expected_modifier_occurrences(project_root: str | Path) -> list[dict[str, str]]:
    old, new = _research_rows(project_root)
    result: list[dict[str, str]] = []
    for row in old:
        for modifier in _split(row["required_modifiers"]):
            effect_id = row["rule_id"]
            effect_tag = ""
            if row["rule_id"] == "R020" and modifier == "procurement_backlog":
                effect_id, effect_tag = "R020::propagated::PT.IND.AEROSPACE_DEFENSE", "PT.IND.AEROSPACE_DEFENSE"
            elif row["rule_id"] == "R020" and modifier == "supply_restoration":
                effect_id, effect_tag = "R020::propagated::PT.SEC.ENERGY", "PT.SEC.ENERGY"
            result.append(_modifier_context_row(row, modifier, effect_id, effect_tag, "R"))
    for row in new:
        for modifier in _split(row["mandatory_modifiers"]):
            result.append(_modifier_context_row(row, modifier, row["rule_id"], "", "G"))
    if len(result) != 669:
        raise CatalogValidationError(f"modifier occurrence expansion must produce 669 rows, got {len(result)}")
    return result


def _modifier_context_row(row: Mapping[str, str], modifier: str, effect_id: str, effect_tag: str, source_dataset: str) -> dict[str, str]:
    return {
        "rule_id": row["rule_id"],
        "effect_id_or_rule": effect_id,
        "modifier": modifier,
        "research_sentence": row["trigger_example"],
        "economic_mechanism": row["economic_mechanism"],
        "effect_tag": effect_tag,
        "evidence_ids": _join(_split(row["evidence_ids"])),
        "source_dataset": source_dataset,
        "scope": "",
        "basis": "",
        "reviewer_id": "",
        "reviewed_at_utc": "",
        "review_status": "",
        "rubric_hash": "",
        "evidence_hash": "",
    }


def modifier_review_rubric_hash() -> str:
    """Hash the explicit rubric that governs accepted modifier reviews."""

    return canonical_sha256(MODIFIER_REVIEW_RUBRIC)


def modifier_review_evidence_hash(row: Mapping[str, str]) -> str:
    """Hash the reviewed modifier content, excluding its approval digests."""

    return canonical_sha256(
        {
            "schema": MODIFIER_REVIEW_RUBRIC["schema"],
            "rule_id": row.get("rule_id", ""),
            "effect_id_or_rule": row.get("effect_id_or_rule", ""),
            "modifier": row.get("modifier", ""),
            "scope": row.get("scope", ""),
            "basis": row.get("basis", ""),
            "evidence_ids": row.get("evidence_ids", ""),
            "research_sentence": row.get("research_sentence", ""),
            "economic_mechanism": row.get("economic_mechanism", ""),
            "effect_tag": row.get("effect_tag", ""),
            "source_dataset": row.get("source_dataset", ""),
        }
    )


def actor_review_rubric_hash() -> str:
    return canonical_sha256(ACTOR_REVIEW_RUBRIC)


def actor_review_evidence_hash(row: Mapping[str, str]) -> str:
    return canonical_sha256(
        {
            "schema": ACTOR_REVIEW_RUBRIC["schema"],
            "occurrence_id": row.get("occurrence_id", ""),
            "rule_id": row.get("rule_id", ""),
            "selector": row.get("selector", ""),
            "source_kind": row.get("source_kind", ""),
            "source_dataset": row.get("source_dataset", ""),
            "event_family": row.get("event_family", ""),
            "event_subtype": row.get("event_subtype", ""),
            "trigger_example": row.get("trigger_example", ""),
            "economic_mechanism": row.get("economic_mechanism", ""),
            "research_propagation_scope": row.get("research_propagation_scope", ""),
            "actor_role": row.get("actor_role", ""),
            "direction_prior": row.get("direction_prior", ""),
            "direction_basis": row.get("direction_basis", ""),
            "activation_policy": row.get("activation_policy", ""),
            "event_required_modifiers": row.get("event_required_modifiers", ""),
            "stock_exposure_predicates": row.get("stock_exposure_predicates", ""),
            "selector_group_id": row.get("selector_group_id", ""),
            "selector_cardinality": row.get("selector_cardinality", ""),
            "relationship_requirement": row.get("relationship_requirement", ""),
            "evidence_ids": row.get("evidence_ids", ""),
            "evidence_grade": row.get("evidence_grade", ""),
            "implementation_status": row.get("implementation_status", ""),
        }
    )


def recall_review_rubric_hash() -> str:
    return canonical_sha256(RECALL_REVIEW_RUBRIC)


def recall_review_corpus_hash(rules: Mapping[str, Any]) -> str:
    return canonical_sha256({"rules": rules})


def recall_review_evidence_hash(rules: Mapping[str, Any], reviewed_corpus_sha256: str) -> str:
    return canonical_sha256(
        {
            "schema": RECALL_REVIEW_RUBRIC["schema"],
            "reviewed_corpus_sha256": reviewed_corpus_sha256,
            "rules": rules,
        }
    )


def validate_modifier_review_rows(
    rows: Sequence[Mapping[str, str]],
    *,
    project_root: str | Path | None = None,
    allow_synthetic_test: bool = False,
    input_origin: str = "REAL_PROVIDER",
) -> list[dict[str, str]]:
    if not rows:
        raise CatalogValidationError("modifier review rows are empty")
    columns = tuple(rows[0])
    formal = columns == FORMAL_MODIFIER_REVIEW_COLUMNS
    candidate = columns == MODIFIER_REVIEW_COLUMNS
    if not formal and not candidate:
        raise CatalogValidationError("modifier review columns are not exact")
    if input_origin not in INPUT_ORIGINS:
        raise CatalogValidationError("modifier review input origin is unknown")
    expected = expected_modifier_occurrences(project_root) if project_root is not None else None
    actual = [dict(row) for row in rows]
    if expected is not None:
        expected_keys = {(row["rule_id"], row["effect_id_or_rule"], row["modifier"]) for row in expected}
        actual_keys = {(row["rule_id"], row["effect_id_or_rule"], row["modifier"]) for row in actual}
        if actual_keys != expected_keys or len(actual) != len(expected):
            raise CatalogValidationError("modifier review coverage missing or extra")
        expected_by_key = {
            (row["rule_id"], row["effect_id_or_rule"], row["modifier"]): row
            for row in expected
        }
        if candidate:
            context_fields = ("research_sentence", "economic_mechanism", "effect_tag", "evidence_ids", "source_dataset")
            for row in actual:
                expected_row = expected_by_key[(row["rule_id"], row["effect_id_or_rule"], row["modifier"])]
                if any(row[field] != expected_row[field] for field in context_fields):
                    raise CatalogValidationError("modifier review source context mismatch")
        else:
            for row in actual:
                expected_row = expected_by_key[(row["rule_id"], row["effect_id_or_rule"], row["modifier"])]
                if row["evidence_ids"] != expected_row["evidence_ids"]:
                    raise CatalogValidationError("formal modifier review evidence context mismatch")
    for row in actual:
        if row["scope"] not in {"event", "stock"}:
            raise CatalogValidationError("modifier review scope must be event or stock")
        if not row.get("basis") or not row.get("evidence_ids"):
            raise CatalogValidationError("modifier review basis/evidence_ids are required")
        _validate_approval(
            row,
            allow_synthetic_test=allow_synthetic_test,
            input_origin=input_origin,
            evidence_hash=modifier_review_evidence_hash(row),
            rubric_hash=modifier_review_rubric_hash(),
        )
    return actual


def validate_actor_review_rows(
    rows: Sequence[Mapping[str, str]],
    *,
    project_root: str | Path | None = None,
    allow_synthetic_test: bool = False,
    input_origin: str = "REAL_PROVIDER",
) -> list[dict[str, str]]:
    if not rows:
        raise CatalogValidationError("actor review rows are empty")
    if tuple(rows[0]) != ACTOR_REVIEW_COLUMNS:
        raise CatalogValidationError("actor review columns are not exact")
    if input_origin not in INPUT_ORIGINS:
        raise CatalogValidationError("actor review input origin is unknown")
    actual = [dict(row) for row in rows]
    if project_root is not None:
        expected = expected_actor_occurrences(project_root)
        expected_keys = {row["occurrence_id"] for row in expected}
        actual_keys = {row["occurrence_id"] for row in actual}
        if actual_keys != expected_keys or len(actual) != len(expected):
            raise CatalogValidationError("actor review coverage missing or extra")
        expected_by_id = {row["occurrence_id"]: row for row in expected}
        context_fields = (
            "rule_id", "selector", "source_kind", "source_dataset", "event_family", "event_subtype",
            "trigger_example", "economic_mechanism", "research_propagation_scope", "evidence_ids", "evidence_grade",
        )
        for row in actual:
            expected_row = expected_by_id[row["occurrence_id"]]
            if any(row[field] != expected_row[field] for field in context_fields):
                raise CatalogValidationError("actor review source context mismatch")
    for row in actual:
        if row["actor_role"] not in {role.value for role in ActorRole}:
            raise CatalogValidationError("actor role is missing or unknown")
        if row["direction_prior"] not in {direction.value for direction in EventDirection}:
            raise CatalogValidationError("actor direction prior is missing or unknown")
        if row["selector_cardinality"] not in {"required_all", "required_any", "optional"}:
            raise CatalogValidationError("selector cardinality is missing or unknown")
        if row["relationship_requirement"] not in {"named_in_article", "verified_counterparty", "none"}:
            raise CatalogValidationError("relationship requirement is missing or unknown")
        if row["activation_policy"] not in {"direct_confirmed", "modifier_confirmed", "review_only"}:
            raise CatalogValidationError("actor activation policy is missing or unknown")
        if row["automation_policy"] not in {"AUTO_ELIGIBILITY", "REVIEW_ONLY"}:
            raise CatalogValidationError("actor automation policy is missing or unknown")
        if not row.get("direction_basis") or not row.get("selector_group_id") or not row.get("implementation_status"):
            raise CatalogValidationError("actor semantic review fields are incomplete")
        _validate_approval(
            row,
            allow_synthetic_test=allow_synthetic_test,
            input_origin=input_origin,
            evidence_hash=actor_review_evidence_hash(row),
            rubric_hash=actor_review_rubric_hash(),
        )
    return actual


def _validate_approval(
    row: Mapping[str, str],
    *,
    allow_synthetic_test: bool,
    input_origin: str,
    rubric_hash: str,
    evidence_hash: str,
) -> None:
    if row.get("review_status") != "ACCEPTED":
        raise CatalogValidationError("review_status must be ACCEPTED")
    reviewer = row.get("reviewer_id", "")
    if (
        not HUMAN_REVIEWER_ID_RE.fullmatch(reviewer)
        or DISALLOWED_REVIEWER_TOKEN_RE.search(reviewer)
    ):
        raise CatalogValidationError(
            "reviewer_id must match canonical human:<stable-id> and identify a human reviewer"
        )
    content_marker = row.get("basis", "") or row.get("direction_basis", "")
    synthetic_content = content_marker.startswith("SYNTHETIC_TEST")
    if synthetic_content and not (allow_synthetic_test and input_origin == "SYNTHETIC_TEST"):
        raise CatalogValidationError(
            "SYNTHETIC_TEST approval requires explicit test mode and content origin"
        )
    if input_origin == "SYNTHETIC_TEST" and not synthetic_content:
        raise CatalogValidationError("synthetic review content origin marker is missing")
    if not row.get("reviewed_at_utc", "").endswith("Z"):
        raise CatalogValidationError("reviewed_at_utc must be UTC")
    if row.get("rubric_hash") != rubric_hash:
        raise CatalogValidationError("rubric_hash does not match the explicit review rubric")
    if row.get("evidence_hash") != evidence_hash:
        raise CatalogValidationError("evidence_hash does not match reviewed content")


def build_discovery_queries(
    project_root: str | Path,
    *,
    recall_corpus: str | Path | None = None,
    allow_candidate: bool = True,
    allow_synthetic_test: bool = False,
    input_origin: str = "REAL_PROVIDER",
) -> dict[str, Any]:
    if input_origin not in INPUT_ORIGINS:
        raise CatalogValidationError("discovery input origin is unknown")
    old, new = _research_rows(project_root)
    definitions = [
        {
            "query_id": query_id,
            "rule_families": list(families),
            "query_text": query_text,
            "language": "en",
            "sort_by": "publishedAt",
            "page_size": 100,
        }
        for query_id, families, query_text, _ in QUERY_DEFINITIONS
    ]
    by_family = {family: query_id for query_id, families, _, _ in QUERY_DEFINITIONS for family in families}
    # Special families are routed to the closest frozen bounded query definition.
    aliases = {
        "geopolitical": ("Q02_GEOPOLITICAL_DEESCALATION", "Q01_GEOPOLITICAL_CONFLICT"),
        "semiconductor_ai_cyber": ("Q06_SEMICONDUCTORS",),
    }
    mapping: dict[str, tuple[str, ...]] = {}
    clauses: dict[str, tuple[str, ...]] = {}
    query_terms = {query_id: terms for query_id, _, _, terms in QUERY_DEFINITIONS}
    for row in old + new:
        family = row["event_family"]
        if row["rule_id"].startswith("G") and row["event_class"] in {"corporate", "market_technical"}:
            continue
        if family == "geopolitical":
            lower = f"{row['event_subtype']} {row['trigger_example']}".lower()
            query_ids = aliases[family][:1] if any(term in lower for term in ("ceasefire", "peace", "deescalation", "sanction")) else aliases[family][1:]
        elif family in by_family:
            query_ids = (by_family[family],)
        elif family in aliases:
            query_ids = aliases[family]
        elif row.get("event_class") in {"sector", "theme", "cross_sector", "macro"}:
            query_ids = ("Q04_FISCAL_REGULATORY",)
        else:
            continue
        mapping[row["rule_id"]] = tuple(query_ids)
        positive = tuple(dict.fromkeys(term for query_id in query_ids for term in query_terms[query_id]))
        clauses[row["rule_id"]] = (
            ";".join(query_ids),
            "positive:" + "|".join(positive),
            "near_negative:rumor|speculation|unconfirmed",
        )
    if set(mapping) != DISCOVERY_MAPPED_RULE_IDS or set(clauses) != DISCOVERY_MAPPED_RULE_IDS:
        raise CatalogValidationError("discovery mapping and clause rule sets are not exact")
    corpus_hash = ""
    if recall_corpus is not None:
        corpus_path = Path(recall_corpus)
        if not corpus_path.is_file():
            raise CatalogValidationError(f"missing recall corpus: {corpus_path}")
        corpus_hash = file_sha256(corpus_path)
        payload = json.loads(corpus_path.read_text(encoding="utf-8"))
        approval = payload.get("review_approval")
        if approval is not None and not isinstance(approval, Mapping):
            raise CatalogValidationError("recall corpus review_approval must be an object")
        approval_fields: Mapping[str, Any] = approval if isinstance(approval, Mapping) else payload
        status = approval_fields.get("status", approval_fields.get("review_status"))
        if status != "ACCEPTED":
            raise CatalogValidationError("recall corpus must be ACCEPTED")
        reviewer = str(approval_fields.get("reviewer_id", ""))
        if (
            not HUMAN_REVIEWER_ID_RE.fullmatch(reviewer)
            or DISALLOWED_REVIEWER_TOKEN_RE.search(reviewer)
        ):
            raise CatalogValidationError(
                "recall corpus reviewer_id must match canonical human:<stable-id>"
            )
        if input_origin == "SYNTHETIC_TEST" and payload.get("origin") != "SYNTHETIC_TEST":
            raise CatalogValidationError("synthetic recall content origin marker is missing")
        if input_origin == "REAL_PROVIDER" and payload.get("origin") == "SYNTHETIC_TEST":
            raise CatalogValidationError("synthetic recall content cannot enter the formal path")
        if not str(approval_fields.get("reviewed_at_utc", "")).endswith("Z"):
            raise CatalogValidationError("recall corpus reviewed_at_utc must be UTC")
        if approval_fields.get("rubric_hash") != recall_review_rubric_hash():
            raise CatalogValidationError("recall corpus rubric_hash is not the reviewed rubric")
        rules_payload = payload.get("rules")
        if not isinstance(rules_payload, Mapping):
            raise CatalogValidationError("recall corpus rules are required")
        reviewed_corpus_sha256 = recall_review_corpus_hash(rules_payload)
        declared_reviewed_corpus_sha256 = payload.get(
            "reviewed_corpus_sha256",
            approval_fields.get("reviewed_corpus_sha256"),
        )
        if declared_reviewed_corpus_sha256 is not None and declared_reviewed_corpus_sha256 != reviewed_corpus_sha256:
            raise CatalogValidationError("recall corpus reviewed content hash mismatch")
        if approval_fields.get("evidence_hash") != recall_review_evidence_hash(rules_payload, reviewed_corpus_sha256):
            raise CatalogValidationError("recall corpus evidence_hash is not bound to reviewed content")
        covered = set(payload.get("rules", {}))
        required_rules = set(mapping)
        if covered != required_rules:
            missing = sorted(required_rules - covered, key=_natural_rule_id)
            extra = sorted(covered - required_rules, key=_natural_rule_id)
            raise CatalogValidationError(
                f"recall corpus rule coverage is not exact; missing={missing[:5]}, extra={extra[:5]}"
            )
        for rule_id in mapping:
            entry = payload["rules"].get(rule_id, {})
            if not isinstance(entry, Mapping):
                raise CatalogValidationError(f"recall corpus rule entry is not an object for {rule_id}")
            positive = entry.get("positive", entry.get("positive_examples", ()))
            near_negative = entry.get("near_negative", entry.get("near_negative_examples", ()))
            if (
                not isinstance(positive, Sequence)
                or isinstance(positive, (str, bytes))
                or not positive
                or any(not isinstance(example, str) or not example.strip() for example in positive)
            ):
                raise CatalogValidationError(f"recall corpus positive examples are incomplete for {rule_id}")
            if (
                not isinstance(near_negative, Sequence)
                or isinstance(near_negative, (str, bytes))
                or not near_negative
            ):
                raise CatalogValidationError(f"recall corpus clause is incomplete for {rule_id}")
            for example in near_negative:
                if not isinstance(example, Mapping) or set(example) != {"text", "expected_outcome"}:
                    raise CatalogValidationError(
                        f"recall corpus near-negative contract is not exact for {rule_id}"
                    )
                if not isinstance(example["text"], str) or not example["text"].strip():
                    raise CatalogValidationError(
                        f"recall corpus near-negative text is incomplete for {rule_id}"
                    )
                if example["expected_outcome"] != NEAR_NEGATIVE_EXPECTED_OUTCOME:
                    raise CatalogValidationError(
                        f"recall corpus near-negative must be {NEAR_NEGATIVE_EXPECTED_OUTCOME} for {rule_id}"
                    )
            query_terms = clauses[rule_id][1].removeprefix("positive:").split("|")
            if any(
                not any(term.lower() in example.lower() for term in query_terms)
                for example in positive
            ):
                raise CatalogValidationError(
                    f"recall corpus positive recall failed for mapped queries of {rule_id}"
                )
    elif not allow_candidate:
        raise CatalogValidationError("accepted recall corpus is required")
    canonical = {
        "schema_version": (
            SYNTHETIC_QUERY_SCHEMA_VERSION
            if input_origin == "SYNTHETIC_TEST"
            else QUERY_SCHEMA_VERSION
        ),
        "definitions": definitions,
        "rule_query_mapping": {key: list(mapping[key]) for key in sorted(mapping, key=_natural_rule_id)},
        "rule_clauses": {key: list(clauses[key]) for key in sorted(clauses, key=_natural_rule_id)},
        "recall_corpus_sha256": corpus_hash,
    }
    canonical["catalog_hash"] = canonical_sha256(canonical)
    return canonical


def write_event_discovery_queries(path: str | Path, payload: Mapping[str, Any]) -> None:
    validate_exact_keys(payload, QUERY_KEYS, context="event discovery query catalog")
    Path(path).write_bytes(canonical_json_bytes(payload))


def publish_catalog_directory(source: str | Path, destination: str | Path) -> Path:
    return rename_directory_without_overwrite(source, destination)


def _parse_event_rule(row: Mapping[str, str]) -> EventRule:
    return EventRule(
        rule_id=row["rule_id"],
        event_class=row["event_class"],
        event_family=row["event_family"],
        event_subtype=row["event_subtype"],
        trigger_example=row["trigger_example"],
        research_direction_prior=row["research_direction_prior"],
        direction_prior=EventDirection(row["direction_prior"]),
        economic_mechanism=row["economic_mechanism"],
        event_modifiers=_split(row["event_modifiers"]),
        stock_exposure_predicates=_split(row["stock_exposure_predicates"]),
        actor_selectors=_split(row["actor_selectors"]),
        object_selectors=_split(row["object_selectors"]),
        research_propagation_scope=row["research_propagation_scope"],
        direct_scope=row["direct_scope"],
        relationship_scope=row["relationship_scope"],
        default_horizon=row["default_horizon"],
        evidence_ids=_split(row["evidence_ids"]),
        evidence_grade=row["evidence_grade"],
        implementation_status=row["implementation_status"],
        source_dataset=row["source_dataset"],
    )


def _parse_effect(row: Mapping[str, str]) -> EventTagEffect:
    return EventTagEffect(
        effect_id=row["effect_id"], rule_id=row["rule_id"], tag_code=row["tag_code"], effect_role=row["effect_role"],
        direction_prior=EventDirection(row["direction_prior"]), direction_basis=row["direction_basis"],
        activation_policy=row["activation_policy"], event_required_modifiers=_split(row["event_required_modifiers"]),
        stock_exposure_predicates=_split(row["stock_exposure_predicates"]), modifier_basis=row["modifier_basis"],
        direct_scope=row["direct_scope"], relationship_scope=row["relationship_scope"], evidence_ids=_split(row["evidence_ids"]),
        evidence_grade=row["evidence_grade"], automation_policy=row["automation_policy"], implementation_status=row["implementation_status"],
    )


def _parse_actor(row: Mapping[str, str]) -> EventActorEffect:
    return EventActorEffect(
        actor_effect_id=row["actor_effect_id"], rule_id=row["rule_id"], selector=row["selector"], actor_role=ActorRole(row["actor_role"]),
        direction_prior=EventDirection(row["direction_prior"]), direction_basis=row["direction_basis"], activation_policy=row["activation_policy"],
        event_required_modifiers=_split(row["event_required_modifiers"]), stock_exposure_predicates=_split(row["stock_exposure_predicates"]),
        selector_group_id=row["selector_group_id"], selector_cardinality=row["selector_cardinality"], relationship_requirement=row["relationship_requirement"],
        evidence_ids=_split(row["evidence_ids"]), evidence_grade=row["evidence_grade"], automation_policy=row["automation_policy"], implementation_status=row["implementation_status"],
    )


def _parse_query(
    payload: Mapping[str, Any],
    *,
    expected_schema_version: str = QUERY_SCHEMA_VERSION,
) -> EventDiscoveryQueryCatalogV1:
    validate_exact_keys(payload, QUERY_KEYS, context="event discovery query catalog")
    if payload["schema_version"] != expected_schema_version:
        raise CatalogValidationError(
            f"discovery query schema does not match expected {expected_schema_version}"
        )
    expected_hash = canonical_sha256({key: payload[key] for key in QUERY_KEYS if key != "catalog_hash"})
    if payload["catalog_hash"] != expected_hash:
        raise CatalogValidationError("discovery query catalog hash mismatch")
    expected_definition_keys = {"query_id", "rule_families", "query_text", "language", "sort_by", "page_size"}
    if len(payload["definitions"]) != 12:
        raise CatalogValidationError("discovery query definitions must contain 12 rows")
    definitions_list = []
    for item in payload["definitions"]:
        if set(item) != expected_definition_keys:
            raise CatalogValidationError("discovery query definition columns are not exact")
        if item["language"] != "en" or item["sort_by"] != "publishedAt" or item["page_size"] != 100:
            raise CatalogValidationError("discovery query definition contract mismatch")
        if not isinstance(item["query_text"], str) or len(item["query_text"].encode("utf-8")) > 500:
            raise CatalogValidationError("discovery query text exceeds UTF-8 limit")
        definitions_list.append(EventDiscoveryQueryDefinitionV1(
            query_id=item["query_id"], rule_families=tuple(item["rule_families"]), query_text=item["query_text"], language=item["language"], sort_by=item["sort_by"], page_size=item["page_size"]
        ))
    definitions = tuple(definitions_list)
    if tuple(definition.query_id for definition in definitions) != tuple(query_id for query_id, *_ in QUERY_DEFINITIONS):
        raise CatalogValidationError("discovery query IDs/order are not exact")
    for definition, (query_id, families, query_text, _) in zip(definitions, QUERY_DEFINITIONS, strict=True):
        if (
            definition.query_id != query_id
            or definition.rule_families != tuple(families)
            or definition.query_text != query_text
        ):
            raise CatalogValidationError("discovery query definition text/families are not exact")
    if not isinstance(payload["rule_query_mapping"], Mapping) or not isinstance(payload["rule_clauses"], Mapping):
        raise CatalogValidationError("discovery mapping/clause objects are not mappings")
    if any(not isinstance(value, list) or not value for value in payload["rule_query_mapping"].values()):
        raise CatalogValidationError("discovery query mapping is empty")
    known_query_ids = {definition.query_id for definition in definitions}
    if any(query_id not in known_query_ids for values in payload["rule_query_mapping"].values() for query_id in values):
        raise CatalogValidationError("discovery query mapping references unknown query")
    if any(not isinstance(value, list) or len(value) != 3 or not value[1].startswith("positive:") or not value[2].startswith("near_negative:") for value in payload["rule_clauses"].values()):
        raise CatalogValidationError("discovery rule clause schema mismatch")
    if set(payload["rule_query_mapping"]) != set(payload["rule_clauses"]):
        raise CatalogValidationError("discovery mapping/clause rule sets are not equal")
    definition_terms = {
        query_id: terms for query_id, _, _, terms in QUERY_DEFINITIONS
    }
    for rule_id, query_ids in payload["rule_query_mapping"].items():
        clause = payload["rule_clauses"].get(rule_id)
        expected_positive = tuple(
            dict.fromkeys(term for query_id in query_ids for term in definition_terms[query_id])
        )
        expected_clause = [
            ";".join(query_ids),
            "positive:" + "|".join(expected_positive),
            "near_negative:rumor|speculation|unconfirmed",
        ]
        if clause != expected_clause:
            raise CatalogValidationError("discovery mapping/clause semantics are not exact")
    return EventDiscoveryQueryCatalogV1(
        schema_version=payload["schema_version"], definitions=definitions,
        rule_query_mapping=MappingProxyType({key: tuple(value) for key, value in payload["rule_query_mapping"].items()}),
        rule_clauses=MappingProxyType({key: tuple(value) for key, value in payload["rule_clauses"].items()}),
        recall_corpus_sha256=payload["recall_corpus_sha256"], catalog_hash=payload["catalog_hash"],
    )


def _contains_synthetic_marker(value: Any) -> bool:
    if isinstance(value, str):
        return SYNTHETIC_CONTENT_MARKER in value
    if isinstance(value, Mapping):
        return any(_contains_synthetic_marker(item) for item in value.values())
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return any(_contains_synthetic_marker(item) for item in value)
    return False


def _validate_generated_content_origin(
    *,
    rules: Sequence[Mapping[str, str]],
    effects: Sequence[Mapping[str, str]],
    actors: Sequence[Mapping[str, str]],
    query_payload: Mapping[str, Any],
    input_origin: str,
) -> None:
    content = [*rules, *effects, *actors, query_payload]
    if input_origin == "REAL_PROVIDER":
        if any(_contains_synthetic_marker(item) for item in content):
            raise CatalogValidationError(
                "formal catalog content contains a synthetic test marker"
            )
        return
    if input_origin != "SYNTHETIC_TEST":
        raise CatalogValidationError("catalog content origin is unknown")
    if any(
        row.get("implementation_status") != SYNTHETIC_CONTENT_MARKER
        or row.get("source_dataset") != SYNTHETIC_CONTENT_MARKER
        for row in rules
    ):
        raise CatalogValidationError("synthetic rule content markers are not exact")
    if any(
        row.get("implementation_status") != SYNTHETIC_CONTENT_MARKER
        for row in [*effects, *actors]
    ):
        raise CatalogValidationError("synthetic effect/actor content markers are not exact")
    if query_payload.get("schema_version") != SYNTHETIC_QUERY_SCHEMA_VERSION:
        raise CatalogValidationError("synthetic query schema marker is not exact")


FROZEN_ACTOR_CONTRACTS: Mapping[str, Mapping[str, str]] = {
    "R047::actor::VICTIM_STOCK::VICTIM": {
        "direction_prior": "NEGATIVE",
        "selector_group_id": "R047::victim",
        "selector_cardinality": "required_any",
        "relationship_requirement": "named_in_article",
    },
    "R056::actor::ISSUER_ONLY::ISSUER": {
        "direction_prior": "POSITIVE",
        "selector_group_id": "R056::issuer",
        "selector_cardinality": "required_any",
        "relationship_requirement": "named_in_article",
    },
    "R056::actor::GENERIC_COMPETITOR::COMPETITOR": {
        "direction_prior": "NEGATIVE",
        "selector_group_id": "R056::competitor",
        "selector_cardinality": "required_any",
        "relationship_requirement": "named_in_article",
    },
    "R074::actor::AFFECTED_OPERATOR::OPERATOR": {
        "direction_prior": "NEGATIVE",
        "selector_group_id": "R074::operator",
        "selector_cardinality": "required_any",
        "relationship_requirement": "named_in_article",
    },
    "R074::actor::COMPETITOR_WITH_SPARE_CAPACITY::COMPETITOR": {
        "direction_prior": "POSITIVE",
        "selector_group_id": "R074::competitor",
        "selector_cardinality": "optional",
        "relationship_requirement": "named_in_article",
    },
    "G007::actor::TARGET::TARGET": {
        "direction_prior": "POSITIVE",
        "selector_group_id": "G007::counterparties",
        "selector_cardinality": "required_all",
        "relationship_requirement": "named_in_article",
    },
    "G007::actor::ACQUIRER::ACQUIRER": {
        "direction_prior": "MIXED",
        "selector_group_id": "G007::counterparties",
        "selector_cardinality": "required_all",
        "relationship_requirement": "named_in_article",
    },
    "G066::actor::DIRECT_IMPORTERS::IMPORTER": {
        "direction_prior": "MIXED",
        "selector_group_id": "G066::direct_importers",
        "selector_cardinality": "required_any",
        "relationship_requirement": "named_in_article",
    },
    "G066::actor::DOMESTIC_SUBSTITUTES::SUBSTITUTE": {
        "direction_prior": "MIXED",
        "selector_group_id": "G066::domestic_substitutes",
        "selector_cardinality": "required_any",
        "relationship_requirement": "named_in_article",
    },
    "G066::actor::VERIFIED_SUPPLIERS_CUSTOMERS::CUSTOMER": {
        "direction_prior": "MIXED",
        "selector_group_id": "G066::verified_network",
        "selector_cardinality": "required_any",
        "relationship_requirement": "verified_counterparty",
    },
    "G066::actor::VERIFIED_SUPPLIERS_CUSTOMERS::SUPPLIER": {
        "direction_prior": "MIXED",
        "selector_group_id": "G066::verified_network",
        "selector_cardinality": "required_any",
        "relationship_requirement": "verified_counterparty",
    },
    "G068::actor::NAMED_PAYERS::PAYER": {
        "direction_prior": "MIXED",
        "selector_group_id": "G068::named_payers",
        "selector_cardinality": "required_any",
        "relationship_requirement": "named_in_article",
    },
    "G068::actor::PROVIDERS::PROVIDER": {
        "direction_prior": "MIXED",
        "selector_group_id": "G068::providers",
        "selector_cardinality": "required_any",
        "relationship_requirement": "named_in_article",
    },
}


def _validate_frozen_actor_contracts(actors: Mapping[str, EventActorEffect]) -> None:
    for actor_id, expected in FROZEN_ACTOR_CONTRACTS.items():
        actor = actors.get(actor_id)
        if actor is None:
            raise CatalogValidationError(f"frozen actor contract is missing: {actor_id}")
        for field, value in expected.items():
            if getattr(actor, field) != value:
                raise CatalogValidationError(
                    f"frozen actor contract mismatch for {actor_id}: {field}"
                )
    g068_selectors = {
        actor.selector for actor in actors.values() if actor.rule_id == "G068"
    }
    if "PRODUCTS" in g068_selectors or g068_selectors != {"NAMED_PAYERS", "PROVIDERS"}:
        raise CatalogValidationError("G068 object PRODUCTS must remain review context only")


def load_event_rule_catalog(
    manifest_path: str | Path,
    *,
    catalog_paths: Mapping[str, str | Path],
    allow_synthetic_test: bool = False,
    input_origin: str = "REAL_PROVIDER",
    enforce_release_basename: bool = True,
) -> EventRuleCatalog:
    """Load a release using only the explicit manifest and five catalog paths."""

    expected_paths = {"event_tag_rules", "event_tag_effects", "event_actor_effects", "event_tag_sources", "event_discovery_queries"}
    if set(catalog_paths) != expected_paths:
        raise CatalogValidationError("catalog_paths must contain exactly five explicit paths")
    if input_origin not in INPUT_ORIGINS:
        raise CatalogValidationError("catalog input origin is unknown")
    if input_origin == "SYNTHETIC_TEST" and not allow_synthetic_test:
        raise CatalogValidationError("synthetic catalog loading requires explicit test mode")
    manifest_file = Path(manifest_path)
    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CatalogValidationError("manifest is unreadable") from exc
    validate_exact_keys(manifest, MANIFEST_KEYS, context="event tag manifest")
    expected_catalog_version = CATALOG_VERSION
    if input_origin == "SYNTHETIC_TEST":
        expected_catalog_version = SYNTHETIC_CATALOG_VERSION
    if manifest["catalog_version"] != expected_catalog_version:
        raise CatalogValidationError(
            f"catalog version does not match input origin: expected {expected_catalog_version}"
        )
    if manifest["catalog_release_id"] != canonical_sha256({key: manifest[key] for key in MANIFEST_KEYS if key != "catalog_release_id"}):
        raise CatalogValidationError("catalog release identity mismatch")
    paths = {key: Path(value) for key, value in catalog_paths.items()}
    manifest_directory = manifest_file.resolve().parent
    expected_filenames = {
        "event_tag_rules": "event_tag_rules_v1.csv", "event_tag_effects": "event_tag_effects_v1.csv",
        "event_actor_effects": "event_actor_effects_v1.csv", "event_tag_sources": "event_tag_sources_v1.csv",
        "event_discovery_queries": "event_discovery_queries_v1.json",
    }
    for key, path in paths.items():
        if path.name != expected_filenames[key] or not path.is_file():
            raise CatalogValidationError(f"explicit catalog path is missing or has wrong basename: {key}")
        if path.resolve().parent != manifest_directory:
            raise CatalogValidationError("all catalog artifacts must be bundle-local beside the manifest")
    if enforce_release_basename and manifest_directory.name != manifest["catalog_release_id"]:
        raise CatalogValidationError("release basename must equal catalog_release_id")
    if enforce_release_basename and input_origin == "SYNTHETIC_TEST":
        raise CatalogValidationError("formal release path rejects synthetic catalog content")
    hash_fields = {
        "event_tag_rules": "rules_sha256", "event_tag_effects": "effects_sha256", "event_actor_effects": "actor_effects_sha256", "event_tag_sources": "sources_sha256", "event_discovery_queries": "discovery_queries_sha256",
    }
    for key, field in hash_fields.items():
        if file_sha256(paths[key]) != manifest[field]:
            raise CatalogValidationError(f"{key} SHA does not match manifest")
    rule_rows = _rows(paths["event_tag_rules"], RULE_COLUMNS)
    effect_rows = _rows(paths["event_tag_effects"], EFFECT_COLUMNS)
    actor_rows = _rows(paths["event_actor_effects"], ACTOR_COLUMNS)
    source_rows = _rows(paths["event_tag_sources"], SOURCE_COLUMNS)
    if (len(rule_rows), len(effect_rows), len(actor_rows), len(source_rows)) != (152, 522, 63, 84):
        raise CatalogValidationError("catalog row counts must be 152/522/63/84")
    expected_manifest_counts = {
        "rule_count": 152,
        "effect_count": 522,
        "actor_effect_count": 63,
        "source_count": 84,
        "referenced_source_count": 81,
        "discovery_query_count": 12,
        "sector_count": 11,
        "industry_count": 118,
        "theme_count": 14,
        "value_chain_stage_count": 43,
    }
    if any(manifest[key] != expected for key, expected in expected_manifest_counts.items()):
        raise CatalogValidationError("manifest count contract mismatch")
    if len({row["rule_id"] for row in rule_rows}) != len(rule_rows) or len({row["effect_id"] for row in effect_rows}) != len(effect_rows) or len({row["actor_effect_id"] for row in actor_rows}) != len(actor_rows):
        raise CatalogValidationError("catalog identities must be unique")
    rules = {row["rule_id"]: _parse_event_rule(row) for row in rule_rows}
    effects = {row["effect_id"]: _parse_effect(row) for row in effect_rows}
    actors = {row["actor_effect_id"]: _parse_actor(row) for row in actor_rows}
    sources = {row["source_id"]: EventSource(**row) for row in source_rows}
    source_grade_rows = {
        source_id: {"evidence_grade": source.evidence_grade}
        for source_id, source in sources.items()
    }
    if set(sources) != {f"S{i:02d}" for i in range(1, 23)} | {f"N{i:02d}" for i in range(1, 63)}:
        raise CatalogValidationError("source IDs are incomplete")
    if any(source.evidence_grade not in {"A", "B", "UNSPECIFIED"} for source in sources.values()):
        raise CatalogValidationError("unknown source evidence grade")
    if set(rules) != {f"R{i:03d}" for i in range(1, 83)} | {f"G{i:03d}" for i in range(1, 71)}:
        raise CatalogValidationError("rule IDs are incomplete")
    if any(effect.rule_id not in rules for effect in effects.values()) or any(actor.rule_id not in rules for actor in actors.values()):
        raise CatalogValidationError("catalog foreign key missing")
    if any(effect.effect_role not in {"direct", "propagated", "value_chain"} for effect in effects.values()):
        raise CatalogValidationError("unknown effect role")
    if any(rule.evidence_grade not in {"A", "B", "C"} for rule in rules.values()):
        raise CatalogValidationError("unknown rule evidence grade")
    if any(effect.evidence_grade not in {"A", "B", "C", "UNSPECIFIED"} for effect in effects.values()):
        raise CatalogValidationError("unknown effect evidence grade")
    for effect in effects.values():
        expected_effect_id = f"{effect.rule_id}::{effect.effect_role}::{effect.tag_code}"
        if effect.effect_id != expected_effect_id:
            raise CatalogValidationError("effect identity mismatch")
        if effect.automation_policy not in {"AUTO_ELIGIBILITY", "REVIEW_ONLY"}:
            raise CatalogValidationError("unknown effect automation policy")
        expected_grade = _conservative_grade(
            rules[effect.rule_id].evidence_grade,
            effect.evidence_ids,
            source_grade_rows,
        )
        if effect.evidence_grade != expected_grade:
            raise CatalogValidationError(
                f"effect evidence_grade is not conservative for {effect.effect_id}"
            )
        expected_policy = (
            "AUTO_ELIGIBILITY"
            if effect.effect_role == "direct" and expected_grade in {"A", "B"}
            else "REVIEW_ONLY"
        )
        if effect.automation_policy != expected_policy:
            raise CatalogValidationError(
                f"effect automation policy is not conservative for {effect.effect_id}"
            )
    role_counts = Counter(effect.effect_role for effect in effects.values())
    if role_counts != Counter({"direct": 240, "propagated": 178, "value_chain": 104}):
        raise CatalogValidationError("effect role count reconciliation failed")
    if any(effect.direct_scope not in {"none", "named_actors", "sector_conditioned"} or effect.relationship_scope not in {"none", "verified_network_only", "verified_chain_only"} for effect in effects.values()):
        raise CatalogValidationError("unknown effect scope")
    r020 = rules.get("R020")
    if r020 is None or r020.event_modifiers != ("credibility", "sanctions"):
        raise CatalogValidationError("R020 rule-level event modifiers are not exact")
    r020_effects = {
        effect.effect_id: effect
        for effect in effects.values()
        if effect.rule_id == "R020"
    }
    for effect_id, predicate in {
        "R020::propagated::PT.IND.AEROSPACE_DEFENSE": "procurement_backlog",
        "R020::propagated::PT.SEC.ENERGY": "supply_restoration",
    }.items():
        effect = r020_effects.get(effect_id)
        if (
            effect is None
            or effect.direction_prior != EventDirection.NEGATIVE
            or effect.direction_basis != "research_text_override"
            or effect.activation_policy != "modifier_confirmed"
            or effect.event_required_modifiers != ("credibility", "sanctions")
            or effect.stock_exposure_predicates != (predicate,)
            or effect.modifier_basis != "effect_specific_reviewed_mapping"
        ):
            raise CatalogValidationError(f"R020 effect-level modifier semantics are not exact: {effect_id}")
    if any(actor.automation_policy not in {"AUTO_ELIGIBILITY", "REVIEW_ONLY"} for actor in actors.values()):
        raise CatalogValidationError("unknown actor automation policy")
    for actor in actors.values():
        expected_grade = _conservative_grade(
            rules[actor.rule_id].evidence_grade,
            actor.evidence_ids,
            source_grade_rows,
        )
        if actor.evidence_grade != expected_grade:
            raise CatalogValidationError(
                f"actor evidence_grade is not conservative for {actor.actor_effect_id}"
            )
        if expected_grade not in {"A", "B"} and actor.automation_policy != "REVIEW_ONLY":
            raise CatalogValidationError(
                f"actor automation policy is not conservative for {actor.actor_effect_id}"
            )
    referenced = set()
    for rule in rules.values():
        referenced.update(rule.evidence_ids)
    for effect in effects.values():
        referenced.update(effect.evidence_ids)
    for actor in actors.values():
        referenced.update(actor.evidence_ids)
    if len(referenced) != manifest["referenced_source_count"] or set(sources) - referenced != {"N04", "N06", "N07"}:
        raise CatalogValidationError("source reference reconciliation failed")
    expected_actor_ids: set[str] = set()
    for rule in rules.values():
        for selector in rule.actor_selectors:
            roles = ACTOR_SELECTOR_TO_ROLES.get(selector)
            if roles is None:
                raise CatalogValidationError(f"unknown actor selector: {selector}")
            expected_actor_ids.update(f"{rule.rule_id}::actor::{selector}::{role}" for role in roles)
    for rule_id in CORPORATE_OVERRIDE_RULES:
        rule = rules[rule_id]
        if not any(selector in {"VICTIM_STOCK", "AFFECTED_OPERATOR"} for selector in rule.actor_selectors):
            expected_actor_ids.add(f"{rule_id}::actor::ISSUER_ONLY::ISSUER")
    if set(actors) != expected_actor_ids:
        raise CatalogValidationError("actor selector coverage or explicit corporate override legs mismatch")
    _validate_frozen_actor_contracts(actors)
    try:
        query_payload = json.loads(paths["event_discovery_queries"].read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CatalogValidationError("discovery query JSON is invalid") from exc
    _validate_generated_content_origin(
        rules=rule_rows,
        effects=effect_rows,
        actors=actor_rows,
        query_payload=query_payload,
        input_origin=input_origin,
    )
    expected_query_schema = (
        SYNTHETIC_QUERY_SCHEMA_VERSION
        if input_origin == "SYNTHETIC_TEST"
        else QUERY_SCHEMA_VERSION
    )
    queries = _parse_query(
        query_payload,
        expected_schema_version=expected_query_schema,
    )
    if len(queries.definitions) != manifest["discovery_query_count"]:
        raise CatalogValidationError("discovery query count mismatch")
    if not queries.recall_corpus_sha256:
        raise CatalogValidationError("accepted discovery recall corpus hash is required")
    if any(rule_id not in rules for rule_id in queries.rule_query_mapping):
        raise CatalogValidationError("discovery query mapping references unknown rule")
    if set(queries.rule_query_mapping) != DISCOVERY_MAPPED_RULE_IDS:
        raise CatalogValidationError("discovery query mapping rule set is not exact")
    if set(queries.rule_clauses) != DISCOVERY_MAPPED_RULE_IDS:
        raise CatalogValidationError("discovery query clause rule set is not exact")
    tags = [effect.tag_code for effect in effects.values()]
    known_sectors = frozenset(tag for tag in tags if tag.startswith("PT.SEC."))
    known_industries = frozenset(tag for tag in tags if tag.startswith("PT.IND."))
    known_themes = frozenset(tag for tag in tags if tag.startswith("PT.THEME."))
    known_stages = frozenset(tag for tag in tags if tag.startswith("PT.VCS."))
    if (len(known_sectors), len(known_industries), len(known_themes), len(known_stages)) != (11, 118, 14, 43):
        raise CatalogValidationError("catalog taxonomy coverage is incomplete")
    return EventRuleCatalog(
        version=manifest["catalog_version"], rules=MappingProxyType(rules), effects=MappingProxyType(effects), actor_effects=MappingProxyType(actors), sources=MappingProxyType(sources), discovery_queries=queries,
        context_actor_selectors=CONTEXT_ACTOR_SELECTORS, known_sectors=known_sectors, known_industries=known_industries, known_themes=known_themes, known_value_chain_stages=known_stages,
        event_rule_catalog_hash=manifest["rules_sha256"], event_tag_effect_catalog_hash=manifest["effects_sha256"], event_actor_effect_catalog_hash=manifest["actor_effects_sha256"], event_source_catalog_hash=manifest["sources_sha256"],
        modifier_scope_sha256=manifest["modifier_scope_sha256"], actor_effect_review_sha256=manifest["actor_effect_review_sha256"], discovery_queries_sha256=manifest["discovery_queries_sha256"], event_discovery_query_catalog_hash=queries.catalog_hash, event_tag_manifest_sha256=file_sha256(manifest_file),
    )


__all__ = [
    "ACTOR_COLUMNS", "ACTOR_REVIEW_COLUMNS", "ACTOR_REVIEW_RUBRIC", "CANDIDATE_ACTOR_REVIEW_COLUMNS", "CANDIDATE_MODIFIER_REVIEW_COLUMNS", "CATALOG_VERSION", "CatalogValidationError", "DISCOVERY_MAPPED_RULE_IDS", "EFFECT_COLUMNS", "EventActorEffect", "EventDiscoveryQueryCatalogV1", "EventDiscoveryQueryDefinitionV1", "EventRule", "EventRuleCatalog", "EventSource", "EventTagEffect", "FORMAL_MODIFIER_REVIEW_COLUMNS", "MANIFEST_KEYS", "MODIFIER_REVIEW_COLUMNS", "MODIFIER_REVIEW_RUBRIC", "NEAR_NEGATIVE_EXPECTED_OUTCOME", "RECALL_REVIEW_RUBRIC", "RULE_COLUMNS", "SOURCE_COLUMNS", "SYNTHETIC_CATALOG_VERSION", "SYNTHETIC_CONTENT_MARKER", "SYNTHETIC_QUERY_SCHEMA_VERSION", "actor_review_evidence_hash", "actor_review_rubric_hash", "build_discovery_queries", "build_effect_rows", "build_rule_rows", "build_source_rows", "count_research_occurrences", "expected_actor_occurrences", "expected_modifier_occurrences", "load_event_rule_catalog", "modifier_review_evidence_hash", "modifier_review_rubric_hash", "publish_catalog_directory", "recall_review_corpus_hash", "recall_review_evidence_hash", "recall_review_rubric_hash", "validate_actor_review_rows", "validate_modifier_review_rows", "write_event_discovery_queries",
]
