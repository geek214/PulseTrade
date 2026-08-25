from pathlib import Path

import pytest

from pulsestock.taxonomy import (
    TaxonomyValidationError,
    industry_lookup,
    load_industry_taxonomy,
)


DUPLICATE_CODE_YAML = """
version: 1.0.0
sectors:
  - code: PT.SEC.ENERGY
    name_en: Energy
    name_cn: 能源
    industries:
      - code: PT.IND.DUPLICATE
        name_cn: 示例行业一
        definition: Receives revenue from the first example activity.
        status: active
      - code: PT.IND.DUPLICATE
        name_cn: 示例行业二
        definition: Receives revenue from the second example activity.
        status: active
"""


def test_taxonomy_has_unique_codes_and_exactly_eleven_sectors() -> None:
    """Catches missing candidate industries, duplicate identifiers, or invalid statuses."""
    frame = load_industry_taxonomy(Path("data/taxonomy/industry_taxonomy.yaml"))

    assert frame["SectorCode"].nunique() == 11
    assert frame["IndustryCode"].is_unique
    assert len(frame) == 118
    assert set(frame["Status"]) == {"reserve"}


def test_taxonomy_rejects_duplicate_industry_code(tmp_path: Path) -> None:
    """Catches a validator regression that accepts permanent code reuse."""
    path = tmp_path / "taxonomy.yaml"
    path.write_text(
        Path("data/taxonomy/industry_taxonomy.yaml")
        .read_text(encoding="utf-8")
        .replace("PT.IND.OIL_GAS_E_P", "PT.IND.OIL_GAS_INTEGRATED", 1),
        encoding="utf-8",
    )

    with pytest.raises(TaxonomyValidationError, match="duplicate industry code"):
        load_industry_taxonomy(path)


def test_industry_lookup_is_keyed_by_industry_code() -> None:
    """Catches lookup output that cannot retrieve the row by its permanent code."""
    frame = load_industry_taxonomy(Path("data/taxonomy/industry_taxonomy.yaml"))

    lookup = industry_lookup(frame)

    assert lookup["PT.IND.SEMI_DESIGN"] == {
        "TaxonomyVersion": "1.0.0",
        "SectorCode": "PT.SEC.IT",
        "SectorEN": "Information Technology",
        "SectorCN": "信息技术",
        "IndustryCode": "PT.IND.SEMI_DESIGN",
        "IndustryCN": "无晶圆芯片设计",
        "Definition": "Receives principal revenue from designing semiconductor products without owning wafer fabrication facilities.",
        "Status": "reserve",
    }


def test_taxonomy_rejects_count_preserving_sector_substitution(tmp_path: Path) -> None:
    """Catches replacement of a permanent sector code with a unique impostor."""
    path = tmp_path / "taxonomy.yaml"
    path.write_text(
        Path("data/taxonomy/industry_taxonomy.yaml")
        .read_text(encoding="utf-8")
        .replace("PT.SEC.ENERGY", "PT.SEC.ENERGY_REPLACED", 1),
        encoding="utf-8",
    )

    with pytest.raises(TaxonomyValidationError, match="canonical sector codes"):
        load_industry_taxonomy(path)


def test_taxonomy_rejects_empty_impostor_sector_declaration(tmp_path: Path) -> None:
    """Catches an empty extra sector that would otherwise disappear during flattening."""
    path = tmp_path / "taxonomy.yaml"
    path.write_text(
        Path("data/taxonomy/industry_taxonomy.yaml").read_text(encoding="utf-8")
        + """
  - code: PT.SEC.IMPOSTOR
    name_en: Impostor
    name_cn: 冒充板块
    industries: []
""",
        encoding="utf-8",
    )

    with pytest.raises(TaxonomyValidationError, match="declared sector"):
        load_industry_taxonomy(path)


def test_taxonomy_rejects_duplicate_declared_sector_code(tmp_path: Path) -> None:
    """Catches a duplicate declared sector even when the flattened rows remain valid."""
    path = tmp_path / "taxonomy.yaml"
    path.write_text(
        Path("data/taxonomy/industry_taxonomy.yaml").read_text(encoding="utf-8")
        + """
  - code: PT.SEC.ENERGY
    name_en: Duplicate Energy
    name_cn: 重复能源
    industries: []
""",
        encoding="utf-8",
    )

    with pytest.raises(TaxonomyValidationError, match="duplicate declared sector code"):
        load_industry_taxonomy(path)


def test_taxonomy_rejects_count_preserving_industry_substitution(tmp_path: Path) -> None:
    """Catches replacement of a canonical industry code/name pair with a unique impostor."""
    path = tmp_path / "taxonomy.yaml"
    path.write_text(
        Path("data/taxonomy/industry_taxonomy.yaml")
        .read_text(encoding="utf-8")
        .replace("PT.IND.OIL_GAS_INTEGRATED", "PT.IND.OIL_GAS_REPLACED", 1),
        encoding="utf-8",
    )

    with pytest.raises(
        TaxonomyValidationError, match="canonical industry code/name bindings"
    ):
        load_industry_taxonomy(path)


def test_taxonomy_rejects_count_preserving_industry_name_substitution(
    tmp_path: Path,
) -> None:
    """Catches a changed display binding even when every industry code is retained."""
    path = tmp_path / "taxonomy.yaml"
    path.write_text(
        Path("data/taxonomy/industry_taxonomy.yaml")
        .read_text(encoding="utf-8")
        .replace("name_cn: 综合石油天然气", "name_cn: 替换后的行业名称", 1),
        encoding="utf-8",
    )

    with pytest.raises(
        TaxonomyValidationError, match="canonical industry code/name bindings"
    ):
        load_industry_taxonomy(path)


def test_taxonomy_rejects_malformed_yaml(tmp_path: Path) -> None:
    """Catches parser exceptions leaking through the taxonomy validation boundary."""
    path = tmp_path / "taxonomy.yaml"
    path.write_text("sectors: [unterminated", encoding="utf-8")

    with pytest.raises(TaxonomyValidationError, match="invalid YAML"):
        load_industry_taxonomy(path)
