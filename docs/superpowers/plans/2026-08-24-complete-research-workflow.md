# PulseTrade 新闻优先完整工作流实施计划

## 计划状态

- 日期：2026-08-24
- 依据：`docs/superpowers/specs/2026-08-24-complete-research-workflow-design.md`
- 本文件是后续实施计划，不代表本轮已经授权实施
- 当前授权仅到文档；代码、配置、数据、账户和交易均未改动

## 一、目标与硬边界

目标流程：

```text
新闻资格 → 条件化模型 Top50 → 人工 Top15 → AI Top5
→ 空仓 paper 计划 / 有仓保持与替换建议 → 监控 → 前瞻验证
```

实施期间必须保持：

- canonical 股票范围不变；
- 现有新闻 catalog 继续唯一拥有 publisher/文章 identity 和全局去重；
- 模型不训练、不替换；
- preliminary 来源评级不发布、不消费；
- `execution_enabled=false`、`mode=paper`、`max_positions=3` 不变；
- 不接账户、不读取凭证、不下真实订单、不部署。

任何扩大这些边界的依赖必须停止并请求新授权。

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

## 二、执行策略与模型路由

本计划属于 Standard/Deep 交界：跨新闻、排名、人机决策、组合状态和验证，但第一阶段完全本地、可逆、paper-only。

只有用户明确授权委派时才使用子代理。届时按任务难度路由：

| 工作 | 建议执行者 | 推理强度 | 理由 |
| --- | --- | --- | --- |
| 架构、新闻资格语义、持仓/执行安全边界 | 主流程或 `gpt-5.6-sol` | high/xhigh | 金融语义和跨模块风险高 |
| 标准多文件合同、CLI、配置接线 | `gpt-5.6-terra` | high | 多文件但边界明确 |
| 固定 schema、fixture、机械文档和常规测试 | `luna-worker` | fixed max | 有界、可逆、验收清楚 |
| 简单查找、字段核对和小型文档修订 | 主流程直接做，或 `gpt-5.6-terra` | low | 委派开销通常大于收益 |
| 最终安全审计 | 主流程 | high | 必须统一核对范围和证据 |

不得为了“用了高级模型”而上调，也不得把复杂边界判断交给简单模型。

## 三、阶段和依赖

```text
P0 合同冻结
 ├─ P1 新闻决策快照
 │    └─ P2 新闻资格池
 │          └─ P3 条件化 Top50
 │                └─ P4 人工 Top15
 │                      └─ P5 AI Top5
 └─ P6 position/reconciliation 合同
        └─ P7 空仓/有仓组合决策
P5 + P7 → P8 监控事件 → P9 paper 编排 → P10 验证与文档
```

## 四、任务清单

### Task 0：冻结合同、范围和基线

- [x] 写 `workflow_manifest`、状态枚举和不可变 hash 合同。
- [x] 记录允许交付物和明确排除项。
- [x] 固定 canonical release、H18 model、新闻 taxonomy、人工量表、AI prompt、成本/风险规则版本。
- [x] 将当前 `execution_enabled=false`、`mode=paper`、`max_positions=3` 写入基线测试。
- [x] 建立小型端到端 fixture，先验证每个阶段都能产生进度工件。

验收：同一 fixture 可生成相同 workflow ID；任何越界配置使测试失败。

### Task 1：扩展现有新闻 catalog 的只读决策快照

所有权：`pulsestock/news/source_rating_archive_catalog.py` 及聚焦测试。

- [x] 在不改变现有身份算法的前提下暴露文章级不可变记录。
- [x] 保留 article key、publisher/source ID、symbol occurrences、published/ingested、link/title 和 corpus hash。
- [x] 为点时过滤、稳定排序、重复目录和转载补充测试。
- [x] 不新增第二套扫描器、publisher normalization 或 dedup。

验收：既有来源评级测试不变；同一 corpus/cutoff 得到相同 snapshot hash。

### Task 2：新增新闻决策证据与资格层

所有权：新的薄适配模块，例如 `pulsestock/news/decision_evidence.py`，以及 schema/test。

- [x] 接收 canonical symbols、catalog snapshot、query status、cutoff 和 final rating snapshot。
- [x] 生成 entity role/relevance、event type/direction/materiality、novelty、independent source/syndication；第一阶段以全局去重 article cluster 作为 independent evidence 代理，并保留全部 source IDs 与转载计数。
- [x] 生成五种 eligibility：`PASS_CATALYST/PASS_CLEAR/REVIEW_REQUIRED/EXCLUDE_EVENT_RISK/DATA_INVALID`。
- [x] final rating 缺失时输出 `UNPUBLISHED` 和空值，禁止读 preliminary。
- [x] 任何 symbol 查询状态缺失、陈旧或失败使整批 `NEWS_INVALID`。
- [x] 合格集合少于 50 输出 `NEWS_POOL_INSUFFICIENT`。

验收：未来信息、错误实体、重复转载、来源未发布、查询失败和不足50均有失败测试。

### Task 3：让现有模型支持冻结候选池内的 Top50

所有权：排名入口、selection 合同和聚焦测试。

- [ ] 为正式排名入口增加显式候选 symbol list/snapshot identity。
- [ ] 固定 H18 和无 legacy overlay。
- [ ] 输出恰好50、无重复、有限分数和 conditional rank。
- [ ] 将 candidate pool/model/input hashes 写入输出。
- [ ] 保留 full-universe ranking 仅作实验基线。

验收：候选集合外股票绝不出现；输入少于50时失败；新闻不得修改 model score。

### Task 4：严格人工 Top15 合同

所有权：review schema、CLI/UI 最小接线和测试。

- [ ] 生成恰好50行的冻结 review packet。
- [ ] 每行记录选择、原因码、证据、风险和失效条件。
- [ ] 未审完50行、重复 symbol、不是恰好15时保持 `HUMAN_PENDING`。
- [ ] 决定文件绑定 reviewer、时间和 packet hash。

验收：只接受 Top50 子集的恰好15只，任何未来收益字段不得进入 packet。

### Task 5：AI Top5 文件合同

所有权：AI packet builder/validator 和测试；不接在线 AI API。

- [ ] 从冻结 Top15 生成 AI packet。
- [ ] 验证恰好5只、有序、均属于Top15。
- [ ] 标记 #1–#3 主选、#4–#5 替补/挑战者。
- [ ] 强制理由、反方证据、风险、失效条件和组合角色。
- [ ] 记录模型 ID、推理强度、prompt/tool/source/output hashes。

验收：AI 不能扩展候选或触发订单；不完整输出保持 `AI_PENDING`。

### Task 6：position snapshot 与对账合同

所有权：新的只读 position schema/reconciliation；不新增 broker 凭证接入。

- [ ] 定义逐 symbol 数量、成本、可用数量、未完成订单、成交回报和 snapshot 时间。
- [ ] 第一阶段只支持明确标记的 paper snapshot。
- [ ] 对账 paper snapshot 与 `ExecutionLedger`；未知/重复/悬挂订单标记 mismatch。
- [ ] 废止仅凭 `current_positions` 数字宣称已完成账户对账的路径。
- [ ] account snapshot 不可用时显式 `UNAVAILABLE`。

验收：任一 mismatch 进入 `HALT_REVIEW`，不得生成可执行 intent。

### Task 7：空仓和有仓组合决策

所有权：portfolio decision schema/service 和测试。

- [ ] `EMPTY`：从 AI #1–#3 生成最多3仓 paper plan。
- [ ] `HOLDING`：给每个持仓生成 KEEP/WATCH/REDUCE/REPLACE/EXIT。
- [ ] 实现交易成本、滑点、不确定性缓冲、冷却期和 no-trade band 的配置化合同。
- [ ] 替换必须一出一进，预检查最大仓位、相关性和风险预算。
- [ ] 阈值初始仅用于 shadow/paper，不能写成已验证参数。

验收：榜单小幅变化不会自动换仓；未对账或超3仓时失败关闭。

### Task 8：多时间尺度监控事件

所有权：monitor schema/orchestrator，paper-only。

- [ ] 新闻新事件生成 review trigger，不直接生成订单。
- [ ] 价格/风险触发和普通排名变化分级。
- [ ] 数据陈旧、行情异常、ledger mismatch 生成 halt。
- [ ] 模型保持固定日频重跑；重大新闻只触发组合复核。
- [ ] 记录事件 identity、前后状态、证据和处理结果。

验收：相同事件幂等；故障不会重复生成计划；无 kill-switch/恢复记录时不进入执行阶段。

### Task 9：端到端 paper 编排和工件目录

所有权：新的 workflow orchestrator/CLI 和集成测试。

- [ ] 严格执行新闻→Top50→Top15→Top5→position→decision 顺序。
- [ ] 每阶段写 checkpoint/status/hash，可从最后安全阶段恢复。
- [ ] pending/invalid 不伪造下游工件。
- [ ] 只输出 paper intent；项目执行总开关保持 false。
- [ ] 首先运行小样本端到端 probe，建立每阶段时限后再运行完整 universe。

验收：正常、新闻不足50、人工未完成、AI未完成、持仓不一致和行情陈旧六条集成路径通过。

### Task 10：实验臂和前瞻验证

所有权：research manifest、portfolio/forward validation 和报告测试。

- [ ] 增加 full-universe vs news-eligible Top50。
- [ ] 增加 human Top15、AI Top5、实际 Top3 paper 组合。
- [ ] 增加 immediate replacement vs no-trade band。
- [ ] 增加 AI with-news vs news-hidden 配对实验。
- [ ] 报告成本后收益、回撤、换手、集中度、事件类别和来源状态。
- [ ] 历史回测与前瞻资格样本严格分开。

验收：没有达到冻结前瞻门槛时只输出 `paper_validating`，live 始终 false。

### Task 11：CLI/UI/README 与最终安全审计

- [ ] 只在前述合同通过后更新用户入口。
- [ ] 明示 Top5 是推荐排名、当前最多3仓。
- [ ] 展示每个 pending/invalid/halt 原因和证据链接。
- [ ] 移除旧“模型Top50后再叠加新闻”作为正式路径的描述。
- [ ] 使用变更图、受影响流程和聚焦测试进行一次最终审计。
- [ ] 核对无训练、发布、账户、凭证、实盘、部署或配置越界。

验收：文档、CLI和状态机一致；工程结果不被表述为策略有效或实盘合格。

## 五、测试矩阵

| 类别 | 必测场景 |
| --- | --- |
| 新闻时点 | published 越界、ingested 越界、迟到文章、陈旧 run |
| 新闻身份 | 相同 ID、相同 link、同标题转载、跨 symbol 重复 |
| 新闻语义 | DIRECT/RELATED/AMBIGUOUS、否定句、主体混淆、来源未发布 |
| 候选池 | 49/50/51 只合格、重复 symbol、查询状态缺失 |
| Top50/15/5 | 精确数量、集合关系、冻结 hash、未来字段隔离 |
| position | empty、holding、mismatch、悬挂订单、超过3仓 |
| 替换 | 强制退出、成本后优势不足、冷却期、风险恶化、一出一进 |
| 监控 | 重复事件、行情陈旧、模型日频、新闻事件 review-only |
| 安全 | execution false、paper mode、无凭证、无真实网络订单 |
| 验证 | 历史/前瞻分离、成本压力、实验 identity 变更 |

## 六、里程碑与停止条件

### Milestone A：新闻资格可回放

Task 0–2 完成。若无法证明全范围查询完整性或合格池稳定达到50，停止在研究阶段，不继续做 Top50 接线。

### Milestone B：人机选择闭环

Task 3–5 完成。能冻结新闻合格池、Top50、人工Top15和AITop5，但不涉及持仓或订单。

### Milestone C：paper 持仓闭环

Task 6–9 完成。只有 paper snapshot 对账、最多3仓和 halt 规则全部通过，才生成 paper intent。

### Milestone D：策略证据

Task 10–11 完成并开始前瞻积累。没有达到冻结期限和样本门槛时，不继续扩大自动化或接入账户。

长任务遵守 stop-loss：先用小型端到端 probe；任何阶段10分钟无可验证工件、超过声明上限或无法估时，停止并保留 checkpoint。

## 七、后续授权门

以下每一项都必须单独询问用户，不能从“开始执行本计划”自动推导：

1. 刷新/购买实时新闻数据；
2. 训练新闻模型或修改现有模型特征；
3. 发布来源评级 final；
4. 接入真实账户和凭证；
5. 将最大仓位从3改为5；
6. 实盘下单、自动替换、部署或开启 live。

## 八、完成定义

本计划的工程完成标准是：新闻资格先于模型，Top50→人工Top15→AI Top5集合严格，空仓/有仓与 no-trade band 可回放，paper 状态可对账，故障失败关闭，前瞻实验身份完整。

即使全部实现并通过测试，也只能写“research/paper 工作流完成”。策略有效性取决于未来样本，实盘仍需要新的明确授权。
