# Binance 美股股票与标签双语化设计

## 目标与范围

为现有 3,394 只 Binance 可用美国上市公司股票补充模型可读的中英文名称，并把现有行业、主题和价值链本体的中英文标签展开到股票标签及关联边产物中。

本次只修改股票信息、标签和关联产物，不增加新闻、预测、交易、定时任务或其他系统功能。中文名称不参与行业分类推断，也不改变既有标签状态。

## 字段设计

股票池保留现有 `Name` 以兼容已有消费者，并新增：

- `NameEN`：英文证券名称，来自 Nasdaq Stock Screener。
- `NameCN`：模型展示使用的中文名称。
- `NameCNStatus`：`binance_official`、`public_verified` 或 `candidate_translation`。
- `NameCNSourceUri`：中文名称的直接来源或翻译来源说明 URI。
- `NameCNConfidence`：来源对应的置信度。

股票标签表新增：

- `NameEN`、`NameCN`。
- `SectorLabelEN`、`SectorLabelCN`。
- `IndustryLabelEN`、`IndustryLabelCN`。

股票—标签关联边新增：

- `TargetLabelEN`、`TargetLabelCN`。

关联边的目标可能是行业、主题或价值链节点；两种标签均从 canonical ontology nodes 按代码连接，禁止根据代码文本临时翻译。

## 中文公司名来源优先级

1. Binance 简体中文股票页展示名称，状态为 `binance_official`。
2. 能通过 SEC CIK 或股票代码严格对应的可信公开中文名称，状态为 `public_verified`。
3. 前两级缺失时使用机器翻译候选，状态为 `candidate_translation`；不得冒充官方名称。

同一股票只采用最高优先级且身份匹配无冲突的名称。所有来源均记录 URI、观察时间和置信度。发现代码、CIK 或发行人冲突时不得采用冲突来源；改用英文证券名生成 `candidate_translation`，并同时进入名称复核清单。

## 数据流与产物

1. 读取现有 Binance 股票池、Nasdaq 英文证券名和 SEC 身份。
2. 建立以 `Symbol + CIK` 为主键约束的中文名称映射。
3. 按来源优先级选择中文名，并记录来源状态和置信度。
4. 将双语名称连接到股票池和股票标签表。
5. 将本体节点的 `LabelEN`、`LabelCN` 连接到直接及推断关联边。
6. 重新生成 CSV、Parquet、manifest 和复核清单；Parquet 继续作为模型主文件。

## 异常处理

- 中文名称为空、非中文、与代码/CIK 冲突或来源不可追溯时，不标记为已验证；必须降级到可追溯的 `candidate_translation`，不能留下无状态名称。
- 机器翻译必须保持候选状态，并允许后续由官方名称覆盖。
- 不允许用中文名称推断或修正行业分类。
- CSV 继续遵守 `keep_default_na=False` 读取契约，避免股票代码 `NA` 被解析为空值。

## 验收标准

- 3,394 只股票的 `NameEN` 和 `NameCN` 均非空。
- 每条中文公司名都有状态、来源和置信度。
- 所有已编码行业一级和二级标签均包含本体中的中英文名称；待定代码使用明确的 `Unclassified` / `待分类` 展示值，同时保留原有 `pending` 状态和待定原因，不伪造本体代码。
- 所有股票—标签关联边的目标代码均存在，且目标中英文标签完整。
- 原股票数量、可买性、经营性证券过滤、SEC 身份状态、标签状态数量和源数据哈希不发生意外变化。
- 抽查 AAPL、NVDA、MSFT、TSLA、TSM 等常见公司，并对候选翻译进行分层抽样。
- 全量测试、数据不变量检查和独立复核通过。
