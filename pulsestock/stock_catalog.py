"""Binance-listed U.S. operating-equity catalog and model-facing tags."""

from __future__ import annotations

from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
import re
import tempfile
from typing import Any

import pandas as pd

from pulsestock.bilingual_names import OUTPUT_COLUMNS as BILINGUAL_NAME_COLUMNS
from pulsestock.security_master import normalise_sec_company_tickers


NASDAQ_STOCKS_URI = "https://api.nasdaq.com/api/screener/stocks?tableonly=true&download=true"
TAG_SOURCE_URI = "https://api.nasdaq.com/api/screener/stocks"

NASDAQ_COLUMNS = [
    "Symbol",
    "Name",
    "Country",
    "NasdaqSector",
    "NasdaqIndustry",
    "MarketCap",
    "NasdaqUrl",
    "SecurityType",
    "IsOperatingEquity",
    "ExclusionReason",
    "NasdaqObservedAtUtc",
    "NasdaqSourceUri",
]

TAG_COLUMNS = [
    "Symbol",
    "Name",
    "NameEN",
    "NameCN",
    "NameCNStatus",
    "NameCNSourceUri",
    "NameCNConfidence",
    "SectorCode",
    "SectorLabelEN",
    "SectorLabelCN",
    "IndustryCode",
    "IndustryLabelEN",
    "IndustryLabelCN",
    "TagConfidence",
    "TagStatus",
    "TagSourceType",
    "NeedsReview",
    "ReviewReason",
    "SourceSector",
    "SourceIndustry",
    "SourceUri",
    "ObservedAtUtc",
    "TaxonomyVersion",
]

EDGE_COLUMNS = [
    "EdgeId",
    "Source",
    "Target",
    "RelationshipType",
    "DirectOrInferred",
    "Confidence",
    "Status",
    "Basis",
    "TargetLabelEN",
    "TargetLabelCN",
]

_BILINGUAL_DISPLAY_COLUMNS = [
    "NameEN",
    "NameCN",
    "NameCNStatus",
    "NameCNSourceUri",
    "NameCNConfidence",
]
_PENDING_LABELS = {"EN": "Unclassified", "CN": "待分类"}

_SECTOR_MAP = {
    "Basic Materials": "PT.SEC.MATERIALS",
    "Consumer Discretionary": "PT.SEC.CONSUMER_DISCRETIONARY",
    "Consumer Staples": "PT.SEC.CONSUMER_STAPLES",
    "Energy": "PT.SEC.ENERGY",
    "Finance": "PT.SEC.FINANCIALS",
    "Health Care": "PT.SEC.HEALTH_CARE",
    "Industrials": "PT.SEC.INDUSTRIALS",
    "Real Estate": "PT.SEC.REAL_ESTATE",
    "Technology": "PT.SEC.IT",
    "Telecommunications": "PT.SEC.COMMUNICATION_SERVICES",
    "Utilities": "PT.SEC.UTILITIES",
}


def _rules() -> dict[str, tuple[str, str]]:
    groups: dict[tuple[str, str], set[str]] = {
        ("PT.SEC.ENERGY", "PT.IND.OIL_GAS_INTEGRATED"): {"Integrated oil Companies"},
        ("PT.SEC.ENERGY", "PT.IND.OIL_GAS_E_P"): {"Oil & Gas Production"},
        ("PT.SEC.ENERGY", "PT.IND.REFINING_MARKETING"): {"Oil Refining/Marketing"},
        ("PT.SEC.ENERGY", "PT.IND.MIDSTREAM"): {"Oil/Gas Transmission"},
        ("PT.SEC.ENERGY", "PT.IND.OILFIELD_SERVICES"): {"Oilfield Services/Equipment", "Oil and Gas Field Machinery"},
        ("PT.SEC.ENERGY", "PT.IND.COAL_FUELS"): {"Coal Mining"},
        ("PT.SEC.MATERIALS", "PT.IND.CHEMICALS"): {"Major Chemicals", "Specialty Chemicals"},
        ("PT.SEC.MATERIALS", "PT.IND.AGRICULTURAL_CHEMICALS"): {"Agricultural Chemicals"},
        ("PT.SEC.MATERIALS", "PT.IND.COATINGS_SURFACES"): {"Paints/Coatings"},
        ("PT.SEC.MATERIALS", "PT.IND.COPPER_DIVERSIFIED_MINING"): {"Metal Mining", "Other Metals and Minerals", "Aluminum"},
        ("PT.SEC.MATERIALS", "PT.IND.GOLD_PRECIOUS_METALS"): {"Precious Metals"},
        ("PT.SEC.MATERIALS", "PT.IND.STEEL_METAL_FABRICATION"): {"Steel/Iron Ore", "Metal Fabrications"},
        ("PT.SEC.MATERIALS", "PT.IND.CONSTRUCTION_MATERIALS"): {"Mining & Quarrying of Nonmetallic Minerals (No Fuels)", "Building Materials"},
        ("PT.SEC.MATERIALS", "PT.IND.PACKAGING_MATERIALS"): {"Containers/Packaging", "Plastic Products"},
        ("PT.SEC.MATERIALS", "PT.IND.FOREST_PAPER_WOOD"): {"Paper", "Forest Products"},
        ("PT.SEC.INDUSTRIALS", "PT.IND.AEROSPACE_DEFENSE"): {"Aerospace", "Military/Government/Technical", "Ordnance And Accessories"},
        ("PT.SEC.INDUSTRIALS", "PT.IND.MACHINERY"): {"Industrial Machinery/Components", "Construction/Ag Equipment/Trucks", "Fluid Controls", "Tools/Hardware"},
        ("PT.SEC.INDUSTRIALS", "PT.IND.ELECTRICAL_POWER_EQUIPMENT"): {"Electrical Products"},
        ("PT.SEC.INDUSTRIALS", "PT.IND.CONSTRUCTION_ENGINEERING"): {"Engineering & Construction", "Building Products", "Water Sewer Pipeline Comm & Power Line Construction", "General Bldg Contractors - Nonresidential Bldgs"},
        ("PT.SEC.INDUSTRIALS", "PT.IND.INDUSTRIAL_CONGLOMERATES"): {"Miscellaneous manufacturing industries", "Miscellaneous"},
        ("PT.SEC.INDUSTRIALS", "PT.IND.INDUSTRIAL_DISTRIBUTION"): {"Wholesale Distributors", "Rental/Leasing Companies", "Misc Corporate Leasing Services"},
        ("PT.SEC.INDUSTRIALS", "PT.IND.ENVIRONMENTAL_WASTE"): {"Environmental Services", "Pollution Control Equipment"},
        ("PT.SEC.INDUSTRIALS", "PT.IND.RAIL_TRANSPORT"): {"Railroads"},
        ("PT.SEC.INDUSTRIALS", "PT.IND.AIR_TRANSPORT"): {"Air Freight/Delivery Services"},
        ("PT.SEC.INDUSTRIALS", "PT.IND.LOGISTICS_FREIGHT_FORWARDING"): {"Transportation Services", "Trucking Freight/Courier Services", "Integrated Freight & Logistics", "Marine Transportation"},
        ("PT.SEC.INDUSTRIALS", "PT.IND.HR_BPO"): {"Business Services"},
        ("PT.SEC.INDUSTRIALS", "PT.IND.TESTING_PROFESSIONAL_DATA"): {"Professional Services", "Diversified Commercial Services", "Professional and commerical equipment"},
        ("PT.SEC.CONSUMER_DISCRETIONARY", "PT.IND.AUTOMOBILE_MANUFACTURING"): {"Auto Manufacturing", "Motor Vehicles"},
        ("PT.SEC.CONSUMER_DISCRETIONARY", "PT.IND.AUTO_PARTS"): {"Auto Parts:O.E.M."},
        ("PT.SEC.CONSUMER_DISCRETIONARY", "PT.IND.AUTO_RETAIL_AFTERMARKET"): {"Retail-Auto Dealers and Gas Stations", "Automotive Aftermarket", "Auto & Home Supply Stores"},
        ("PT.SEC.CONSUMER_DISCRETIONARY", "PT.IND.HOMEBUILDING_DURABLES"): {"Homebuilding", "Home Furnishings", "Durable Goods"},
        ("PT.SEC.CONSUMER_DISCRETIONARY", "PT.IND.APPAREL_FOOTWEAR_LUXURY"): {"Apparel", "Shoe Manufacturing", "Garments and Clothing", "Textiles"},
        ("PT.SEC.CONSUMER_DISCRETIONARY", "PT.IND.RESTAURANTS"): {"Restaurants"},
        ("PT.SEC.CONSUMER_DISCRETIONARY", "PT.IND.HOTELS_RESORTS"): {"Hotels/Resorts"},
        ("PT.SEC.CONSUMER_DISCRETIONARY", "PT.IND.CRUISES_CASINOS_LEISURE"): {"Services-Misc. Amusement & Recreation", "Recreational Games/Products/Toys"},
        ("PT.SEC.CONSUMER_DISCRETIONARY", "PT.IND.GENERAL_RETAIL"): {"Department/Specialty Retail Stores"},
        ("PT.SEC.CONSUMER_DISCRETIONARY", "PT.IND.HOME_IMPROVEMENT_RETAIL"): {"RETAIL: Building Materials"},
        ("PT.SEC.CONSUMER_DISCRETIONARY", "PT.IND.SPECIALTY_RETAIL"): {"Other Specialty Stores", "Catalog/Specialty Distribution", "Clothing/Shoe/Accessory Stores", "Consumer Electronics/Video Chains"},
        ("PT.SEC.CONSUMER_DISCRETIONARY", "PT.IND.EDUCATION_CONSUMER_SERVICES"): {"Other Consumer Services", "Consumer Specialties"},
        ("PT.SEC.CONSUMER_STAPLES", "PT.IND.AGRICULTURAL_PROCESSING_TRADING"): {"Farming/Seeds/Milling"},
        ("PT.SEC.CONSUMER_STAPLES", "PT.IND.PACKAGED_FOODS"): {"Packaged Foods", "Specialty Foods", "Meat/Poultry/Fish"},
        ("PT.SEC.CONSUMER_STAPLES", "PT.IND.FOOD_DISTRIBUTION_STAPLES_RETAIL"): {"Food Chains", "Food Distributors", "Retail-Drug Stores and Proprietary Stores"},
        ("PT.SEC.CONSUMER_STAPLES", "PT.IND.ALCOHOLIC_BEVERAGES"): {"Beverages (Production/Distribution)"},
        ("PT.SEC.CONSUMER_STAPLES", "PT.IND.HOUSEHOLD_PERSONAL_PRODUCTS"): {"Package Goods/Cosmetics"},
        ("PT.SEC.CONSUMER_STAPLES", "PT.IND.TOBACCO"): {"Tobacco"},
        ("PT.SEC.HEALTH_CARE", "PT.IND.PHARMACEUTICALS"): {"Biotechnology: Pharmaceutical Preparations", "Medicinal Chemicals and Botanical Products", "Other Pharmaceuticals", "Pharmaceuticals and Biotechnology"},
        ("PT.SEC.HEALTH_CARE", "PT.IND.BIOTECHNOLOGY"): {"Biotechnology: Biological Products (No Diagnostic Substances)", "Biotechnology: Commercial Physical & Biological Resarch"},
        ("PT.SEC.HEALTH_CARE", "PT.IND.LIFE_SCIENCE_TOOLS"): {"Biotechnology: Laboratory Analytical Instruments", "Misc Health and Biotechnology Services"},
        ("PT.SEC.HEALTH_CARE", "PT.IND.MEDICAL_DEVICES"): {"Medical/Dental Instruments", "Biotechnology: Electromedical & Electrotherapeutic Apparatus", "Medical Specialities", "Industrial Specialties", "Ophthalmic Goods", "Medical Electronics", "Precision Instruments"},
        ("PT.SEC.HEALTH_CARE", "PT.IND.HEALTH_CARE_FACILITIES_SERVICES"): {"Medical/Nursing Services", "Hospital/Nursing Management"},
        ("PT.SEC.HEALTH_CARE", "PT.IND.MEDICAL_DIAGNOSTICS_LABS"): {"Biotechnology: In Vitro & In Vivo Diagnostic Substances"},
        ("PT.SEC.FINANCIALS", "PT.IND.DIVERSIFIED_BANKS"): {"Commercial Banks", "Banks"},
        ("PT.SEC.FINANCIALS", "PT.IND.REGIONAL_BANKS"): {"Major Banks", "Savings Institutions"},
        ("PT.SEC.FINANCIALS", "PT.IND.BROKERAGE_INVESTMENT_BANKING"): {"Investment Bankers/Brokers/Service"},
        ("PT.SEC.FINANCIALS", "PT.IND.TRADITIONAL_ASSET_MANAGEMENT"): {"Investment Managers", "Finance/Investors Services", "Trusts Except Educational Religious and Charitable"},
        ("PT.SEC.FINANCIALS", "PT.IND.P_C_INSURANCE"): {"Property-Casualty Insurers", "Specialty Insurers"},
        ("PT.SEC.FINANCIALS", "PT.IND.LIFE_HEALTH_REINSURANCE"): {"Life Insurance", "Accident &Health Insurance"},
        ("PT.SEC.FINANCIALS", "PT.IND.CONSUMER_FINANCE"): {"Finance: Consumer Services", "Finance Companies"},
        ("PT.SEC.FINANCIALS", "PT.IND.COMMERCIAL_MORTGAGE_FINANCE"): {"Real Estate"},
        ("PT.SEC.FINANCIALS", "PT.IND.MULTI_SECTOR_HOLDINGS"): {"Multi-Sector Companies", "Diversified Financial Services"},
        ("PT.SEC.IT", "PT.IND.ENTERPRISE_APPLICATION_SOFTWARE"): {"Computer Software: Prepackaged Software", "Computer Software: Programming Data Processing"},
        ("PT.SEC.IT", "PT.IND.IT_SERVICES_CONSULTING"): {"EDP Services"},
        ("PT.SEC.IT", "PT.IND.CONSUMER_ELECTRONICS"): {"Computer Manufacturing", "Consumer Electronics/Appliances"},
        ("PT.SEC.IT", "PT.IND.SERVERS_COMPUTING_EQUIPMENT"): {"Office Equipment/Supplies/Services"},
        ("PT.SEC.IT", "PT.IND.DATA_STORAGE_EQUIPMENT"): {"Computer peripheral equipment"},
        ("PT.SEC.IT", "PT.IND.COMMUNICATION_NETWORK_EQUIPMENT"): {"Telecommunications Equipment", "Radio And Television Broadcasting And Communications Equipment", "Computer Communications Equipment"},
        ("PT.SEC.IT", "PT.IND.OPTICAL_COMPONENTS_EMS"): {"Electronic Components", "Electronics Distribution"},
        ("PT.SEC.COMMUNICATION_SERVICES", "PT.IND.TELECOM_OPERATORS"): {"Cable & Other Pay Television Services"},
        ("PT.SEC.COMMUNICATION_SERVICES", "PT.IND.ADVERTISING_MARKETING_SERVICES"): {"Advertising"},
        ("PT.SEC.COMMUNICATION_SERVICES", "PT.IND.TRADITIONAL_MEDIA"): {"Broadcasting", "Publishing", "Newspapers/Magazines", "Books", "Movies/Entertainment"},
        ("PT.SEC.UTILITIES", "PT.IND.REGULATED_ELECTRICITY"): {"Electric Utilities: Central"},
        ("PT.SEC.UTILITIES", "PT.IND.GAS_WATER_UTILITIES"): {"Natural Gas Distribution", "Water Supply"},
        ("PT.SEC.UTILITIES", "PT.IND.INDEPENDENT_POWER_ENERGY_TRADING"): {"Power Generation"},
        ("PT.SEC.REAL_ESTATE", "PT.IND.SPECIALTY_REIT_REAL_ESTATE_SERVICES"): {"Building operators"},
    }
    result: dict[str, tuple[str, str]] = {}
    for (sector_code, industry_code), labels in groups.items():
        for label in labels:
            prior = result.setdefault(label, (sector_code, industry_code))
            if prior != (sector_code, industry_code):
                raise RuntimeError(f"duplicate Nasdaq industry mapping: {label}")
    return result


_DIRECT_RULES = _rules()
_AMBIGUOUS_RULES = {
    "Semiconductors": (
        "PT.SEC.IT",
        "PT.IND.SEMI_DESIGN",
        "Nasdaq's generic semiconductor label does not identify the design, IDM/memory, foundry/test, or equipment subtype.",
    ),
    "Real Estate Investment Trusts": (
        "PT.SEC.REAL_ESTATE",
        "PT.IND.SPECIALTY_REIT_REAL_ESTATE_SERVICES",
        "Nasdaq's generic REIT label does not identify the property subtype.",
    ),
    "Retail: Computer Software & Peripheral Equipment": (
        "PT.SEC.IT",
        "PT.IND.IT_SERVICES_CONSULTING",
        "The Nasdaq label combines technology distribution, resale, and services and requires issuer-level review.",
    ),
    "Biotechnology: Pharmaceutical Preparations": (
        "PT.SEC.HEALTH_CARE",
        "PT.IND.PHARMACEUTICALS",
        "The Nasdaq label combines biotechnology and pharmaceutical preparation and requires issuer-level review.",
    ),
    "Major Banks": (
        "PT.SEC.FINANCIALS",
        "PT.IND.REGIONAL_BANKS",
        "The Nasdaq major-bank label does not distinguish globally diversified banks from regional banks.",
    ),
    "Catalog/Specialty Distribution": (
        "PT.SEC.CONSUMER_DISCRETIONARY",
        "PT.IND.SPECIALTY_RETAIL",
        "The Nasdaq label does not distinguish internet retail from specialty distribution.",
    ),
    "Air Freight/Delivery Services": (
        "PT.SEC.INDUSTRIALS",
        "PT.IND.AIR_TRANSPORT",
        "The Nasdaq label combines air transport, parcel delivery, and logistics business models.",
    ),
    "Marine Transportation": (
        "PT.SEC.INDUSTRIALS",
        "PT.IND.LOGISTICS_FREIGHT_FORWARDING",
        "PulseTrade has no dedicated marine-transport subtype, so the logistics mapping requires review.",
    ),
    "Computer Software: Prepackaged Software": (
        "PT.SEC.IT",
        "PT.IND.ENTERPRISE_APPLICATION_SOFTWARE",
        "The Nasdaq software label combines enterprise, consumer, platform, infrastructure, and security software.",
    ),
    "Computer Software: Programming Data Processing": (
        "PT.SEC.IT",
        "PT.IND.ENTERPRISE_APPLICATION_SOFTWARE",
        "The Nasdaq programming/data-processing label combines software products and transaction-processing services.",
    ),
}

_OVERRIDE_SECTOR_BY_INDUSTRY = {
    "PT.IND.SEMI_DESIGN": "PT.SEC.IT",
    "PT.IND.CONSUMER_ELECTRONICS": "PT.SEC.IT",
    "PT.IND.DIGITAL_PLATFORMS_ONLINE_ADVERTISING": "PT.SEC.COMMUNICATION_SERVICES",
}


def _utc_timestamp(value: datetime | pd.Timestamp) -> pd.Timestamp:
    timestamp = pd.Timestamp(value)
    if timestamp.tzinfo is None:
        raise ValueError("observed_at must be timezone-aware")
    return timestamp.tz_convert(timezone.utc)


def _market_cap(value: Any) -> float | pd.NA:
    try:
        return float(str(value).replace("$", "").replace(",", ""))
    except (TypeError, ValueError):
        return pd.NA


def _text(value: Any) -> str:
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return ""
    return str(value).strip()


def _canonical_code(value: Any) -> str:
    """Keep canonical-code joins exact while giving null codes a stable empty value."""
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return ""
    return str(value)


def _attach_bilingual_names(
    stock_pool: pd.DataFrame,
    bilingual_names: pd.DataFrame | None,
) -> pd.DataFrame:
    """Attach the resolver's one-row-per-symbol display names to the stock pool."""
    pool = stock_pool.copy()
    if bilingual_names is None:
        pool["NameEN"] = pool["Name"].map(_text)
        pool["NameCN"] = ""
        pool["NameCNStatus"] = "unresolved"
        pool["NameCNSourceUri"] = None
        pool["NameCNConfidence"] = None
        return pool

    missing_columns = [column for column in BILINGUAL_NAME_COLUMNS if column not in bilingual_names]
    if missing_columns:
        raise ValueError(f"bilingual_names is missing columns: {missing_columns}")
    names = bilingual_names.copy()
    names["Symbol"] = names["Symbol"].map(_text).str.upper()
    duplicates = names.loc[names["Symbol"].duplicated(False), "Symbol"].tolist()
    if duplicates:
        raise ValueError(f"duplicate bilingual name Symbol values: {sorted(set(duplicates))}")

    pool["Symbol"] = pool["Symbol"].map(_text).str.upper()
    pool = pool.merge(
        names[["Symbol", *_BILINGUAL_DISPLAY_COLUMNS]],
        on="Symbol",
        how="left",
        validate="one_to_one",
    )
    missing_name_symbols = pool.loc[
        ~pool["NameEN"].map(_text).astype(bool) | ~pool["NameCN"].map(_text).astype(bool),
        "Symbol",
    ].tolist()
    if missing_name_symbols:
        raise ValueError(
            "bilingual name table is missing NameEN or NameCN for symbols: "
            f"{sorted(missing_name_symbols)}"
        )
    return pool


def _ontology_label_index(ontology_nodes: pd.DataFrame | None) -> dict[str, tuple[str, str]]:
    """Return exact canonical-code labels while rejecting ambiguous ontology nodes."""
    if ontology_nodes is None:
        return {}
    required_columns = {"Code", "LabelEN", "LabelCN"}
    missing_columns = sorted(required_columns.difference(ontology_nodes.columns))
    if missing_columns:
        raise ValueError(f"ontology_nodes is missing columns: {missing_columns}")
    nodes = ontology_nodes.copy()
    nodes["Code"] = nodes["Code"].map(_canonical_code)
    duplicates = nodes.loc[nodes["Code"].duplicated(False), "Code"].tolist()
    if duplicates:
        raise ValueError(f"duplicate ontology Code values: {sorted(set(duplicates))}")
    return {
        record["Code"]: (_text(record["LabelEN"]), _text(record["LabelCN"]))
        for record in nodes[["Code", "LabelEN", "LabelCN"]].to_dict("records")
    }


def _labels_for_code(
    label_index: dict[str, tuple[str, str]],
    code: str,
    *,
    label_type: str,
) -> tuple[str, str]:
    labels = label_index.get(code)
    if labels is None:
        raise ValueError(f"missing ontology label for {label_type} code: {code}")
    if not labels[0] or not labels[1]:
        raise ValueError(f"missing ontology label for {label_type} code: {code}")
    return labels


def _attach_canonical_tag_labels(
    tags: pd.DataFrame,
    label_index: dict[str, tuple[str, str]],
) -> pd.DataFrame:
    """Attach canonical sector and industry labels without changing classification facts."""
    output = tags.copy()
    labels: list[dict[str, str]] = []
    for tag in output.to_dict("records"):
        if _text(tag.get("TagStatus")) == "pending":
            labels.append(
                {
                    "SectorLabelEN": _PENDING_LABELS["EN"],
                    "SectorLabelCN": _PENDING_LABELS["CN"],
                    "IndustryLabelEN": _PENDING_LABELS["EN"],
                    "IndustryLabelCN": _PENDING_LABELS["CN"],
                }
            )
            continue
        sector_code = _canonical_code(tag.get("SectorCode"))
        industry_code = _canonical_code(tag.get("IndustryCode"))
        if not sector_code or not industry_code:
            raise ValueError(
                f"missing canonical code for non-pending tag: {_text(tag.get('Symbol'))}"
            )
        sector_en, sector_cn = _labels_for_code(
            label_index, sector_code, label_type="sector"
        )
        industry_en, industry_cn = _labels_for_code(
            label_index, industry_code, label_type="industry"
        )
        labels.append(
            {
                "SectorLabelEN": sector_en,
                "SectorLabelCN": sector_cn,
                "IndustryLabelEN": industry_en,
                "IndustryLabelCN": industry_cn,
            }
        )
    return output.drop(
        columns=["SectorLabelEN", "SectorLabelCN", "IndustryLabelEN", "IndustryLabelCN"],
        errors="ignore",
    ).join(pd.DataFrame(labels, index=output.index))


def _attach_edge_target_labels(
    tag_edges: pd.DataFrame,
    label_index: dict[str, tuple[str, str]],
) -> pd.DataFrame:
    """Attach the exact ontology labels for every stock-tag edge target."""
    output = tag_edges.copy()
    target_labels: list[dict[str, str]] = []
    for target in output.get("Target", pd.Series(dtype=object)).map(_canonical_code):
        labels = label_index.get(target)
        if labels is None:
            raise ValueError(f"unknown ontology target: {target}")
        if not labels[0] or not labels[1]:
            raise ValueError(f"missing ontology label for edge target: {target}")
        target_labels.append({"TargetLabelEN": labels[0], "TargetLabelCN": labels[1]})
    label_frame = pd.DataFrame(
        target_labels,
        index=output.index,
        columns=["TargetLabelEN", "TargetLabelCN"],
    )
    return output.drop(
        columns=["TargetLabelEN", "TargetLabelCN"], errors="ignore"
    ).join(label_frame)


def _security_type(name: str, industry: str) -> tuple[str, bool, str]:
    if re.search(r"\bWarrants?\b", name):
        return "WARRANT", False, "NON_OPERATING_SECURITY:WARRANT"
    if re.search(r"\bRights?\b", name):
        return "RIGHT", False, "NON_OPERATING_SECURITY:RIGHT"
    if re.search(r"\bPreferred (?:Stock|Shares|Securities)\b", name, re.IGNORECASE) or re.search(
        r"Depositary Shares.*Preferred", name, re.IGNORECASE
    ):
        return "PREFERRED", False, "NON_OPERATING_SECURITY:PREFERRED"
    if re.search(r"\b(?:Senior |Subordinated |Convertible |Exchangeable )?Notes? due\b|\bBonds?\b|\bDebentures?\b", name, re.IGNORECASE):
        return "DEBT", False, "NON_OPERATING_SECURITY:DEBT"
    if industry == "Blank Checks":
        return "SPAC", False, "BLANK_CHECK_COMPANY"
    if re.search(r"\b(?:ETF|ETN)\b", name):
        return "FUND", False, "NON_OPERATING_SECURITY:FUND"
    if "American Depositary" in name or "American Depository" in name or " ADR" in name:
        return "ADR", True, ""
    if "Common Units" in name or "Partnership Units" in name:
        return "LP_UNIT", True, ""
    if industry == "Real Estate Investment Trusts":
        return "REIT_SHARE", True, ""
    if "Ordinary Share" in name:
        return "ORDINARY_SHARE", True, ""
    if "Common Stock" in name or "Common Share" in name:
        return "COMMON_STOCK", True, ""
    return "EQUITY_OTHER", True, ""


def normalise_nasdaq_stock_screener(
    payload: dict[str, Any], observed_at: datetime | pd.Timestamp
) -> pd.DataFrame:
    """Normalize Nasdaq's U.S.-listed stock screener with explicit security types."""
    observed = _utc_timestamp(observed_at)
    data = payload.get("data", payload) if isinstance(payload, dict) else None
    rows = data.get("rows", []) if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("Nasdaq stock screener payload has no row list")
    output: list[dict[str, Any]] = []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        symbol = str(raw.get("symbol") or "").strip().upper().replace(".", "-")
        if not symbol:
            continue
        name = str(raw.get("name") or "").strip()
        industry = str(raw.get("industry") or "").strip()
        security_type, operating, reason = _security_type(name, industry)
        relative_url = str(raw.get("url") or "").strip()
        output.append(
            {
                "Symbol": symbol,
                "Name": name,
                "Country": str(raw.get("country") or "").strip(),
                "NasdaqSector": str(raw.get("sector") or "").strip(),
                "NasdaqIndustry": industry,
                "MarketCap": _market_cap(raw.get("marketCap")),
                "NasdaqUrl": f"https://www.nasdaq.com{relative_url}" if relative_url.startswith("/") else relative_url,
                "SecurityType": security_type,
                "IsOperatingEquity": operating,
                "ExclusionReason": reason,
                "NasdaqObservedAtUtc": observed,
                "NasdaqSourceUri": NASDAQ_STOCKS_URI,
            }
        )
    if not output:
        return pd.DataFrame(columns=NASDAQ_COLUMNS)
    frame = pd.DataFrame(output, columns=NASDAQ_COLUMNS)
    if frame["Symbol"].duplicated().any():
        duplicate_rows = frame.loc[frame["Symbol"].duplicated(False)]
        conflicting = duplicate_rows.groupby("Symbol", sort=False).filter(
            lambda group: len(group.drop_duplicates()) > 1
        )
        if not conflicting.empty:
            raise ValueError(f"Nasdaq screener has conflicting duplicate symbols: {sorted(conflicting['Symbol'].unique())}")
        frame = frame.drop_duplicates("Symbol")
    return frame.sort_values("Symbol", kind="stable").reset_index(drop=True)


def build_binance_us_stock_catalog(
    binance_pool: pd.DataFrame, nasdaq_stocks: pd.DataFrame
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Intersect Binance website products with Nasdaq operating-company stocks."""
    if "Symbol" not in binance_pool or "Symbol" not in nasdaq_stocks:
        raise ValueError("Binance and Nasdaq inputs must both contain Symbol")
    binance = binance_pool.copy()
    nasdaq = nasdaq_stocks.copy()
    binance["Symbol"] = binance["Symbol"].astype(str).str.upper()
    nasdaq["Symbol"] = nasdaq["Symbol"].astype(str).str.upper()
    nasdaq_index = nasdaq.set_index("Symbol", drop=False)
    catalog_rows: list[dict[str, Any]] = []
    excluded_rows: list[dict[str, Any]] = []
    for _, product in binance.sort_values("Symbol", kind="stable").iterrows():
        symbol = product["Symbol"]
        if symbol not in nasdaq_index.index:
            excluded_rows.append({"Symbol": symbol, "ExclusionReason": "NOT_IN_NASDAQ_STOCK_SCREENER"})
            continue
        stock = nasdaq_index.loc[symbol]
        if isinstance(stock, pd.DataFrame):
            raise ValueError(f"Nasdaq input has duplicate Symbol {symbol}")
        if not bool(product.get("CanBuy", False)):
            excluded_rows.append({"Symbol": symbol, "ExclusionReason": "BINANCE_ORDER_UNSUPPORTED"})
            continue
        if not bool(stock.get("IsOperatingEquity", False)):
            excluded_rows.append({"Symbol": symbol, "ExclusionReason": str(stock["ExclusionReason"])})
            continue
        merged = product.to_dict()
        for column, value in stock.to_dict().items():
            if column != "Symbol":
                merged[column] = value
        catalog_rows.append(merged)
    catalog = pd.DataFrame(catalog_rows)
    exclusions = pd.DataFrame(excluded_rows, columns=["Symbol", "ExclusionReason"])
    if not catalog.empty:
        catalog = catalog.sort_values("Symbol", kind="stable").reset_index(drop=True)
    if not exclusions.empty:
        exclusions = exclusions.sort_values("Symbol", kind="stable").reset_index(drop=True)
    return catalog, exclusions


def tag_stock_catalog(
    catalog: pd.DataFrame,
    taxonomy_version: str,
    observed_at: datetime | pd.Timestamp,
    *,
    issuer_overrides: dict[str, Any] | None = None,
) -> pd.DataFrame:
    """Map exchange industry evidence to canonical model tags without hiding ambiguity."""
    observed = _utc_timestamp(observed_at)
    override_document = issuer_overrides or {}
    override_index = override_document.get("issuers", override_document)
    if not isinstance(override_index, dict):
        raise ValueError("issuer_overrides must contain an issuer mapping")
    output: list[dict[str, Any]] = []
    for _, row in catalog.sort_values("Symbol", kind="stable").iterrows():
        source_sector = str(row.get("NasdaqSector") or "").strip()
        source_industry = str(row.get("NasdaqIndustry") or "").strip()
        if source_industry in _AMBIGUOUS_RULES:
            sector_code, industry_code, review_reason = _AMBIGUOUS_RULES[source_industry]
            confidence, status, source_type, needs_review = 0.55, "candidate", "nasdaq_industry_mapping", True
        elif source_industry in _DIRECT_RULES:
            sector_code, industry_code = _DIRECT_RULES[source_industry]
            confidence, status, source_type, needs_review, review_reason = 0.90, "accepted", "nasdaq_industry_mapping", False, ""
        else:
            sector_code = _SECTOR_MAP.get(source_sector, "")
            industry_code = ""
            confidence = 0.40 if sector_code else 0.0
            status, source_type, needs_review = "pending", "nasdaq_sector_only", True
            review_reason = "Nasdaq industry is blank or has no audited canonical mapping."
        source_sector_code = _SECTOR_MAP.get(source_sector, "")
        if (
            status == "accepted"
            and source_sector_code
            and source_sector_code != sector_code
        ):
            confidence, status, needs_review = 0.75, "candidate", True
            review_reason = (
                f"Nasdaq sector {source_sector!r} conflicts with the canonical parent "
                f"sector {sector_code!r} for the mapped industry."
            )

        issuer_value = row.get("IssuerId")
        issuer_id = "" if issuer_value is None or pd.isna(issuer_value) else str(issuer_value)
        override = override_index.get(issuer_id)
        source_uri = TAG_SOURCE_URI
        if isinstance(override, dict) and str(override.get("status")) == "active":
            known_at = pd.Timestamp(override.get("known_at"))
            effective_from = pd.Timestamp(override.get("effective_from"))
            override_industry = str(override.get("industry_code") or "")
            override_confidence = float(override.get("confidence", 0.0))
            if (
                known_at.tzinfo is not None
                and effective_from.tzinfo is not None
                and known_at.tz_convert("UTC") <= observed
                and effective_from.tz_convert("UTC") <= observed
                and override_confidence >= 0.90
                and override_industry in _OVERRIDE_SECTOR_BY_INDUSTRY
            ):
                industry_code = override_industry
                sector_code = _OVERRIDE_SECTOR_BY_INDUSTRY[override_industry]
                confidence, status, source_type, needs_review, review_reason = (
                    override_confidence,
                    "accepted",
                    "reviewed_override",
                    False,
                    "",
                )
                source_uri = str(override.get("source_uri") or "")
        output.append(
            {
                "Symbol": str(row["Symbol"]),
                "Name": _text(row.get("Name")),
                "NameEN": _text(row.get("NameEN")) or _text(row.get("Name")),
                "NameCN": _text(row.get("NameCN")),
                "NameCNStatus": _text(row.get("NameCNStatus")) or "unresolved",
                "NameCNSourceUri": _text(row.get("NameCNSourceUri")) or None,
                "NameCNConfidence": row.get("NameCNConfidence"),
                "SectorCode": sector_code,
                "SectorLabelEN": "",
                "SectorLabelCN": "",
                "IndustryCode": industry_code,
                "IndustryLabelEN": "",
                "IndustryLabelCN": "",
                "TagConfidence": confidence,
                "TagStatus": status,
                "TagSourceType": source_type,
                "NeedsReview": needs_review,
                "ReviewReason": review_reason,
                "SourceSector": source_sector,
                "SourceIndustry": source_industry,
                "SourceUri": source_uri,
                "ObservedAtUtc": observed,
                "TaxonomyVersion": str(taxonomy_version),
            }
        )
    return pd.DataFrame(output, columns=TAG_COLUMNS)


def build_stock_tag_edges(tags: pd.DataFrame, ontology_edges: pd.DataFrame) -> pd.DataFrame:
    """Connect stock nodes to sector/industry tags and their reviewed ontology neighbors."""
    rows: list[dict[str, Any]] = []
    edge_index: dict[str, list[dict[str, Any]]] = {}
    if not ontology_edges.empty:
        for record in ontology_edges.to_dict("records"):
            if str(record.get("RelationshipType")) == "PARENT_SECTOR":
                continue
            if str(record.get("Status")) not in {"active", "structural"}:
                continue
            edge_index.setdefault(str(record.get("Source")), []).append(record)
    for tag in tags.sort_values("Symbol", kind="stable").to_dict("records"):
        symbol = str(tag["Symbol"])
        source = f"STOCK:{symbol}"
        confidence = float(tag.get("TagConfidence", 0.0))
        status = str(tag.get("TagStatus", "pending"))
        sector_code = str(tag.get("SectorCode") or "")
        industry_code = str(tag.get("IndustryCode") or "")
        if sector_code:
            rows.append({"EdgeId": f"STOCK.{symbol}.SECTOR", "Source": source, "Target": sector_code, "RelationshipType": "PRIMARY_SECTOR", "DirectOrInferred": "direct", "Confidence": confidence, "Status": status, "Basis": "Nasdaq stock screener sector evidence"})
        if industry_code:
            rows.append({"EdgeId": f"STOCK.{symbol}.INDUSTRY", "Source": source, "Target": industry_code, "RelationshipType": "PRIMARY_INDUSTRY", "DirectOrInferred": "direct", "Confidence": confidence, "Status": status, "Basis": "Nasdaq industry mapped to PulseTrade taxonomy"})
            for ontology in sorted(edge_index.get(industry_code, []), key=lambda item: (str(item.get("RelationshipType")), str(item.get("Target")))):
                target = str(ontology.get("Target") or "")
                relationship = str(ontology.get("RelationshipType") or "RELATED_TO")
                if not target:
                    continue
                rows.append({"EdgeId": f"STOCK.{symbol}.INFERRED.{relationship}.{target}", "Source": source, "Target": target, "RelationshipType": relationship, "DirectOrInferred": "inferred", "Confidence": confidence * float(ontology.get("Confidence", 0.0)), "Status": status, "Basis": f"inferred through {industry_code}"})
    if not rows:
        return pd.DataFrame(columns=EDGE_COLUMNS)
    priority = {"PRIMARY_SECTOR": 0, "PRIMARY_INDUSTRY": 1}
    frame = pd.DataFrame(rows, columns=EDGE_COLUMNS)
    frame["_priority"] = frame["RelationshipType"].map(priority).fillna(2)
    return frame.sort_values(["Source", "_priority", "RelationshipType", "Target"], kind="stable").drop(columns="_priority").reset_index(drop=True)


def build_stock_catalog_artifacts(
    binance_payload: dict[str, Any],
    nasdaq_payload: dict[str, Any],
    sec_ticker_payload: dict[str, Any],
    ontology_edges: pd.DataFrame,
    *,
    ontology_nodes: pd.DataFrame | None = None,
    bilingual_names: pd.DataFrame | None = None,
    issuer_overrides: dict[str, Any] | None = None,
    taxonomy_version: str,
    observed_at: datetime | pd.Timestamp,
) -> dict[str, pd.DataFrame]:
    """Build the complete point-in-time catalog without performing network or disk I/O."""
    from pulsestock.binance_stocks import normalise_exchange_info

    observed = _utc_timestamp(observed_at)
    binance_pool = normalise_exchange_info(binance_payload, observed.to_pydatetime())
    nasdaq_stocks = normalise_nasdaq_stock_screener(nasdaq_payload, observed)
    stock_pool, exclusions = build_binance_us_stock_catalog(binance_pool, nasdaq_stocks)

    sec_issuers, sec_securities = normalise_sec_company_tickers(
        sec_ticker_payload, observed.to_pydatetime()
    )
    identity = sec_securities[["Symbol", "IssuerId"]].merge(
        sec_issuers[["IssuerId", "CIK", "IssuerName"]], on="IssuerId", how="left"
    )
    stock_pool = stock_pool.merge(identity, on="Symbol", how="left", validate="one_to_one")
    stock_pool["IdentityStatus"] = stock_pool["CIK"].notna().map(
        {True: "SEC_VERIFIED", False: "MISSING_SEC_IDENTITY"}
    )
    stock_pool = _attach_bilingual_names(stock_pool, bilingual_names)

    tags = tag_stock_catalog(
        stock_pool,
        taxonomy_version,
        observed,
        issuer_overrides=issuer_overrides,
    )
    ontology_label_index = _ontology_label_index(ontology_nodes)
    tags = _attach_canonical_tag_labels(tags, ontology_label_index)
    tag_edges = _attach_edge_target_labels(
        build_stock_tag_edges(tags, ontology_edges), ontology_label_index
    )
    stock_nodes = pd.DataFrame(
        {
            "Code": "STOCK:" + stock_pool["Symbol"].astype(str),
            "NodeType": "STOCK",
            "LabelEN": stock_pool["NameEN"].astype(str),
            "LabelCN": stock_pool["NameCN"].astype(str),
            "Definition": "Binance-order-supported U.S.-listed operating equity.",
        }
    )
    review = tags.merge(
        stock_pool[["Symbol", "IdentityStatus"]], on="Symbol", how="left", validate="one_to_one"
    )
    review = review.loc[
        review["NeedsReview"].astype(bool)
        | review["IdentityStatus"].ne("SEC_VERIFIED")
    ].sort_values(["TagStatus", "TagConfidence", "Symbol"], kind="stable").reset_index(drop=True)
    return {
        "binance_products": binance_pool,
        "nasdaq_stocks": nasdaq_stocks,
        "stock_pool": stock_pool.sort_values("Symbol", kind="stable").reset_index(drop=True),
        "exclusions": exclusions,
        "stock_tags": tags,
        "stock_nodes": stock_nodes.sort_values("Code", kind="stable").reset_index(drop=True),
        "stock_tag_edges": tag_edges,
        "review_queue": review,
        "ontology_edges": ontology_edges.copy(),
        "ontology_nodes": (
            ontology_nodes.copy() if ontology_nodes is not None else pd.DataFrame()
        ),
    }


def _atomic_write(destination: Path, writer: Any) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="wb",
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
        delete=False,
    )
    temporary = Path(handle.name)
    handle.close()
    try:
        writer(temporary)
        temporary.replace(destination)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _archive_raw_json(
    destination: Path, payload: dict[str, Any]
) -> None:
    if destination.exists():
        with gzip.open(destination, "rt", encoding="utf-8") as handle:
            existing = json.load(handle)
        if existing != payload:
            raise ValueError(f"immutable raw snapshot collision: {destination}")
        return

    def writer(temporary: Path) -> None:
        with gzip.open(temporary, "wt", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))

    _atomic_write(destination, writer)


def _payload_sha256(payload: dict[str, Any]) -> str:
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def write_stock_catalog_artifacts(
    root: str | Path,
    artifacts: dict[str, pd.DataFrame],
    binance_payload: dict[str, Any],
    nasdaq_payload: dict[str, Any],
    observed_at: datetime | pd.Timestamp,
    *,
    name_source_metadata: dict[str, str] | None = None,
    sec_source_metadata: dict[str, str] | None = None,
) -> dict[str, Path]:
    """Atomically publish raw snapshots and model-facing catalog tables."""
    project_root = Path(root)
    observed = _utc_timestamp(observed_at)
    timestamp = observed.strftime("%Y%m%dT%H%M%SZ")
    paths = {
        "binance_raw": project_root / f"data/binance/stocks/raw/exchange_info/{timestamp}.json.gz",
        "nasdaq_raw": project_root / f"data/nasdaq/stocks/raw/screener/{timestamp}.json.gz",
        "binance_universe_csv": project_root / "data/binance/stocks_universe.csv",
        "stock_pool_csv": project_root / "data/stocks/binance_us_stock_pool.csv",
        "stock_pool_parquet": project_root / "data/stocks/binance_us_stock_pool.parquet",
        "stock_tags_csv": project_root / "data/stocks/binance_us_stock_tags.csv",
        "stock_tags_parquet": project_root / "data/stocks/binance_us_stock_tags.parquet",
        "stock_nodes_parquet": project_root / "data/stocks/binance_us_stock_nodes.parquet",
        "stock_tag_edges_parquet": project_root / "data/stocks/binance_us_stock_tag_edges.parquet",
        "tag_ontology_nodes_parquet": project_root / "data/stocks/tag_ontology_nodes.parquet",
        "tag_ontology_edges_parquet": project_root / "data/stocks/tag_ontology_edges.parquet",
        "exclusions_csv": project_root / "data/stocks/binance_us_stock_exclusions.csv",
        "exclusions_parquet": project_root / "data/stocks/binance_us_stock_exclusions.parquet",
        "review_queue_csv": project_root / "data/stocks/binance_us_stock_review_queue.csv",
        "review_queue_parquet": project_root / "data/stocks/binance_us_stock_review_queue.parquet",
        "manifest_json": project_root / "data/stocks/binance_us_stock_manifest.json",
    }
    _archive_raw_json(paths["binance_raw"], binance_payload)
    _archive_raw_json(paths["nasdaq_raw"], nasdaq_payload)

    csv_tables = {
        "binance_universe_csv": artifacts["binance_products"],
        "stock_pool_csv": artifacts["stock_pool"],
        "stock_tags_csv": artifacts["stock_tags"],
        "exclusions_csv": artifacts["exclusions"],
        "review_queue_csv": artifacts["review_queue"],
    }
    for key, frame in csv_tables.items():
        _atomic_write(
            paths[key],
            lambda temporary, data=frame: data.to_csv(
                temporary, index=False, encoding="utf-8-sig"
            ),
        )
    parquet_tables = {
        "stock_pool_parquet": artifacts["stock_pool"],
        "stock_tags_parquet": artifacts["stock_tags"],
        "stock_nodes_parquet": artifacts["stock_nodes"],
        "stock_tag_edges_parquet": artifacts["stock_tag_edges"],
        "tag_ontology_nodes_parquet": artifacts["ontology_nodes"],
        "tag_ontology_edges_parquet": artifacts["ontology_edges"],
        "exclusions_parquet": artifacts["exclusions"],
        "review_queue_parquet": artifacts["review_queue"],
    }
    for key, frame in parquet_tables.items():
        _atomic_write(
            paths[key],
            lambda temporary, data=frame: data.to_parquet(temporary, index=False),
        )

    manifest = {
        "observed_at_utc": observed.isoformat(),
        "sources": {
            "binance": "https://www.binance.com/bapi/equity/v2/public/equity/symbol/get-exchange-info",
            "nasdaq": NASDAQ_STOCKS_URI,
        },
        "sha256": {
            "binance": _payload_sha256(binance_payload),
            "nasdaq": _payload_sha256(nasdaq_payload),
        },
        "counts": {
            "binance_products": len(artifacts["binance_products"]),
            "nasdaq_stocks": len(artifacts["nasdaq_stocks"]),
            "stock_pool": len(artifacts["stock_pool"]),
            "accepted_tags": int(artifacts["stock_tags"]["TagStatus"].eq("accepted").sum()),
            "candidate_tags": int(artifacts["stock_tags"]["TagStatus"].eq("candidate").sum()),
            "pending_tags": int(artifacts["stock_tags"]["TagStatus"].eq("pending").sum()),
            "review_queue": len(artifacts["review_queue"]),
            "exclusions": len(artifacts["exclusions"]),
            "stock_tag_edges": len(artifacts["stock_tag_edges"]),
        },
        "canonical_artifacts": {
            "stock_pool": paths["stock_pool_parquet"].name,
            "stock_tags": paths["stock_tags_parquet"].name,
            "stock_nodes": paths["stock_nodes_parquet"].name,
            "stock_tag_edges": paths["stock_tag_edges_parquet"].name,
            "ontology_nodes": paths["tag_ontology_nodes_parquet"].name,
            "ontology_edges": paths["tag_ontology_edges_parquet"].name,
            "exclusions": paths["exclusions_parquet"].name,
            "review_queue": paths["review_queue_parquet"].name,
        },
        "csv_read_options": {"keep_default_na": False},
    }
    if name_source_metadata is not None:
        name_statuses = artifacts["stock_pool"]["NameCNStatus"]
        manifest["name_sources"] = {
            "snapshot": name_source_metadata["snapshot"],
            "sha256": name_source_metadata["sha256"],
            "counts": {
                status: int(name_statuses.eq(status).sum())
                for status in (
                    "binance_official",
                    "public_verified",
                    "candidate_translation",
                )
            },
        }
    if sec_source_metadata is not None:
        manifest["sources"]["sec"] = sec_source_metadata["uri"]
        manifest["source_snapshots"] = {
            "sec": {
                "path": sec_source_metadata["snapshot"],
                "observed_at_utc": sec_source_metadata["observed_at_utc"],
            }
        }
        manifest["sha256"]["sec"] = sec_source_metadata["canonical_sha256"]
        manifest["raw_sha256"] = {"sec": sec_source_metadata["raw_sha256"]}
    _atomic_write(
        paths["manifest_json"],
        lambda temporary: temporary.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        ),
    )
    return paths
