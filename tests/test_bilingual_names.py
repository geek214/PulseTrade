from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd
import pytest
import requests

from pulsestock.bilingual_names import (
    fetch_candidate_translations,
    fetch_wikidata_labels,
    normalise_wikidata_labels,
    resolve_bilingual_names,
)


OUTPUT_COLUMNS = [
    "Symbol",
    "CIK",
    "NameEN",
    "NameCN",
    "NameCNStatus",
    "NameCNSourceUri",
    "NameCNConfidence",
    "NameCNObservedAtUtc",
]


def test_normalise_wikidata_labels_uses_chinese_label_and_utc_observation():
    payload = {
        "results": {
            "bindings": [
                {
                    "item": {"value": "http://www.wikidata.org/entity/Q312"},
                    "cik": {"value": "320193"},
                    "itemLabel": {"value": "Apple Inc."},
                    "labelZhHans": {"value": "苹果公司"},
                }
            ]
        }
    }

    actual = normalise_wikidata_labels(
        payload, datetime(2026, 8, 16, 8, 0, tzinfo=timezone.utc)
    )

    assert actual.to_dict("records") == [
        {
            "CIK": "0000320193",
            "NameEN": "Apple Inc.",
            "NameCN": "苹果公司",
            "NameCNStatus": "public_verified",
            "NameCNSourceUri": "https://www.wikidata.org/entity/Q312",
            "NameCNConfidence": 0.90,
            "NameCNObservedAtUtc": "2026-08-16T08:00:00+00:00",
        }
    ]


def test_normalise_wikidata_labels_accepts_the_service_selected_chinese_item_label():
    payload = {
        "results": {
            "bindings": [
                {
                    "item": {"value": "https://www.wikidata.org/entity/Q2283"},
                    "cik": {"value": "789019"},
                    "itemLabel": {"value": "\u5fae\u8f6f"},
                    "labelEn": {"value": "Microsoft Corporation"},
                }
            ]
        }
    }

    actual = normalise_wikidata_labels(
        payload, datetime(2026, 8, 16, 8, 0, tzinfo=timezone.utc)
    )

    assert actual.loc[0, "NameCN"] == "\u5fae\u8f6f"
    assert actual.loc[0, "NameEN"] == "Microsoft Corporation"


def test_resolver_applies_priority_and_rejects_mismatched_or_non_chinese_verified_names():
    stock_pool = pd.DataFrame(
        {
            "Symbol": ["AAPL", "MSFT", "TSLA", "NONE"],
            "CIK": ["0000320193", "0000789019", "0001318605", "0000000001"],
            "Name": ["Apple Inc.", "Microsoft Corporation", "Tesla, Inc.", "No Name Inc."],
        }
    )
    binance_names = pd.DataFrame(
        {
            "Symbol": ["AAPL", "MSFT", "TSLA"],
            "CIK": ["0000320193", "9999999999", "0001318605"],
            "NameCN": ["苹果", "微软", "Tesla"],
            "NameCNSourceUri": ["https://binance.test/aapl", "https://binance.test/msft", "https://binance.test/tsla"],
        }
    )
    public_names = pd.DataFrame(
        {
            "CIK": ["0000789019", "0001318605"],
            "NameEN": ["Microsoft Corporation", "Tesla Incorporated"],
            "NameCN": ["微软公司", "特斯拉"],
            "NameCNSourceUri": ["https://www.wikidata.org/entity/Q2283", "https://www.wikidata.org/entity/Q478214"],
        }
    )
    candidate_names = pd.DataFrame(
        {
            "NameEN": ["Tesla, Inc.", "No Name Inc."],
            "NameCN": ["特斯拉候选译名", "No Name"],
        }
    )

    actual = resolve_bilingual_names(stock_pool, binance_names, public_names, candidate_names)

    assert list(actual.columns) == OUTPUT_COLUMNS
    assert actual.to_dict("records") == [
        {
            "Symbol": "AAPL",
            "CIK": "0000320193",
            "NameEN": "Apple Inc.",
            "NameCN": "苹果",
            "NameCNStatus": "binance_official",
            "NameCNSourceUri": "https://binance.test/aapl",
            "NameCNConfidence": 1.00,
            "NameCNObservedAtUtc": None,
        },
        {
            "Symbol": "MSFT",
            "CIK": "0000789019",
            "NameEN": "Microsoft Corporation",
            "NameCN": "微软公司",
            "NameCNStatus": "public_verified",
            "NameCNSourceUri": "https://www.wikidata.org/entity/Q2283",
            "NameCNConfidence": 0.90,
            "NameCNObservedAtUtc": None,
        },
        {
            "Symbol": "TSLA",
            "CIK": "0001318605",
            "NameEN": "Tesla, Inc.",
            "NameCN": "特斯拉",
            "NameCNStatus": "public_verified",
            "NameCNSourceUri": "https://www.wikidata.org/entity/Q478214",
            "NameCNConfidence": 0.90,
            "NameCNObservedAtUtc": None,
        },
        {
            "Symbol": "NONE",
            "CIK": "0000000001",
            "NameEN": "No Name Inc.",
            "NameCN": None,
            "NameCNStatus": "unresolved",
            "NameCNSourceUri": None,
            "NameCNConfidence": None,
            "NameCNObservedAtUtc": None,
        },
    ]


def test_resolver_uses_matching_cik_for_public_issuer_when_security_name_differs():
    stock_pool = pd.DataFrame(
        {
            "Symbol": ["AAPL"],
            "CIK": ["0000320193"],
            "Name": ["Apple Inc. Common Stock"],
            "IssuerName": ["Apple Inc."],
        }
    )
    public_names = pd.DataFrame(
        {
            "CIK": ["0000320193"],
            "NameEN": ["Apple Inc."],
            "NameCN": ["\u82f9\u679c\u516c\u53f8"],
            "NameCNSourceUri": ["https://www.wikidata.org/entity/Q312"],
        }
    )

    actual = resolve_bilingual_names(
        stock_pool,
        pd.DataFrame(),
        public_names,
        pd.DataFrame(),
    )

    assert actual.loc[0, "NameCN"] == "\u82f9\u679c\u516c\u53f8"
    assert actual.loc[0, "NameCNStatus"] == "public_verified"
    assert actual.loc[0, "NameCNConfidence"] == 0.90


def test_duplicate_cik_public_entities_require_one_current_sec_issuer_match():
    """Fails if duplicate-CIK entities are resolved first-wins or ambiguously."""
    stock_pool = pd.DataFrame(
        [
            {
                "Symbol": "CUR",
                "CIK": "1",
                "Name": "Current Holdings Common Stock",
                "IssuerName": "Current Holdings, Inc.",
            },
            {
                "Symbol": "PAR",
                "CIK": "2",
                "Name": "Parent Group Common Stock",
                "IssuerName": "Parent Group Inc",
            },
            {
                "Symbol": "BLK",
                "CIK": "3",
                "Name": "Blank Current Common Stock",
                "IssuerName": "Blank Current LLC",
            },
            {
                "Symbol": "AMB",
                "CIK": "4",
                "Name": "Ambiguous Common Stock",
                "IssuerName": "Ambiguous Inc.",
            },
            {
                "Symbol": "MISS",
                "CIK": "5",
                "Name": "Missing Match Common Stock",
                "IssuerName": "Missing Match Corp.",
            },
        ]
    )
    public_names = pd.DataFrame(
        [
            {"CIK": "1", "NameEN": "Old Industries", "NameCN": "\u65e7\u5de5\u4e1a", "NameCNSourceUri": "https://www.wikidata.org/entity/QOLD"},
            {"CIK": "1", "NameEN": "Current Holdings", "NameCN": "\u5f53\u524d\u63a7\u80a1", "NameCNSourceUri": "https://www.wikidata.org/entity/QCUR"},
            {"CIK": "1", "NameEN": "Current Holdings", "NameCN": "\u5f53\u524d\u63a7\u80a1", "NameCNSourceUri": "https://www.wikidata.org/entity/QCUR"},
            {"CIK": "2", "NameEN": "Subsidiary Bank", "NameCN": "\u5b50\u516c\u53f8\u94f6\u884c", "NameCNSourceUri": "https://www.wikidata.org/entity/QSUB"},
            {"CIK": "2", "NameEN": "Parent Group", "NameCN": "\u6bcd\u516c\u53f8\u96c6\u56e2", "NameCNSourceUri": "https://www.wikidata.org/entity/QPAR"},
            {"CIK": "3", "NameEN": "", "NameCN": "\u65e7\u7a7a\u767d\u5b9e\u4f53", "NameCNSourceUri": "https://www.wikidata.org/entity/QBLANK"},
            {"CIK": "3", "NameEN": "Blank Current", "NameCN": "\u5f53\u524d\u5b9e\u4f53", "NameCNSourceUri": "https://www.wikidata.org/entity/QBLKCUR"},
            {"CIK": "4", "NameEN": "Ambiguous", "NameCN": "\u6a21\u7cca\u7532", "NameCNSourceUri": "https://www.wikidata.org/entity/QAMB1"},
            {"CIK": "4", "NameEN": "Ambiguous Inc", "NameCN": "\u6a21\u7cca\u4e59", "NameCNSourceUri": "https://www.wikidata.org/entity/QAMB2"},
            {"CIK": "5", "NameEN": "Unrelated One", "NameCN": "\u65e0\u5173\u7532", "NameCNSourceUri": "https://www.wikidata.org/entity/QMISS1"},
            {"CIK": "5", "NameEN": "Unrelated Two", "NameCN": "\u65e0\u5173\u4e59", "NameCNSourceUri": "https://www.wikidata.org/entity/QMISS2"},
        ]
    )
    candidate_names = pd.DataFrame(
        [
            {"NameEN": "Ambiguous Common Stock", "NameCN": "\u6a21\u7cca\u5019\u9009", "NameCNSourceUri": "https://translate.googleapis.com/translate_a/single"},
            {"NameEN": "Missing Match Common Stock", "NameCN": "\u65e0\u5339\u914d\u5019\u9009", "NameCNSourceUri": "https://translate.googleapis.com/translate_a/single"},
        ]
    )

    actual = resolve_bilingual_names(
        stock_pool, pd.DataFrame(), public_names, candidate_names
    ).set_index("Symbol")

    assert actual.loc["CUR", ["NameCN", "NameCNSourceUri"]].tolist() == [
        "\u5f53\u524d\u63a7\u80a1",
        "https://www.wikidata.org/entity/QCUR",
    ]
    assert actual.loc["PAR", ["NameCN", "NameCNSourceUri"]].tolist() == [
        "\u6bcd\u516c\u53f8\u96c6\u56e2",
        "https://www.wikidata.org/entity/QPAR",
    ]
    assert actual.loc["BLK", ["NameCN", "NameCNSourceUri"]].tolist() == [
        "\u5f53\u524d\u5b9e\u4f53",
        "https://www.wikidata.org/entity/QBLKCUR",
    ]
    assert actual.loc["AMB", "NameCNStatus"] == "candidate_translation"
    assert actual.loc["AMB", "NameCN"] == "\u6a21\u7cca\u5019\u9009"
    assert actual.loc["MISS", "NameCNStatus"] == "candidate_translation"
    assert actual.loc["MISS", "NameCN"] == "\u65e0\u5339\u914d\u5019\u9009"


class _Response:
    def __init__(self, status_code: int, payload: object):
        self.status_code = status_code
        self._payload = payload
        self.text = "response text"

    def json(self):
        return self._payload


class _Session:
    def __init__(self, responses: list[_Response]):
        self.responses = list(responses)
        self.calls: list[tuple[str, dict[str, object]]] = []

    def get(self, url: str, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)


def test_wikidata_fetch_batches_ciks_requests_required_labels_and_retries_transient_failures(monkeypatch):
    import pulsestock.bilingual_names as names

    session = _Session(
        [
            _Response(429, {}),
            _Response(503, {}),
            _Response(200, {"results": {"bindings": [{"cik": {"value": "1"}}]}}),
            _Response(200, {"results": {"bindings": [{"cik": {"value": "151"}}]}}),
        ]
    )
    delays: list[float] = []
    monkeypatch.setattr(names.time, "sleep", delays.append)

    actual = fetch_wikidata_labels([f"{index:010d}" for index in range(1, 152)], session)

    assert actual == {
        "results": {"bindings": [{"cik": {"value": "1"}}, {"cik": {"value": "151"}}]}
    }
    assert len(session.calls) == 4
    first_query = session.calls[0][1]["params"]["query"]
    second_batch_query = session.calls[-1][1]["params"]["query"]
    assert '"0000000001"' in first_query and '"0000000150"' in first_query
    assert '"0000000151"' not in first_query and '"0000000151"' in second_batch_query
    assert 'wikibase:language "zh-hans,zh,en"' in first_query
    assert delays == [0.25, 0.5]


def test_candidate_translation_fetches_bounded_batches_and_omits_failed_non_chinese_results(monkeypatch):
    import pulsestock.bilingual_names as names

    session = _Session(
        [
            _Response(200, [[['苹果公司', 'Apple Inc.', None, None, 1]], None, 'en']),
            _Response(500, {}),
            _Response(500, {}),
            _Response(500, {}),
            _Response(500, {}),
        ]
    )
    monkeypatch.setattr(names.time, "sleep", lambda _: None)
    names_to_translate = ["Apple Inc.", "B" * 2_995]

    actual = fetch_candidate_translations(names_to_translate, session)

    assert actual == {"Apple Inc.": "苹果公司"}
    assert len(session.calls) == 5
    assert all(len(call[1]["params"]["q"]) < 3_000 for call in session.calls)


def _ads_fallback(name, session):
    try:
        from scripts.materialize_bilingual_stock_catalog import (
            fetch_candidate_with_ads_fallback,
        )
    except ImportError:
        pytest.fail("strict ADS fallback helper is missing")
    return fetch_candidate_with_ads_fallback(name, session)["translated_text"]


def test_non_ads_translation_miss_never_uses_company_fallback():
    session = _Session(
        [
            _Response(200, [[['No Name Inc.', 'No Name Inc.', None, None, 1]], None, 'en']),
            _Response(200, [[['\u65e0\u540d\u516c\u53f8', 'No Name Inc. company', None, None, 1]], None, 'en']),
        ]
    )

    assert _ads_fallback("No Name Inc.", session) is None
    assert len(session.calls) == 1


@pytest.mark.parametrize("failure_kind", ["network", "http", "parse"])
def test_ads_request_failure_never_uses_company_fallback(failure_kind, monkeypatch):
    import pulsestock.bilingual_names as names

    class ActionSession:
        def __init__(self):
            if failure_kind == "network":
                self.actions = [requests.ConnectionError("offline"), _Response(200, {})]
            elif failure_kind == "http":
                self.actions = [
                    _Response(500, {}),
                    _Response(500, {}),
                    _Response(500, {}),
                    _Response(500, {}),
                    _Response(200, [[['\u57fa\u56e0\u6cf0\u514b\u516c\u53f8', 'Genmab company', None, None, 1]], None, 'en']),
                ]
            else:
                broken = _Response(200, {})
                broken.json = lambda: (_ for _ in ()).throw(ValueError("invalid json"))
                self.actions = [broken, _Response(200, {})]
            self.calls = []

        def get(self, url, **kwargs):
            self.calls.append((url, kwargs))
            action = self.actions.pop(0)
            if isinstance(action, Exception):
                raise action
            return action

    monkeypatch.setattr(names.time, "sleep", lambda _: None)
    session = ActionSession()

    assert _ads_fallback("Genmab A/S ADS", session) is None
    assert len(session.calls) == {"network": 1, "http": 4, "parse": 1}[failure_kind]


def test_ads_successful_input_echo_is_the_only_company_fallback_trigger():
    session = _Session(
        [
            _Response(200, [[['Genmab A/S ADS', 'Genmab A/S ADS', None, None, 1]], None, 'en']),
            _Response(200, [[['Genmab\u516c\u53f8', 'Genmab A/S company', None, None, 1]], None, 'en']),
        ]
    )

    assert _ads_fallback("Genmab A/S ADS", session) == "Genmab\u516c\u53f8"
    assert [call[1]["params"]["q"] for call in session.calls] == [
        "Genmab A/S ADS",
        "Genmab A/S company",
    ]
