from pathlib import Path

import pytest

from pulsestock.tag_network import (
    EDGE_STATUSES,
    RELATIONSHIP_TYPES,
    THEME_ROLES,
    TagNetworkValidationError,
    load_tag_network,
    load_tag_relationships,
)
from pulsestock.taxonomy import load_industry_taxonomy


TAXONOMY_DIR = Path("data/taxonomy")


def _network_paths(tmp_path: Path) -> tuple[Path, Path, Path]:
    paths = []
    for name in ("theme_taxonomy.yaml", "value_chain_taxonomy.yaml", "tag_relationships.yaml"):
        destination = tmp_path / name
        destination.write_text((TAXONOMY_DIR / name).read_text(encoding="utf-8"), encoding="utf-8")
        paths.append(destination)
    return tuple(paths)  # type: ignore[return-value]


def _load_mutated(tmp_path: Path, mutate) -> None:
    themes, chains, relationships = _network_paths(tmp_path)
    mutate(themes, chains, relationships)
    load_tag_network(TAXONOMY_DIR, themes, chains, relationships)


def _assert_edge(edges, source: str, target: str, relationship_type: str, role: str | None = None) -> None:
    match = (
        (edges["Source"] == source)
        & (edges["Target"] == target)
        & (edges["RelationshipType"] == relationship_type)
    )
    if role is not None:
        match &= edges["Role"] == role
    assert match.any(), f"missing {source} -> {target} ({relationship_type}, {role})"


def test_every_industry_has_an_explicit_reviewed_non_parent_mapping() -> None:
    """Catches sector-wide expansion or an omitted industry-specific ontology edge."""
    explicit = load_tag_relationships(TAXONOMY_DIR / "tag_relationships.yaml")
    industries = load_industry_taxonomy(TAXONOMY_DIR / "industry_taxonomy.yaml")
    non_parent = explicit[explicit["RelationshipType"].isin(["PARTICIPATES_IN", "THEME_EXPOSURE"])]

    assert "sector_stage_bindings" not in (TAXONOMY_DIR / "tag_relationships.yaml").read_text(encoding="utf-8")
    assert set(non_parent["Source"]) == set(industries["IndustryCode"])
    assert non_parent.groupby("Source").size().ge(1).all()
    assert non_parent["Rationale"].str.contains("company", case=False).sum() == 0
    theme_sectors = (
        non_parent.loc[non_parent["RelationshipType"] == "THEME_EXPOSURE"]
        .merge(industries[["IndustryCode", "SectorCode"]], left_on="Source", right_on="IndustryCode")
        .groupby("Target")["SectorCode"]
        .nunique()
    )
    assert theme_sectors.ge(2).all()


def test_network_integrity_and_exact_parent_agreement() -> None:
    """Catches dangling nodes, invalid enums, duplicate identities, self loops, and parent drift."""
    nodes, edges = load_tag_network(TAXONOMY_DIR)
    industries = load_industry_taxonomy(TAXONOMY_DIR / "industry_taxonomy.yaml")
    expected_parent = dict(zip(industries["IndustryCode"], industries["SectorCode"], strict=True))
    parents = edges[edges["RelationshipType"] == "PARENT_SECTOR"]

    assert len(industries) == len(parents) == 118
    assert dict(zip(parents["Source"], parents["Target"], strict=True)) == expected_parent
    assert nodes["Code"].is_unique and edges["EdgeID"].is_unique
    assert set(edges["Source"]).issubset(set(nodes["Code"]))
    assert set(edges["Target"]).issubset(set(nodes["Code"]))
    assert not (edges["Source"] == edges["Target"]).any()
    assert set(edges["RelationshipType"]).issubset(RELATIONSHIP_TYPES)
    assert set(edges["Status"]).issubset(EDGE_STATUSES)
    assert set(edges["Role"].dropna()).issubset(THEME_ROLES)


def test_each_declared_stage_and_theme_is_used() -> None:
    """Catches orphaned themes and value-chain stages that cannot support traversal."""
    nodes, edges = load_tag_network(TAXONOMY_DIR)
    stages = set(nodes.loc[nodes["NodeType"] == "VALUE_CHAIN_STAGE", "Code"])
    themes = set(nodes.loc[nodes["NodeType"] == "THEME", "Code"])
    participating_stages = set(edges.loc[edges["RelationshipType"] == "PARTICIPATES_IN", "Target"])
    exposed_themes = set(edges.loc[edges["RelationshipType"] == "THEME_EXPOSURE", "Target"])

    assert stages == participating_stages
    assert themes == exposed_themes
    assert 35 <= len(stages) <= 60
    stage_counts = edges.loc[edges["RelationshipType"] == "PARTICIPATES_IN", "Target"].value_counts()
    assert stage_counts.max() <= 8 and (stage_counts >= 2).sum() * 2 >= len(stages)
    assert sum(code.rsplit(".", 1)[-1] in set(nodes.loc[nodes["NodeType"] == "INDUSTRY", "Code"].str.removeprefix("PT.IND.")) for code in stages) <= len(stages) * 0.2
    assert nodes.loc[nodes["NodeType"] == "VALUE_CHAIN_STAGE", "LabelCN"].str.contains(r"[一-龥]").all()
    assert (edges["RelationshipType"] == "UPSTREAM_OF").sum() < len(stages) - 11
    _assert_edge(edges, "PT.VCS.SEMICONDUCTOR.CHIP_DESIGN", "PT.VCS.SEMICONDUCTOR.CHIP_FABRICATION", "UPSTREAM_OF")
    _assert_edge(edges, "PT.THEME.AI_INFRASTRUCTURE", "PT.VCS.SEMICONDUCTOR.AI_COMPUTE", "DRIVES_DEMAND_FOR")
    false_pairs = {
        ("PT.VCS.CONSUMER.DURABLES_LUXURY", "PT.VCS.CONSUMER.TRAVEL_LEISURE"),
        ("PT.VCS.FINANCIALS.CREDIT_INTERMEDIATION", "PT.VCS.FINANCIALS.CAPITAL_MARKETS"),
        ("PT.VCS.REAL_ESTATE.DIGITAL_PROPERTY", "PT.VCS.REAL_ESTATE.COMMERCIAL_PROPERTY"),
        ("PT.THEME.GLP_1", "PT.VCS.HEALTHCARE.THERAPEUTICS"),
        ("PT.THEME.ROBOTICS", "PT.VCS.INDUSTRIALS.MANUFACTURING_AUTOMATION"),
    }
    upstream_or_demand = edges[edges["RelationshipType"].isin(["UPSTREAM_OF", "DRIVES_DEMAND_FOR"])]
    assert not any(
        ((upstream_or_demand["Source"] == source) & (upstream_or_demand["Target"] == target)).any()
        for source, target in false_pairs
    )


def test_representative_industry_and_theme_mappings_are_semantically_specific() -> None:
    """Catches collapse of distinct sector activities or required theme families."""
    _, edges = load_tag_network(TAXONOMY_DIR)
    for source, target in [
            ("PT.IND.OIL_GAS_E_P", "PT.VCS.ENERGY.UPSTREAM_SUPPLY"),
            ("PT.IND.COPPER_DIVERSIFIED_MINING", "PT.VCS.MATERIALS.METALS_MINING"),
            ("PT.IND.AEROSPACE_DEFENSE", "PT.VCS.INDUSTRIALS.ADVANCED_SYSTEMS"),
            ("PT.IND.AUTOMOBILE_MANUFACTURING", "PT.VCS.MOBILITY.VEHICLE_PRODUCTION"),
            ("PT.IND.PACKAGED_FOODS", "PT.VCS.CONSUMER.FOOD_BEVERAGE"),
            ("PT.IND.PHARMACEUTICALS", "PT.VCS.HEALTHCARE.THERAPEUTICS"),
            ("PT.IND.SECURITIES_EXCHANGES", "PT.VCS.FINANCIALS.CAPITAL_MARKETS"),
        ("PT.IND.SEMI_DESIGN", "PT.VCS.SEMICONDUCTOR.AI_COMPUTE"),
            ("PT.IND.TELECOM_OPERATORS", "PT.VCS.MEDIA.TELECOM_CONNECTIVITY"),
            ("PT.IND.RENEWABLE_ENERGY_OPERATIONS", "PT.VCS.ENERGY.POWER_GENERATION"),
            ("PT.IND.DATA_CENTER_REIT", "PT.VCS.REAL_ESTATE.DIGITAL_PROPERTY"),
    ]:
        _assert_edge(edges, source, target, "PARTICIPATES_IN")
    for source, target, role in [
        ("PT.IND.SEMI_DESIGN", "PT.THEME.AI_INFRASTRUCTURE", "ENABLER"),
        ("PT.IND.ENTERPRISE_APPLICATION_SOFTWARE", "PT.THEME.GENERATIVE_AI", "PRODUCER"),
        ("PT.IND.IT_SERVICES_CONSULTING", "PT.THEME.CLOUD", "OPERATOR"),
        ("PT.IND.INDUSTRIAL_AUTOMATION", "PT.THEME.ROBOTICS", "PRODUCER"),
        ("PT.IND.AUTOMOBILE_MANUFACTURING", "PT.THEME.AUTONOMOUS_DRIVING", "ADOPTER"),
        ("PT.IND.AUTO_PARTS", "PT.THEME.ELECTRIC_VEHICLES", "ENABLER"),
            ("PT.IND.SEMI_EQUIPMENT_MATERIALS", "PT.THEME.QUANTUM", "ENABLER"),
        ("PT.IND.AEROSPACE_DEFENSE", "PT.THEME.COMMERCIAL_SPACE", "PRODUCER"),
        ("PT.IND.RENEWABLE_ENERGY_OPERATIONS", "PT.THEME.ENERGY_TRANSITION", "OPERATOR"),
        ("PT.IND.PHARMACEUTICALS", "PT.THEME.GLP_1", "PRODUCER"),
        ("PT.IND.CYBERSECURITY_SOFTWARE", "PT.THEME.CYBERSECURITY", "PRODUCER"),
        ("PT.IND.DIGITAL_ASSET_FINANCE_FINTECH", "PT.THEME.DIGITAL_ASSETS", "OPERATOR"),
        ("PT.IND.AEROSPACE_DEFENSE", "PT.THEME.DEFENSE_MODERNIZATION", "PRODUCER"),
        ("PT.IND.DATA_CENTER_REIT", "PT.THEME.DATA_CENTER_EXPANSION", "OPERATOR"),
    ]:
        _assert_edge(edges, source, target, "THEME_EXPOSURE", role)


def test_network_is_sorted_and_ai_is_a_theme_not_an_industry() -> None:
    """Catches non-deterministic output or reclassification of AI as an industry."""
    nodes, edges = load_tag_network(TAXONOMY_DIR)
    repeated_nodes, repeated_edges = load_tag_network(TAXONOMY_DIR)

    assert nodes.equals(repeated_nodes) and edges.equals(repeated_edges)
    assert nodes.equals(nodes.sort_values("Code").reset_index(drop=True))
    assert edges.equals(edges.sort_values("EdgeID").reset_index(drop=True))
    assert "PT.IND.AI" not in set(nodes["Code"])
    assert "PT.THEME.AI_INFRASTRUCTURE" in set(nodes["Code"])


@pytest.mark.parametrize(
    ("mutate", "error"),
    [
        (
            lambda themes, chains, relations: relations.write_text(
                relations.read_text(encoding="utf-8").replace(
                    "target: PT.THEME.AI_INFRASTRUCTURE", "target: PT.THEME.UNKNOWN", 1
                ), encoding="utf-8"
            ),
            "dangling endpoint",
        ),
        (
            lambda themes, chains, relations: relations.write_text(
                relations.read_text(encoding="utf-8")
                + "\n  - id: REL.MUTATION.WRONG_PARENT\n    source: PT.IND.OIL_GAS_INTEGRATED\n    target: PT.SEC.IT\n    relationship_type: PARENT_SECTOR\n    confidence: 1.0\n    status: structural\n    basis: mutation\n    rationale: Wrong canonical sector mutation.\n",
                encoding="utf-8",
            ),
            "parent sector",
        ),
        (
            lambda themes, chains, relations: relations.write_text(
                relations.read_text(encoding="utf-8").replace(
                    "source: PT.IND.OIL_GAS_INTEGRATED", "source: PT.IND.OIL_GAS_E_P", 1
                ), encoding="utf-8"
            ),
            "missing non-parent",
        ),
        (
            lambda themes, chains, relations: relations.write_text(
                relations.read_text(encoding="utf-8").replace(
                        "id: REL.IND.PT.IND.OIL_GAS_INTEGRATED.PARTICIPATES.HYDROCARBON_VALUE", "id: REL.IND.PT.IND.OIL_GAS_E_P.PARTICIPATES.UPSTREAM_SUPPLY", 1
                ), encoding="utf-8"
            ),
            "duplicate edge",
        ),
        (
            lambda themes, chains, relations: relations.write_text(
                relations.read_text(encoding="utf-8").replace("role: ENABLER", "role: INVALID", 1), encoding="utf-8"
            ),
            "invalid role",
        ),
        (
            lambda themes, chains, relations: relations.write_text(
                relations.read_text(encoding="utf-8")
                + "\n  - id: REL.MUTATION.SEMANTIC_DUPLICATE\n    source: PT.IND.SEMI_DESIGN\n    target: PT.THEME.AI_INFRASTRUCTURE\n    relationship_type: THEME_EXPOSURE\n    role: ENABLER\n    confidence: 1.0\n    status: structural\n    basis: mutation\n    rationale: Semantic duplicate mutation.\n",
                encoding="utf-8",
            ),
            "duplicate semantic edge",
        ),
        (
            lambda themes, chains, relations: relations.write_text(
                relations.read_text(encoding="utf-8").replace("confidence: 0.9", "confidence: true", 1), encoding="utf-8"
            ),
            "confidence",
        ),
        (
            lambda themes, chains, relations: relations.write_text(
                relations.read_text(encoding="utf-8")
                + "\n  - id: REL.MUTATION.SELF_LOOP\n    source: PT.VCS.SEMICONDUCTOR.SEMICONDUCTOR_DESIGN\n    target: PT.VCS.SEMICONDUCTOR.SEMICONDUCTOR_DESIGN\n    relationship_type: UPSTREAM_OF\n    confidence: 1.0\n    status: structural\n    basis: mutation\n    rationale: Self-loop mutation.\n",
                encoding="utf-8",
            ),
            "self-loop",
        ),
    ],
)
def test_network_rejects_edge_mutations(tmp_path: Path, mutate, error: str) -> None:
    """Catches malformed reviewed-edge records and their ontology consequences."""
    with pytest.raises(TagNetworkValidationError, match=error):
        _load_mutated(tmp_path, mutate)


def test_network_rejects_namespaces_unused_stages_cycles_and_malformed_yaml(tmp_path: Path) -> None:
    """Catches invented namespaces, unreachable declared stages, cycles, and parser leakage."""
    themes, chains, relationships = _network_paths(tmp_path)
    themes.write_text(
        themes.read_text(encoding="utf-8").replace("PT.THEME.AI_INFRASTRUCTURE", "NOT_NAMESPACED_AI"),
        encoding="utf-8",
    )
    relationships.write_text(
        relationships.read_text(encoding="utf-8").replace("PT.THEME.AI_INFRASTRUCTURE", "NOT_NAMESPACED_AI"),
        encoding="utf-8",
    )
    with pytest.raises(TagNetworkValidationError, match="namespace"):
        load_tag_network(TAXONOMY_DIR, themes, chains, relationships)

    themes, chains, relationships = _network_paths(tmp_path)
    chains.write_text(
        chains.read_text(encoding="utf-8")
        + "\n  - code: PT.VC.MUTATION\n    name_en: Mutation chain\n    name_cn: 变更链条\n    definition: Mutation chain.\n    stages:\n      - code: PT.VCS.MUTATION.UNUSED\n        name_en: Unused stage\n        name_cn: 未使用阶段\n        definition: Unused mutation stage.\n",
        encoding="utf-8",
    )
    with pytest.raises(TagNetworkValidationError, match="unused value-chain stage"):
        load_tag_network(TAXONOMY_DIR, themes, chains, relationships)

    themes, chains, relationships = _network_paths(tmp_path)
    relationships.write_text(
        relationships.read_text(encoding="utf-8")
        + "\n  - id: REL.MUTATION.CYCLE\n    source: PT.VCS.SEMICONDUCTOR.AI_COMPUTE\n    target: PT.VCS.SEMICONDUCTOR.CHIP_DESIGN\n    relationship_type: UPSTREAM_OF\n    confidence: 0.7\n    status: candidate\n    basis: mutation\n    rationale: Cycle mutation.\n",
        encoding="utf-8",
    )
    with pytest.raises(TagNetworkValidationError, match="cycle"):
        load_tag_network(TAXONOMY_DIR, themes, chains, relationships)

    relationships.write_text("edges: [unterminated", encoding="utf-8")
    with pytest.raises(TagNetworkValidationError, match="invalid YAML"):
        load_tag_network(TAXONOMY_DIR, themes, chains, relationships)


def test_network_rejects_schema_identifier_and_chain_nesting_mutations(tmp_path: Path) -> None:
    """Catches silent YAML-schema drift and malformed controlled identifiers."""
    themes, chains, relationships = _network_paths(tmp_path)
    relationships.write_text(
        relationships.read_text(encoding="utf-8") + "\nversion: 1.0.0\n",
        encoding="utf-8",
    )
    with pytest.raises(TagNetworkValidationError, match="duplicate YAML key"):
        load_tag_network(TAXONOMY_DIR, themes, chains, relationships)

    themes, chains, relationships = _network_paths(tmp_path)
    relationships.write_text(
        relationships.read_text(encoding="utf-8") + "\n? [a, b]\n: value\n",
        encoding="utf-8",
    )
    with pytest.raises(TagNetworkValidationError, match="YAML key"):
        load_tag_network(TAXONOMY_DIR, themes, chains, relationships)

    themes, chains, relationships = _network_paths(tmp_path)
    relationships.write_text(
        relationships.read_text(encoding="utf-8").replace(
            "    source: PT.IND.OIL_GAS_E_P",
            "    ? [a, b]\n    : value\n    source: PT.IND.OIL_GAS_E_P",
            1,
        ),
        encoding="utf-8",
    )
    with pytest.raises(TagNetworkValidationError, match="YAML key"):
        load_tag_network(TAXONOMY_DIR, themes, chains, relationships)

    themes, chains, relationships = _network_paths(tmp_path)
    relationships.write_text(
        relationships.read_text(encoding="utf-8").replace(
            "    source: PT.IND.OIL_GAS_E_P",
            "    source: PT.IND.OIL_GAS_E_P\n    source: PT.IND.OIL_GAS_E_P",
            1,
        ),
        encoding="utf-8",
    )
    with pytest.raises(TagNetworkValidationError, match="duplicate YAML key"):
        load_tag_network(TAXONOMY_DIR, themes, chains, relationships)

    themes, chains, relationships = _network_paths(tmp_path)
    relationships.write_text(
        relationships.read_text(encoding="utf-8") + "\nunexpected_top_level: true\n",
        encoding="utf-8",
    )
    with pytest.raises(TagNetworkValidationError, match="schema"):
        load_tag_network(TAXONOMY_DIR, themes, chains, relationships)

    themes, chains, relationships = _network_paths(tmp_path)
    relationships.write_text(
        relationships.read_text(encoding="utf-8")
        + "\n  - id: invalid edge id\n    source: PT.IND.OIL_GAS_E_P\n    target: PT.VCS.ENERGY.UPSTREAM_SUPPLY\n    relationship_type: PARTICIPATES_IN\n    confidence: 0.7\n    status: candidate\n    basis: mutation\n    rationale: Invalid ID mutation.\n",
        encoding="utf-8",
    )
    with pytest.raises(TagNetworkValidationError, match="EdgeID"):
        load_tag_network(TAXONOMY_DIR, themes, chains, relationships)

    themes, chains, relationships = _network_paths(tmp_path)
    chains.write_text(
        chains.read_text(encoding="utf-8").replace(
            "PT.VCS.ENERGY.UPSTREAM_SUPPLY", "PT.VCS.MATERIALS.UPSTREAM_SUPPLY", 1
        ),
        encoding="utf-8",
    )
    with pytest.raises(TagNetworkValidationError, match="containing value chain"):
        load_tag_network(TAXONOMY_DIR, themes, chains, relationships)
