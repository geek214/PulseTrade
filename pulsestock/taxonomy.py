"""Versioned PulseTrade industry taxonomy loading and validation."""

from pathlib import Path

import pandas as pd
import yaml


TAXONOMY_COLUMNS = [
    "TaxonomyVersion",
    "SectorCode",
    "SectorEN",
    "SectorCN",
    "IndustryCode",
    "IndustryCN",
    "Definition",
    "Status",
]
VALID_STATUSES = {"active", "reserve"}
CANONICAL_VERSION = "1.0.0"
CANONICAL_SECTOR_CODES = frozenset(
    {
        "PT.SEC.ENERGY",
        "PT.SEC.MATERIALS",
        "PT.SEC.INDUSTRIALS",
        "PT.SEC.CONSUMER_DISCRETIONARY",
        "PT.SEC.CONSUMER_STAPLES",
        "PT.SEC.HEALTH_CARE",
        "PT.SEC.FINANCIALS",
        "PT.SEC.IT",
        "PT.SEC.COMMUNICATION_SERVICES",
        "PT.SEC.UTILITIES",
        "PT.SEC.REAL_ESTATE",
    }
)
CANONICAL_INDUSTRY_BINDINGS = frozenset(
    {
        ("PT.IND.OIL_GAS_INTEGRATED", "综合石油天然气"),
        ("PT.IND.OIL_GAS_E_P", "油气勘探与生产"),
        ("PT.IND.REFINING_MARKETING", "炼油与营销"),
        ("PT.IND.MIDSTREAM", "管道、储运与中游"),
        ("PT.IND.OILFIELD_SERVICES", "油服、钻井与能源设备"),
        ("PT.IND.COAL_FUELS", "煤炭及其他燃料"),
        ("PT.IND.ENERGY_RIGHTS", "能源矿权与特许权"),
        ("PT.IND.INDUSTRIAL_GASES", "工业气体"),
        ("PT.IND.CHEMICALS", "特种与综合化工"),
        ("PT.IND.AGRICULTURAL_CHEMICALS", "农业化学品与化肥"),
        ("PT.IND.COATINGS_SURFACES", "涂料与表面材料"),
        ("PT.IND.COPPER_DIVERSIFIED_MINING", "铜与综合金属矿业"),
        ("PT.IND.GOLD_PRECIOUS_METALS", "黄金与贵金属"),
        ("PT.IND.STEEL_METAL_FABRICATION", "钢铁与金属加工"),
        ("PT.IND.CONSTRUCTION_MATERIALS", "水泥、骨料与建筑材料"),
        ("PT.IND.PACKAGING_MATERIALS", "包装材料"),
        ("PT.IND.FOREST_PAPER_WOOD", "林业、纸张与木制品"),
        ("PT.IND.AEROSPACE_DEFENSE", "航空航天与国防"),
        ("PT.IND.MACHINERY", "机械与工业设备"),
        ("PT.IND.ELECTRICAL_POWER_EQUIPMENT", "电气、电网与动力设备"),
        ("PT.IND.INDUSTRIAL_AUTOMATION", "工业自动化与机器人设备"),
        ("PT.IND.CONSTRUCTION_ENGINEERING", "建筑工程与建筑产品"),
        ("PT.IND.INDUSTRIAL_CONGLOMERATES", "工业集团"),
        ("PT.IND.INDUSTRIAL_DISTRIBUTION", "工业分销与设备租赁"),
        ("PT.IND.ENVIRONMENTAL_WASTE", "环保与废物处理"),
        ("PT.IND.RAIL_TRANSPORT", "铁路运输"),
        ("PT.IND.AIR_TRANSPORT", "航空运输"),
        ("PT.IND.TRUCKING_GROUND_FREIGHT", "卡车与地面货运"),
        ("PT.IND.LOGISTICS_FREIGHT_FORWARDING", "物流、货代与快递"),
        ("PT.IND.MOBILITY_PASSENGER_PLATFORMS", "移动出行与客运平台"),
        ("PT.IND.HR_BPO", "人力资源、薪资与业务流程服务"),
        ("PT.IND.TESTING_PROFESSIONAL_DATA", "检测认证、专业服务与工业数据"),
        ("PT.IND.AUTOMOBILE_MANUFACTURING", "汽车制造"),
        ("PT.IND.AUTO_PARTS", "汽车零部件"),
        ("PT.IND.AUTO_RETAIL_AFTERMARKET", "汽车零售与售后服务"),
        ("PT.IND.HOMEBUILDING_DURABLES", "住宅建筑与家居耐用品"),
        ("PT.IND.APPAREL_FOOTWEAR_LUXURY", "服装、鞋履与奢侈品"),
        ("PT.IND.RESTAURANTS", "餐饮"),
        ("PT.IND.ONLINE_TRAVEL_BOOKING", "在线旅游与预订平台"),
        ("PT.IND.HOTELS_RESORTS", "酒店与度假村"),
        ("PT.IND.CRUISES_CASINOS_LEISURE", "邮轮、赌场与休闲娱乐"),
        ("PT.IND.GENERAL_RETAIL", "综合零售"),
        ("PT.IND.HOME_IMPROVEMENT_RETAIL", "家装零售"),
        ("PT.IND.SPECIALTY_RETAIL", "专业零售"),
        ("PT.IND.INTERNET_RETAIL", "互联网零售"),
        ("PT.IND.EDUCATION_CONSUMER_SERVICES", "教育及其他消费服务"),
        ("PT.IND.AGRICULTURAL_PROCESSING_TRADING", "农产品加工与贸易"),
        ("PT.IND.PACKAGED_FOODS", "包装食品"),
        ("PT.IND.FOOD_DISTRIBUTION_STAPLES_RETAIL", "食品分销与必需品零售"),
        ("PT.IND.NON_ALCOHOLIC_BEVERAGES", "非酒精饮料"),
        ("PT.IND.ALCOHOLIC_BEVERAGES", "酒类"),
        ("PT.IND.HOUSEHOLD_PERSONAL_PRODUCTS", "家庭与个人用品"),
        ("PT.IND.TOBACCO", "烟草"),
        ("PT.IND.PHARMACEUTICALS", "制药"),
        ("PT.IND.BIOTECHNOLOGY", "生物科技"),
        ("PT.IND.LIFE_SCIENCE_TOOLS", "生命科学工具与服务"),
        ("PT.IND.MEDICAL_DEVICES", "医疗器械与耗材"),
        ("PT.IND.HEALTH_CARE_FACILITIES_SERVICES", "医疗机构与服务"),
        ("PT.IND.MANAGED_CARE_HEALTH_INSURANCE", "管理式医疗与健康保险"),
        ("PT.IND.PHARMACEUTICAL_DISTRIBUTION_PBM", "医药分销与药房福利管理"),
        ("PT.IND.MEDICAL_DIAGNOSTICS_LABS", "医疗诊断与实验室"),
        ("PT.IND.ANIMAL_HEALTH", "动物保健与兽医诊断"),
        ("PT.IND.HEALTH_CARE_SOFTWARE", "医疗软件与临床数据服务"),
        ("PT.IND.DIVERSIFIED_BANKS", "大型综合银行"),
        ("PT.IND.REGIONAL_BANKS", "区域银行"),
        ("PT.IND.BROKERAGE_INVESTMENT_BANKING", "券商与投资银行"),
        ("PT.IND.TRADITIONAL_ASSET_MANAGEMENT", "传统资产管理与托管"),
        ("PT.IND.ALTERNATIVE_ASSET_MANAGEMENT", "私募股权与另类资产管理"),
        ("PT.IND.P_C_INSURANCE", "财产责任保险"),
        ("PT.IND.LIFE_HEALTH_REINSURANCE", "寿险、健康险与再保险"),
        ("PT.IND.INSURANCE_BROKERAGE", "保险经纪"),
        ("PT.IND.PAYMENTS_TRANSACTION_PROCESSING", "支付与交易处理"),
        ("PT.IND.CONSUMER_FINANCE", "消费金融"),
        ("PT.IND.COMMERCIAL_MORTGAGE_FINANCE", "商业与抵押金融"),
        ("PT.IND.SECURITIES_EXCHANGES", "证券交易所"),
        ("PT.IND.RATINGS_INDEX_FINANCIAL_DATA", "评级、指数与金融数据"),
        ("PT.IND.DIGITAL_ASSET_FINANCE_FINTECH", "数字资产金融与金融科技"),
        ("PT.IND.MULTI_SECTOR_HOLDINGS", "多板块控股公司"),
        ("PT.IND.SEMI_DESIGN", "无晶圆芯片设计"),
        ("PT.IND.IDM_MEMORY", "IDM 与存储芯片"),
        ("PT.IND.FOUNDRY_PACKAGING_TEST", "晶圆制造、封装与测试"),
        ("PT.IND.SEMI_EQUIPMENT_MATERIALS", "半导体设备与材料"),
        ("PT.IND.ENTERPRISE_APPLICATION_SOFTWARE", "企业与应用软件"),
        ("PT.IND.SYSTEMS_DATABASE_SOFTWARE", "基础软件与数据库"),
        ("PT.IND.CYBERSECURITY_SOFTWARE", "网络安全软件"),
        ("PT.IND.ENGINEERING_EDA_SOFTWARE", "工程设计与 EDA 软件"),
        ("PT.IND.IT_SERVICES_CONSULTING", "IT 服务与咨询"),
        ("PT.IND.CONSUMER_ELECTRONICS", "消费电子与终端设备"),
        ("PT.IND.SERVERS_COMPUTING_EQUIPMENT", "服务器与计算设备"),
        ("PT.IND.DATA_STORAGE_EQUIPMENT", "数据存储设备"),
        ("PT.IND.COMMUNICATION_NETWORK_EQUIPMENT", "通信与网络设备"),
        ("PT.IND.OPTICAL_COMPONENTS_EMS", "光通信、电子元件与电子代工"),
        ("PT.IND.DIGITAL_ASSET_COMPUTE_INFRA", "数字资产计算基础设施"),
        ("PT.IND.TELECOM_OPERATORS", "电信运营"),
        ("PT.IND.DIGITAL_PLATFORMS_ONLINE_ADVERTISING", "数字平台与在线广告"),
        ("PT.IND.ADVERTISING_MARKETING_SERVICES", "广告代理与营销服务"),
        ("PT.IND.TRADITIONAL_MEDIA", "传统影视传媒"),
        ("PT.IND.STREAMING_DIGITAL_CONTENT", "流媒体与数字内容"),
        ("PT.IND.GAMING_INTERACTIVE_ENTERTAINMENT", "游戏与互动娱乐"),
        ("PT.IND.LIVE_ENTERTAINMENT", "现场娱乐"),
        ("PT.IND.REGULATED_ELECTRICITY", "受监管电力"),
        ("PT.IND.GAS_WATER_UTILITIES", "燃气与水务"),
        ("PT.IND.MULTI_UTILITIES", "综合公用事业"),
        ("PT.IND.INDEPENDENT_POWER_ENERGY_TRADING", "独立电力生产与能源交易"),
        ("PT.IND.NUCLEAR_POWER_OPERATIONS", "核电运营"),
        ("PT.IND.RENEWABLE_ENERGY_OPERATIONS", "可再生能源运营"),
        ("PT.IND.DATA_CENTER_REIT", "数据中心 REIT"),
        ("PT.IND.TOWER_REIT", "通信塔 REIT"),
        ("PT.IND.INDUSTRIAL_LOGISTICS_REIT", "工业物流 REIT"),
        ("PT.IND.RESIDENTIAL_REIT", "住宅 REIT"),
        ("PT.IND.RETAIL_REIT", "零售 REIT"),
        ("PT.IND.OFFICE_REIT", "办公 REIT"),
        ("PT.IND.HEALTH_CARE_REIT", "医疗地产 REIT"),
        ("PT.IND.SELF_STORAGE_REIT", "自助仓储 REIT"),
        ("PT.IND.HOTEL_GAMING_REIT", "酒店与博彩地产 REIT"),
        ("PT.IND.TIMBER_REIT", "林业 REIT"),
        ("PT.IND.NET_LEASE_REIT", "净租赁 REIT"),
        ("PT.IND.SPECIALTY_REIT_REAL_ESTATE_SERVICES", "其他专业 REIT 与房地产服务"),
    }
)


class TaxonomyValidationError(ValueError):
    """Raised when a taxonomy document violates its permanent-code contract."""


def load_industry_taxonomy(path: Path) -> pd.DataFrame:
    """Load a versioned industry taxonomy YAML document into a sorted frame."""
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise TaxonomyValidationError("invalid YAML") from exc
    if not isinstance(document, dict):
        raise TaxonomyValidationError("taxonomy document must be a mapping")

    try:
        version = str(document["version"])
        sectors = document["sectors"]
    except KeyError as exc:
        raise TaxonomyValidationError(f"missing taxonomy field: {exc.args[0]}") from exc
    _validate_declared_sectors(sectors)

    rows: list[dict[str, str]] = []
    try:
        for sector in sectors:
            for industry in sector["industries"]:
                rows.append(
                    {
                        "TaxonomyVersion": version,
                        "SectorCode": str(sector["code"]),
                        "SectorEN": str(sector["name_en"]),
                        "SectorCN": str(sector["name_cn"]),
                        "IndustryCode": str(industry["code"]),
                        "IndustryCN": str(industry["name_cn"]),
                        "Definition": str(industry["definition"]),
                        "Status": str(industry["status"]),
                    }
                )
    except (KeyError, TypeError) as exc:
        raise TaxonomyValidationError("invalid sector or industry entry") from exc

    frame = pd.DataFrame(rows, columns=TAXONOMY_COLUMNS)
    _validate_taxonomy_frame(frame)
    return frame.sort_values(["SectorCode", "IndustryCode"]).reset_index(drop=True)


def industry_lookup(frame: pd.DataFrame) -> dict[str, dict[str, str]]:
    """Return taxonomy records keyed by their permanent industry code."""
    _validate_taxonomy_frame(frame)
    return {
        str(row["IndustryCode"]): {column: str(row[column]) for column in TAXONOMY_COLUMNS}
        for _, row in frame.iterrows()
    }


def _validate_declared_sectors(sectors: object) -> None:
    """Validate the YAML sector declarations before empty lists can disappear."""
    if not isinstance(sectors, list):
        raise TaxonomyValidationError("declared sectors must be a list")

    declared_codes: list[str] = []
    for sector in sectors:
        if not isinstance(sector, dict):
            raise TaxonomyValidationError("declared sector must be a mapping")
        code = sector.get("code")
        if not isinstance(code, str) or not code.strip():
            raise TaxonomyValidationError("declared sector code must be a non-blank string")
        declared_codes.append(code)

    if len(set(declared_codes)) != len(declared_codes):
        raise TaxonomyValidationError("duplicate declared sector code")
    if len(declared_codes) != len(CANONICAL_SECTOR_CODES):
        raise TaxonomyValidationError("declared sector count must be exactly 11")
    if set(declared_codes) != CANONICAL_SECTOR_CODES:
        raise TaxonomyValidationError("non-canonical sector codes in declared collection")
    if any(
        not isinstance(sector.get("industries"), list) or not sector["industries"]
        for sector in sectors
    ):
        raise TaxonomyValidationError("declared sector must contain industries")


def _validate_taxonomy_frame(frame: pd.DataFrame) -> None:
    missing_columns = set(TAXONOMY_COLUMNS).difference(frame.columns)
    if missing_columns:
        raise TaxonomyValidationError(
            f"missing taxonomy columns: {', '.join(sorted(missing_columns))}"
        )
    if frame.empty:
        raise TaxonomyValidationError("taxonomy must contain at least one industry")
    if frame[TAXONOMY_COLUMNS].isna().any().any():
        raise TaxonomyValidationError("taxonomy values must not be empty")
    if (frame[TAXONOMY_COLUMNS].astype(str).apply(lambda column: column.str.strip()) == "").any().any():
        raise TaxonomyValidationError("taxonomy values must not be blank")
    if frame["IndustryCode"].duplicated().any():
        raise TaxonomyValidationError("duplicate industry code")
    if set(frame["TaxonomyVersion"]) != {CANONICAL_VERSION}:
        raise TaxonomyValidationError("invalid taxonomy version")
    if set(frame["SectorCode"]) != CANONICAL_SECTOR_CODES:
        raise TaxonomyValidationError("non-canonical sector codes")
    if len(frame) != len(CANONICAL_INDUSTRY_BINDINGS) or set(
        zip(frame["IndustryCode"], frame["IndustryCN"])
    ) != CANONICAL_INDUSTRY_BINDINGS:
        raise TaxonomyValidationError("non-canonical industry code/name bindings")
    invalid_statuses = set(frame["Status"]).difference(VALID_STATUSES)
    if invalid_statuses:
        raise TaxonomyValidationError(
            f"invalid industry status: {', '.join(sorted(invalid_statuses))}"
        )
    if set(frame["Status"]) != {"reserve"}:
        raise TaxonomyValidationError("taxonomy must seed all industries as reserve")
