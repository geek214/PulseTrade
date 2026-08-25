# PulseTrade「模型 Top50 → 人工 Top15 → AI Top5」策略整改设计

> 2026-08-24 状态：本文的人机整改要求已并入 `docs/superpowers/specs/2026-08-24-complete-research-workflow-design.md`；后者补齐了全项目模块图，并明确复用 `source_rating_archive_catalog.py` 的现有新闻 identity/全局去重核心。

## 文档状态

- 日期：2026-08-23
- 状态：整改实施基线；本文件本身不授权代码修改、模型重训、模拟盘启动或实盘交易
- 适用范围：当前 IVV 大盘股研究池、现有 18 个交易日 LightGBM 排名模型、人工复核与 AI 最终组合选择
- 核心流程：`模型 Top50 → 冻结新闻证据包 → 人工固定筛选 Top15 → AI 从该 Top15 中固定选择 Top5`
- 安全状态：保持 `project.execution_enabled=false`、`execution.live_enabled=false`

## 一、整改结论

当前最需要整改的不是股票池，也不是立即重训模型，而是补齐真实决策流程的定义、留痕、回放和增量归因。

现有历史评估只验证了两条机械基线：模型 Top50 和模型直接 Top5。它没有验证人工 Top15，更没有验证 AI 在人工 Top15 内选择 Top5。因此：

1. 已完成的 Top50/Top5 历史包是有效的模型基线，但不是当前混合策略的业绩证明。
2. 实际策略应正式定义为三层漏斗，而不是把人工和 AI 当作不可追踪的临时操作。
3. 人工 Top15 与 AI Top5 必须使用同一时点冻结的数据，各自保留完整决策记录，才能判断哪一层增加或损害了收益。
4. AI Top5 的首要职责是组合构建和风险约束，不是在 Top15 之外重新发明股票，也不能无记录地覆盖人工选择。
5. 在真实流程通过配对验证前，不改模型、不扩股票池、不宣称策略有效、不推进模拟盘资格或实盘。

整改后的判断链为：

```text
冻结数据与模型版本
        ↓
模型生成 Top50（候选发现层）
        ↓
对 Top50 生成点时新闻证据包（不改变模型排名）
        ↓
人工在截止时点前选出恰好 Top15（信息复核层）
        ↓
AI 只能在该 Top15 内选出恰好 Top5（组合构建层）
        ↓
按冻结的建仓、持有/退出、成本和风控规则模拟
        ↓
分别归因模型、人工和 AI 的增量贡献
```

## 二、已经核实的项目基线

### 2.1 现有资产继续复用

- 股票目录已经建成，不重建。权威入口为 `data/stocks/binance_us_stock_manifest.json` 指向的 `canonical_artifacts`。
- 当前模型研究范围是固定的当前 IVV Top400 与权威股票目录的交集，现有覆盖为 397 只股票。
- 当前主模型是已有的 18 个交易日 LightGBM 横截面排名模型；历史评估明确披露固定当前成分与幸存者偏差，不能声称点时成分有效。
- 历史命令采用信号日后下一交易日开盘成交、18 个交易日退出、40 bps 往返成本为主情景，并保留 20/70 bps 压力情景。
- 工程验收已通过：397 项测试通过，最终复核为 0 Critical / 0 Important / 0 Minor。

### 2.2 当前历史基线结果

验证区间为模型生产训练截止日之后的 `2026-06-30..2026-07-28`，共 20 个信号日，结算至 `2026-08-21`。20 个信号日样本很小，只能用于发现问题，不能形成稳定策略结论。

| 指标 | 模型 Top50 基线 | 模型直接 Top5 诊断 |
|---|---:|---:|
| 年化收益 | 12.008% | 14.823% |
| Sharpe | 0.821 | 0.707 |
| 最大回撤 | -4.750% | -5.998% |
| 相对 SPY 年化超额 | -5.566% | -3.193% |
| 研究门槛 | 未通过 | 未通过 |
| 主要失败原因 | 相对 SPY 超额不为正 | 相对 SPY 超额不为正；Sharpe 低于 0.80 |

这组结果说明：集中到 5 只股票提高了同期绝对收益，但没有证明战胜基准，也没有证明风险调整后表现改善。更不能由此推断人工 Top15 或 AI Top5 有效。

### 2.3 当前人工复核路径的实际能力

当前 `pulsestock/review.py` 接受 5 至 15 个用户所选代码，并调用 `pulsestock/risk.py` 的贪心相关性重排。当前重排分数是：

```text
review_score = model_score - 0.12 × 与已选股票的最大正相关系数
```

相关性使用最近 60 天数据。该逻辑是一个可复现的分散化基线，但还不是本文定义的“AI Top5”：

- 它只处理模型分和两两相关性；
- 它未利用人工选择理由、事件风险、证据质量、行业/因子暴露和组合层成本；
- 它没有对 AI 相对该确定性基线的增量价值做验证。

### 2.4 当前退出规则存在口径差异

- 历史组合评估按固定 18 个交易日退出。
- 交互式交易计划使用 ATR、结构低点、止损上下限和最低收益风险比；当前配置为单笔账户风险 0.5%、ATR 倍数 1.8、止损距离 1.5% 至 8%、最低收益风险比 2、目标上限 20%。

两种退出策略不能混在同一业绩结论中。整改期间应作为两个独立实验臂保留，直到以相同信号、成交和成本假设完成比较。

### 2.5 现有新闻模块的能力与阻塞

项目不是没有新闻模块，而是已有三段尚未闭环的能力：

1. `pulsestock/research_archive.py` 已把 Yahoo Finance Search 新闻保存到 `data/research/companies/<SYMBOL>/news/articles.jsonl`；当前有 400 个文件、6,173 条有效记录、125 个 publisher，399 个股票目录至少有一条新闻。
2. `pulsestock/market_overlays.py` 已按 72 小时窗口、24 小时半衰期计算标题短语分，并以 `0.10 × news_score` 加入 `decision_score`；部分短语可直接触发 `news_veto`。
3. `pulsestock/news/` 已有来源身份、可靠性/影响力双轴、immutable snapshot、registry/service、干预和调度。2026-08 preliminary 覆盖 125 个来源，但全部调整为 0，状态仍为 `not_published`，没有 final 工件或 `latest.json`。

当前新闻最新发布时间为 `2026-07-28T04:04:11Z`，相对本文日期已约 25.5 天，不能满足 72 小时正式决策窗口。现有标题叠加不处理跨目录去重、公司主体相关性、事件角色、新颖度、来源评级或独立来源数，也没有在真实混合流程中通过样本外验证。

新闻整改详细研究见 `docs/superpowers/specs/2026-08-23-news-module-integration-research.md`。正式方案是复用现有采集和来源评级基础，新增只读新闻证据适配层；不再造采集器，不自动发布来源评级，不立即训练新闻模型。

## 三、整改边界

### 3.1 本次整改允许的内容

1. 固化 Top50、人工 Top15、AI Top5 三层职责和输入输出合同。
2. 定义人工与 AI 决策记录、原因码、时间戳、证据和版本要求。
3. 定义配对回测/影子验证实验、归因指标和验收门槛。
4. 规定固定 18 日退出与 ATR 止盈止损的独立验证口径。
5. 将现有新闻归档和来源评级接入人工/AI证据包，并定义点时、去重、相关性、新颖度、来源状态和消融验证。
6. 规定后续实施阶段、停止条件和禁止事项。

### 3.2 明确排除

- 不重建或扩展股票池，不修改 397 只模型研究范围。
- 不重训、调参、换模型、挖新特征或引入新的模型家族。
- 不修改现有历史基线包，不把事后人工观点补写成当时决策。
- 不重建新闻采集器、不抓取付费正文、不自动发布 preliminary 来源评级、不安装 FinBERT 或训练新闻收益模型。
- 不接券商、不使用账户或凭证、不下单、不转账、不部署、不发布、不启用实盘开关。
- 不用这 20 个历史信号日调优人工规则、AI 提示词或组合参数后，再把同一批数据称为样本外结果。

## 四、三层决策职责

### 4.1 第一层：模型 Top50——候选发现

模型层只负责从固定研究范围中给出可排序的候选，不负责最终持仓。

必须冻结：

- 信号日期、信息截止时间和最早允许成交时间；
- 模型文件及 SHA-256、特征版本、配置版本；
- 397 只研究范围与权威目录版本；
- 每只股票的 `model_score`、`model_rank`、关键特征快照和数据新鲜度；
- 恰好 50 只候选；不足 50 只时失败关闭，不静默缩小样本。

禁止：

- 用人工 Top15 或 AI Top5 的结果回改 Top50 排名；
- 在已知未来收益后重算当日候选；
- 将当日缺失数据用未来数据填补。

### 4.2 第二层：人工 Top15——信息复核

人工层的价值假设是补充模型当时没有表达好的新信息、语境和尾部风险，而不是凭直觉重复模型排名。

#### 允许使用的信息

- 截止时点前已经公开的 SEC 文件、公司公告、业绩会和指引变化；
- 与 18 个交易日持有期相关的明确催化剂或事件风险；
- 会计质量、治理、诉讼、监管和资本结构风险；
- 数据质量、停牌、流动性或可交易性异常；
- Top50 内行业、主题、商业模式或事件暴露的高度重复；
- 对模型结论的明确反证，但必须附来源和失效条件。

#### 禁止的做法

- 使用决策截止时点之后的信息、价格或新闻；
- 事后补录“当时的理由”；
- 用“看好”“感觉强”“大概率涨”等不可验证描述代替证据；
- 每次改变入选数量；人工必须从冻结 Top50 中选出恰好 15 只；
- 把 Top50 之外的股票静默加入 Top15；
- 因看到后续收益而修改评分量表、理由码或选择记录。

#### 每次必须记录的字段

| 字段 | 要求 |
|---|---|
| `symbol` | 必须来自当日冻结 Top50 |
| `decision` | `include` 或 `exclude`；最终恰好 15 个 `include` |
| `decision_timestamp_utc` | 实际决定时间 |
| `information_cutoff_utc` | 可使用信息的最晚时间 |
| `reason_codes` | 至少一个标准原因码 |
| `evidence_urls` | 对关键判断提供可回查来源；没有来源时明确为空 |
| `one_sentence_thesis` | 一句话说明为何相对其他 Top50 更值得进入 Top15 |
| `invalidation_condition` | 什么事实会推翻该选择 |
| `confidence` | 固定 1 至 5，不允许自由尺度 |
| `reviewer` | 记录执行者，不匿名 |

#### 标准原因码

- `CATALYST_CONFIRMED`：持有期内催化剂已由公开证据确认。
- `GUIDANCE_CHANGE`：管理层指引或市场预期发生可验证变化。
- `EVENT_RISK`：财报、监管、诉讼、并购等事件使风险不对称。
- `ACCOUNTING_RISK`：会计质量或财务口径存在明确疑点。
- `GOVERNANCE_RISK`：治理或管理层可信度风险。
- `LIQUIDITY_RISK`：点差、成交或可交易性不足。
- `DATA_QUALITY`：输入数据缺失、异常或新鲜度不足。
- `THEME_DUPLICATION`：与已入选股票的行业/主题风险高度重复。
- `MODEL_DISAGREEMENT`：人工基于可引用证据明确反对模型。
- `NO_ORTHOGONAL_EDGE`：没有发现超出模型已有信息的增量依据。

人工阶段需要记录完整 50 只的入选/排除结果，而不是只保存 15 只赢家，防止无法回放选择过程。

### 4.3 第三层：AI Top5——受约束的组合构建

AI 的任务定义为：在冻结的人工 Top15 内，在不改变候选范围的前提下，兼顾预期收益、人工证据、相关性、行业/因子集中、事件风险、流动性和交易成本，选择恰好 5 只。

AI 不是自由选股器。它不得：

- 选择 Top15 之外的股票；
- 使用截止时点之后的信息；
- 隐瞒无法读取、无法核验或相互冲突的证据；
- 因“常识”补造财务数据、新闻或预测；
- 静默改变持有期、成本、仓位、风险限制；
- 用同一批已结算结果反复修改提示词直至得到好结果。

#### AI 的固定输入

1. 冻结 Top15 及其 Top50 原始模型分与排名。
2. 人工对全部 Top50 的决策记录，重点包含 Top15 理由、来源和失效条件。
3. 截止时点可用的波动率、ATR、60 日相关性、行业/主题和流动性信息。
4. 明确的建仓、持有/退出、成本、仓位和组合约束。
5. 与人工阶段完全相同、已冻结 SHA-256 的 `news_evidence_packet.json`；不得在 AI 阶段刷新或补入新文章。
6. 本轮允许使用的其他外部资料清单；所有外部资料必须带发布时间与访问时间。

#### AI 的硬门槛

- 输入不是恰好 15 只，失败关闭。
- 任一入选股票不在冻结 Top15，失败关闭。
- 输出不是 5 只互不重复的股票，失败关闭。
- 数据或证据超出截止时点，失败关闭。
- 价格、流动性或关键风险字段无效时，不允许静默通过。
- 模型、提示词、工具、配置、资料清单任一版本无法记录，整轮不得进入资格样本。

#### AI 的固定输出

- `selected_top5`：5 只正式选择；
- `alternates`：2 只有顺序的替补，但不计入正式组合；
- 对 Top15 全部 15 只给出 `selected` 或 `rejected` 及标准化理由；
- 每只 Top5 的选择理由、主要风险、失效条件和证据引用；
- 组合的行业/主题分布、最大两两相关性、波动和流动性摘要；
- 相对“模型直接 Top5”与“当前相关性重排 Top5”的差异解释；
- `ai_model_id`、模型快照/版本、推理强度、提示词 SHA-256、工具清单、执行时间和输出 SHA-256；
- `confidence` 与 `uncertainties`，不得用确定性语言掩盖证据不足。

#### 选择原则

AI 应最大化保留模型与人工的有效确信，同时减少不能获得补偿的组合风险。实际目标函数、权重和约束必须在进入验证前固定并版本化。本文不凭当前 20 个信号日反推最优权重。

当前 `model_score - 0.12 × max_positive_correlation` 继续作为确定性对照臂，不直接被包装成 AI，也不在验证前删除。

### 4.4 横向新闻证据层——只提供证据，不重排 Top50

新闻层位于模型 Top50 之后，同时服务人工和 AI；它不是第四个选股器。正式混合流程必须先以 `with_overlays=False` 冻结原始 `model_rank` Top50，再生成新闻证据包。

每篇规范新闻至少记录：文章/事件簇 ID、目标股票、公司角色、相关性、事件类型与方向、发布时间、摄取时间、截止时间、新颖度、独立来源数、转载数、publisher/source_id、来源评级状态、可靠性、影响力、旧短语诊断分、复核状态和 URL。

规则如下：

- 同 ID/link 或高度相似标题全局去重；转载增加传播计数，不伪装成多条新信息。
- 公司相关性分为 `DIRECT/RELATED/AMBIGUOUS/UNRELATED`；模糊或仅弱关联报道不进入方向判断。
- 可靠性只影响证据可信度，影响力只描述传播/注意力，二者不合成单一权威分。
- `SourceRatingService` 只读取 final snapshot。当前没有 `latest.json` 时写入 `rating_status=UNPUBLISHED`，评级字段为空，绝不读取 preliminary。
- 文章必须同时满足 `published_at_utc <= cutoff` 和 `ingested_at_utc <= cutoff`。
- 必须区分 `QUERY_SUCCESS_NO_NEWS`、`QUERY_SUCCESS_WITH_NEWS`、`QUERY_FAILED` 和 `STALE`；没有文章不能代替完成采集的证据。
- 现有 `news_score/news_veto` 仅作为 `LEGACY_PHRASE_OVERLAY` 诊断。标题短语命中只能产生 `NEWS_REVIEW_REQUIRED`，不能自动阻断正式混合策略。
- 只有 SEC/监管/公司原始发布，或两个独立且已 final 评级为 A/B、置信度至少 0.80 的来源一致报道，才能标记 `CONFIRMED`。新闻稿分发渠道属于 issuer statement，不算两个独立来源。

新闻用于人工的 `CATALYST_CONFIRMED/GUIDANCE_CHANGE/EVENT_RISK/ACCOUNTING_RISK` 等原因码，也用于 AI 检查事件集中、催化剂、来源质量与不确定性。初始阶段不把新闻分加入 LightGBM，也不凭当前归档反推最优新闻权重。

## 五、组合与交易规则必须统一

### 5.1 入场与成本

- 所有实验臂使用同一信号截止时间和下一有效交易日开盘入场规则。
- 主报告继续使用 40 bps 往返成本，并同时报告 20/70 bps 压力情景。
- 缺失价格、无效报价或超出流动性限制必须明确拒绝，不得前向填充或事后换股。

### 5.2 仓位

第一阶段采用等权 Top5 作为可解释主基线；风险预算/优化权重只能作为单独实验臂，不能覆盖等权结果。

若后续引入优化器，至少要显式约束：

- 单一股票、行业和主题集中度；
- 组合波动、最大两两相关性和共同行业/因子暴露；
- 换手、点差、成交量参与率和交易成本；
- 约束不可行时失败关闭，不能偷偷放宽。

### 5.3 退出

必须并行保留、分别报告：

- `EXIT_H18`：下一交易日开盘进入，固定 18 个交易日退出；与当前模型目标一致。
- `EXIT_ATR`：按已冻结的 ATR 止损、目标和仓位规则退出。

二者的交易、NAV、成本和门槛必须分开。只有同一实验臂内可以比较模型、人工和 AI，不允许将 H18 的入场与 ATR 的有利退出片段拼成一个结果。

## 六、配对验证与增量归因

### 6.1 同日实验臂

每个合格信号日必须从同一冻结快照同时生成以下实验臂：

| 代码 | 组合 | 用途 |
|---|---|---|
| `A_TOP50_MODEL` | 模型 Top50 等权 | 现有模型宽组合基线 |
| `B_TOP5_MODEL` | 模型排名前 5 等权 | 集中度基线 |
| `C_TOP15_MODEL` | 模型排名前 15 等权 | 判断人工 Top15 的直接对照 |
| `D_TOP15_HUMAN` | 人工 Top15 等权 | 测量人工阶段整体增量 |
| `E_TOP5_CORR` | 从人工 Top15 用当前相关性重排选 5 | AI 的确定性组合构建对照 |
| `F_TOP5_AI` | AI 从同一人工 Top15 选 5 | 真实目标策略 |
| `G_TOP15_RANDOM` | 在 Top50 内按约束随机选 15，多次重复 | 排除人工结果只是抽样运气 |
| `H_TOP5_RANDOM` | 在人工 Top15 内按约束随机选 5，多次重复 | 排除 AI 结果只是集中抽样运气 |
| `F_TOP5_AI_NO_NEWS` | 同一人工 Top15、同一 AI/约束，但隐藏新闻字段 | 测量 AI 阶段新闻的增量 |

所有实验臂必须共享信息截止、可交易集合、入场、退出、成本、行业分类和价格数据。随机臂必须固定种子并保存完整抽样分布，而不是只挑一个有利样本。

### 6.2 归因公式

- 人工增量：`D_TOP15_HUMAN - C_TOP15_MODEL`，同时与 `G_TOP15_RANDOM` 分布比较。
- AI 增量：`F_TOP5_AI - E_TOP5_CORR`，并辅助比较 `F_TOP5_AI - B_TOP5_MODEL` 与 `H_TOP5_RANDOM` 分布。
- 完整策略价值：`F_TOP5_AI - A_TOP50_MODEL` 以及 `F_TOP5_AI - SPY`。
- 集中化影响：`B_TOP5_MODEL - A_TOP50_MODEL`。
- AI 新闻增量：`F_TOP5_AI - F_TOP5_AI_NO_NEWS`。由于人工 Top15 已可能使用新闻，这不是完整的人类新闻因果效应。
- 人工与 AI 的风险影响必须与收益影响同时报告，不能只报告收益差。

### 6.3 核心指标

- 扣成本绝对收益、相对 SPY 超额收益、信息比率、Sharpe、最大回撤、Calmar；
- 每期命中率、Top-K 目标收益、Rank IC、收益分布尾部；
- 换手、交易成本、拒单率、成交量参与率和现金占比；
- 单股、行业、主题、因子和事件集中度，最大/平均两两相关性；
- 人工覆盖率、理由码分布、证据完整率、人工覆盖模型排名的程度；
- AI 选择稳定性、重复运行一致性、无效输出率、引用可核验率和覆盖人工意见的频率；
- 各阶段相对其直接对照的成对日收益差及置信区间。
- 新闻查询覆盖/失败/新鲜度、DIRECT/RELATED 比例、去重率、novelty、独立来源数、来源评级状态、事件类型和 `F_TOP5_AI` 相对无新闻 AI 的增量。

### 6.4 过拟合控制

- 验证前冻结人工量表、原因码、AI 提示词、模型版本、组合约束和主指标。
- 改一次规则就产生新的实验版本，不得与旧版本拼接。
- 探索样本、选择样本和最终验证样本分开；同一结算结果不能既调参又验收。
- 记录尝试过的全部规则和提示词，不只保存表现最好的版本。
- 对多次试验使用多重检验控制，并报告 Deflated Sharpe Ratio；具备足够组合试验历史时再估计 Probability of Backtest Overfitting。
- 20 个现有信号日只作为初始诊断，不允许据此优化后宣布通过。

## 七、数据与审计留痕

每个信号日创建不可变决策目录，建议结构如下：

```text
data/decision_ledger/<experiment_id>/<signal_date>/
├── decision_manifest.json
├── top50_snapshot.csv
├── top50_snapshot.json
├── news_evidence_packet.json
├── human_top15_decision.json
├── ai_top5_decision.json
├── portfolio_constraints.json
├── trade_plan_h18.json
├── trade_plan_atr.json
└── realized_outcomes.json
```

`decision_manifest.json` 至少包含：

- 实验 ID、信号日、信息截止时点、最早成交时点；
- 模型、特征、提示词、配置、目录、价格和来源清单的版本及 SHA-256；
- 新闻查询批次、文章归档、事件 taxonomy、去重/相关性规则、来源评级 generation 或 `UNPUBLISHED` 标记及新闻包 SHA-256；
- 人工执行者、AI 模型 ID、推理强度、工具版本；
- Top50、Top15、Top5 的数量和成员哈希；
- 入场、退出、成本、仓位、风险和随机种子；
- 数据缺失、拒绝、人工覆盖、AI 不确定性和异常事件；
- `research_only=true`、`live_execution_authorized=false`。

决策文件先写入、计算哈希并冻结，再允许读取结算收益。结算文件只能追加结果，不能覆盖原决策。

## 八、验收门槛

### 8.1 数据与工程门槛

- 100% 的合格信号日都能回放到相同 Top50、Top15 和 Top5。
- Top50/Top15/Top5 数量分别严格为 50/15/5；越界即失败关闭。
- 全部选择都满足集合包含关系：`Top5 ⊂ Top15 ⊂ Top50`。
- 决策时间、信息截止和来源发布时间不存在未来泄漏。
- 人工和 AI 决策字段、理由、证据、哈希和版本完整率为 100%。
- Top50 50 只全部具有明确新闻查询状态；未来 published/ingested 文章为 0；跨目录重复文章不能重复计分；来源 final 缺失时不得出现正式评级数值。
- 相同冻结输入下，确定性对照臂可完全复现；AI 若不能确定性复现，必须保存重复运行分布且固定采样参数。

### 8.2 人工层门槛

人工阶段只有同时满足以下条件，才算提供了增量证据：

- `D_TOP15_HUMAN` 扣成本后的配对超额相对 `C_TOP15_MODEL` 为正；
- 相对 `G_TOP15_RANDOM` 分布不是普通抽样结果；
- 最大回撤、行业/主题集中和换手没有突破冻结风险门槛；
- 增量不是由一只股票、一个行业或单一事件贡献。

### 8.3 AI 层门槛

AI 阶段只有同时满足以下条件，才算提供了增量证据：

- `F_TOP5_AI` 扣成本后的配对超额相对 `E_TOP5_CORR` 为正；
- 风险调整收益不低于确定性对照，且回撤、相关性和行业集中没有恶化到门槛外；
- 相对 `H_TOP5_RANDOM` 分布不是普通抽样结果；
- 引用、原因、约束、版本和不确定性记录完整；
- 没有越出 Top15、未来泄漏、静默换股或事后改提示词。
- `F_TOP5_AI` 相对 `F_TOP5_AI_NO_NEWS` 的扣成本增量单独报告；未为正时不得声称 AI 新闻层增加价值。

### 8.4 组合研究与模拟盘门槛

延续项目已有研究门槛：

- 40 bps 往返成本后，相对 SPY 的组合年化超额为正；
- 年化 Sharpe 至少 0.80；
- 最大回撤不差于 -20%；
- 最大行业权重不超过 40%；
- 交易、持仓、现金与 NAV 精确对账；
- 固定输入复现相同实验身份和报告。

这只允许产生 `research_candidate`。进入 `paper_qualified` 还必须满足：

- 至少 6 个自然月的前瞻影子运行；
- 至少 90 个已经完整结算的 18 日信号快照；
- 实现成本后前瞻超额为正；
- 前瞻 Sharpe 至少 0.50，最大回撤不差于 -20%；
- 无未解决的数据、目录哈希、对账、漂移或滑点警报。

历史回填的人工/AI 决策不得计入这 90 个前瞻快照。即使人工或 AI 某一层表现良好，只要完整 `F_TOP5_AI` 没有通过组合门槛，最终策略仍不合格。

## 九、整改实施顺序

### P0：先补测量闭环

1. 冻结本文定义、人工量表、原因码、AI 输入输出和实验臂。
2. 建立不可变决策账本，保证 Top50、Top15、Top5 同时点留痕。
3. 复用现有新闻归档，建立点时、去重、实体相关、事件、新颖度和来源状态证据包；不改模型排名。
4. 将真实人工 Top15 与 AI Top5 接入历史/影子评估，但不改模型。
5. 把固定 H18 与 ATR 退出拆成两个独立报告。
6. 先用少量历史日期做端到端可回放探针，只验证数据链和归因，不用于选参数。

### P1：完成配对影子验证

1. 每个新信号日同步运行 A 至 H 实验臂。
2. 同步保存 AI 无新闻消融臂，并按事件类型、相关性、新颖度和来源状态分层报告；人工新闻因果效果只有在事前盲化/随机展示设计下才能声称。
3. 按月审计数据完整性，按季度做一次预先约定的中期分析。
4. 满足至少 6 个月和 90 个完整结算快照后，才作资格判断。
5. 若人工、AI 或新闻不增加价值，保留更简单的通过臂，不为维持复杂流程而放宽门槛。

### P2：仅在证据指出具体瓶颈时研究模型变更

只有在能够区分以下问题后，才另立设计研究整改：

- Top50 模型本身没有稳定 alpha；
- 人工 Top15 删除了有效信号；
- AI Top5 过度集中或没有超越确定性相关性重排；
- 退出、仓位或成本吞噬信号；
- 固定当前成分造成历史估计偏差。

任何重训、调参、新特征或新模型都属于新范围，不能借本文件直接实施。

## 十、停止条件

出现以下任一情形，本轮实验停止纳入资格样本，但保留失败记录：

- 无法证明信息截止时点，或发现未来泄漏；
- Top50/Top15/Top5 数量或集合关系错误；
- 人工理由、AI 版本、提示词、来源或哈希缺失；
- 新闻查询未覆盖 Top50、归档过期、新闻包缺哈希、未来摄取/发布时间泄漏，或代码读取未发布的来源评级；
- 组合约束不可行、成交数据无效、NAV 无法对账；
- 规则在看到结算结果后被无版本修改；
- 长任务 10 分钟没有产生有意义的阶段产物，或超过标定上限/两倍基线；
- 用户未授权的账户、资金、部署、发布或实盘动作成为必需条件。

## 十一、需要在实施前冻结的五项选择

以下项目必须在写代码前形成版本化配置；推荐默认值用于启动研究，不代表已经授权实施：

1. **AI 身份**：固定具体模型快照、推理强度、工具和采样参数，禁止自动漂移到“最新模型”。
2. **事件规则**：默认不自动排除财报期股票，但必须显式标记和限制组合事件集中度；如决定排除，需创建新实验版本。
3. **仓位规则**：主实验默认等权 Top5；风险预算作为独立对照，不覆盖等权结果。
4. **退出规则**：H18 为模型一致性主实验；ATR 为独立实务实验；两者分别验收。
5. **新闻规则**：正式流程默认不使用标题硬 veto；冻结 24h/72h/7d 窗口、公司相关性、事件 taxonomy、新颖度、独立来源和 source-rating fallback。来源评级从 `UNPUBLISHED` 变为 final generation 时创建新实验版本。

## 十二、整改完成定义

本整改不是以“做出一个 Top5 列表”为完成，而是以下条件全部成立：

1. 任一历史或新信号日都能从冻结输入完整重放 Top50 → Top15 → Top5。
2. 人工和 AI 的选择、排除、证据、版本、风险与异常都有不可变记录。
3. A 至 H 实验臂在相同条件下形成配对结果，能把人工增量与 AI 增量分开。
4. H18 与 ATR 退出不再混用业绩口径。
5. 新闻包可点时重放，来源评级 publication 边界未被绕过，标题 veto 不再替代事件确认。
6. 研究报告明确显示每层相对直接对照以及 AI 新闻消融是增加价值、无差异还是损害价值。
7. 未满足研究与前瞻门槛时，系统保持研究状态和全部实盘开关关闭。

## 十三、证据来源

### 项目内证据

- `docs/superpowers/specs/2026-08-23-institutional-research-validation-design.md`：现有股票池、模型范围、组合门槛和纸面资格定义。
- `docs/superpowers/specs/2026-08-23-historical-out-of-sample-evaluation-design.md`：历史样本外窗口、Top-K 一致性和研究包合同。
- `.superpowers/sdd/2026-08-23-historical-out-of-sample-evaluation/final-audit.md`：397 项测试、20 个信号日、Top50/Top5 指标与最终门槛结论。
- `pulsestock/review.py`、`pulsestock/risk.py`：当前人工选择入口和相关性重排实现。
- `pulsestock/portfolio_backtest.py`、`config.yaml`：固定 18 日退出与 ATR 风险计划的当前口径。
- `pulsestock/research_archive.py`、`pulsestock/market_overlays.py`、`pulsestock/news/`：现有新闻采集、标题叠加和来源评级基础。
- `docs/superpowers/specs/2026-08-23-news-module-integration-research.md`：本地新闻库存、外部方法研究、目标证据合同和接入边界。

### 外部研究依据

- [MSCI — The Common Language of Portfolio Construction](https://www.msci.com/downloads/web/msci-com/research-and-insights/paper/the-common-language-of-portfolio-construction/the-common-language-of-portfolio-construction.pdf)：投资观点、风险暴露、约束和执行应分层表达，组合构建不能等同于信号排名。
- [BlackRock — Augmented Investment Management](https://www.blackrock.com/institutions/en-us/insights/thought-leadership/investment-actions/augmented-investment-management)：将 alpha 预测通过风险、成本和约束转化为组合，并保留人类专业判断。
- [State Street — How AI Is Transforming Investment Management](https://www.ssga.com/us/en/institutional/insights/how-ai-is-transforming-investment-management-state-street-strategic-approach)：AI 应优先服务于透明、稳健、可解释的排序和风险预算，人类判断仍是治理中心。
- [IOSCO — AI Use Cases, Risks and Challenges in Capital Markets](https://www.iosco.org/library/pubdocs/pdf/IOSCOPD822.pdf)：明确人机职责、输入输出留痕、覆盖记录、独立验证和可追踪性。
- [Bailey et al. — The Probability of Backtest Overfitting](https://www.davidhbailey.com/dhbpapers/backtest-prob.pdf)：重复尝试并选择最佳回测会制造假发现，需要记录全部试验并评估过拟合概率。
- [NBER Working Paper 21329](https://www.nber.org/system/files/working_papers/w21329/w21329.pdf)：从大量信号或组合中选择会带来严重的多重检验偏差。
- [Integrated Alpha Modeling](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=1978156)：alpha 的可预测性、衰减、风险、换手和成本需要在同一组合构建框架内衡量。
- [AlphaAgents](https://arxiv.org/abs/2508.11152v1)：角色分工、日志和人工复核可作为多智能体研究流程参考；该论文属于较新研究，不作为业绩有效性的权威证明。
- [LSEG Machine Readable News](https://www.lseg.com/content/dam/data-analytics/en_us/documents/fact-sheets/machine-readable-news-and-quantitative-data-factsheet.pdf)：机构新闻数据把公司实体、相关性、新颖度、情绪、事件与点时时间戳分开提供。
- [RavenPack News Analytics](https://www.ravenpack.com/products/edge/data/news-analytics)：新闻处理的通用字段包括实体、事件 taxonomy、相关性、新颖度和时间属性；供应商收益宣传不作为本项目业绩证明。
- [Tetlock — Giving Content to Investor Sentiment](https://www.columbia.edu/~pt2238/papers/Tetlock_Media_Sentiment_JF.pdf)：媒体悲观可能反映短期价格压力和流动性/情绪，而不一定是新的基本面信息。
- [Ke, Kelly, Xiu — Predicting Returns With Text Data](https://www.nber.org/system/files/working_papers/w26186/w26186.pdf)：监督文本分数需要与目标和语料匹配，fresh/stale 新闻的作用强度和吸收期不同。

## 最终约束

本文只定义整改方案。后续实施必须另行获得用户“开始实施”的明确指令，并继续遵守项目硬范围：任何未在实施任务中明确授权的扩展、重训、交易、部署或实盘动作均不得执行。
