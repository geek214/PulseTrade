"""Load and validate the controlled, model-facing tag relationship ontology."""

from __future__ import annotations

from collections import defaultdict, deque
from pathlib import Path
from typing import Any
import re

import pandas as pd
import yaml

from pulsestock.taxonomy import load_industry_taxonomy


NODE_COLUMNS = ["Code", "NodeType", "LabelEN", "LabelCN", "Definition"]
EDGE_COLUMNS = [
    "EdgeID", "Source", "Target", "RelationshipType", "Role", "Confidence",
    "Status", "Basis", "Rationale",
]
NODE_TYPES = frozenset({"SECTOR", "INDUSTRY", "THEME", "VALUE_CHAIN", "VALUE_CHAIN_STAGE"})
RELATIONSHIP_TYPES = frozenset(
    {"PARENT_SECTOR", "THEME_EXPOSURE", "PARTICIPATES_IN", "STAGE_OF", "UPSTREAM_OF", "DRIVES_DEMAND_FOR"}
)
THEME_ROLES = frozenset({"ENABLER", "PRODUCER", "OPERATOR", "ADOPTER", "BENEFICIARY", "RISK_EXPOSED"})
EDGE_STATUSES = frozenset({"structural", "candidate", "retired"})
_NAMESPACE_BY_TYPE = {
    "SECTOR": "PT.SEC.", "INDUSTRY": "PT.IND.", "THEME": "PT.THEME.",
    "VALUE_CHAIN": "PT.VC.", "VALUE_CHAIN_STAGE": "PT.VCS.",
}
_CODE_PATTERNS = {
    "SECTOR": re.compile(r"PT\.SEC\.[A-Z][A-Z0-9_]*"),
    "INDUSTRY": re.compile(r"PT\.IND\.[A-Z][A-Z0-9_]*"),
    "THEME": re.compile(r"PT\.THEME\.[A-Z][A-Z0-9_]*"),
    "VALUE_CHAIN": re.compile(r"PT\.VC\.[A-Z][A-Z0-9_]*"),
    "VALUE_CHAIN_STAGE": re.compile(r"PT\.VCS\.[A-Z][A-Z0-9_]*\.[A-Z][A-Z0-9_]*"),
}
_EDGE_ID_PATTERN = re.compile(r"REL(?:\.[A-Z][A-Z0-9_]*)+")


class TagNetworkValidationError(ValueError):
    """Raised when a tag ontology document violates its controlled contract."""


class _UniqueKeyLoader(yaml.SafeLoader):
    """Safe YAML loader that rejects duplicate mapping keys before normalization."""


def _construct_unique_mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False) -> dict[object, object]:
    mapping: dict[object, object] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            hash(key)
        except TypeError as exc:
            raise TagNetworkValidationError("invalid composite YAML key") from exc
        if key in mapping:
            raise TagNetworkValidationError(f"duplicate YAML key: {key}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping)


def load_theme_taxonomy(path: Path) -> pd.DataFrame:
    """Load reviewed theme definitions into a deterministic node frame."""
    document = _load_mapping(path, "theme taxonomy", {"version", "themes"})
    themes = document.get("themes")
    if not isinstance(themes, list):
        raise TagNetworkValidationError("theme taxonomy themes must be a list")
    _validate_exact_keys(themes, {"code", "name_en", "name_cn", "definition"}, "theme")
    return _validate_nodes(
        pd.DataFrame([_node_row(item, "THEME") for item in themes], columns=NODE_COLUMNS),
        {"THEME"},
    )


def load_value_chain_taxonomy(path: Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Load reviewed value-chain and activity-stage definitions."""
    document = _load_mapping(path, "value-chain taxonomy", {"version", "value_chains"})
    chains = document.get("value_chains")
    if not isinstance(chains, list):
        raise TagNetworkValidationError("value-chain taxonomy value_chains must be a list")
    chain_rows: list[dict[str, str]] = []
    stage_rows: list[dict[str, str]] = []
    for chain in chains:
        _validate_exact_keys([chain], {"code", "name_en", "name_cn", "definition", "stages"}, "value chain")
        chain_rows.append(_node_row(chain, "VALUE_CHAIN"))
        stages = chain.get("stages") if isinstance(chain, dict) else None
        if not isinstance(stages, list) or not stages:
            raise TagNetworkValidationError("value chain must contain stages")
        for stage in stages:
            _validate_exact_keys([stage], {"code", "name_en", "name_cn", "definition"}, "value-chain stage")
            row = _node_row(stage, "VALUE_CHAIN_STAGE")
            row["ValueChainCode"] = _required_text(chain, "code")
            if not row["Code"].startswith(f"PT.VCS.{row['ValueChainCode'].removeprefix('PT.VC.')}."):
                raise TagNetworkValidationError("stage code does not match containing value chain")
            stage_rows.append(row)
    chain_frame = _validate_nodes(pd.DataFrame(chain_rows, columns=NODE_COLUMNS), {"VALUE_CHAIN"})
    stage_frame = pd.DataFrame(stage_rows, columns=[*NODE_COLUMNS, "ValueChainCode"])
    _validate_nodes(stage_frame[NODE_COLUMNS], {"VALUE_CHAIN_STAGE"})
    if stage_frame["ValueChainCode"].isna().any() or (
        stage_frame["ValueChainCode"].astype(str).str.strip() == ""
    ).any():
        raise TagNetworkValidationError("stage value-chain code must be non-blank")
    if not set(stage_frame["ValueChainCode"]).issubset(set(chain_frame["Code"])):
        raise TagNetworkValidationError("stage references an unknown value chain")
    return chain_frame, stage_frame.sort_values("Code").reset_index(drop=True)


def load_tag_relationships(path: Path) -> pd.DataFrame:
    """Load explicit reviewed relationship edges into a deterministic frame."""
    document = _load_mapping(path, "tag relationships", {"version", "edges"})
    edges = document.get("edges")
    if not isinstance(edges, list) or not all(isinstance(edge, dict) for edge in edges):
        raise TagNetworkValidationError("relationship edges must be a list of mappings")
    _validate_exact_keys(
        edges, {"id", "source", "target", "relationship_type", "confidence", "status", "basis", "rationale"},
        "relationship edge", optional={"role"},
    )
    rows = [
        _edge(
            _required_text(item, "id"),
            _required_text(item, "source"),
            _required_text(item, "target"),
            _required_text(item, "relationship_type"),
            role=item.get("role"),
            confidence=item.get("confidence"),
            status=_required_text(item, "status"),
            basis=_required_text(item, "basis"),
            rationale=_required_text(item, "rationale"),
        )
        for item in edges
    ]
    frame = pd.DataFrame(rows, columns=EDGE_COLUMNS)
    if not frame["EdgeID"].map(lambda value: isinstance(value, str) and _EDGE_ID_PATTERN.fullmatch(value)).all():
        raise TagNetworkValidationError("invalid EdgeID format")
    return frame.sort_values("EdgeID").reset_index(drop=True)


def load_tag_network(
    taxonomy_dir: Path = Path("data/taxonomy"),
    theme_path: Path | None = None,
    value_chain_path: Path | None = None,
    relationship_path: Path | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return deterministic ontology nodes and canonical-direction edges."""
    taxonomy_dir = Path(taxonomy_dir)
    industries = load_industry_taxonomy(taxonomy_dir / "industry_taxonomy.yaml")
    themes = load_theme_taxonomy(theme_path or taxonomy_dir / "theme_taxonomy.yaml")
    chains, stages = load_value_chain_taxonomy(value_chain_path or taxonomy_dir / "value_chain_taxonomy.yaml")
    explicit = load_tag_relationships(relationship_path or taxonomy_dir / "tag_relationships.yaml")
    nodes = _build_nodes(industries, themes, chains, stages)
    edges = _build_edges(industries, stages, explicit)
    _validate_network(nodes, edges, industries)
    return nodes.sort_values("Code").reset_index(drop=True), edges.sort_values("EdgeID").reset_index(drop=True)


def _load_mapping(path: Path, document_name: str, allowed_keys: set[str]) -> dict[str, Any]:
    try:
        document = yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueKeyLoader)
    except yaml.YAMLError as exc:
        raise TagNetworkValidationError("invalid YAML") from exc
    except OSError as exc:
        raise TagNetworkValidationError(f"cannot read {document_name}") from exc
    if not isinstance(document, dict):
        raise TagNetworkValidationError(f"{document_name} document must be a mapping")
    if str(document.get("version", "")).strip() != "1.0.0":
        raise TagNetworkValidationError(f"invalid {document_name} version")
    if set(document) != allowed_keys:
        raise TagNetworkValidationError(f"invalid {document_name} schema")
    return document


def _validate_exact_keys(items: object, required: set[str], label: str, optional: set[str] | None = None) -> None:
    optional = optional or set()
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise TagNetworkValidationError(f"{label} must be a mapping")
    for item in items:
        if set(item) != required.union(optional) and not (
            required.issubset(item) and set(item).issubset(required.union(optional))
        ):
            raise TagNetworkValidationError(f"invalid {label} schema")


def _required_text(item: object, field: str) -> str:
    if not isinstance(item, dict):
        raise TagNetworkValidationError("ontology entry must be a mapping")
    value = item.get(field)
    if not isinstance(value, str) or not value.strip():
        raise TagNetworkValidationError(f"{field} must be a non-blank string")
    return value.strip()


def _node_row(item: object, node_type: str) -> dict[str, str]:
    return {
        "Code": _required_text(item, "code"), "NodeType": node_type,
        "LabelEN": _required_text(item, "name_en"),
        "LabelCN": _required_text(item, "name_cn"),
        "Definition": _required_text(item, "definition"),
    }


def _validate_nodes(frame: pd.DataFrame, expected_types: set[str] | frozenset[str]) -> pd.DataFrame:
    if frame.empty or set(frame.columns) != set(NODE_COLUMNS):
        raise TagNetworkValidationError("invalid ontology nodes")
    actual_types = set(frame["NodeType"])
    if actual_types != set(expected_types) or not actual_types.issubset(NODE_TYPES):
        raise TagNetworkValidationError("invalid node type")
    if frame[NODE_COLUMNS].isna().any().any() or (
        frame[NODE_COLUMNS].astype(str).apply(lambda column: column.str.strip()) == ""
    ).any().any():
        raise TagNetworkValidationError("node values must be non-blank")
    if frame["Code"].duplicated().any():
        raise TagNetworkValidationError("duplicate node code")
    for code, node_type in zip(frame["Code"], frame["NodeType"], strict=True):
        if not _CODE_PATTERNS[node_type].fullmatch(code):
            raise TagNetworkValidationError("invalid node code namespace")
    return frame.sort_values("Code").reset_index(drop=True)


def _build_nodes(
    industries: pd.DataFrame, themes: pd.DataFrame, chains: pd.DataFrame, stages: pd.DataFrame
) -> pd.DataFrame:
    sectors = industries[["SectorCode", "SectorEN", "SectorCN"]].drop_duplicates().rename(
        columns={"SectorCode": "Code", "SectorEN": "LabelEN", "SectorCN": "LabelCN"}
    )
    sectors["NodeType"] = "SECTOR"
    sectors["Definition"] = "Canonical sector grouping from the industry taxonomy."
    industry_nodes = pd.DataFrame(
        {
            "Code": industries["IndustryCode"],
            "NodeType": "INDUSTRY",
            "LabelEN": industries["IndustryCode"].str.removeprefix("PT.IND.").str.replace("_", " ").str.title(),
            "LabelCN": industries["IndustryCN"],
            "Definition": industries["Definition"],
        }
    )
    return _validate_nodes(
        pd.concat([sectors[NODE_COLUMNS], industry_nodes, themes, chains, stages[NODE_COLUMNS]], ignore_index=True),
        NODE_TYPES,
    )


def _edge(
    edge_id: str, source: str, target: str, relationship_type: str, *, role: object = None,
    confidence: object = 1.0, status: str = "structural", basis: str = "canonical ontology",
    rationale: str = "Reviewed structural ontology relationship.",
) -> dict[str, Any]:
    return {
        "EdgeID": edge_id, "Source": source, "Target": target,
        "RelationshipType": relationship_type, "Role": role, "Confidence": confidence,
        "Status": status, "Basis": basis, "Rationale": rationale,
    }


def _build_edges(industries: pd.DataFrame, stages: pd.DataFrame, explicit: pd.DataFrame) -> pd.DataFrame:
    rows = [
        _edge(
            f"REL.IND.{industry}.PARENT", industry, sector, "PARENT_SECTOR",
            basis="canonical industry taxonomy",
            rationale="Canonical industry taxonomy assigns this industry to its sector.",
        )
        for industry, sector in zip(industries["IndustryCode"], industries["SectorCode"], strict=True)
    ]
    rows.extend(
        _edge(
            f"REL.STAGE.{stage}.STAGE_OF.{chain}", stage, chain, "STAGE_OF",
            rationale="This reviewed activity stage belongs to its declared value chain.",
        )
        for stage, chain in zip(stages["Code"], stages["ValueChainCode"], strict=True)
    )
    rows.extend(explicit.to_dict(orient="records"))
    return pd.DataFrame(rows, columns=EDGE_COLUMNS)


def _validate_network(nodes: pd.DataFrame, edges: pd.DataFrame, industries: pd.DataFrame) -> None:
    _validate_nodes(nodes, NODE_TYPES)
    if edges.empty or list(edges.columns) != EDGE_COLUMNS:
        raise TagNetworkValidationError("ontology edges must not be empty")
    if edges[EDGE_COLUMNS].drop(columns=["Role"]).isna().any().any():
        raise TagNetworkValidationError("edge values must be non-blank")
    if not edges["EdgeID"].map(
        lambda value: isinstance(value, str)
        and value.startswith("REL.")
        and " " not in value
        and bool(_EDGE_ID_PATTERN.fullmatch(value))
    ).all():
        raise TagNetworkValidationError("invalid EdgeID format")
    if edges["EdgeID"].duplicated().any():
        raise TagNetworkValidationError("duplicate edge identity")
    semantic_identity = pd.DataFrame(
        {
            "Source": edges["Source"], "Target": edges["Target"],
            "RelationshipType": edges["RelationshipType"],
            "Role": edges["Role"].fillna("").astype(str).str.strip().str.upper(),
        }
    )
    if semantic_identity.duplicated().any():
        raise TagNetworkValidationError("duplicate semantic edge")
    if (edges["Source"] == edges["Target"]).any():
        raise TagNetworkValidationError("self-loop edge")
    if not set(edges["RelationshipType"]).issubset(RELATIONSHIP_TYPES):
        raise TagNetworkValidationError("invalid relationship type")
    if not set(edges["Status"]).issubset(EDGE_STATUSES):
        raise TagNetworkValidationError("invalid edge status")
    if not edges["Confidence"].map(lambda value: type(value) in (int, float) and 0 <= value <= 1).all():
        raise TagNetworkValidationError("confidence must be a numeric value within [0, 1]")
    role_edges = edges[edges["RelationshipType"] == "THEME_EXPOSURE"]
    if role_edges["Role"].isna().any() or not set(role_edges["Role"]).issubset(THEME_ROLES):
        raise TagNetworkValidationError("invalid role")
    if edges.loc[edges["RelationshipType"] != "THEME_EXPOSURE", "Role"].notna().any():
        raise TagNetworkValidationError("role is only allowed for THEME_EXPOSURE")
    if (edges["Basis"].astype(str).str.strip() == "").any() or (edges["Rationale"].astype(str).str.strip() == "").any():
        raise TagNetworkValidationError("edge basis and rationale must be non-blank")

    types = dict(zip(nodes["Code"], nodes["NodeType"], strict=True))
    if not set(edges["Source"]).issubset(types) or not set(edges["Target"]).issubset(types):
        raise TagNetworkValidationError("dangling endpoint")
    _validate_relationship_endpoints(edges, types)
    expected_parent = dict(zip(industries["IndustryCode"], industries["SectorCode"], strict=True))
    parents = edges[edges["RelationshipType"] == "PARENT_SECTOR"]
    actual_parent = dict(zip(parents["Source"], parents["Target"], strict=True))
    if len(parents) != len(expected_parent) or actual_parent != expected_parent:
        raise TagNetworkValidationError("parent sector coverage or agreement is invalid")
    non_parent = edges[edges["RelationshipType"].isin(["THEME_EXPOSURE", "PARTICIPATES_IN"])]
    if set(non_parent["Source"]) != set(expected_parent):
        raise TagNetworkValidationError("missing non-parent industry coverage")
    stage_codes = {code for code, node_type in types.items() if node_type == "VALUE_CHAIN_STAGE"}
    participation = non_parent[non_parent["RelationshipType"] == "PARTICIPATES_IN"]
    if set(participation["Target"]) != stage_codes:
        raise TagNetworkValidationError("unused value-chain stage")
    stage_counts = participation.groupby("Target").size()
    if not stage_counts.le(8).all() or stage_counts.ge(2).sum() * 2 < len(stage_codes):
        raise TagNetworkValidationError("invalid stage participation distribution")
    if not 35 <= len(stage_codes) <= 60:
        raise TagNetworkValidationError("invalid stage count")
    industry_tails = set(industries["IndustryCode"].str.removeprefix("PT.IND."))
    matching_tails = sum(code.rsplit(".", 1)[-1] in industry_tails for code in stage_codes)
    if matching_tails > len(stage_codes) * 0.2:
        raise TagNetworkValidationError("stage codes mirror industry codes")
    theme_codes = {code for code, node_type in types.items() if node_type == "THEME"}
    if set(role_edges["Target"]) != theme_codes:
        raise TagNetworkValidationError("orphan theme")
    sectors = dict(zip(industries["IndustryCode"], industries["SectorCode"], strict=True))
    theme_sector_counts = role_edges.assign(Sector=role_edges["Source"].map(sectors)).groupby("Target")["Sector"].nunique()
    if not theme_sector_counts.ge(2).all():
        raise TagNetworkValidationError("insufficient cross-sector theme coverage")
    _validate_upstream_dag(edges)


def _validate_relationship_endpoints(edges: pd.DataFrame, types: dict[str, str]) -> None:
    allowed = {
        "PARENT_SECTOR": ({"INDUSTRY"}, {"SECTOR"}),
        "THEME_EXPOSURE": ({"INDUSTRY"}, {"THEME"}),
        "PARTICIPATES_IN": ({"INDUSTRY"}, {"VALUE_CHAIN_STAGE"}),
        "STAGE_OF": ({"VALUE_CHAIN_STAGE"}, {"VALUE_CHAIN"}),
        "UPSTREAM_OF": ({"VALUE_CHAIN_STAGE"}, {"VALUE_CHAIN_STAGE"}),
        "DRIVES_DEMAND_FOR": ({"THEME", "VALUE_CHAIN_STAGE"}, {"VALUE_CHAIN_STAGE"}),
    }
    for _, edge in edges.iterrows():
        source_types, target_types = allowed[edge["RelationshipType"]]
        if types[edge["Source"]] not in source_types or types[edge["Target"]] not in target_types:
            raise TagNetworkValidationError("invalid relationship endpoint types")
        if edge["RelationshipType"] == "UPSTREAM_OF" and edge["Source"].split(".")[2] != edge["Target"].split(".")[2]:
            raise TagNetworkValidationError("cross-chain UPSTREAM_OF relationship")


def _validate_upstream_dag(edges: pd.DataFrame) -> None:
    upstream = edges[edges["RelationshipType"] == "UPSTREAM_OF"]
    adjacency: dict[str, set[str]] = defaultdict(set)
    indegree: dict[str, int] = defaultdict(int)
    for source, target in zip(upstream["Source"], upstream["Target"], strict=True):
        if target not in adjacency[source]:
            adjacency[source].add(target)
            indegree[target] += 1
        indegree.setdefault(source, 0)
    queue = deque(sorted(code for code, degree in indegree.items() if degree == 0))
    visited = 0
    while queue:
        source = queue.popleft()
        visited += 1
        for target in adjacency[source]:
            indegree[target] -= 1
            if indegree[target] == 0:
                queue.append(target)
    if visited != len(indegree):
        raise TagNetworkValidationError("UPSTREAM_OF stage graph contains a cycle")
