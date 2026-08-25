"""Chinese issuer names and industry labels for user-facing rankings."""

from __future__ import annotations

import pandas as pd


SECTOR_CN = {
    "Information Technology": "信息技术",
    "Health Care": "医疗保健",
    "Financials": "金融",
    "Consumer Discretionary": "非必需消费",
    "Communication": "通信服务",
    "Communication Services": "通信服务",
    "Industrials": "工业",
    "Energy": "能源",
    "Consumer Staples": "必需消费",
    "Utilities": "公用事业",
    "Materials": "原材料",
    "Real Estate": "房地产",
}

# Curated aliases for the most common S&P 500 / Binance Stocks symbols.  The
# broad sector fallback still covers new symbols without silently dropping
# metadata.
COMPANY_NAME_CN = {
    "AAPL": "苹果", "NVDA": "英伟达", "MSFT": "微软", "AMZN": "亚马逊",
    "GOOGL": "谷歌A", "GOOG": "谷歌C", "META": "脸书母公司Meta", "AVGO": "博通",
    "BRK-B": "伯克希尔哈撒韦B", "TSLA": "特斯拉", "LLY": "礼来", "JPM": "摩根大通",
    "V": "Visa", "WMT": "沃尔玛", "MA": "万事达", "XOM": "埃克森美孚",
    "UNH": "联合健康", "ORCL": "甲骨文", "COST": "好市多", "HD": "家得宝",
    "PG": "宝洁", "JNJ": "强生", "NFLX": "奈飞", "ABBV": "艾伯维",
    "BAC": "美国银行", "KO": "可口可乐", "CRM": "赛富时", "AMD": "超威半导体",
    "QCOM": "高通", "INTC": "英特尔", "DELL": "戴尔科技", "DDOG": "Datadog",
    "HPE": "慧与科技", "NTAP": "NetApp", "PANW": "派拓网络", "HPQ": "惠普公司",
    "CRWD": "CrowdStrike", "CTSH": "高知特", "FTNT": "飞塔", "HUM": "Humana",
    "ON": "安森美半导体", "JBL": "捷普", "WDC": "西部数据", "SMCI": "超微电脑",
    "ACN": "埃森哲", "AKAM": "阿卡迈", "WDAY": "Workday", "IP": "国际纸业",
    "STX": "希捷科技", "CVNA": "Carvana", "FCX": "自由港麦克莫兰", "IQV": "艾昆纬",
    "FIX": "Comfort Systems USA", "MRNA": "莫德纳", "AXON": "Axon Enterprise",
    "CNC": "Centene", "HOOD": "Robinhood", "COIN": "Coinbase", "LII": "Lennox",
    "CAT": "卡特彼勒", "NRG": "NRG能源", "PWR": "Quanta Services", "VRT": "Vertiv",
    "UAL": "联合航空", "DLTR": "Dollar Tree", "GEV": "GE Vernova", "GS": "高盛",
    "ISRG": "直觉外科", "SW": "Smurfit WestRock", "VST": "Vistra", "XYZ": "Block",
    "EME": "EMCOR", "CNP": "CenterPoint Energy", "EIX": "爱迪生国际", "CMS": "CMS能源",
    "ETN": "伊顿",
}

INDUSTRY_CN_BY_SYMBOL = {
    "AAPL": "消费电子与软件", "NVDA": "AI芯片与半导体", "MSFT": "软件与云计算",
    "AMZN": "电商与云计算", "GOOGL": "互联网与数字广告", "GOOG": "互联网与数字广告",
    "META": "社交媒体与数字广告", "AVGO": "通信芯片与基础软件", "TSLA": "新能源汽车与储能",
    "LLY": "创新药", "JPM": "银行与综合金融", "V": "支付网络", "WMT": "商超零售",
    "XOM": "油气勘探与炼化", "UNH": "医疗保险与健康服务", "ORCL": "企业软件与云计算",
    "NFLX": "流媒体娱乐", "AMD": "CPU/GPU与半导体", "QCOM": "通信芯片",
    "INTC": "CPU与半导体制造", "DELL": "服务器与IT硬件", "DDOG": "云监控软件",
    "HPE": "服务器与企业IT", "NTAP": "数据存储", "PANW": "网络安全",
    "HPQ": "PC与打印设备", "CRWD": "网络安全软件", "CTSH": "IT服务与咨询",
    "FTNT": "网络安全设备", "HUM": "医疗保险", "ON": "功率半导体", "JBL": "电子制造服务",
    "WDC": "数据存储", "SMCI": "AI服务器", "ACN": "IT咨询与外包", "AKAM": "内容分发与云安全",
    "WDAY": "人力资源云软件", "IP": "纸业与包装", "STX": "硬盘与数据存储", "CVNA": "二手车电商",
    "FCX": "铜矿与金属", "IQV": "临床研发服务", "FIX": "机电工程服务", "MRNA": "生物科技与疫苗",
    "AXON": "公共安全设备与软件", "CNC": "医疗保险", "HOOD": "互联网券商", "COIN": "数字资产交易平台",
    "LII": "暖通空调设备", "CAT": "工程机械", "NRG": "电力与能源服务", "PWR": "电网与电力工程",
    "VRT": "数据中心基础设施", "UAL": "航空运输", "DLTR": "折扣零售", "GEV": "电力设备与能源技术",
    "GS": "投资银行与证券", "ISRG": "手术机器人", "SW": "纸业与包装", "VST": "发电与电力零售",
    "XYZ": "金融科技与支付", "EME": "机电工程服务", "CNP": "电力与公用事业", "EIX": "电力公用事业",
    "CMS": "电力公用事业", "ETN": "电气设备",
}


def _fallback_name(name: object, symbol: str) -> str:
    text = str(name or "").strip()
    if not text or text.lower() == "nan":
        return f"暂无中文名（{symbol}）"
    return f"暂无中文名（{text.title()}）"


def enrich_company_metadata(frame: pd.DataFrame) -> pd.DataFrame:
    """Add ``NameCN``/``IndustryCN`` and exact Chinese output headers."""

    result = frame.copy()
    symbols = result["Symbol"].astype(str).str.upper().str.strip()
    result["Symbol"] = symbols
    names = result.get("Name", pd.Series("", index=result.index))
    sectors = result.get("Sector", pd.Series("", index=result.index))
    result["NameCN"] = [
        COMPANY_NAME_CN.get(symbol, _fallback_name(name, symbol))
        for symbol, name in zip(symbols, names)
    ]
    result["IndustryCN"] = [
        INDUSTRY_CN_BY_SYMBOL.get(symbol, SECTOR_CN.get(str(sector), str(sector) or "其他"))
        for symbol, sector in zip(symbols, sectors)
    ]
    result["中文名称"] = result["NameCN"]
    result["产业"] = result["IndustryCN"]
    return result
