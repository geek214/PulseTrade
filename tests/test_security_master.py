from datetime import datetime, timezone

import pandas as pd
import pandas.testing as pdt
import pytest

from pulsestock.security_master import build_security_master, normalise_sec_company_tickers


OBSERVED_AT = datetime(2026, 8, 16, 20, 30, tzinfo=timezone.utc)
SEC_URI = "https://www.sec.gov/files/company_tickers.json"
ISSUER_COLUMNS = ["IssuerId", "CIK", "IssuerName", "ObservedAtUtc", "KnownAtUtc", "SourceUri"]

ALPHABET_SEC_PAYLOAD = {
    "0": {"cik_str": 1652044, "ticker": "GOOG", "title": "Alphabet Inc."},
    "1": {"cik_str": "1652044", "ticker": "GOOGL", "title": "Alphabet Inc."},
    "2": {"cik_str": 1067983, "ticker": "BRK.B", "title": "Berkshire Hathaway Inc."},
}


def _inputs():
    sec_issuers, sec_securities = normalise_sec_company_tickers(ALPHABET_SEC_PAYLOAD, OBSERVED_AT)
    ivv = pd.DataFrame(
        [
            {"Symbol": "GOOG", "Name": "Alphabet ADR Holdings", "Asset Class": "Equity", "Location": "United States", "Exchange": "nasdaq"},
            {"Symbol": "SPY", "Name": "SPDR S&P 500 ETF", "Asset Class": "Equity", "Location": "United States", "Exchange": "arca"},
        ]
    )
    binance = pd.DataFrame(
        [
            {"Symbol": "MYSTERY", "Exchange": "NYSE"},
            {"Symbol": "QQQ", "Exchange": "NASDAQ"},
        ]
    )
    return ivv, sec_issuers, sec_securities, binance


def test_sec_share_classes_keep_distinct_security_ids_and_one_padded_issuer():
    issuers, securities = normalise_sec_company_tickers(ALPHABET_SEC_PAYLOAD, OBSERVED_AT)

    share_classes = securities.loc[securities["Symbol"].isin(["GOOG", "GOOGL"])]
    assert issuers.loc[issuers["CIK"].eq("0001652044"), "IssuerId"].tolist() == ["CIK:0001652044"]
    assert share_classes["IssuerId"].nunique() == 1
    assert share_classes["SecurityId"].tolist() == ["US:UNKNOWN:GOOG", "US:UNKNOWN:GOOGL"]


def test_sec_normalisation_is_order_stable_and_replaces_dot_in_symbol():
    issuers, securities = normalise_sec_company_tickers(ALPHABET_SEC_PAYLOAD, OBSERVED_AT)
    reversed_issuers, reversed_securities = normalise_sec_company_tickers(
        dict(reversed(list(ALPHABET_SEC_PAYLOAD.items()))), OBSERVED_AT
    )

    pdt.assert_frame_equal(issuers, reversed_issuers)
    pdt.assert_frame_equal(securities, reversed_securities)
    assert "BRK-B" in securities["Symbol"].tolist()


def test_contradictory_normalised_ticker_cik_mapping_raises_instead_of_selecting_one():
    payload = {
        "0": {"cik_str": 1, "ticker": "BRK.B", "title": "One"},
        "1": {"cik_str": 2, "ticker": "brk-b", "title": "Two"},
    }

    with pytest.raises(ValueError, match="contradictory.*BRK-B"):
        normalise_sec_company_tickers(payload, OBSERVED_AT)


def test_builder_marks_proven_ivv_equity_common_but_fails_closed_for_binance_only():
    issuers, securities = build_security_master(*_inputs(), OBSERVED_AT)

    goog = securities.loc[securities["Symbol"].eq("GOOG")].iloc[0]
    mystery = securities.loc[securities["Symbol"].eq("MYSTERY")].iloc[0]
    assert goog["SecurityType"] == "COMMON_STOCK"
    assert goog["SecurityTypeConfidence"] == 1.0
    assert goog["IsADR"] is False
    assert mystery["SecurityType"] == "UNKNOWN"
    assert mystery["SecurityTypeConfidence"] == 0.0
    assert pd.isna(mystery["IssuerId"])
    assert pd.isna(mystery["IsADR"])
    assert "MYSTERY" not in issuers["IssuerName"].tolist()


def test_spy_and_qqq_are_benchmark_etfs_not_candidate_common_stocks():
    _, securities = build_security_master(*_inputs(), OBSERVED_AT)

    benchmarks = securities.set_index("Symbol").loc[["SPY", "QQQ"]]
    assert benchmarks["SecurityType"].tolist() == ["ETF", "ETF"]
    assert benchmarks["SecurityTypeConfidence"].tolist() == [1.0, 1.0]
    assert benchmarks["IsBenchmark"].tolist() == [True, True]
    assert benchmarks["IsADR"].tolist() == [False, False]


def test_adr_words_in_company_name_do_not_override_structured_ivv_proof():
    ivv, sec_issuers, sec_securities, binance = _inputs()
    ivv = ivv.loc[ivv["Symbol"].eq("GOOG")].copy()
    ivv.loc[:, "Asset Class"] = "Fund"
    ivv.loc[:, "Name"] = "ADR Common Stock Fund"

    _, securities = build_security_master(ivv, sec_issuers, sec_securities, binance.iloc[0:0], OBSERVED_AT)
    goog = securities.loc[securities["Symbol"].eq("GOOG")].iloc[0]
    assert goog["SecurityType"] == "UNKNOWN"
    assert goog["SecurityTypeConfidence"] == 0.0
    assert pd.isna(goog["IsADR"])


def test_prefiltered_normalized_ivv_and_exchange_evidence_are_handled_deterministically():
    sec_issuers, sec_securities = normalise_sec_company_tickers(ALPHABET_SEC_PAYLOAD, OBSERVED_AT)
    sec_securities.loc[sec_securities["Symbol"].eq("GOOGL"), "Exchange"] = "nasdaq"
    ivv = pd.DataFrame(
        [
            {"UniverseRank": 1, "Symbol": "GOOGL", "Name": "Alphabet", "Sector": "Technology", "Weight": 1.0, "Exchange": pd.NA},
        ]
    )
    binance = pd.DataFrame([{"Symbol": "GOOGL", "Exchange": "NYSE"}])

    _, securities = build_security_master(ivv, sec_issuers, sec_securities, binance, OBSERVED_AT)
    googl = securities.loc[securities["Symbol"].eq("GOOGL")].iloc[0]
    assert googl["SecurityType"] == "COMMON_STOCK"
    assert googl["Exchange"] == "NASDAQ"
    assert googl["SecurityId"] == "US:NASDAQ:GOOGL"


def _acme_sec_inputs():
    return normalise_sec_company_tickers(
        {"0": {"cik_str": 1, "ticker": "ACME", "title": "Acme Inc."}}, OBSERVED_AT
    )


def _acme_ivv(exchange="NASDAQ"):
    return pd.DataFrame(
        [{"Symbol": "ACME", "Asset Class": "Equity", "Location": "United States", "Exchange": exchange}]
    )


def test_builder_rejects_security_issuer_link_missing_from_supplied_issuer_facts():
    _, sec_securities = _acme_sec_inputs()

    with pytest.raises(ValueError, match="IssuerId.*CIK:0000000001"):
        build_security_master(_acme_ivv(), pd.DataFrame(columns=ISSUER_COLUMNS), sec_securities, pd.DataFrame(), OBSERVED_AT)


@pytest.mark.parametrize("source", ["sec", "ivv", "binance"])
@pytest.mark.parametrize("exchanges", [("NYSE", "NASDAQ"), ("NASDAQ", "NYSE")])
def test_conflicting_known_exchange_evidence_for_one_source_raises_in_either_order(source, exchanges):
    sec_issuers, sec_securities = _acme_sec_inputs()
    ivv = _acme_ivv()
    binance = pd.DataFrame()
    if source == "sec":
        sec_securities = pd.DataFrame(
            [{"Symbol": "ACME", "IssuerId": "CIK:0000000001", "Exchange": exchange} for exchange in exchanges]
        )
    elif source == "ivv":
        ivv = pd.concat([_acme_ivv(exchange) for exchange in exchanges], ignore_index=True)
    else:
        binance = pd.DataFrame([{"Symbol": "ACME", "Exchange": exchange} for exchange in exchanges])

    with pytest.raises(ValueError, match="conflicting known exchanges.*ACME"):
        build_security_master(ivv, sec_issuers, sec_securities, binance, OBSERVED_AT)


@pytest.mark.parametrize("source", ["sec", "ivv", "binance"])
@pytest.mark.parametrize("exchanges", [("NASDAQ", "NASDAQ"), ("UNKNOWN", "NASDAQ")])
def test_identical_or_unknown_plus_known_exchange_evidence_is_accepted(source, exchanges):
    sec_issuers, sec_securities = _acme_sec_inputs()
    ivv = _acme_ivv()
    binance = pd.DataFrame()
    if source == "sec":
        sec_securities = pd.DataFrame(
            [{"Symbol": "ACME", "IssuerId": "CIK:0000000001", "Exchange": exchange} for exchange in exchanges]
        )
    elif source == "ivv":
        ivv = pd.concat([_acme_ivv(exchange) for exchange in exchanges], ignore_index=True)
    else:
        binance = pd.DataFrame([{"Symbol": "ACME", "Exchange": exchange} for exchange in exchanges])

    _, securities = build_security_master(ivv, sec_issuers, sec_securities, binance, OBSERVED_AT)
    assert securities.loc[securities["Symbol"].eq("ACME"), "SecurityId"].item() == "US:NASDAQ:ACME"


@pytest.mark.parametrize("issuer_rows", [
    [
        {"IssuerId": "CIK:0000000001", "CIK": "0000000001", "IssuerName": "Alpha", "ObservedAtUtc": OBSERVED_AT, "KnownAtUtc": OBSERVED_AT, "SourceUri": "https://a.example"},
        {"IssuerId": "CIK:0000000001", "CIK": "0000000001", "IssuerName": "Beta", "ObservedAtUtc": OBSERVED_AT, "KnownAtUtc": OBSERVED_AT, "SourceUri": "https://b.example"},
    ],
    [
        {"IssuerId": "CIK:0000000001", "CIK": "0000000001", "IssuerName": "Beta", "ObservedAtUtc": OBSERVED_AT, "KnownAtUtc": OBSERVED_AT, "SourceUri": "https://b.example"},
        {"IssuerId": "CIK:0000000001", "CIK": "0000000001", "IssuerName": "Alpha", "ObservedAtUtc": OBSERVED_AT, "KnownAtUtc": OBSERVED_AT, "SourceUri": "https://a.example"},
    ],
])
def test_conflicting_referenced_issuer_facts_raise_in_either_order(issuer_rows):
    _, sec_securities = _acme_sec_inputs()

    with pytest.raises(ValueError, match="conflicting issuer facts.*CIK:0000000001"):
        build_security_master(_acme_ivv(), pd.DataFrame(issuer_rows), sec_securities, pd.DataFrame(), OBSERVED_AT)


def test_identical_referenced_issuer_duplicates_collapse_and_preserve_referential_integrity():
    sec_issuers, sec_securities = _acme_sec_inputs()
    duplicated_issuers = pd.concat([sec_issuers, sec_issuers], ignore_index=True)

    issuers, securities = build_security_master(_acme_ivv(), duplicated_issuers, sec_securities, pd.DataFrame(), OBSERVED_AT)
    assert issuers["IssuerId"].tolist() == ["CIK:0000000001"]
    assert set(securities["IssuerId"].dropna()).issubset(set(issuers["IssuerId"]))


def test_identical_builder_calls_return_frame_equal_outputs():
    first = build_security_master(*_inputs(), OBSERVED_AT)
    second = build_security_master(*_inputs(), OBSERVED_AT)

    pdt.assert_frame_equal(first[0], second[0])
    pdt.assert_frame_equal(first[1], second[1])


@pytest.mark.parametrize("function", [normalise_sec_company_tickers, build_security_master])
def test_naive_observation_time_is_rejected_before_producing_results(function):
    naive = datetime(2026, 8, 16, 20, 30)
    if function is normalise_sec_company_tickers:
        with pytest.raises(ValueError, match="timezone-aware"):
            function(ALPHABET_SEC_PAYLOAD, naive)
    else:
        with pytest.raises(ValueError, match="timezone-aware"):
            function(*_inputs(), naive)
