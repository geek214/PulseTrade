from __future__ import annotations

from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest

from pulsestock.binance_stocks import normalise_exchange_info
import pulsestock.stock_catalog as stock_catalog
from pulsestock.stock_catalog import (
    build_binance_us_stock_catalog,
    build_stock_tag_edges,
    normalise_nasdaq_stock_screener,
    tag_stock_catalog,
)


OBSERVED_AT = datetime(2026, 8, 16, 9, tzinfo=timezone.utc)


def _sec_payload():
    return {
        "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
        "1": {"cik_str": 1158114, "ticker": "AAOI", "title": "Applied Optoelectronics, Inc."},
    }


def _bilingual_names():
    return pd.DataFrame(
        [
            {
                "Symbol": "AAPL",
                "CIK": "0000320193",
                "NameEN": "Apple Inc.",
                "NameCN": "苹果公司",
                "NameCNStatus": "public_verified",
                "NameCNSourceUri": "https://www.wikidata.org/wiki/Q312",
                "NameCNConfidence": 0.90,
                "NameCNObservedAtUtc": "2026-08-16T09:00:00+00:00",
            },
            {
                "Symbol": "AAOI",
                "CIK": "0001158114",
                "NameEN": "Applied Optoelectronics, Inc.",
                "NameCN": "应用光电公司",
                "NameCNStatus": "public_verified",
                "NameCNSourceUri": "https://www.wikidata.org/wiki/Q123",
                "NameCNConfidence": 0.90,
                "NameCNObservedAtUtc": "2026-08-16T09:00:00+00:00",
            },
        ]
    )


def _ontology_nodes():
    return pd.DataFrame(
        [
            {"Code": "PT.SEC.IT", "NodeType": "SECTOR", "LabelEN": "Information Technology", "LabelCN": "信息技术", "Definition": "Technology companies."},
            {"Code": "PT.IND.CONSUMER_ELECTRONICS", "NodeType": "INDUSTRY", "LabelEN": "Consumer Electronics", "LabelCN": "消费电子", "Definition": "Consumer electronic device producers."},
            {"Code": "PT.IND.SEMI_DESIGN", "NodeType": "INDUSTRY", "LabelEN": "Semiconductor Design", "LabelCN": "半导体设计", "Definition": "Semiconductor design companies."},
            {"Code": "PT.THEME.EDGE_AI", "NodeType": "THEME", "LabelEN": "Edge AI", "LabelCN": "边缘人工智能", "Definition": "Edge artificial intelligence exposure."},
        ]
    )


def _binance_payload():
    return {
        "data": {
            "tz": "UTC",
            "syms": [
                {"s": "AAPL", "ac": "EQ_AAPL", "tr": "BUY_SELL", "os": True, "fr": True, "fe": True, "es": True, "ss": "0.000000001", "mnn": "5"},
                {"s": "AAOI", "ac": "EQ_AAOI", "tr": "BUY_SELL", "os": True, "fr": True, "fe": True, "es": True, "ss": "0.000000001", "mnn": "5"},
                {"s": "AACB", "ac": "EQ_AACB", "tr": "BUY_SELL", "os": True, "fr": False, "fe": False, "es": True, "ss": "0.000000001", "mnn": "5"},
                {"s": "AACIW", "ac": "EQ_AACIW", "tr": "BUY_SELL", "os": True, "fr": False, "fe": False, "es": True, "ss": "0.000000001", "mnn": "5"},
                {"s": "AAL", "ac": "EQ_AAL", "tr": "BUY_SELL", "os": False, "fr": True, "fe": True, "es": True, "ss": "0.000000001", "mnn": "5"},
                {"s": "AAAU", "ac": "EQ_AAAU", "tr": "BUY_SELL", "os": True, "fr": True, "fe": True, "es": True, "ss": "0.000000001", "mnn": "5"},
            ],
        }
    }


def _nasdaq_payload():
    return {
        "data": {
            "rows": [
                {"symbol": "AAPL", "name": "Apple Inc. Common Stock", "country": "United States", "sector": "Technology", "industry": "Computer Manufacturing", "marketCap": "4500000000000", "url": "/market-activity/stocks/aapl"},
                {"symbol": "AAOI", "name": "Applied Optoelectronics Inc. Common Stock", "country": "United States", "sector": "Technology", "industry": "Semiconductors", "marketCap": "12000000000", "url": "/market-activity/stocks/aaoi"},
                {"symbol": "AACB", "name": "Artius II Acquisition Inc. Class A Ordinary Shares", "country": "United States", "sector": "Finance", "industry": "Blank Checks", "marketCap": "0", "url": "/market-activity/stocks/aacb"},
                {"symbol": "AACIW", "name": "Armada Acquisition Corp. III Warrant", "country": "United States", "sector": "Finance", "industry": "Blank Checks", "marketCap": "0", "url": "/market-activity/stocks/aaciw"},
                {"symbol": "AAL", "name": "American Airlines Group Inc. Common Stock", "country": "United States", "sector": "Consumer Discretionary", "industry": "Air Freight/Delivery Services", "marketCap": "9000000000", "url": "/market-activity/stocks/aal"},
            ]
        }
    }


def test_catalog_keeps_only_binance_buyable_operating_equities():
    """Fails if ETFs, warrants, SPACs, or unsupported symbols leak into the company pool."""
    binance = normalise_exchange_info(_binance_payload(), OBSERVED_AT)
    nasdaq = normalise_nasdaq_stock_screener(_nasdaq_payload(), OBSERVED_AT)

    catalog, exclusions = build_binance_us_stock_catalog(binance, nasdaq)

    assert list(catalog["Symbol"]) == ["AAOI", "AAPL"]
    reasons = dict(zip(exclusions["Symbol"], exclusions["ExclusionReason"]))
    assert reasons == {
        "AAAU": "NOT_IN_NASDAQ_STOCK_SCREENER",
        "AACB": "BLANK_CHECK_COMPANY",
        "AACIW": "NON_OPERATING_SECURITY:WARRANT",
        "AAL": "BINANCE_ORDER_UNSUPPORTED",
    }


def test_tags_record_direct_and_ambiguous_industry_evidence_differently():
    """Fails if a generic Nasdaq label is silently promoted to a precise industry fact."""
    binance = normalise_exchange_info(_binance_payload(), OBSERVED_AT)
    nasdaq = normalise_nasdaq_stock_screener(_nasdaq_payload(), OBSERVED_AT)
    catalog, _ = build_binance_us_stock_catalog(binance, nasdaq)

    tags = tag_stock_catalog(catalog, taxonomy_version="1.0.0", observed_at=OBSERVED_AT)
    aapl = tags.loc[tags["Symbol"].eq("AAPL")].iloc[0]
    aaoi = tags.loc[tags["Symbol"].eq("AAOI")].iloc[0]

    assert aapl["SectorCode"] == "PT.SEC.IT"
    assert aapl["IndustryCode"] == "PT.IND.CONSUMER_ELECTRONICS"
    assert aapl["TagStatus"] == "accepted"
    assert not bool(aapl["NeedsReview"])
    assert aaoi["SectorCode"] == "PT.SEC.IT"
    assert aaoi["IndustryCode"] == "PT.IND.SEMI_DESIGN"
    assert aaoi["TagStatus"] == "candidate"
    assert bool(aaoi["NeedsReview"])
    assert "subtype" in aaoi["ReviewReason"].lower()


def test_unresolved_nasdaq_distribution_label_remains_a_reviewable_candidate():
    """Fails if a current Nasdaq label is left untagged or silently treated as precise."""
    catalog = pd.DataFrame(
        [
            {
                "Symbol": "INGM",
                "Name": "Ingram Micro Holding Corporation Common Stock",
                "NasdaqSector": "Technology",
                "NasdaqIndustry": "Retail: Computer Software & Peripheral Equipment",
            }
        ]
    )

    row = tag_stock_catalog(catalog, "1.0.0", OBSERVED_AT).iloc[0]

    assert row["SectorCode"] == "PT.SEC.IT"
    assert row["IndustryCode"] == "PT.IND.IT_SERVICES_CONSULTING"
    assert row["TagStatus"] == "candidate"
    assert bool(row["NeedsReview"])


def test_sector_conflict_cannot_be_silently_accepted():
    """Fails if a source-sector disagreement is hidden behind a precise canonical tag."""
    catalog = pd.DataFrame(
        [
            {
                "Symbol": "CHEM",
                "Name": "Example Chemical Common Stock",
                "NasdaqSector": "Industrials",
                "NasdaqIndustry": "Major Chemicals",
            }
        ]
    )

    row = tag_stock_catalog(catalog, "1.0.0", OBSERVED_AT).iloc[0]

    assert row["SectorCode"] == "PT.SEC.MATERIALS"
    assert row["IndustryCode"] == "PT.IND.CHEMICALS"
    assert row["TagStatus"] == "candidate"
    assert row["TagConfidence"] == 0.75
    assert bool(row["NeedsReview"])
    assert "sector" in row["ReviewReason"].lower()


def test_eligible_issuer_override_wins_over_generic_exchange_industry():
    """Fails if audited issuer evidence loses to a generic Nasdaq software label."""
    catalog = pd.DataFrame(
        [
            {
                "Symbol": "GOOGL",
                "Name": "Alphabet Inc. Class A Common Stock",
                "IssuerId": "CIK:0001652044",
                "NasdaqSector": "Technology",
                "NasdaqIndustry": "Computer Software: Prepackaged Software",
            }
        ]
    )
    overrides = {
        "issuers": {
            "CIK:0001652044": {
                "industry_code": "PT.IND.DIGITAL_PLATFORMS_ONLINE_ADVERTISING",
                "confidence": 0.95,
                "status": "active",
                "source_type": "reviewed_override",
                "source_uri": "https://www.sec.gov/example/alphabet-10k.htm",
                "known_at": "2026-02-04T21:56:03Z",
                "effective_from": "2025-12-31T00:00:00Z",
            }
        }
    }

    generic = stock_catalog.tag_stock_catalog(catalog, "1.0.0", OBSERVED_AT).iloc[0]
    assert generic["TagStatus"] == "candidate"
    assert bool(generic["NeedsReview"])

    row = stock_catalog.tag_stock_catalog(
        catalog,
        "1.0.0",
        OBSERVED_AT,
        issuer_overrides=overrides,
    ).iloc[0]

    assert row["SectorCode"] == "PT.SEC.COMMUNICATION_SERVICES"
    assert row["IndustryCode"] == "PT.IND.DIGITAL_PLATFORMS_ONLINE_ADVERTISING"
    assert row["TagStatus"] == "accepted"
    assert row["TagConfidence"] == 0.95
    assert row["TagSourceType"] == "reviewed_override"
    assert not bool(row["NeedsReview"])


def test_stock_tag_edges_include_sector_industry_and_indirect_theme_exposure():
    """Fails if per-stock tags cannot connect into the reviewed tag network."""
    tags = pd.DataFrame(
        [
            {
                "Symbol": "AAPL",
                "SectorCode": "PT.SEC.IT",
                "IndustryCode": "PT.IND.CONSUMER_ELECTRONICS",
                "TagConfidence": 0.90,
                "TagStatus": "accepted",
            }
        ]
    )
    ontology_edges = pd.DataFrame(
        [
            {
                "Source": "PT.IND.CONSUMER_ELECTRONICS",
                "Target": "PT.THEME.EDGE_AI",
                "RelationshipType": "THEME_EXPOSURE",
                "Confidence": 0.90,
                "Status": "structural",
            }
        ]
    )
    edges = build_stock_tag_edges(tags, ontology_edges)

    assert edges[["Source", "Target", "RelationshipType", "DirectOrInferred"]].to_dict("records") == [
        {"Source": "STOCK:AAPL", "Target": "PT.SEC.IT", "RelationshipType": "PRIMARY_SECTOR", "DirectOrInferred": "direct"},
        {"Source": "STOCK:AAPL", "Target": "PT.IND.CONSUMER_ELECTRONICS", "RelationshipType": "PRIMARY_INDUSTRY", "DirectOrInferred": "direct"},
        {"Source": "STOCK:AAPL", "Target": "PT.THEME.EDGE_AI", "RelationshipType": "THEME_EXPOSURE", "DirectOrInferred": "inferred"},
    ]


def test_empty_edge_labels_preserve_target_label_schema():
    """Fails if an empty emitted edge artifact drops its target-label columns."""
    edges = stock_catalog._attach_edge_target_labels(
        pd.DataFrame(columns=stock_catalog.EDGE_COLUMNS), {}
    )

    assert len(edges) == 0
    assert {"TargetLabelEN", "TargetLabelCN"} <= set(edges.columns)


def test_artifacts_attach_bilingual_names_and_canonical_tag_labels():
    """Fails if model artifacts lose user-visible bilingual or canonical labels."""
    ontology_edges = pd.DataFrame(
        [
            {
                "Source": "PT.IND.CONSUMER_ELECTRONICS",
                "Target": "PT.THEME.EDGE_AI",
                "RelationshipType": "THEME_EXPOSURE",
                "Confidence": 0.90,
                "Status": "structural",
            }
        ]
    )

    artifacts = stock_catalog.build_stock_catalog_artifacts(
        _binance_payload(),
        _nasdaq_payload(),
        _sec_payload(),
        ontology_edges,
        ontology_nodes=_ontology_nodes(),
        bilingual_names=_bilingual_names(),
        taxonomy_version="1.0.0",
        observed_at=OBSERVED_AT,
    )

    assert {"NameEN", "NameCN", "NameCNStatus", "NameCNSourceUri", "NameCNConfidence"} <= set(artifacts["stock_pool"].columns)
    assert {"NameEN", "NameCN", "SectorLabelEN", "SectorLabelCN", "IndustryLabelEN", "IndustryLabelCN"} <= set(artifacts["stock_tags"].columns)
    assert artifacts["stock_pool"].set_index("Symbol").loc["AAPL", "Name"] == "Apple Inc. Common Stock"
    assert artifacts["stock_tags"].set_index("Symbol").loc["AAPL", "SectorLabelCN"] == "信息技术"
    assert artifacts["stock_tag_edges"][["TargetLabelEN", "TargetLabelCN"]].notna().all().all()


def test_artifacts_without_bilingual_names_preserve_legacy_name_fallback():
    """The optional bilingual input must not break legacy callers or invent a name."""
    artifacts = stock_catalog.build_stock_catalog_artifacts(
        _binance_payload(),
        _nasdaq_payload(),
        _sec_payload(),
        pd.DataFrame(),
        ontology_nodes=_ontology_nodes(),
        bilingual_names=None,
        taxonomy_version="1.0.0",
        observed_at=OBSERVED_AT,
    )

    pool = artifacts["stock_pool"].set_index("Symbol")
    assert pool.loc["AAPL", [
        "Name",
        "NameEN",
        "NameCN",
        "NameCNStatus",
        "NameCNSourceUri",
        "NameCNConfidence",
    ]].to_dict() == {
        "Name": "Apple Inc. Common Stock",
        "NameEN": "Apple Inc. Common Stock",
        "NameCN": "",
        "NameCNStatus": "unresolved",
        "NameCNSourceUri": None,
        "NameCNConfidence": None,
    }

    tags = artifacts["stock_tags"].set_index("Symbol")
    assert tags.loc["AAPL", ["NameEN", "NameCN", "NameCNStatus"]].to_dict() == {
        "NameEN": "Apple Inc. Common Stock",
        "NameCN": "",
        "NameCNStatus": "unresolved",
    }


def test_artifacts_reject_duplicate_bilingual_name_symbols():
    """Fails if ambiguous name rows can silently select one spelling for a stock."""
    duplicate_names = pd.concat([_bilingual_names(), _bilingual_names().iloc[[0]]], ignore_index=True)

    with pytest.raises(ValueError, match="duplicate bilingual name Symbol"):
        stock_catalog.build_stock_catalog_artifacts(
            _binance_payload(),
            _nasdaq_payload(),
            _sec_payload(),
            pd.DataFrame(),
            ontology_nodes=_ontology_nodes(),
            bilingual_names=duplicate_names,
            taxonomy_version="1.0.0",
            observed_at=OBSERVED_AT,
        )


def test_artifacts_reject_unresolved_bilingual_names():
    """Fails if a supplied bilingual table leaves a stock without either display name."""
    incomplete_names = _bilingual_names()
    incomplete_names.loc[incomplete_names["Symbol"].eq("AAOI"), "NameCN"] = ""

    with pytest.raises(ValueError, match="missing NameEN or NameCN"):
        stock_catalog.build_stock_catalog_artifacts(
            _binance_payload(),
            _nasdaq_payload(),
            _sec_payload(),
            pd.DataFrame(),
            ontology_nodes=_ontology_nodes(),
            bilingual_names=incomplete_names,
            taxonomy_version="1.0.0",
            observed_at=OBSERVED_AT,
        )


def test_artifacts_reject_unknown_edge_target_label():
    """Fails if an edge target lacking a canonical node label reaches model output."""
    unknown_target_edges = pd.DataFrame(
        [
            {
                "Source": "PT.IND.CONSUMER_ELECTRONICS",
                "Target": "PT.THEME.UNKNOWN",
                "RelationshipType": "THEME_EXPOSURE",
                "Confidence": 0.90,
                "Status": "structural",
            }
        ]
    )

    with pytest.raises(ValueError, match="unknown ontology target"):
        stock_catalog.build_stock_catalog_artifacts(
            _binance_payload(),
            _nasdaq_payload(),
            _sec_payload(),
            unknown_target_edges,
            ontology_nodes=_ontology_nodes(),
            bilingual_names=_bilingual_names(),
            taxonomy_version="1.0.0",
            observed_at=OBSERVED_AT,
        )


@pytest.mark.parametrize(
    ("nodes", "message"),
    [
        (
            pd.concat([_ontology_nodes(), _ontology_nodes().iloc[[0]]], ignore_index=True),
            "duplicate ontology Code",
        ),
        (
            _ontology_nodes().assign(
                LabelCN=lambda frame: frame["LabelCN"].mask(
                    frame["Code"].eq("PT.SEC.IT"), ""
                )
            ),
            "missing ontology label for sector code",
        ),
    ],
)
def test_artifacts_reject_ambiguous_or_unlabeled_canonical_nodes(nodes, message):
    """Fails if canonical labels can be selected ambiguously or displayed incomplete."""
    with pytest.raises(ValueError, match=message):
        stock_catalog.build_stock_catalog_artifacts(
            _binance_payload(),
            _nasdaq_payload(),
            _sec_payload(),
            pd.DataFrame(),
            ontology_nodes=nodes,
            bilingual_names=_bilingual_names(),
            taxonomy_version="1.0.0",
            observed_at=OBSERVED_AT,
        )


def test_artifacts_use_unclassified_labels_for_pending_classification():
    """Fails if a pending classification fabricates or borrows a canonical display label."""
    pending_binance = _binance_payload()
    pending_binance["data"]["syms"] = [pending_binance["data"]["syms"][0]]
    pending_nasdaq = _nasdaq_payload()
    pending_nasdaq["data"]["rows"] = [pending_nasdaq["data"]["rows"][0]]
    pending_nasdaq["data"]["rows"][0]["industry"] = "Unmapped Industry"
    pending_names = _bilingual_names().loc[lambda frame: frame["Symbol"].eq("AAPL")]

    artifacts = stock_catalog.build_stock_catalog_artifacts(
        pending_binance,
        pending_nasdaq,
        {"0": _sec_payload()["0"]},
        pd.DataFrame(),
        ontology_nodes=_ontology_nodes(),
        bilingual_names=pending_names,
        taxonomy_version="1.0.0",
        observed_at=OBSERVED_AT,
    )

    row = artifacts["stock_tags"].iloc[0]
    assert row[["SectorCode", "IndustryCode", "TagStatus", "NeedsReview", "ReviewReason"]].to_dict() == {
        "SectorCode": "PT.SEC.IT",
        "IndustryCode": "",
        "TagStatus": "pending",
        "NeedsReview": True,
        "ReviewReason": "Nasdaq industry is blank or has no audited canonical mapping.",
    }
    assert row[["SectorLabelEN", "SectorLabelCN", "IndustryLabelEN", "IndustryLabelCN"]].to_dict() == {
        "SectorLabelEN": "Unclassified",
        "SectorLabelCN": "待分类",
        "IndustryLabelEN": "Unclassified",
        "IndustryLabelCN": "待分类",
    }


def test_artifacts_attach_sec_identity_and_publish_model_ready_files(tmp_path):
    """Fails if the completed run omits stable identity, review, or graph artifacts."""
    sec_payload = {
        "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
        "1": {"cik_str": 1158114, "ticker": "AAOI", "title": "Applied Optoelectronics, Inc."},
    }
    ontology_edges = pd.DataFrame(
        [
            {
                "Source": "PT.IND.CONSUMER_ELECTRONICS",
                "Target": "PT.THEME.EDGE_AI",
                "RelationshipType": "THEME_EXPOSURE",
                "Confidence": 0.90,
                "Status": "structural",
            }
        ]
    )
    ontology_nodes = _ontology_nodes()

    artifacts = stock_catalog.build_stock_catalog_artifacts(
        _binance_payload(),
        _nasdaq_payload(),
        sec_payload,
        ontology_edges,
        ontology_nodes=ontology_nodes,
        taxonomy_version="1.0.0",
        observed_at=OBSERVED_AT,
    )
    # ``NA`` is a valid ticker, but pandas treats the bare CSV token as a
    # missing value by default.  The canonical machine artifact must preserve
    # it without requiring consumer-specific CSV options.
    artifacts["exclusions"] = pd.concat(
        [
            artifacts["exclusions"],
            artifacts["exclusions"].iloc[[0]].assign(Symbol="NA"),
        ],
        ignore_index=True,
    )

    assert artifacts["stock_pool"][["Symbol", "CIK", "IdentityStatus"]].to_dict("records") == [
        {"Symbol": "AAOI", "CIK": "0001158114", "IdentityStatus": "SEC_VERIFIED"},
        {"Symbol": "AAPL", "CIK": "0000320193", "IdentityStatus": "SEC_VERIFIED"},
    ]
    assert list(artifacts["review_queue"]["Symbol"]) == ["AAOI"]

    paths = stock_catalog.write_stock_catalog_artifacts(
        tmp_path,
        artifacts,
        _binance_payload(),
        _nasdaq_payload(),
        OBSERVED_AT,
    )

    assert paths["stock_pool_csv"] == tmp_path / "data/stocks/binance_us_stock_pool.csv"
    assert paths["stock_tags_parquet"].exists()
    assert paths["stock_tag_edges_parquet"].exists()
    assert paths["tag_ontology_nodes_parquet"].exists()
    assert paths["tag_ontology_edges_parquet"].exists()
    assert paths["exclusions_parquet"].exists()
    assert paths["review_queue_parquet"].exists()
    assert paths["review_queue_csv"].exists()
    assert paths["manifest_json"].exists()
    assert paths["binance_raw"].exists()
    assert paths["nasdaq_raw"].exists()
    assert len(pd.read_csv(paths["stock_pool_csv"])) == 2
    assert "NA" in set(pd.read_parquet(paths["exclusions_parquet"])["Symbol"])

    manifest = json.loads(paths["manifest_json"].read_text(encoding="utf-8"))
    assert manifest["canonical_artifacts"]["exclusions"] == "binance_us_stock_exclusions.parquet"
    assert manifest["canonical_artifacts"]["review_queue"] == "binance_us_stock_review_queue.parquet"
    assert manifest["csv_read_options"] == {"keep_default_na": False}
    assert "name_sources" not in manifest


def test_writer_records_bilingual_name_snapshot_hash_and_exact_status_counts(tmp_path):
    """Fails if a materialized name source cannot be audited from the manifest."""
    names = _bilingual_names()
    names.loc[names["Symbol"].eq("AAPL"), ["NameCNStatus", "NameCNConfidence"]] = [
        "binance_official",
        1.0,
    ]
    names.loc[names["Symbol"].eq("AAOI"), ["NameCNStatus", "NameCNConfidence"]] = [
        "candidate_translation",
        0.55,
    ]
    names.loc[names["Symbol"].eq("AAOI"), "NameCNSourceUri"] = (
        "https://translate.googleapis.com/translate_a/single"
    )
    artifacts = stock_catalog.build_stock_catalog_artifacts(
        _binance_payload(),
        _nasdaq_payload(),
        _sec_payload(),
        pd.DataFrame(),
        ontology_nodes=_ontology_nodes(),
        bilingual_names=names,
        taxonomy_version="1.0.0",
        observed_at=OBSERVED_AT,
    )

    paths = stock_catalog.write_stock_catalog_artifacts(
        tmp_path,
        artifacts,
        _binance_payload(),
        _nasdaq_payload(),
        OBSERVED_AT,
        name_source_metadata={
            "snapshot": "data/research/public/company_names_zh/20260816T090000Z.parquet",
            "sha256": "ab" * 32,
        },
    )

    manifest = json.loads(paths["manifest_json"].read_text(encoding="utf-8"))
    assert manifest["name_sources"] == {
        "snapshot": "data/research/public/company_names_zh/20260816T090000Z.parquet",
        "sha256": "ab" * 32,
        "counts": {
            "binance_official": 1,
            "public_verified": 0,
            "candidate_translation": 1,
        },
    }


def test_materializer_rejects_partial_names_before_any_stock_publication(tmp_path):
    """Fails if an unresolved Chinese name can overwrite a complete stock release."""
    try:
        from scripts.materialize_bilingual_stock_catalog import publish_complete_catalog
    except ModuleNotFoundError:
        pytest.fail("bilingual stock materializer is missing")

    manifest_path = tmp_path / "data/stocks/binance_us_stock_manifest.json"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_bytes(b'{"release":"complete"}')
    incomplete_names = _bilingual_names()
    incomplete_names.loc[incomplete_names["Symbol"].eq("AAOI"), "NameCN"] = ""
    snapshot_path = (
        tmp_path
        / "data/research/public/company_names_zh/20260816T090000Z.parquet"
    )

    with pytest.raises(ValueError, match="incomplete bilingual name materialization"):
        publish_complete_catalog(
            tmp_path,
            bilingual_names=incomplete_names,
            expected_symbols={"AAPL", "AAOI"},
            name_snapshot_path=snapshot_path,
            artifacts={},
            binance_payload={},
            nasdaq_payload={},
            observed_at=OBSERVED_AT,
        )

    assert manifest_path.read_bytes() == b'{"release":"complete"}'
    assert not snapshot_path.exists()


def test_materializer_reuses_name_cache_and_fetches_only_unresolved_sources(tmp_path):
    """Fails if resumability re-queries resolved issuers or loses exact source results."""
    try:
        from scripts.materialize_bilingual_stock_catalog import materialize_bilingual_names
    except ImportError:
        pytest.fail("materialize_bilingual_names is missing")

    class Response:
        status_code = 200
        text = "response text"

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

    class Session:
        def __init__(self):
            self.calls = []
            self.responses = [
                Response({"results": {"bindings": []}}),
                Response([[["\u7279\u65af\u62c9", "Tesla, Inc.", None, None, 1]], None, "en"]),
                Response([[['No Name Inc.', 'No Name Inc.', None, None, 1]], None, 'en']),
            ]

        def get(self, url, **kwargs):
            self.calls.append((url, kwargs))
            return self.responses.pop(0)

    cache_dir = tmp_path / "data/research/public/company_names_zh"
    cache_dir.mkdir(parents=True)
    pd.DataFrame(
        [
            {
                "Symbol": "MSFT",
                "CIK": "0000789019",
                "NameEN": "Microsoft Corporation",
                "NameCN": "\u5fae\u8f6f\u516c\u53f8",
                "NameCNStatus": "public_verified",
                "NameCNSourceUri": "https://www.wikidata.org/entity/Q2283",
                "NameCNConfidence": 0.90,
                "NameCNObservedAtUtc": "2026-08-15T09:00:00+00:00",
            }
        ]
    ).to_parquet(cache_dir / "20260815T090000Z.parquet", index=False)
    stock_pool = pd.DataFrame(
        [
            {"Symbol": "AAPL", "CIK": "0000320193", "Name": "Apple Inc."},
            {"Symbol": "MSFT", "CIK": "0000789019", "Name": "Microsoft Corporation"},
            {"Symbol": "TSLA", "CIK": "0001318605", "Name": "Tesla, Inc."},
            {"Symbol": "NONE", "CIK": "", "Name": "No Name Inc."},
        ]
    )
    overrides = pd.DataFrame(
        [
            {
                "Symbol": "AAPL",
                "CIK": "0000320193",
                "NameCN": "\u82f9\u679c",
                "NameCNSourceUri": "https://www.binance.com/zh-CN/stocks/EQ_AAPL",
                "NameCNObservedAtUtc": "2026-08-16T09:00:00+00:00",
            }
        ]
    )
    session = Session()

    actual = materialize_bilingual_names(
        stock_pool,
        overrides,
        cache_dir,
        session,
        observed_at=OBSERVED_AT,
        retrieved_at=datetime(2026, 8, 16, 10, 5, 6, 123456, tzinfo=timezone.utc),
    )

    assert actual[["Symbol", "NameCNStatus", "NameCN"]].to_dict("records") == [
        {"Symbol": "AAPL", "NameCNStatus": "binance_official", "NameCN": "\u82f9\u679c"},
        {"Symbol": "MSFT", "NameCNStatus": "public_verified", "NameCN": "\u5fae\u8f6f\u516c\u53f8"},
        {"Symbol": "TSLA", "NameCNStatus": "candidate_translation", "NameCN": "\u7279\u65af\u62c9"},
        {"Symbol": "NONE", "NameCNStatus": "unresolved", "NameCN": None},
    ]
    assert len(session.calls) == 3
    wikidata_query = session.calls[0][1]["params"]["query"]
    assert '"0001318605"' in wikidata_query
    assert '"0000320193"' not in wikidata_query
    assert '"0000789019"' not in wikidata_query
    assert session.calls[1][1]["params"]["q"] == "Tesla, Inc."
    assert session.calls[2][1]["params"]["q"] == "No Name Inc."

    wikidata_archive = cache_dir / "raw/wikidata/20260816T100506123456Z.json.gz"
    translation_archive = cache_dir / "raw/translations/20260816T100506123456Z.json.gz"
    with gzip.open(wikidata_archive, "rt", encoding="utf-8") as handle:
        assert json.load(handle) == {"results": {"bindings": []}}
    with gzip.open(translation_archive, "rt", encoding="utf-8") as handle:
        assert json.load(handle) == {"Tesla, Inc.": "\u7279\u65af\u62c9"}


def test_manifest_selected_name_snapshot_alone_replays_without_network(tmp_path):
    """Fails if resume depends on a legacy root-level name Parquet."""
    from scripts.materialize_bilingual_stock_catalog import materialize_bilingual_names

    cache_dir = tmp_path / "data/research/public/company_names_zh"
    snapshot = cache_dir / "snapshots/canonical.parquet"
    snapshot.parent.mkdir(parents=True)
    names = _bilingual_names().loc[lambda frame: frame["Symbol"].eq("AAPL")]
    names.to_parquet(snapshot, index=False)
    manifest_path = tmp_path / "data/stocks/binance_us_stock_manifest.json"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text(
        json.dumps(
            {
                "name_sources": {
                    "snapshot": snapshot.relative_to(tmp_path).as_posix(),
                    "sha256": hashlib.sha256(snapshot.read_bytes()).hexdigest(),
                }
            }
        ),
        encoding="utf-8",
    )

    class NoNetworkSession:
        def get(self, url, **kwargs):
            raise AssertionError("canonical snapshot should satisfy offline resume")

    actual = materialize_bilingual_names(
        pd.DataFrame(
            [{"Symbol": "AAPL", "CIK": "0000320193", "Name": "Apple Inc.", "IssuerName": "Apple Inc."}]
        ),
        pd.DataFrame(),
        cache_dir,
        NoNetworkSession(),
        observed_at=OBSERVED_AT,
        active_manifest_path=manifest_path,
    )

    assert actual.loc[0, "NameCN"] == names.iloc[0]["NameCN"]
    assert actual.loc[0, "NameCNStatus"] == "public_verified"


def test_manifest_selected_name_snapshot_hash_mismatch_fails_closed(tmp_path):
    """Fails if a canonical snapshot is consumed without its manifest hash check."""
    from scripts.materialize_bilingual_stock_catalog import materialize_bilingual_names

    cache_dir = tmp_path / "data/research/public/company_names_zh"
    snapshot = cache_dir / "snapshots/canonical.parquet"
    snapshot.parent.mkdir(parents=True)
    _bilingual_names().iloc[[0]].to_parquet(snapshot, index=False)
    manifest_path = tmp_path / "data/stocks/binance_us_stock_manifest.json"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text(
        json.dumps(
            {
                "name_sources": {
                    "snapshot": snapshot.relative_to(tmp_path).as_posix(),
                    "sha256": "00" * 32,
                }
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="name snapshot hash mismatch"):
        materialize_bilingual_names(
            pd.DataFrame(
                [{"Symbol": "AAPL", "CIK": "0000320193", "Name": "Apple Inc.", "IssuerName": "Apple Inc."}]
            ),
            pd.DataFrame(),
            cache_dir,
            object(),
            observed_at=OBSERVED_AT,
            active_manifest_path=manifest_path,
        )


def test_raw_public_entities_override_rewritten_prior_public_identity(tmp_path):
    """Fails if a prior security NameEN disguises a predecessor Wikidata entity."""
    from scripts.materialize_bilingual_stock_catalog import materialize_bilingual_names

    cache_dir = tmp_path / "company_names_zh"
    cache_dir.mkdir(parents=True)
    pd.DataFrame(
        [
            {
                "Symbol": "CUR",
                "CIK": "0000000001",
                "NameEN": "Current Holdings Common Stock",
                "NameCN": "\u65e7\u5b9e\u4f53",
                "NameCNStatus": "public_verified",
                "NameCNSourceUri": "https://www.wikidata.org/entity/QOLD",
                "NameCNConfidence": 0.9,
                "NameCNObservedAtUtc": "2026-08-15T00:00:00+00:00",
            }
        ]
    ).to_parquet(cache_dir / "20260815T000000Z.parquet", index=False)
    raw_path = cache_dir / "raw/wikidata/20260816T000000Z.json.gz"
    raw_path.parent.mkdir(parents=True)
    with gzip.open(raw_path, "wt", encoding="utf-8") as handle:
        json.dump(
            {
                "results": {
                    "bindings": [
                        {
                            "item": {"value": "https://www.wikidata.org/entity/QOLD"},
                            "cik": {"value": "1"},
                            "labelEn": {"value": "Old Industries"},
                            "labelZhHans": {"value": "\u65e7\u5b9e\u4f53"},
                        },
                        {
                            "item": {"value": "https://www.wikidata.org/entity/QCUR"},
                            "cik": {"value": "1"},
                            "labelEn": {"value": "Current Holdings"},
                            "labelZhHans": {"value": "\u5f53\u524d\u5b9e\u4f53"},
                        },
                    ]
                }
            },
            handle,
        )

    class NoNetworkSession:
        def get(self, url, **kwargs):
            raise AssertionError("raw public candidates should resolve this issuer")

    actual = materialize_bilingual_names(
        pd.DataFrame(
            [
                {
                    "Symbol": "CUR",
                    "CIK": "0000000001",
                    "Name": "Current Holdings Common Stock",
                    "IssuerName": "Current Holdings, Inc.",
                }
            ]
        ),
        pd.DataFrame(),
        cache_dir,
        NoNetworkSession(),
        observed_at=OBSERVED_AT,
    )

    assert actual.loc[0, "NameCN"] == "\u5f53\u524d\u5b9e\u4f53"
    assert actual.loc[0, "NameCNSourceUri"] == "https://www.wikidata.org/entity/QCUR"


def test_cached_non_ads_company_query_never_aliases_to_stock_name(tmp_path):
    """Fails if offline cache lookup bypasses the non-ADS fallback prohibition."""
    from scripts.materialize_bilingual_stock_catalog import materialize_bilingual_names

    cache_dir = tmp_path / "company_names_zh"
    archive = cache_dir / "raw/translations/20260815T090000Z.json.gz"
    archive.parent.mkdir(parents=True)
    with gzip.open(archive, "wt", encoding="utf-8") as handle:
        json.dump({"Acme company": "\u9519\u8bef\u516c\u53f8"}, handle)

    class Response:
        status_code = 200

        def json(self):
            return [[['Acme', 'Acme', None, None, 1]], None, 'en']

    class Session:
        def __init__(self):
            self.calls = []

        def get(self, url, **kwargs):
            self.calls.append((url, kwargs))
            return Response()

    session = Session()
    actual = materialize_bilingual_names(
        pd.DataFrame([{"Symbol": "ACME", "CIK": "", "Name": "Acme"}]),
        pd.DataFrame(),
        cache_dir,
        session,
        observed_at=OBSERVED_AT,
        retrieved_at=datetime(2026, 8, 16, 10, tzinfo=timezone.utc),
    )

    assert actual.loc[0, "NameCNStatus"] == "unresolved"
    assert [call[1]["params"]["q"] for call in session.calls] == ["Acme"]


def test_cached_ads_fallback_without_primary_echo_evidence_is_ignored(tmp_path):
    """Fails if a fallback-shaped cache key alone is treated as provenance evidence."""
    from scripts.materialize_bilingual_stock_catalog import materialize_bilingual_names

    cache_dir = tmp_path / "company_names_zh"
    archive = cache_dir / "raw/translations/20260815T090000Z.json.gz"
    archive.parent.mkdir(parents=True)
    with gzip.open(archive, "wt", encoding="utf-8") as handle:
        json.dump({"Issuer company": "\u9519\u8bef\u516c\u53f8"}, handle)

    class Response:
        status_code = 200

        def json(self):
            return [[['\u53d1\u884c\u4eba\u516c\u53f8', 'Issuer ADS', None, None, 1]], None, 'en']

    class Session:
        def __init__(self):
            self.calls = []

        def get(self, url, **kwargs):
            self.calls.append((url, kwargs))
            return Response()

    session = Session()
    actual = materialize_bilingual_names(
        pd.DataFrame([{"Symbol": "ISS", "CIK": "", "Name": "Issuer ADS"}]),
        pd.DataFrame(),
        cache_dir,
        session,
        observed_at=OBSERVED_AT,
        retrieved_at=datetime(2026, 8, 16, 10, tzinfo=timezone.utc),
    )

    assert actual.loc[0, "NameCN"] == "\u53d1\u884c\u4eba\u516c\u53f8"
    assert [call[1]["params"]["q"] for call in session.calls] == ["Issuer ADS"]


def test_ads_primary_translation_is_archived_under_the_primary_query(tmp_path):
    """Fails if every successful ADS translation is mislabeled as fallback output."""
    from scripts.materialize_bilingual_stock_catalog import materialize_bilingual_names

    class Response:
        status_code = 200

        def json(self):
            return [[['\u53d1\u884c\u4eba\u516c\u53f8', 'Issuer ADS', None, None, 1]], None, 'en']

    class Session:
        def get(self, url, **kwargs):
            return Response()

    cache_dir = tmp_path / "company_names_zh"
    materialize_bilingual_names(
        pd.DataFrame([{"Symbol": "ISS", "CIK": "", "Name": "Issuer ADS"}]),
        pd.DataFrame(),
        cache_dir,
        Session(),
        observed_at=OBSERVED_AT,
        retrieved_at=datetime(2026, 8, 16, 10, tzinfo=timezone.utc),
    )

    archive = cache_dir / "raw/translations/20260816T100000Z.json.gz"
    with gzip.open(archive, "rt", encoding="utf-8") as handle:
        assert json.load(handle) == {"Issuer ADS": "\u53d1\u884c\u4eba\u516c\u53f8"}


def test_cached_ads_fallback_with_primary_echo_evidence_replays_offline(tmp_path):
    """Preserves evidence-backed ADS fallback replay without a network request."""
    from scripts.materialize_bilingual_stock_catalog import materialize_bilingual_names

    class Response:
        status_code = 200

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

    class OnlineSession:
        def __init__(self):
            self.responses = [
                Response([[['Issuer ADS', 'Issuer ADS', None, None, 1]], None, 'en']),
                Response([[['\u53d1\u884c\u4eba\u516c\u53f8', 'Issuer company', None, None, 1]], None, 'en']),
            ]

        def get(self, url, **kwargs):
            return self.responses.pop(0)

    class OfflineSession:
        def get(self, url, **kwargs):
            raise AssertionError("evidence-backed fallback should replay offline")

    stock_pool = pd.DataFrame(
        [{"Symbol": "ISS", "CIK": "", "Name": "Issuer ADS"}]
    )
    cache_dir = tmp_path / "company_names_zh"
    online = materialize_bilingual_names(
        stock_pool,
        pd.DataFrame(),
        cache_dir,
        OnlineSession(),
        observed_at=OBSERVED_AT,
        retrieved_at=datetime(2026, 8, 16, 10, tzinfo=timezone.utc),
    )
    replayed = materialize_bilingual_names(
        stock_pool,
        pd.DataFrame(),
        cache_dir,
        OfflineSession(),
        observed_at=OBSERVED_AT,
        retrieved_at=datetime(2026, 8, 17, 10, tzinfo=timezone.utc),
    )

    assert replayed.to_dict("records") == online.to_dict("records")


def test_materializer_main_builds_from_immutable_inputs_and_publishes_complete_outputs(tmp_path):
    """Fails if the CLI cannot turn point-in-time inputs into one auditable release."""
    try:
        from scripts.materialize_bilingual_stock_catalog import main
    except ImportError:
        pytest.fail("materializer main is missing")

    inputs = {
        "data/binance/stocks/raw/exchange_info/20260816T095142Z.json.gz": _binance_payload(),
        "data/nasdaq/stocks/raw/screener/20260816T095142Z.json.gz": _nasdaq_payload(),
        "data/research/public/sec/ticker_map/history/2026-07-27.json.gz": _sec_payload(),
    }
    for relative_path, payload in inputs.items():
        path = tmp_path / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(path, "wt", encoding="utf-8") as handle:
            json.dump(payload, handle)
    stocks_dir = tmp_path / "data/stocks"
    stocks_dir.mkdir(parents=True, exist_ok=True)
    _ontology_nodes().to_parquet(stocks_dir / "tag_ontology_nodes.parquet", index=False)
    pd.DataFrame(columns=["Source", "Target", "RelationshipType", "Confidence", "Status"]).to_parquet(
        stocks_dir / "tag_ontology_edges.parquet", index=False
    )
    (stocks_dir / "company_name_overrides_zh.yaml").write_text(
        """overrides:
  - Symbol: AAPL
    CIK: \"0000320193\"
    NameCN: \"\u82f9\u679c\"
    NameCNSourceUri: \"https://www.binance.com/zh-CN/stocks/EQ_AAPL\"
    NameCNObservedAtUtc: \"2026-08-16T09:51:42+00:00\"
""",
        encoding="utf-8",
    )
    taxonomy_dir = tmp_path / "data/taxonomy"
    taxonomy_dir.mkdir(parents=True)
    (taxonomy_dir / "issuer_overrides.yaml").write_text(
        "version: 1.0.0\nissuers: {}\n", encoding="utf-8"
    )

    class Response:
        status_code = 200
        text = "response text"

        def json(self):
            return {
                "results": {
                    "bindings": [
                        {
                            "item": {"value": "https://www.wikidata.org/entity/Q123"},
                            "cik": {"value": "1158114"},
                            "labelEn": {"value": "Applied Optoelectronics, Inc."},
                            "labelZhHans": {"value": "\u5e94\u7528\u5149\u7535\u516c\u53f8"},
                        }
                    ]
                }
            }

    class Session:
        def get(self, url, **kwargs):
            return Response()

    paths = main(tmp_path, session=Session(), expected_stock_count=2)

    pool = pd.read_parquet(paths["stock_pool_parquet"])
    assert pool[["Symbol", "NameCNStatus"]].to_dict("records") == [
        {"Symbol": "AAOI", "NameCNStatus": "public_verified"},
        {"Symbol": "AAPL", "NameCNStatus": "binance_official"},
    ]
    manifest = json.loads(paths["manifest_json"].read_text(encoding="utf-8"))
    snapshot = tmp_path / manifest["name_sources"]["snapshot"]
    assert list(pd.read_parquet(snapshot).columns) == list(_bilingual_names().columns)
    assert snapshot.parent == (
        tmp_path / "data/research/public/company_names_zh/snapshots"
    )
    assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == manifest["name_sources"]["sha256"]
    assert manifest["name_sources"]["counts"] == {
        "binance_official": 1,
        "public_verified": 1,
        "candidate_translation": 0,
    }


def _release_artifacts():
    return stock_catalog.build_stock_catalog_artifacts(
        _binance_payload(),
        _nasdaq_payload(),
        _sec_payload(),
        pd.DataFrame(),
        ontology_nodes=_ontology_nodes(),
        bilingual_names=_bilingual_names(),
        taxonomy_version="1.0.0",
        observed_at=OBSERVED_AT,
    )


def _seed_active_release(root: Path):
    old_release = root / "data/stocks/releases/old-release"
    old_release.mkdir(parents=True)
    old_artifacts = {
        "stock_pool": old_release / "binance_us_stock_pool.parquet",
        "stock_tags": old_release / "binance_us_stock_tags.parquet",
    }
    old_artifacts["stock_pool"].write_bytes(b"old pool bytes")
    old_artifacts["stock_tags"].write_bytes(b"old tag bytes")
    old_snapshot = root / "data/research/public/company_names_zh/legacy.parquet"
    old_snapshot.parent.mkdir(parents=True)
    old_snapshot.write_bytes(b"old immutable name snapshot")
    manifest = {
        "release": {
            "id": "old-release",
            "directory": "data/stocks/releases/old-release",
        },
        "canonical_artifacts": {
            key: path.relative_to(root).as_posix()
            for key, path in old_artifacts.items()
        },
        "canonical_artifact_sha256": {
            key: hashlib.sha256(path.read_bytes()).hexdigest()
            for key, path in old_artifacts.items()
        },
        "name_sources": {
            "snapshot": old_snapshot.relative_to(root).as_posix(),
            "sha256": hashlib.sha256(old_snapshot.read_bytes()).hexdigest(),
        },
    }
    manifest_path = root / "data/stocks/binance_us_stock_manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    referenced = [manifest_path, old_snapshot, *old_artifacts.values()]
    return manifest_path, old_snapshot, {
        path: path.read_bytes() for path in referenced
    }


def _publish_valid_release(
    root: Path,
    snapshot_path: Path,
    *,
    sec_source_metadata: dict[str, str] | None = None,
):
    from scripts.materialize_bilingual_stock_catalog import publish_complete_catalog

    return publish_complete_catalog(
        root,
        bilingual_names=_bilingual_names(),
        expected_symbols={"AAPL", "AAOI"},
        name_snapshot_path=snapshot_path,
        artifacts=_release_artifacts(),
        binance_payload=_binance_payload(),
        nasdaq_payload=_nasdaq_payload(),
        observed_at=OBSERVED_AT,
        sec_source_metadata=sec_source_metadata,
    )


def test_sec_provenance_is_recorded_and_changes_release_identity(tmp_path):
    """Fails if immutable SEC identity evidence is absent from release identity."""
    first_root = tmp_path / "first"
    second_root = tmp_path / "second"
    metadata = {
        "uri": "https://www.sec.gov/files/company_tickers.json",
        "snapshot": "data/research/public/sec/ticker_map/history/2026-07-27.json.gz",
        "observed_at_utc": "2026-07-27T00:00:00+00:00",
        "canonical_sha256": "07" * 32,
        "raw_sha256": "86" * 32,
    }

    first = _publish_valid_release(
        first_root,
        first_root / "data/research/public/company_names_zh/current.parquet",
        sec_source_metadata=metadata,
    )
    changed = {**metadata, "raw_sha256": "99" * 32}
    second = _publish_valid_release(
        second_root,
        second_root / "data/research/public/company_names_zh/current.parquet",
        sec_source_metadata=changed,
    )

    manifest = json.loads(first["manifest_json"].read_text(encoding="utf-8"))
    assert manifest["sources"]["sec"] == metadata["uri"]
    assert manifest["source_snapshots"]["sec"] == {
        "path": metadata["snapshot"],
        "observed_at_utc": metadata["observed_at_utc"],
    }
    assert manifest["sha256"]["sec"] == metadata["canonical_sha256"]
    assert manifest["raw_sha256"]["sec"] == metadata["raw_sha256"]
    assert first["release_directory"].name != second["release_directory"].name


def test_staging_failure_preserves_old_active_release_bytes(tmp_path, monkeypatch):
    """Fails if staging can overwrite any file referenced by the old manifest."""
    _, old_snapshot, before = _seed_active_release(tmp_path)
    original = pd.DataFrame.to_parquet
    calls = 0

    def fail_during_staging(frame, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("injected staging failure")
        return original(frame, *args, **kwargs)

    monkeypatch.setattr(pd.DataFrame, "to_parquet", fail_during_staging)

    with pytest.raises(RuntimeError, match="injected staging failure"):
        _publish_valid_release(tmp_path, old_snapshot)

    assert {path: path.read_bytes() for path in before} == before


def test_pre_activation_failure_preserves_old_active_release_bytes(tmp_path, monkeypatch):
    """Fails if an exception before manifest activation mutates the active generation."""
    import scripts.materialize_bilingual_stock_catalog as materializer

    manifest_path, old_snapshot, before = _seed_active_release(tmp_path)
    original = Path.replace

    def fail_active_manifest_replace(source, target):
        if Path(target).resolve() == manifest_path.resolve():
            raise RuntimeError("injected pre-activation failure")
        return original(source, target)

    monkeypatch.setattr(materializer.Path, "replace", fail_active_manifest_replace)

    with pytest.raises(RuntimeError, match="injected pre-activation failure"):
        _publish_valid_release(tmp_path, old_snapshot)

    assert {path: path.read_bytes() for path in before} == before


def test_successful_activation_uses_one_immutable_hashed_release(tmp_path):
    """Fails if the active manifest can resolve to mutable or mixed canonical files."""
    manifest_path, old_snapshot, before = _seed_active_release(tmp_path)

    paths = _publish_valid_release(tmp_path, old_snapshot)

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    canonical_paths = {
        key: tmp_path / relative
        for key, relative in manifest["canonical_artifacts"].items()
    }
    release_directory = tmp_path / manifest["release"]["directory"]
    assert release_directory.parent == tmp_path / "data/stocks/releases"
    assert all(path.parent == release_directory for path in canonical_paths.values())
    assert all(path.exists() for path in canonical_paths.values())
    assert manifest["canonical_artifact_sha256"] == {
        key: hashlib.sha256(path.read_bytes()).hexdigest()
        for key, path in canonical_paths.items()
    }
    snapshot = tmp_path / manifest["name_sources"]["snapshot"]
    assert snapshot != old_snapshot
    assert snapshot.parent == tmp_path / "data/research/public/company_names_zh/snapshots"
    assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == manifest["name_sources"]["sha256"]
    assert old_snapshot.read_bytes() == before[old_snapshot]
    assert paths["manifest_json"] == manifest_path
    assert paths["stock_pool_parquet"] == canonical_paths["stock_pool"]


def test_release_directory_contains_no_staged_writer_manifest(tmp_path):
    """Fails if directory discovery finds an invalid second active-manifest namesake."""
    _, old_snapshot, _ = _seed_active_release(tmp_path)

    paths = _publish_valid_release(tmp_path, old_snapshot)

    assert not (paths["release_directory"] / "binance_us_stock_manifest.json").exists()


def test_cleanup_failure_after_activation_is_reported_as_committed_success(
    tmp_path, monkeypatch
):
    """Fails if best-effort cleanup turns a committed activation into an exception."""
    import scripts.materialize_bilingual_stock_catalog as materializer

    manifest_path, old_snapshot, _ = _seed_active_release(tmp_path)

    def fail_cleanup(path, *args, **kwargs):
        raise OSError(f"injected cleanup failure: {path}")

    monkeypatch.setattr(materializer.shutil, "rmtree", fail_cleanup)

    paths = _publish_valid_release(tmp_path, old_snapshot)

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    release_directory = tmp_path / manifest["release"]["directory"]
    assert paths["manifest_json"] == manifest_path
    assert paths["release_directory"] == release_directory
    assert all(
        hashlib.sha256((tmp_path / relative).read_bytes()).hexdigest()
        == manifest["canonical_artifact_sha256"][key]
        for key, relative in manifest["canonical_artifacts"].items()
    )


def test_future_fetch_archives_exact_raw_envelopes_and_replays_them_offline(tmp_path):
    """Fails if normalization cannot be reproduced from indexed upstream envelopes."""
    from scripts.materialize_bilingual_stock_catalog import materialize_bilingual_names

    wikidata_payload = {
        "head": {"vars": ["item", "cik", "labelZhHans", "labelEn"]},
        "results": {
            "bindings": [
                {
                    "item": {"value": "https://www.wikidata.org/entity/Q2283"},
                    "cik": {"value": "789019"},
                    "labelEn": {"value": "Microsoft Corporation"},
                    "labelZhHans": {"value": "\u5fae\u8f6f\u516c\u53f8"},
                }
            ]
        },
    }
    translation_payload = [
        [["\u827e\u514b\u7c73\u516c\u53f8", "Acme Inc.", None, None, 1]],
        None,
        "en",
    ]

    class Response:
        status_code = 200
        text = "exact response text"

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

    class Session:
        def __init__(self):
            self.responses = [Response(wikidata_payload), Response(translation_payload)]

        def get(self, url, **kwargs):
            return self.responses.pop(0)

    stock_pool = pd.DataFrame(
        [
            {"Symbol": "MSFT", "CIK": "0000789019", "Name": "Microsoft Corporation"},
            {"Symbol": "ACME", "CIK": "", "Name": "Acme Inc."},
        ]
    )
    cache_dir = tmp_path / "data/research/public/company_names_zh"
    retrieved_at = datetime(2026, 8, 16, 10, 5, 6, 123456, tzinfo=timezone.utc)

    actual = materialize_bilingual_names(
        stock_pool,
        pd.DataFrame(),
        cache_dir,
        Session(),
        observed_at=OBSERVED_AT,
        retrieved_at=retrieved_at,
    )

    assert actual["NameCNStatus"].tolist() == [
        "public_verified",
        "candidate_translation",
    ]
    index_path = cache_dir / "raw/index/20260816T100506123456Z.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    assert [entry["source"] for entry in index["entries"]] == [
        "wikidata",
        "translation",
    ]
    expected_payloads = [wikidata_payload, translation_payload]
    for entry, expected_payload in zip(index["entries"], expected_payloads):
        raw_path = cache_dir / entry["raw_path"]
        assert raw_path.is_file()
        assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == entry["sha256"]
        assert entry["http_status"] == 200
        assert entry["json_parsed"] is True
        assert entry["request_url"].startswith("https://")
        assert isinstance(entry["request_params"], dict)
        with gzip.open(raw_path, "rt", encoding="utf-8") as handle:
            envelope = json.load(handle)
        assert envelope["response"]["json"] == expected_payload
        assert envelope["request"] == {
            "url": entry["request_url"],
            "params": entry["request_params"],
        }

    class OfflineSession:
        def get(self, url, **kwargs):
            raise AssertionError("network must not be used during cache replay")

    replayed = materialize_bilingual_names(
        stock_pool,
        pd.DataFrame(),
        cache_dir,
        OfflineSession(),
        observed_at=OBSERVED_AT,
        retrieved_at=datetime(2026, 8, 17, tzinfo=timezone.utc),
    )
    assert replayed.to_dict("records") == actual.to_dict("records")
