# PulseTrade 新闻优先完整工作流设计

## 文档状态与授权边界

- 日期：2026-08-24
- 状态：取代此前“模型 Top50 在新闻之前”的版本，成为当前唯一目标设计
- 上游研究：`2026-08-24-news-first-selection-and-position-lifecycle-research.md`
- 目标：整合既有股票范围、新闻、模型、人工 Top15、AI Top5、空仓/持仓决策、监控与前瞻验证
- 本文只定义 research/paper 目标，不授权代码实施、数据刷新、账户、资金、订单、部署或实盘

## news_to_top50_scope

本阶段的 active contract 只有新闻资格到条件化 H18 Top50。五个有序信息时点为
`universe_captured_at_utc`、`news_content_cutoff_utc`、`collection_frozen_at_utc`、
`review_completed_at_utc`、`information_cutoff_utc`；另有独立的
`artifact_created_at_utc`，不参与信息可得性判断。

输入必须绑定 `CanonicalUniverseSnapshotV1`、`ProviderAuditBundleV1`、`ReviewApproval`、
`SourceRatingDecisionSnapshotV1` 和 `ValidatedRankingCandidateScope`。新闻采集同时使用
`SYMBOL_DIRECT` 与 `EVENT_DISCOVERY` 两类 query channel。

workflow root 固定为
`outputs/news_first_workflow/{signal_date}/{workflow_id}/`，根部包含
`workflow_manifest.json`、`inputs/` 和 `derived/`。eligibility 只允许 JSON 工件：
`derived/news_eligibility_snapshot.json`。

V1 exact 10 input keys: `workflow_manifest,canonical_stock_manifest,canonical_stock_pool,canonical_universe,ranking_input,model_artifact,archive_decision,news_query,news_annotation,source_rating`

V2 exact 19 input keys: `workflow_manifest,canonical_stock_manifest,canonical_stock_pool,canonical_universe,ranking_input,model_artifact,archive_decision,news_query,news_annotation,source_rating,event_tag_manifest,event_tag_rules,event_tag_effects,event_actor_effects,event_tag_sources,event_discovery_queries,stock_tag_exposure,stock_exposure,verified_relationship`

本阶段明确排除：Top15、Top5、holdings、monitoring、execution remain pending and are not implemented here。

其余长篇章节保留为解释性历史材料；不得覆盖本 scoped contract。

## 一、冻结的业务顺序

```text
既有 canonical 股票范围
  → 实时新闻扫描与新闻资格
  → 新闻合格候选池
  → 模型 Top50
  → 人工 Top15
  → AI Top5
  → 读取组合状态
       ├─ 空仓：生成 paper 买入计划
       └─ 有仓：KEEP / WATCH / REDUCE / REPLACE / EXIT
  → 多时间尺度监控
  → 前瞻结算与资格判断
```

不再允许正式工作流先生成全市场模型 Top50、再给新闻做 overlay。旧路径只保留为实验对照。

## 二、不可变决策

1. 继续使用现有 canonical 股票范围，不重建股票池。
2. 新闻是模型前置资格层；新闻不直接改写模型分。
3. 新闻资格包含 `PASS_CATALYST` 和 `PASS_CLEAR`，避免把“有正面标题”错误当成唯一合格条件。
4. 资格池少于 50 或新闻查询不完整时失败关闭，不静默补数。
5. 人工必须审阅 50 行并恰好选 15；AI 只能从这 15 只中恰好选 5。
6. AI Top5 是排序后的推荐名单；当前 `max_positions=3` 不变，因此 #1–#3 是目标仓位候选，#4–#5 是替补/挑战者。
7. 持仓替换必须使用成本后优势和 no-trade band，不能只看新排名。
8. 实时新闻/价格只触发复核；日频模型不因盘中噪声连续重跑。
9. 账户或 ledger 不一致、数据陈旧、订单状态未知时失败关闭。
10. research、paper qualified 与 live authorization 是不同状态；本文永远不产生 live 授权。

## 三、现有模块映射

| 领域 | 复用模块 | 目标职责 | 关键缺口 |
| --- | --- | --- | --- |
| 股票范围 | `stock_catalog_runtime.py`、`stock_catalog.py`、`security_master.py`、`universe.py` | 新闻扫描和排名初始范围 | 将 release/hash 写入 workflow identity |
| 新闻采集 | `research_archive.py` | 保存原始文章、published/ingested 时间 | 实时查询完成度与全范围 run status |
| 新闻治理 | `news/source_rating_archive_catalog.py` | 唯一 publisher/文章身份、全局去重 | 暴露决策所需文章快照 |
| 来源证据 | `news/source_rating_archive_provider.py` | 覆盖、传播、staleness 代理 | 不承担公司事件方向判断 |
| 来源评级 | `news/source_rating_service.py` 等 | 只读 final snapshot | 当前 final 未发布，正式字段必须为空 |
| 旧新闻 overlay | `market_overlays.py` | legacy 对照 | 不再参与正式候选或硬 veto |
| 模型排名 | `features.py`、`model.py`、`pipeline.py`、`selection.py` | 在新闻合格池内生成 Top50 | 需要显式 universe 参数和条件化身份 |
| 人工复核 | `review.py`、`ui.py` | Top50→Top15 | 当前不是 50 行全覆盖严格合同 |
| AI 决策 | 尚无独立模块 | Top15→Top5 | 需要冻结输入/输出合同 |
| 风险计划 | `risk.py`、`execution_prices.py` | 仓位、止损、目标、相关性、成本 | 与组合状态机连接 |
| paper 执行 | `automation.py`、`binance_stocks.py` | paper intent、幂等 ledger | 缺账户持仓/订单真相对账闭环 |
| 研究验证 | `portfolio_backtest.py`、`forward_validation.py`、`model_promotion.py` | 配对实验和前瞻 gate | 扩展新闻资格、人类、AI和替换臂 |

## 四、统一身份与时间合同

每次决策生成唯一 `workflow_id`，至少绑定：

- canonical catalog release、manifest hash、symbol list hash；
- `information_cutoff_utc`、交易日、时区和市场状态；
- 新闻 run ID、查询覆盖、archive corpus hash、article snapshot hash；
- 来源评级 generation 或 `UNPUBLISHED`；
- 新闻 taxonomy/规则版本；
- 模型 ID、模型 SHA、特征版本、H18 horizon；
- 人工量表版本、AI 提示词 hash、AI 模型 ID/推理强度；
- 组合约束、成本模型、替换阈值、冷却期、风险规则版本；
- paper ledger snapshot hash；如无账户读取能力，显式 `account_snapshot=UNAVAILABLE`。

文章必须同时满足：

```text
published_at_utc <= information_cutoff_utc
ingested_at_utc  <= information_cutoff_utc
```

任一冻结文件不可原地覆盖；变更生成新 workflow/version。

## 五、新闻资格层

### 5.1 处理顺序

```text
全范围 query status
  → 复用 ArchivePublisherCatalog 的文章身份和全局去重
  → entity role / relevance
  → event type / direction / materiality
  → novelty / independent sources / syndication
  → final source rating（若不存在则 UNPUBLISHED）
  → per-symbol eligibility
```

不得在新适配层再造 publisher ID、文章 ID 或全局去重算法。

### 5.2 资格输出

每只股票必须输出：

- `query_status`：`COMPLETE_WITH_NEWS/COMPLETE_NO_NEWS/FAILED/STALE`；
- `eligibility`：`PASS_CATALYST/PASS_CLEAR/REVIEW_REQUIRED/EXCLUDE_EVENT_RISK/DATA_INVALID`；
- 主要事件、证据 URL、公司角色、相关性、新颖度；
- 独立来源和转载数量；
- 来源评级状态，只有 final 才能填数值；
- 规则命中、人工复核需要、决定原因。

### 5.3 失败关闭

以下任一条件使整批状态停在 `NEWS_INVALID`：

- 有 symbol 未得到查询状态；
- cutoff 后文章进入快照；
- 新闻 run 未完成、数据陈旧或 corpus identity 不一致；
- 资格通过集合少于 50；
- 文章身份没有来自现有 catalog；
- preliminary 被当作 final 使用。

## 六、条件化模型 Top50

模型只接收 `PASS_CATALYST + PASS_CLEAR` 的冻结 symbol list。输出恰好 50 只，至少包含：

- `model_score` 和 `conditional_model_rank`；
- 新闻资格和主要事件摘要；
- 模型/candidate-pool/input hashes；
- 可投资性、价格/基本面完整性状态；
- `legacy_full_universe_rank` 仅可用于实验对照，不参与正式决策。

模型不得读取人工/AI决定，不得因新闻直接加减 `model_score`。

## 七、人工 Top15 和 AI Top5

### 7.1 人工 Top15

人工必须审阅全部 50 行，每行写：

- `selected/rejected`；
- 标准原因码和自由文本理由；
- 主要新闻/基本面/模型证据；
- 风险和失效条件；
- 决策者、时间和 packet hash。

最终必须恰好 15 只，否则状态为 `HUMAN_PENDING`。

### 7.2 AI Top5

AI 只能读取冻结 Top15 packet，只能从中输出：

- 恰好 5 只，按 1–5 排序；
- #1–#3 的目标组合角色；
- #4–#5 的替补/挑战者角色；
- 每只选择理由、反方证据、主要风险、失效条件；
- 组合集中度/相关性说明；
- `ai_model_id`、推理强度、提示词 hash、工具/来源清单和输出 hash。

AI 不得扩展候选、修改人工决定、联网补充未入包资料、读取凭证或发订单。

## 八、组合状态机

```text
SELECTION_READY
  → POSITION_STATE_UNKNOWN ──> HALT_REVIEW
  → EMPTY
       → PLAN_BUY（最多 3 仓）
       → USER/PAPER_GATE
  → HOLDING
       → HOLDINGS_RECONCILED
       → KEEP / WATCH / REDUCE / REPLACE / EXIT
       → USER/PAPER_GATE
```

### 8.1 当前账户边界

现有代码没有被确认具备 broker position snapshot 与 ledger 对账闭环。因此：

- 第一阶段只接受显式 paper position snapshot；
- 不能把调用方传入的一个 `current_positions` 数字称为账户真相；
- 未实现逐 symbol 数量、成本、未完成订单和成交回报对账前，状态不得进入自动执行；
- 账户读取、凭证和 broker 集成需要新授权。

### 8.2 空仓计划

空仓时，AI Top5 的前 3 只进入候选组合优化，输出计划数量、参考入场、止损、目标、风险预算、相关性、成本和失效条件。#4–#5 只作为替补。输出是 research/paper plan。

### 8.3 有仓复核

现有持仓和 Top5 挑战者在同一快照下比较。决策优先级：

1. 数据/账户/订单不一致 → `HALT_REVIEW`；
2. 风险硬触发或确认逻辑失效 → `EXIT`；
3. 组合风险恶化 → `REDUCE`；
4. 成本后优势大于冻结阈值，风险不恶化且冷却期满足 → `REPLACE`；
5. 落在 no-trade band → `KEEP`；
6. 证据矛盾 → `WATCH`。

替换采用一出一进，不允许先买后发现超过 `max_positions`。

## 九、监控设计

### 9.1 新闻事件监控

- 新文章到达只生成新事件快照和 `REVIEW_TRIGGER`；
- 先做文章身份、实体、事件、相关性和新颖度，再评估方向；
- 模糊或来源不足事件不能自动退出；
- 确认重大风险可建议 `EXIT_RISK`，仍需 paper/user gate。

### 9.2 价格与风险监控

- 监控止损、波动、成交量/流动性、相关性、组合集中度和异常报价；
- 行情陈旧或异常不产生交易方向，只产生 halt；
- 风险触发和普通排名变化使用不同优先级。

### 9.3 状态与执行监控

- 每个 intent、order、fill、cancel 和 position snapshot 有稳定 identity；
- 检测重复订单、超限数量/价格、超过仓位上限和未知订单；
- paper/live 边界、kill switch、审计日志和恢复步骤独立；
- 未对账时 fail closed。

## 十、实验与资格

| 实验 | 目的 |
| --- | --- |
| `FULL_UNIVERSE_MODEL_TOP50` | 旧顺序基线 |
| `NEWS_ELIGIBLE_MODEL_TOP50` | 新闻资格层增量 |
| `HUMAN_TOP15` | 人工增量 |
| `AI_TOP5` | AI增量 |
| `AI_TOP3_EXECUTABLE` | 当前 3 仓约束下真实 paper 组合 |
| `NO_TRADE_BAND` / `IMMEDIATE_REPLACE` | 替换缓冲的成本后增量 |
| `AI_WITH_NEWS` / `AI_NEWS_HIDDEN` | AI阶段新闻增量 |

资格层级：

- `research_ready`：合同、身份、回放和失败关闭通过；
- `paper_validating`：前瞻样本积累中；
- `paper_qualified`：达到冻结样本期和成本后门槛；
- `live_execution_authorized=false`：除非未来另立范围并明确授权。

历史回测不能计入前瞻样本门槛。策略阈值、来源 generation、taxonomy、模型或持仓上限变化都创建新 experiment ID。

## 十一、统一工件

```text
outputs/news_first_workflow/<signal_date>/<workflow_id>/
  workflow_manifest.json
  input_snapshot.json
  news_query_status.json
  news_article_snapshot.json
  news_eligibility_snapshot.csv
  candidate_pool.json
  conditional_top50.csv
  human_review_packet.json
  human_top15_decision.json
  ai_review_packet.json
  ai_top5_decision.json
  position_snapshot.json
  position_reconciliation.json
  portfolio_decision.json
  paper_trade_plan.json
  monitor_events.jsonl
  realized_outcomes.json
  status.json
```

## 十二、验收定义

1. 正式路径严格按新闻资格→模型 Top50→人工 Top15→AI Top5执行。
2. 现有 catalog 是唯一新闻文章和 publisher identity 核心。
3. 新闻查询、双时点、相关性、新颖度和来源状态可回放。
4. 少于 50 个合格候选时失败关闭。
5. 人工 50 行全覆盖/恰好15，AI恰好5且只能来自15。
6. Top5 和最大持仓3分开表达，未修改配置。
7. 空仓与有仓路径、no-trade band 和替换成本有明确合同。
8. 未对账、数据陈旧或订单未知时不产生可执行意图。
9. 所有自动执行、账户、部署和 live 开关保持关闭。
10. 工程完成只说明工作流可用，不说明策略有效。

## 十三、明确不做

- 不重建股票池或第二套新闻去重系统；
- 不把新闻直接加入模型分或训练新模型；
- 不自动发布来源评级；
- 不修改 `max_positions=3`；
- 不实现账户/凭证/broker 接入；
- 不自动买入、换仓或退出；
- 不部署，不开启 live。
