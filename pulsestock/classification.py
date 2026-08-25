"""Point-in-time, issuer-level primary industry classification."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

import pandas as pd


CLASSIFICATION_COLUMNS = [
    "IssuerId",
    "Symbol",
    "SectorCode",
    "IndustryCode",
    "Confidence",
    "Status",
    "SourceType",
    "SourceUri",
    "KnownAt",
    "EffectiveFrom",
    "Reason",
    "TaxonomyVersion",
]
PENDING_STATUS = "UNCLASSIFIED_PENDING_REVIEW"
ACTIVE_CONFIDENCE = 0.90


@dataclass(frozen=True)
class ClassificationDecision:
    """An immutable issuer decision with the evidence needed to audit it."""

    issuer_id: str
    sector_code: str
    industry_code: str
    confidence: float
    status: str
    source_type: str
    source_uri: str
    known_at: pd.Timestamp | pd.NaT
    effective_from: pd.Timestamp | pd.NaT
    reason: str


def classify_issuers(
    issuers: pd.DataFrame,
    securities: pd.DataFrame,
    taxonomy: pd.DataFrame,
    sic_map: dict[str, str],
    overrides: dict[str, Any],
    as_of: pd.Timestamp,
) -> pd.DataFrame:
    """Classify each supplied nonbenchmark security from eligible issuer evidence.

    Reviewed issuer overrides and audited segment facts may be active.  SEC SIC
    and IVV sector evidence remain candidates by design, so an uncertain signal
    cannot silently become an active primary-industry fact.
    """
    point_in_time = _utc_timestamp(as_of, "as_of")
    taxonomy_index, taxonomy_version = _taxonomy_index(taxonomy)
    issuer_index = _issuer_index(issuers)
    normal_sic_map = _sic_index(sic_map, taxonomy_index)
    override_index = _override_index(overrides)

    decisions: dict[str, ClassificationDecision] = {}
    output_rows: list[dict[str, Any]] = []
    for security in _eligible_securities(securities):
        issuer_id = security["IssuerId"]
        issuer = issuer_index.get(issuer_id)
        if issuer is None:
            raise ValueError(f"dangling security IssuerId: {issuer_id}")
        if issuer_id not in decisions:
            decisions[issuer_id] = _classify_issuer(
                issuer_id, issuer, taxonomy_index, normal_sic_map, override_index, point_in_time
            )
        decision = decisions[issuer_id]
        output_rows.append(
            {
                "IssuerId": issuer_id,
                "Symbol": security["Symbol"],
                "SectorCode": decision.sector_code,
                "IndustryCode": decision.industry_code,
                "Confidence": decision.confidence,
                "Status": decision.status,
                "SourceType": decision.source_type,
                "SourceUri": decision.source_uri,
                "KnownAt": decision.known_at,
                "EffectiveFrom": decision.effective_from,
                "Reason": decision.reason,
                "TaxonomyVersion": taxonomy_version,
            }
        )
    return pd.DataFrame(output_rows, columns=CLASSIFICATION_COLUMNS).sort_values(
        ["IssuerId", "Symbol"], kind="stable"
    ).reset_index(drop=True) if output_rows else pd.DataFrame(columns=CLASSIFICATION_COLUMNS)


def classification_review_queue(classifications: pd.DataFrame) -> pd.DataFrame:
    """Return all decisions that still need review in deterministic priority order."""
    required = {"IssuerId", "Symbol", "Status", "Confidence"}
    missing = required.difference(classifications.columns)
    if missing:
        raise ValueError(f"classification frame is missing columns: {sorted(missing)}")
    queue = classifications.loc[
        classifications["Status"].ne("active")
        | pd.to_numeric(classifications["Confidence"], errors="raise").lt(ACTIVE_CONFIDENCE)
    ].copy()
    return queue.sort_values(["Status", "Confidence", "IssuerId", "Symbol"], kind="stable").reset_index(drop=True)


def _utc_timestamp(value: Any, name: str) -> pd.Timestamp:
    timestamp = pd.Timestamp(value)
    if timestamp.tzinfo is None:
        raise ValueError(f"{name} must be timezone-aware")
    return timestamp.tz_convert("UTC")


def _optional_utc_timestamp(value: Any, name: str) -> pd.Timestamp | pd.NaT:
    if _blank(value):
        return pd.NaT
    return _utc_timestamp(value, name)


def _blank(value: Any) -> bool:
    return value is None or value is pd.NA or (not isinstance(value, (list, dict)) and pd.isna(value)) or (isinstance(value, str) and not value.strip())


def _value(record: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        if name in record:
            return record[name]
    return None


def _taxonomy_index(taxonomy: pd.DataFrame) -> tuple[dict[str, dict[str, str]], str]:
    required = {"TaxonomyVersion", "SectorCode", "IndustryCode"}
    missing = required.difference(taxonomy.columns)
    if missing:
        raise ValueError(f"taxonomy is missing columns: {sorted(missing)}")
    if taxonomy.empty or taxonomy["IndustryCode"].duplicated().any():
        raise ValueError("taxonomy must contain unique industry codes")
    versions = set(taxonomy["TaxonomyVersion"].astype(str))
    if len(versions) != 1:
        raise ValueError("taxonomy must have one version")
    index: dict[str, dict[str, str]] = {}
    for _, row in taxonomy.iterrows():
        industry_code = str(row["IndustryCode"]).strip()
        sector_code = str(row["SectorCode"]).strip()
        if not industry_code or not sector_code:
            raise ValueError("taxonomy industry and sector codes must be nonblank")
        index[industry_code] = {"SectorCode": sector_code}
    return index, next(iter(versions))


def _issuer_index(issuers: pd.DataFrame) -> dict[str, dict[str, Any]]:
    if "IssuerId" not in issuers.columns:
        raise ValueError("issuers is missing IssuerId")
    grouped: dict[str, list[dict[str, Any]]] = {}
    for _, row in issuers.iterrows():
        issuer_id = _normalise_issuer_id(row.get("IssuerId"))
        if issuer_id is None:
            raise ValueError("issuer facts must have a stable IssuerId")
        grouped.setdefault(issuer_id, []).append(row.to_dict())
    index: dict[str, dict[str, Any]] = {}
    for issuer_id, records in grouped.items():
        signatures = {_record_signature(record) for record in records}
        if len(signatures) != 1:
            raise ValueError(f"conflicting issuer facts for IssuerId {issuer_id}")
        index[issuer_id] = records[0]
    return index


def _record_signature(record: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    def normalise(value: Any) -> str:
        if _blank(value):
            return ""
        if isinstance(value, pd.Timestamp):
            return value.isoformat()
        return str(value).strip()
    return tuple(sorted((str(key), normalise(value)) for key, value in record.items()))


def _normalise_issuer_id(value: Any) -> str | None:
    if _blank(value):
        return None
    return str(value).strip()


def _eligible_securities(securities: pd.DataFrame) -> list[dict[str, str]]:
    required = {"IssuerId", "Symbol"}
    missing = required.difference(securities.columns)
    if missing:
        raise ValueError(f"securities is missing columns: {sorted(missing)}")
    records: list[dict[str, str]] = []
    for _, row in securities.iterrows():
        is_benchmark = row.get("IsBenchmark", False)
        if not _blank(is_benchmark) and bool(is_benchmark):
            continue
        issuer_id = _normalise_issuer_id(row.get("IssuerId"))
        symbol = "" if _blank(row.get("Symbol")) else str(row["Symbol"]).upper().strip()
        if issuer_id is None:
            continue
        if not symbol:
            raise ValueError(f"security for IssuerId {issuer_id} has a blank Symbol")
        records.append({"IssuerId": issuer_id, "Symbol": symbol})
    pairs: set[tuple[str, str]] = set()
    symbol_issuers: dict[str, str] = {}
    for record in records:
        pair = (record["IssuerId"], record["Symbol"])
        if pair in pairs:
            raise ValueError(f"duplicate security identity: {pair}")
        pairs.add(pair)
        prior_issuer = symbol_issuers.setdefault(record["Symbol"], record["IssuerId"])
        if prior_issuer != record["IssuerId"]:
            raise ValueError(
                f"normalized Symbol {record['Symbol']} is claimed by different issuers"
            )
    return sorted(records, key=lambda record: (record["IssuerId"], record["Symbol"]))


def _sic_index(sic_map: Mapping[str, Any], taxonomy: Mapping[str, Any]) -> dict[str, str]:
    document = sic_map.get("mappings", sic_map) if isinstance(sic_map, Mapping) else None
    if not isinstance(document, Mapping):
        raise ValueError("sic_map must be a mapping")
    result: dict[str, str] = {}
    for sic, target in document.items():
        if isinstance(target, Mapping):
            target = target.get("industry_code")
        sic_code = str(sic).strip()
        industry_code = "" if _blank(target) else str(target).strip()
        if not sic_code or not industry_code:
            raise ValueError("SIC mappings must have nonblank codes and targets")
        if industry_code not in taxonomy:
            raise ValueError(f"SIC mapping has unknown industry: {industry_code}")
        result[sic_code] = industry_code
    return result


def _override_index(overrides: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    if not isinstance(overrides, Mapping):
        raise ValueError("overrides must be a mapping")
    document = overrides.get("issuers", overrides)
    if not isinstance(document, Mapping):
        raise ValueError("override issuers must be a mapping")
    result: dict[str, Mapping[str, Any]] = {}
    for issuer_id, entry in document.items():
        if issuer_id == "version":
            continue
        if not str(issuer_id).startswith("CIK:"):
            raise ValueError("override keys must be IssuerId values")
        if not isinstance(entry, Mapping):
            raise ValueError(f"override for {issuer_id} must be a mapping")
        result[str(issuer_id)] = entry
    return result


def _classify_issuer(
    issuer_id: str,
    issuer: Mapping[str, Any],
    taxonomy: Mapping[str, Mapping[str, str]],
    sic_map: Mapping[str, str],
    overrides: Mapping[str, Mapping[str, Any]],
    as_of: pd.Timestamp,
) -> ClassificationDecision:
    override = overrides.get(issuer_id)
    if override is not None:
        override_decision = _validated_active_decision(
            issuer_id, override, taxonomy, "reviewed_override"
        )
        if _decision_is_eligible(override_decision, as_of):
            return override_decision
    audited = _audited_evidence(issuer)
    if audited is not None:
        audited_decision = _validated_active_decision(
            issuer_id, audited, taxonomy, "audited_segment"
        )
        if _decision_is_eligible(audited_decision, as_of):
            return audited_decision

    sic = _value(issuer, "SIC", "Sic", "SICCode")
    sic_code = "" if _blank(sic) else str(sic).strip()
    if sic_code and sic_code in sic_map:
        industry_code = sic_map[sic_code]
        sic_state, sic_lineage = _candidate_lineage(issuer, "SIC", as_of)
        if sic_state == "incomplete":
            return _pending(issuer_id, "SEC SIC evidence is incomplete and requires review.")
        if sic_state == "eligible":
            ivv_state, _ = _candidate_lineage(issuer, "IVV", as_of)
            ivv_sector = _ivv_sector(issuer, taxonomy)
            if (
                ivv_state == "eligible"
                and ivv_sector
                and ivv_sector != taxonomy[industry_code]["SectorCode"]
            ):
                raise ValueError("contradictory SIC and IVV sector evidence")
            return ClassificationDecision(
                issuer_id, taxonomy[industry_code]["SectorCode"], industry_code, 0.75,
                "candidate", "sec_sic", str(sic_lineage["source_uri"]), sic_lineage["known_at"],
                sic_lineage["effective_from"],
                f"Exact SEC SIC {sic_code} maps to a candidate industry pending review.",
            )

    ivv_sector = _ivv_sector(issuer, taxonomy)
    if ivv_sector:
        ivv_state, ivv_lineage = _candidate_lineage(issuer, "IVV", as_of)
        if ivv_state == "incomplete":
            return _pending(issuer_id, "IVV sector evidence is incomplete and requires review.")
        if ivv_state == "eligible":
            return ClassificationDecision(
                issuer_id, ivv_sector, "", 0.50, "candidate", "ivv_sector",
                str(ivv_lineage["source_uri"]), ivv_lineage["known_at"],
                ivv_lineage["effective_from"],
                "IVV sector evidence provides a sector-only candidate pending industry review.",
            )
    detail = f"SIC {sic_code} is not mapped" if sic_code else "No eligible reviewed, audited, SIC, or IVV sector evidence"
    return _pending(issuer_id, f"{detail}; primary industry requires review.")


def _pending(issuer_id: str, reason: str) -> ClassificationDecision:
    return ClassificationDecision(
        issuer_id, "", "", 0.0, PENDING_STATUS, "unclassified", "", pd.NaT, pd.NaT, reason
    )


def _decision_is_eligible(decision: ClassificationDecision, as_of: pd.Timestamp) -> bool:
    return decision.known_at <= as_of and decision.effective_from <= as_of


def _validated_active_decision(
    issuer_id: str, evidence: Mapping[str, Any], taxonomy: Mapping[str, Mapping[str, str]], source_type: str
) -> ClassificationDecision:
    industry_code = _value(evidence, "industry_code", "IndustryCode", "AuditedIndustryCode")
    industry_code = "" if _blank(industry_code) else str(industry_code).strip()
    if industry_code not in taxonomy:
        raise ValueError(f"active evidence has unknown industry: {industry_code}")
    sector_code = taxonomy[industry_code]["SectorCode"]
    declared_sector = _value(evidence, "sector_code", "SectorCode", "AuditedSectorCode")
    if not _blank(declared_sector) and str(declared_sector).strip() != sector_code:
        raise ValueError("active evidence sector does not match its industry parent")
    confidence = _value(evidence, "confidence", "Confidence", "AuditedConfidence")
    try:
        confidence = float(confidence)
    except (TypeError, ValueError) as exc:
        raise ValueError("active evidence confidence must be numeric") from exc
    if confidence < ACTIVE_CONFIDENCE:
        raise ValueError("active evidence confidence must be at least 0.90")
    status = _value(evidence, "status", "Status")
    if source_type == "reviewed_override" and (_blank(status) or str(status).strip() != "active"):
        raise ValueError("reviewed active evidence must have status active")
    source_uri = _value(evidence, "source_uri", "SourceUri", "AuditedSourceUri")
    reason = _value(evidence, "reason", "Reason", "AuditedReason")
    if _blank(source_uri):
        raise ValueError("active evidence requires a nonblank source_uri")
    if _blank(reason):
        raise ValueError("active evidence requires a nonblank reason")
    known_at = _optional_utc_timestamp(_value(evidence, "known_at", "KnownAt", "AuditedKnownAt"), "active known_at")
    effective_from = _optional_utc_timestamp(_value(evidence, "effective_from", "EffectiveFrom", "AuditedEffectiveFrom"), "active effective_from")
    if pd.isna(known_at):
        raise ValueError("active evidence requires known_at")
    if pd.isna(effective_from):
        raise ValueError("active evidence requires effective_from")
    declared_source_type = _value(evidence, "source_type", "SourceType")
    if source_type == "reviewed_override" and _blank(declared_source_type):
        raise ValueError("active evidence requires source_type reviewed_override")
    if not _blank(declared_source_type) and str(declared_source_type).strip() != source_type:
        raise ValueError("active evidence source_type conflicts with its decision type")
    return ClassificationDecision(
        issuer_id, sector_code, industry_code, confidence, "active", source_type,
        str(source_uri).strip(), known_at, effective_from, str(reason).strip(),
    )


def _audited_evidence(issuer: Mapping[str, Any]) -> dict[str, Any] | None:
    columns = {
        "industry_code": "AuditedIndustryCode",
        "confidence": "AuditedConfidence",
        "source_uri": "AuditedSourceUri",
        "known_at": "AuditedKnownAt",
        "effective_from": "AuditedEffectiveFrom",
        "reason": "AuditedReason",
    }
    values = {name: _value(issuer, column) for name, column in columns.items()}
    if all(_blank(value) for value in values.values()):
        return None
    if any(_blank(value) for value in values.values()):
        raise ValueError("Audited evidence must be complete when any audited field is supplied")
    return values


def _candidate_lineage(
    issuer: Mapping[str, Any], prefix: str, as_of: pd.Timestamp
) -> tuple[str, dict[str, pd.Timestamp | str]]:
    """Validate explicit SIC/IVV lineage without borrowing generic issuer facts."""
    source_uri = _value(issuer, f"{prefix}SourceUri")
    known_at = _value(issuer, f"{prefix}KnownAt")
    effective_from = _value(issuer, f"{prefix}EffectiveFrom")
    values = (source_uri, known_at, effective_from)
    if any(_blank(value) for value in values):
        return "incomplete", {}
    parsed_known_at = _utc_timestamp(known_at, f"{prefix}KnownAt")
    parsed_effective_from = _utc_timestamp(effective_from, f"{prefix}EffectiveFrom")
    if parsed_known_at > as_of or parsed_effective_from > as_of:
        return "future", {}
    return "eligible", {
        "source_uri": str(source_uri).strip(),
        "known_at": parsed_known_at,
        "effective_from": parsed_effective_from,
    }


def _ivv_sector(issuer: Mapping[str, Any], taxonomy: Mapping[str, Mapping[str, str]]) -> str:
    raw_sector = _value(issuer, "IVVSectorCode", "IVVSector", "SectorCode", "Sector")
    if _blank(raw_sector):
        return ""
    sector = str(raw_sector).strip()
    sector_codes = {record["SectorCode"] for record in taxonomy.values()}
    if sector in sector_codes:
        return sector
    sector_names = {
        "Information Technology": "PT.SEC.IT",
        "Communication Services": "PT.SEC.COMMUNICATION_SERVICES",
        "Communication": "PT.SEC.COMMUNICATION_SERVICES",
        "Health Care": "PT.SEC.HEALTH_CARE",
        "Consumer Discretionary": "PT.SEC.CONSUMER_DISCRETIONARY",
        "Consumer Staples": "PT.SEC.CONSUMER_STAPLES",
        "Financials": "PT.SEC.FINANCIALS",
        "Industrials": "PT.SEC.INDUSTRIALS",
        "Energy": "PT.SEC.ENERGY",
        "Materials": "PT.SEC.MATERIALS",
        "Utilities": "PT.SEC.UTILITIES",
        "Real Estate": "PT.SEC.REAL_ESTATE",
    }
    return sector_names.get(sector, "")
