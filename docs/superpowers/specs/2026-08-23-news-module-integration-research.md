# PulseTrade 新闻模块接入混合选股流程调研

> 2026-08-24 取代说明：本文原先研究的是“模型 Top50 后接新闻证据”，该正式顺序已被用户的新需求取代。新闻文章身份和全局去重仍必须复用 `pulsestock/news/source_rating_archive_catalog.py`；当前主流程改为“新闻资格 → 条件化模型 Top50 → 人工 Top15 → AI Top5”，以 `docs/superpowers/specs/2026-08-24-news-first-selection-and-position-lifecycle-research.md` 和 `docs/superpowers/specs/2026-08-24-complete-research-workflow-design.md` 为准。本文仅保留为历史研究证据。

## 调研范围与结论

本调研回答一个窄问题：项目已经有新闻采集、标题叠加和来源评级，如何复用这些现成能力，把新闻可靠地接入 `模型 Top50 → 人工 Top15 → AI Top5`，而不是再造采集器或直接训练新的新闻模型。

结论是：

1. 项目确实已有新闻基础设施，但当前是三段未闭环能力：公司新闻归档、标题短语叠加、来源评级。
2. 正式混合策略不应继续把标题短语分直接当作 alpha，也不应让单条关键词标题触发硬否决。
3. 应新增一个只读“新闻证据适配层”，完成点时过滤、全局去重、公司相关性、事件分类、新颖度和来源状态绑定，再把证据包交给人工 Top15 与 AI Top5。
4. 模型 Top50 必须先按冻结的原始模型分产生；新闻只在 Top50 之后进入复核层，避免无法区分模型与新闻的贡献。
5. 已有来源评级目前只有 preliminary，没有最终 `latest.json`。下游不得读取 preliminary 充当正式评级，也不得因接入需求自动发布。
6. 当前本地新闻最新发布时间为 `2026-07-28T04:04:11Z`，相对 2026-08-23 已约 25.5 天；在 72 小时窗口下属于过期数据。实施前必须区分“没有新闻”和“没有完成本次采集”。

## 调研方法

使用 Exa 对 4 个方向运行 12 个检索，累计审阅 68 个搜索结果，并深读 7 个一手或高信号来源：

1. 机构/数据商的机器可读新闻方法；
2. 新闻情绪、事件、新颖度与收益关系的学术研究；
3. 公司实体识别、来源可信度、时间对齐和去重；
4. 新闻信号回测的泄漏、稀疏性和多重检验风险。

筛选时优先使用机构方法说明、同行评议/工作论文和直接实践者材料；数据商的业绩宣传只作为流程证据，不作为 PulseTrade 能获得相同收益的证明。

## 一、项目现有能力核验

### 1.1 公司新闻归档已经存在

`pulsestock/research_archive.py` 已经通过 Yahoo Finance Search 按股票采集新闻，保存到：

```text
data/research/companies/<SYMBOL>/news/articles.jsonl
```

每条记录已有：

- `id`、`symbol`、`title`、`publisher`、`link`；
- `published_at_utc`、`ingested_at_utc`；
- `related_symbols`；
- `source=yahoo_finance_search`。

当前本地只读统计：

| 项目 | 当前值 |
|---|---:|
| 新闻文件 | 400 |
| 有效文章行 | 6,173 |
| 格式错误行 | 0 |
| 至少有一条新闻的股票目录 | 399 |
| 唯一 publisher | 125 |
| 最早发布时间 | 2026-06-27 |
| 最新发布时间 | 2026-07-28T04:04:11Z |

现有归档足以建设审查证据包，但不等于实时、完整或点时正确的历史新闻数据库。Yahoo 按 ticker 搜索还会返回“与该代码相关但并非以该公司为主体”的文章。例如本地 `A` 目录第一条标题主体是 Stryker，而 `A` 只是 `related_symbols` 之一。这证明公司相关性不能再由存储目录名直接推断。

### 1.2 当前标题叠加已经参与最新排名

`pulsestock/market_overlays.py` 当前实现：

- 72 小时回看；
- 24 小时半衰期；
- 正负短语表；
- `news_score ∈ [-1, 1]`；
- `decision_score = model_score + 0.10 × news_score + 0.05 × sector_market_score`；
- 命中破产、欺诈/会计/SEC 调查、下调指引、增发、召回等短语可设置 `news_veto=true`；
- `trade_allowed` 会被标题 veto 直接关闭。

它的优点是简单、点时过滤已存在、未来标题不会进入指定 `as_of`。主要缺口是：

- 只看标题，不处理否定、引用、主体/客体和事件角色；
- 不使用 `publisher`、`related_symbols`、来源评级、独立来源数；
- 不做跨股票目录的全局文章去重；
- 没有相关性和新颖度；重复转载可能被多次计权；
- 数值权重 0.10 与硬 veto 没有在真实 Top50→Top15→Top5 流程中通过样本外验证；
- 有效的 20 日历史 Top50/Top5 包没有验证新闻叠加。

因此该逻辑可以保留为 `LEGACY_PHRASE_OVERLAY` 诊断对照，但不应作为整改后混合策略的正式新闻定义。

### 1.3 来源评级系统已经完成基础工程

`pulsestock/news/` 已经包含：

- 来源身份与 parent/variant 模型；
- 可靠性和影响力两个独立轴；
- 证据、置信度、覆盖率和 A—E 可靠性等级；
- immutable preliminary/final 工件、manifest、registry/service；
- 月度调度、干预、比较和发布流程；
- 研究归档驱动的 publisher catalog 和证据 provider；
- 完整的聚焦测试集。

当前生产事实：

- 2026-08 preliminary 含 125 个来源；
- 干预覆盖全部 125 个来源和 250 条证据；
- 125 个可靠性/影响力调整全部为 0；
- 状态为 `intervention_complete`、`not_published`；
- `data/news/source_ratings/latest.json` 不存在；
- `final/` 没有最终工件。

`SourceRatingService` 的合同明确只读 final snapshot。没有 manifest 时抛出稳定的 `RatingNotAvailableError`，preliminary 不能作为下游正式数据。这一边界必须保留。

## 二、外部研究得到的共识

### 2.1 公司相关性和事件类型先于情绪

[LSEG Machine Readable News](https://www.lseg.com/content/dam/data-analytics/en_us/documents/fact-sheets/machine-readable-news-and-quantitative-data-factsheet.pdf) 将每篇文章映射到公司标识，并同时提供公司情绪、相关性、新颖度和事件主题；其风险用例首先问“文章真正与哪些公司相关”“是新信息还是重复报道”。

[RavenPack News Analytics](https://www.ravenpack.com/products/edge/data/news-analytics) 也把实体、事件、相关性、新颖度和时间属性作为独立字段，而不是一个统一情绪分。其材料来自数据供应商，业绩宣传需要谨慎，但字段设计反映了机构新闻数据的通用结构。

[FactSet/Alexandria](https://insight.factset.com/resources/at-a-glance-alexandria-contextual-text-analytics-acta-equity-datafeed) 明确把 entity identification 称为新闻数据质量的核心差异，并在示例研究中只保留对该公司 relevance=1 的报道。它还按事件类型拆分盈利、并购、指引、运营和管理层事件。

对 PulseTrade 的含义：目录名或 `related_symbols` 出现不能自动等于“这条新闻主要影响该股票”。新闻证据必须包含公司角色和相关性；没有把握时标记 `AMBIGUOUS`，不能计入方向分或硬否决。

### 2.2 新颖度、重复转载和传播程度必须分开

LSEG 和 RavenPack 都单独输出 novelty/relevance。Ke、Kelly 与 Xiu 的 [NBER Working Paper 26186](https://www.nber.org/system/files/working_papers/w26186/w26186.pdf) 发现，在其 Dow Jones Newswires 样本中，新鲜新闻的效应比相似旧闻大约高 70%；旧闻约两天被价格吸收，新鲜新闻约四天被吸收。

对 PulseTrade 的含义：

- 相同 ID/link 或高度相似标题的转载应形成一个事件簇；
- “来源多”可能表示传播广度，不等于多条独立新信息；
- `novelty`、`independent_source_count` 和 `syndication_count` 必须分别保存；
- 新闻影响通常比 18 日模型目标更短，应先作为复核、催化剂和风险上下文，而不是直接改 18 日模型分。

### 2.3 来源可靠性与影响力不能合成一个权威分

现有 PulseTrade 来源评级把可靠性与影响力分开，这与机构实践一致：可靠性回答“内容是否值得信”，影响力回答“传播是否可能影响定价/注意力”。一个高影响力社交来源可能不可靠，一个可靠的小型专业来源可能影响力有限。

接入规则应为：

- `reliability_score/tier/confidence` 只影响证据置信和是否允许升级为确认事件；
- `influence_score` 只描述传播/注意力，不提高事实可信度；
- 新闻文章的正负方向不能乘以影响力后伪装成更可靠；
- preliminary、unpublished 或 unrated 的来源保持空值并带状态，不能偷偷使用类别先验。

### 2.4 新闻可能是情绪/流动性信号，不一定是基本面信息

Tetlock 的 [Giving Content to Investor Sentiment](https://www.columbia.edu/~pt2238/papers/Tetlock_Media_Sentiment_JF.pdf) 发现媒体悲观与短期价格压力和交易量相关，随后存在反转；论文并不支持将所有媒体负面语气解释为新的基本面坏消息。

MSCI 的 [News Sentiment 因子研究](https://www.msci.com/research-and-insights/paper/introducing-news-sentiment-a-systematic-equity-strategy-factor) 把事件驱动情绪与综合情绪分开，并将其作为系统化股票因子和风险暴露，而不是单条新闻的确定交易命令。

对 PulseTrade 的含义：新闻必须标注用途：`CATALYST`、`RISK_EVENT`、`ATTENTION`、`SENTIMENT` 或 `UNRESOLVED`。纯负面语气不能自动等同于长期负 alpha。

### 2.5 金融语境需要专用语言处理，但当前不应立即训练

Loughran-McDonald [金融词典](https://sraf.nd.edu/loughranmcdonald-master-dictionary/) 说明通用词典会把大量金融术语误判，金融文本需要专用的负面、正面、不确定、诉讼和 modal 类别。NBER 26186 进一步说明，面向收益预测训练的文本分数可能优于通用字典，但这需要严格的训练/验证隔离。

对 PulseTrade 的含义：

- 当前短语表可作为可解释基线，不应被称为成熟 NLP；
- 初期整改先完成证据、实体、事件、时间和来源结构，不安装 FinBERT、不训练文本收益模型；
- 后续如研究 FinBERT 或监督文本模型，必须另立范围，使用时间顺序切分、完整尝试登记和独立样本外验证。

## 三、目标新闻证据架构

```text
现有 ResearchArchiveCollector
        ↓
articles.jsonl（保留 published + ingested 两个时间）
        ↓
点时过滤：published_at <= cutoff 且 ingested_at <= cutoff
        ↓
全局去重/事件簇：ID → link → normalized headline similarity
        ↓
公司相关性：DIRECT / RELATED / AMBIGUOUS / UNRELATED
        ↓
事件分类：GUIDANCE / EARNINGS / CAPITAL_RAISE / M&A / REGULATORY /
          LITIGATION / PRODUCT_RECALL / CYBER / MANAGEMENT /
          BUYBACK_DIVIDEND / OTHER
        ↓
新颖度、独立来源数、转载数、发布时间与资料 URL
        ↓
可选 final SourceRatingService 绑定
        ↓
Top50 news_evidence_packet.json
        ├── 人工 Top15：证据、风险、失效条件
        └── AI Top5：事件集中、来源质量、相关性和不确定性
```

模型 Top50 在新闻包之前冻结，新闻不改变 `model_score/model_rank`。正式混合流程调用 `build_latest_ranking(..., with_overlays=False)`，另行生成新闻证据包。现有 `apply_market_overlays` 保留为历史兼容/诊断路径。

## 四、新闻证据合同

每篇规范文章至少包含：

| 字段 | 含义 |
|---|---|
| `article_id` / `event_cluster_id` | 原始文章和去重事件簇身份 |
| `symbol` / `entity_role` | 目标股票与主体/关联/不明角色 |
| `entity_relevance` | `DIRECT/RELATED/AMBIGUOUS/UNRELATED` |
| `event_type` / `event_direction` | 事件类别与方向，不能只存总情绪 |
| `published_at_utc` / `ingested_at_utc` | 公开时间与系统知道时间 |
| `information_cutoff_utc` | 决策可用信息截止 |
| `novelty_days` / `similarity_score` | 与该公司历史相似事件的距离 |
| `independent_source_count` | 独立 publisher 数量 |
| `syndication_count` | 重复/转载文章数量 |
| `publisher` / `source_id` | 原始 publisher 与稳定来源身份 |
| `rating_status` | `FINAL/UNPUBLISHED/UNRATED/UNAVAILABLE` |
| `reliability_score/tier/confidence` | 仅 final snapshot 可填 |
| `influence_score` | 独立保存，不作为事实可信度 |
| `headline_rule_score` | 旧短语分，仅诊断 |
| `review_required` | 需要人工/AI 核验，不等于 veto |
| `source_url` | 可回查资料 |

Top50 每只股票还需要一行汇总：事件数、直接相关数、新颖事件数、确认/待核验事件、来源状态分布、最近事件时间、数据查询状态和数据新鲜度。

## 五、硬否决与来源政策

### 5.1 默认不再使用标题硬否决

正式混合流程中，现有 `news_veto` 改为只读诊断字段。命中“bankruptcy”“SEC investigation”等标题短语只产生 `NEWS_REVIEW_REQUIRED`，原因是标题可能是否定句、引用他人、讨论另一家公司或重复旧闻。

### 5.2 确认事件的最低条件

只有以下任一条件成立，事件才可标记 `CONFIRMED`：

1. 可回查的 SEC 文件、公司正式公告或监管机构原始发布；
2. 至少两个独立 publisher 的一致报道，且二者在已发布 final 来源快照中为 A/B 级、置信度至少 0.80。

PR Newswire、Business Wire、GlobeNewswire 等发行渠道属于 `ISSUER_STATEMENT`，可证明公司发布了某项声明，但不能算两个独立新闻来源。没有 final 来源快照时，第 2 条不可使用。

即使事件确认，系统也不自动下单；它最多使人工/AI使用 `EVENT_RISK` 等原因码排除股票。任何自动阻断都需要独立验证和新的授权。

## 六、时间与新鲜度规则

- 文章必须同时满足 `published_at_utc <= cutoff` 和 `ingested_at_utc <= cutoff`。
- 信号包必须记录该 Top50 在截止前是否实际完成查询；“查询成功但无新闻”与“未查询/查询失败”分开。
- 72 小时是当前短期窗口；另保留 7 日事件风险窗口，但两者分开汇总。
- 数据采集完成时间晚于最早成交时间时，该期新闻证据不合格。
- 文章更新、标题修改或迟到收录作为新 generation 追加，不回写旧决策包。
- 当前本地数据已超过 72 小时，任何现在生成的正式新闻包都必须标记 `NEWS_DATA_STALE`。

## 七、验证设计

### 7.1 工程验证

- Top50 全部 50 只都有 `QUERY_SUCCESS_NO_NEWS / QUERY_SUCCESS_WITH_NEWS / QUERY_FAILED / STALE` 状态。
- 相同输入、截止时点和规则版本产生相同文章簇、相关性和事件标签。
- 任一未来 published/ingested 文章不得进入包。
- 全局同 ID/link 只能形成一个文章身份，转载只增加 syndication。
- final rating 缺失时评级字段为空且 `rating_status=UNPUBLISHED`；绝不读取 preliminary。
- 新闻包 SHA-256 进入人工、AI 和实验 manifest。

### 7.2 新闻增量验证

主策略继续使用 A—H 实验臂。另增加新闻消融：

- `F_TOP5_AI_NO_NEWS`：同一人工 Top15、同一 AI 模型与约束，但隐藏新闻字段；用于测量 AI 阶段新闻的增量。
- 人工阶段如需证明新闻因果增量，必须采用事前随机的“先隐藏/后展示”或独立评审设计；仅按原因码统计不能声称因果。
- 按事件类型、DIRECT/RELATED、novelty、来源状态和 24h/72h/7d 窗口报告结果。
- 新闻指标只使用冻结的前瞻快照，不把当前 2026-06-27..07-28 归档事后加工成资格证据。

### 7.3 晋级限制

- 在至少 6 个自然月、90 个完整结算快照前，新闻层只处于 shadow 状态。
- `F_TOP5_AI` 相对 `F_TOP5_AI_NO_NEWS` 的扣成本增量必须为正，风险与集中度不恶化。
- 新闻事件收益不能由一个事件类别、一只股票或单一来源驱动。
- 规则、来源快照或事件 taxonomy 改变即产生新 experiment ID。
- 来源评级从 `UNPUBLISHED` 变为某个 final generation 时，必须创建新实验版本，不能与旧样本直接拼接。

## 八、实施决策

### 立即纳入整改计划

1. 复用现有 collector 和 6,173 行归档，不新建采集系统。
2. 新增只读新闻证据适配层和不可变 `news_evidence_packet.json`。
3. 正式 Top50 使用无 overlay 的原始模型排名。
4. 新闻进入人工 Top15 与 AI Top5 的证据包、风险和事件集中控制。
5. 现有标题短语分和 veto 降级为诊断/复核提示。
6. final SourceRatingService 可选注入；没有 final 时明确降级，不读 preliminary。
7. 增加新闻新鲜度、点时、去重、实体相关、来源状态和消融验证。

### 当前不做

- 不再造新闻采集器，不购买或接入 LSEG/RavenPack/FactSet 数据。
- 不自动发布 125 个来源评级。
- 不安装 FinBERT，不训练新闻收益模型，不把新闻加入 LightGBM 特征。
- 不抓取付费正文，不绕过网站限制，不添加凭证。
- 不用新闻自动下单、调整实盘仓位或启用实盘开关。

## 九、来源质量说明

| 来源 | 用途 | 质量与限制 |
|---|---|---|
| [LSEG MRN](https://www.lseg.com/content/dam/data-analytics/en_us/documents/fact-sheets/machine-readable-news-and-quantitative-data-factsheet.pdf) | 点时、实体、相关性、新颖度和风险用例 | 一线数据供应商方法资料；产品宣传不作为收益证明 |
| [RavenPack](https://www.ravenpack.com/products/edge/data/news-analytics) | 实体/事件 taxonomy、novelty、temporal scoring | 行业实践者；具体业绩声明有销售偏差 |
| [FactSet/Alexandria](https://insight.factset.com/resources/at-a-glance-alexandria-contextual-text-analytics-acta-equity-datafeed) | entity identification、relevance=1、事件分类 | 数据商实务案例；示例结果较旧且不可直接外推 |
| [MSCI News Sentiment](https://www.msci.com/research-and-insights/paper/introducing-news-sentiment-a-systematic-equity-strategy-factor) | 新闻作为系统因子与风险暴露 | 机构研究；摘要可公开核验，完整论文受访问限制 |
| [Tetlock 2007](https://www.columbia.edu/~pt2238/papers/Tetlock_Media_Sentiment_JF.pdf) | 情绪、价格压力、交易量和反转 | 同行评议研究；市场级媒体样本不等于个股交易规则 |
| [Ke, Kelly, Xiu 2019](https://www.nber.org/system/files/working_papers/w26186/w26186.pdf) | 监督文本、fresh/stale、吸收期 | NBER 工作论文/后续学术研究；使用高质量 Newswire 数据 |
| [Loughran-McDonald](https://sraf.nd.edu/loughranmcdonald-master-dictionary/) | 金融语境词典与通用词典误判 | 学术维护的官方资源；词典仍不能代替实体和事件理解 |

## 最终判断

新闻模块不是“没有做”，而是“基础设施已做、决策接入没有做完”。整改应围绕消费边界和证据质量：现有采集器负责留下原始记录，来源评级负责回答来源属性，新证据适配层负责文章/事件/公司/时间结构，人工和 AI 才负责最终判断。任何阶段都不能越级把 preliminary 评级、标题关键词或过期归档包装成已验证 alpha。
