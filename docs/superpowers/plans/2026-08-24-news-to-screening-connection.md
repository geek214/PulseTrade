# PulseTrade 新闻模块连接股票筛选模块实施计划（整改版）

**Plan contract status:** `FROZEN_READY_FOR_IMPLEMENTATION`

**Implementation status:** `NOT_STARTED`；本文只冻结新闻→标签影响→资格→H18 Top50 的实施合同，不代表代码已经落地。

**Frozen acceptance register:** 18 项；后续验收不得临时增加第 19 项。

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:executing-plans` for inline execution. Only if the user explicitly authorizes subagent delegation, use `superpowers:subagent-driven-development`; bounded catalog/test work must use `luna-worker`. Steps use checkbox (`- [ ]`) syntax for tracking.

> **Execution order:** 本文件是 master coordination plan。Task 标签为稳定引用 ID，不代表物理章节顺序；实施者必须严格按 Gate S/P 与顶部 DAG 执行，并一次只领取“独立实施与复核单元”表中的一个 U/S/P 单元。不得把 Task 5/6/7 的多个单元合并成一次实现或一次审查。

**Goal:** 先把现有新闻资格快照安全连接到 H18 股票筛选，使正式路径成为“新闻合格候选池 → 候选池内模型排序 → 恰好 Top50”；连接验收后，再把两轮研究形成的 152 条事件规则、84 项来源目录和现有股票标签边纳入“新闻事件 → 标签影响 → 股票资格”的版本化合同。

**Architecture:** 先通过 Gate S/P 同步 scoped Spec，并建立无业务依赖的 primitives/shared Enum；随后由 Task 0U 在任何 provider 调用前冻结 canonical release、IVV∩canonical active model universe 和 issuer/share-class identity。里程碑 0 建立同时覆盖 `SYMBOL_DIRECT` 与 `EVENT_DISCOVERY` 的 bounded provider、append-only observation、可重算 provider page audit、receipt→occurrence 精确关联和 reviewed evidence packet。里程碑 A 冻结完整 H18 横截面、模型、source-rating decision snapshot 和候选池，生成条件化 Top50。里程碑 B 将已冻结的规则、actor effects、来源目录、typed per-stock exposure assertion 和多事件 annotation 与 stock-tag/relationship artifacts 连接并形成标签影响。里程碑 C 使用 V1 exact 10 keys、V2 exact 19 keys 闭合 concrete schema、失败包和统一工件验收。模块依赖固定为 `workflow_primitives/event_types → universe/archive/query/catalog/tag contracts → decision_evidence → ranking bridge/CLI`；leaf module 不得反向导入 facade。所有规则保持 `research_prior_only`，新闻只改变资格/evidence，不直接修改 `model_score`。

**Tech Stack:** 项目现有 Python 3.10（`D:\PulseTrade\.venv`；`pyproject.toml` 允许 `>=3.10,<3.13`）、dataclasses、Enum、MappingProxyType、`zoneinfo.ZoneInfo`、pandas、argparse、CSV/JSON、pytest、现有 `pulsestock.news`/`pipeline`/`selection`。不得使用只在 Python 3.11/3.12 可用的语法或标准库接口，也不新增 market-calendar 依赖；所有新增 Python 模块首行 docstring 后使用 `from __future__ import annotations`，TypeAlias 仍只能在全部 concrete types 已定义后赋值；session close 采用 benchmark 实际 rows + 保守 16:00 America/New_York 规则。

**Spec:** `docs/superpowers/specs/2026-08-24-complete-research-workflow-design.md`

**Research Basis:**

- `exa-results/cross-sector-event-tag-research-2026-08-24/research.md`
- `exa-results/cross-sector-event-tag-research-2026-08-24/event-sector-matrix.csv`
- `exa-results/cross-sector-event-tag-research-2026-08-24/source-catalog.csv`
- `exa-results/cross-sector-event-tag-gap-audit-v2-2026-08-24/research.md`
- `exa-results/cross-sector-event-tag-gap-audit-v2-2026-08-24/event-sector-gap-rules-v2.csv`
- `exa-results/cross-sector-event-tag-gap-audit-v2-2026-08-24/source-catalog-v2.csv`
- `exa-results/cross-sector-event-tag-gap-audit-v2-2026-08-24/coverage-audit.csv`
- `https://newsapi.org/docs/endpoints/everything`（bounded provider 的 `from/to/page/pageSize/totalResults` 官方合同；API key 仅作另行授权的外部依赖）
- `https://newsapi.org/pricing`（tier、内容延迟与月度请求上限的 capability/preflight 依据）
- `https://newsapi.org/docs/authentication`（正式 adapter 只允许 `X-Api-Key`/`Authorization` header；禁止 query-string key）

## Global Constraints

- 本计划只连接新闻资格与条件化 Top50，并完成直接需要的事件合同；不扩展到人工 Top15、AI Top5、持仓、监控或执行。
- canonical 股票池、release identity 和证券身份仍是唯一股票范围权威，不重建股票池。
- `canonical_symbols` 表示冻结 release 的完整 active model universe；`rankable_symbols` 表示在同一 release 上再排除 benchmark 和 `data.exclude_from_ranking` 后的有序子集。两者必须分别 hash-bound，禁止混用。
- canonical stock manifest 只证明 3,394 条 catalog membership，不能单独证明 active model universe。Task 0U 必须在 provider 调用前生成 `CanonicalUniverseSnapshotV1`：保存 manifest/stock-pool/IVV raw SHA、归一化 IVV rows、有序 IVV∩canonical active symbols，以及每个 symbol 的 `IssuerId/CIK/IdentityStatus`。provider、annotation、ranking 和 V1/V2 manifest 必须消费同一个 snapshot/hash；Task 1 不得事后重建另一份 universe。
- `ArchivePublisherCatalog` 继续唯一拥有 publisher/article identity 和全局去重；新闻 observation 必须 append-only，首次 `ingested_at_utc` 永不覆盖，重复抓取只追加一条带新 `seen_at_utc` 的 observation；内容身份变化才追加新 content version。CLI 只读取由该 catalog 导出的点时冻结 article snapshot，不新增第二套扫描器或 article key。
- 自动候选池只包含 `PASS_CATALYST + PASS_CLEAR`；`REVIEW_REQUIRED`、`EXCLUDE_EVENT_RISK`、`DATA_INVALID` 不进入自动筛选。
- 候选池或可评分股票少于 50、身份/hash 不一致、新闻查询不完整时失败关闭，不得从池外补足。
- 新闻不得向模型分直接加减数值，也不得修改原模型特征定义或模型工件；候选池内的预测百分位记为 `conditional_model_score`，它可以因比较集合变化而不同于实验用 full-universe percentile。正式连接固定 H18、`with_overlays=False`、`with_chronos=False`。
- 计算横截面特征时必须保留完整 active model universe；只有在 `latest_feature_rows` 后才能过滤到新闻候选池。
- 正式排名只能消费可回读的 `RankingInputSnapshot`。snapshot 必须冻结 cutoff 当时的 signal session、完整 artifact feature columns、全 reference rows、scoring rows、sector metadata、resolved model weights/sector cap、price/fundamental/universe artifact hashes 和 model SHA；不得在 replay 时重新读取 mutable `data.raw_path`、`data.universe_path`、fundamental cache、Binance compatibility universe 或模型配置。
- signal session 由 benchmark 实际 session rows 和 `America/New_York` 16:00 regular close 保守解析；只允许 session close `<= information_cutoff_utc`。价格和 fundamental 数据必须先截断到该 session，cutoff 后任何 row 都不得进入特征或排名。
- 研究规则全部保持 `research_prior_only`；第一阶段无固定 `weight`、`score_delta`、训练标签或交易阈值。所谓标签“加分/减分”在本阶段只表示 `positive/negative/mixed` 影响方向及资格原因，不是向模型分写入数值。
- `event_observed_direction` 只描述事件本身，不得直接当作股票方向；direct actor 使用 actor 自身方向，tag impact 使用已验证 `EventTagEffect.direction_prior`。任何未定义或冲突组合一律 `REVIEW_REQUIRED`，禁止猜测或净额抵消。
- 时间轴使用五个不可混用的时点：`universe_captured_at_utc`、`news_content_cutoff_utc`、`collection_frozen_at_utc`、`review_completed_at_utc`、最终 `information_cutoff_utc`；工件另有不参与信息可得性判断的 `artifact_created_at_utc`。固定关系为 `universe_captured_at_utc <= news_content_cutoff_utc <= collection_frozen_at_utc <= review_completed_at_utc <= information_cutoff_utc <= artifact_created_at_utc`。provider 请求及 `published_at_utc` 的闭区间终点是 news cutoff；archive observation 的冻结终点是 collection freeze；人工结论只能在 review completion 后进入最终决策；禁止把工件创建时间回填成较早 cutoff。direct 与 propagated evidence 使用同一闭区间 `[article_window_started_at_utc,news_content_cutoff_utc]`。
- query completion freshness 只证明查询任务近期执行，不能证明内容覆盖。正式 collection 同时包含两类 hash-bound query：`SYMBOL_DIRECT` 逐股查询只负责 direct entity evidence；`EVENT_DISCOVERY` 宏观/行业/主题查询负责发现未提及具体公司的事件，绝不能冒充某股票的 direct entity proof。`COMPLETE_*` 必须从 bundle 内 `ProviderAuditBundleV1` 的逐页 request/envelope/terminal marker 重建，并精确证明 `covered_from_utc == requested_from_utc`、`covered_through_utc == requested_through_utc`、分页无 cap exhaustion；否则只能 `FAILED/STALE`。工件必须标记 `origin=SYNTHETIC_TEST|REAL_PROVIDER`，synthetic 永远不能证明真实 READY。`COMPLETE_*` 只表示 `PROVIDER_QUERY_SCOPE_COMPLETE`，不得写成“全互联网新闻完整”。
- “实时”资格另有不可替代的内容新鲜度门：`information_cutoff_utc - news_content_cutoff_utc <= query_max_age_seconds(900)`。超出该差值的 snapshot 可被完整序列化和审计，但 eligibility 必须为 `NEWS_NOT_READY/NEWS_CONTENT_CUTOFF_STALE`；不得用刚完成的旧内容查询绕过 provider content delay。
- article、source IDs、evidence URLs 和 syndication 统计必须统一消费同一个 `eligible_article_occurrences()` 结果；只要 occurrence 晚于 cutoff 或早于 window start，就不得因同 article cluster 内另一个 occurrence 合格而混入证据。
- `market_technical` 只能 direct-only；`corporate` 默认 direct-only 或已验证对手方；macro/sector/theme/cross_sector 只有命中同一 canonical release 中已接受、未晚于 cutoff 且与 runtime scope 相容的 `StockTagExposure` 才能传播到股票，禁止无证据二阶扩散。
- 所有 workflow 输入都必须由 `prepare-news-workflow-inputs` 一次性复制到 `outputs/news_first_workflow/{signal_date}/{workflow_id}/inputs/`。V1 exact 10 keys 为 `workflow_manifest,canonical_stock_manifest,canonical_stock_pool,canonical_universe,ranking_input,model_artifact,archive_decision,news_query,news_annotation,source_rating`；V2 在其上追加九项 event/tag inputs，形成 exact 19 keys。provider page audit 嵌入 query snapshot，cutoff observation journal 嵌入 archive snapshot，review packet/approval 嵌入 annotation snapshot，ranking source manifest 嵌入 ranking snapshot。每个 writer 统一使用 `workflow_primitives.rename_directory_without_overwrite()`；sibling staging 完成后一次无覆盖 rename，目标存在即失败，禁止半发布和覆盖。
- v1/v2 workflow、eligibility、candidate、Top50 和 status 使用独立 schema identity 与严格 reader dispatch；禁止只改嵌套 record 形状却沿用旧 schema version，也禁止通过给 v1 dataclass 填充 v2 optional 字段伪造迁移。
- final 来源评级必须来自 manifest-bound `SourceRatingDecisionSnapshotV1`；缺失来源在 snapshot 内显式为 `UNPUBLISHED`，不得消费 preliminary。`UNPUBLISHED/UNRATED` 证据只允许 REVIEW，不得单独触发自动 PASS_CATALYST 或 EXCLUDE_EVENT_RISK。
- 所有 interval 默认为 UTC 闭区间：`valid_from_utc <= t <= valid_through_utc`；null start 表示无已知下界，null end 表示只在本 workflow cutoff 审计，不表示永久有效。所有 count 为非负整数，timeout/duration/page-size/concurrency 为正数，比例/置信度为有限 `[0,1]`；NaN/Infinity、倒置区间和 unknown Enum 一律 intrinsic invalid。
- V1 明确是 `RECENT_EVENT_ONLY_V1`：只消费当前 72 小时窗口，不维护跨 workflow active-event ledger。持续战争、制裁或合同在无新合格 evidence 时不会自动延续；本计划不得暗中增加 ledger，也不得声称长期状态已实现。
- `project.execution_enabled=false`、`execution.mode=paper`、`max_positions=3`、`model_horizon_days=18` 保持不变。
- 不训练/替换模型，不读取账户或凭证，不生成 execution intent，不下订单，不部署。
- `D:\PulseTrade` 当前不是 Git worktree；本计划不包含 commit、push 或 PR。

## 本整改版的权威修复基线

以下合同是本文件所有 Task 的前置条件；后文若出现更宽松表述，以本节为准，并必须在对应 Task 内删除冲突，而不是依赖运行时猜测：

1. 真实 READY 必须来自唯一 `BoundedNewsProviderV1`，并完整执行冻结 query catalog 中全部 `SYMBOL_DIRECT + EVENT_DISCOVERY` definitions；当前 Yahoo search adapter 永远只能生成 `FAILED` receipt，不得用于 READY fixture。
2. `ArchiveDecisionSnapshot` builder 必须接收 `article_window_started_at_utc/news_content_cutoff_utc/information_cutoff_utc`，物理排除窗口外或冻结时间后的 occurrence；snapshot identity 只绑定 `seen_at_utc <= information_cutoff_utc` 的 cutoff-limited upstream observation-set hash，不绑定刷新后的当前全量 catalog hash。
3. 每条 receipt 必须列出 canonical `ProviderResultBinding(provider_result_hash,provider_result_id,occurrence_id)`；collection run 绑定完整 query catalog，外层 `NewsQuerySnapshotV2` 再绑定 `archive_decision_snapshot_hash`。`SYMBOL_DIRECT` evidence 只能消费该 symbol receipt 返回的 occurrence，`EVENT_DISCOVERY` evidence 只能触发 event/tag propagation 或 REVIEW，不能证明逐股 direct relevance。
4. `FAILED/STALE/COMPLETE_*` 是严格状态矩阵；失败可以没有 coverage time，但必须有 `error_code`。`STALE` 只能从原本完整的 receipt 按 snapshot freshness 派生。
5. formal builder 只接收 snapshot 对象，不接收裸 records/arrays；所有派生 snapshot 同时具有 intrinsic verifier 和 against-inputs contextual verifier。
6. 旧 R 规则使用 rule-level event class/scope 覆盖；issuer/actor-specific 事件不经 sector edge 扩散。
7. modifiers 分为 typed event attributes 与 per-stock exposure assertions；后者绑定 `(symbol,definition_kind,definition_id,predicate_dimension)` 的点时证据，缺失或 comparator不匹配时 REVIEW。
8. actor effect、entity binding、selector cardinality、event occurred/known/effective time、horizon/valid-until 都进入 catalog/snapshot/hash。
9. 当前没有 verified network/chain 数据时明确为 unsupported-review-only；不得把 inferred `PARTICIPATES_IN` 或 annotation 自报 role 当作 verified relationship。
10. stock-tag snapshot schema/hash/release/edge 损坏在 impact builder 前统一为 `INPUT_INVALID`，不生成 impact snapshot。单个 effect 零 compatible accepted edge只生成 effect/symbol级 `REVIEW_REQUIRED(ZERO_ACCEPTED_COVERAGE)` 或 `NOT_APPLICABLE_DIRECT_ONLY`，不得批量判 invalid。
11. V1/V2 manifest、eligibility、candidate、Top50、failure 和 status 都是独立 concrete types；只有完成 contextual verification 后才能投影成 pipeline 唯一接受的 `ValidatedRankingCandidateScope`。
12. formal scorable predicate 唯一固定为 `feature_row_complete and price_data_status == "COMPLETE"`；fundamental status 只作为冻结状态和审计字段，不额外改变 eligibility。
13. `workflow_id` 只对明确定义的 `workflow_identity_payload` 计算；payload exact keys 不含 `workflow_id`、bundle hash、artifact created time 或输出路径。reader 必须重建 payload 并比较，不得使用包含自身的 raw manifest hash。
14. `ProviderAuditBundleV1`、cutoff observation rows、reviewed evidence packet、source-rating decision snapshot 和 ranking source manifest 是正式 replay/provenance 合同；缺任一项不得生成 READY。
15. event modifier 与 stock exposure 使用 typed operand/operator/unit/object/geography 合同；`satisfied` 只能由 impact builder根据两侧值计算，不能作为 reviewed file 中可直接信任的布尔结论。
16. 所有会被自动消费的 annotation/modifier/actor/exposure row 都必须具有 `ReviewApproval(reviewer_id,reviewed_at_utc,status,rubric_hash,evidence_hash)`；模型只能生成 candidate，不能自我批准。
17. `TAG_SNAPSHOT_INVALID` 不再是运行状态：stock-tag schema/hash/release/edge 破坏在 impact builder 前归为 `INPUT_INVALID`；成功构造的 impact snapshot state 只能是 `TAG_READY`，零 accepted coverage 仍是 effect/symbol 级 REVIEW。
18. event-tag runtime release 是经过 accepted human-review gate 后的 content-addressed trust boundary；runtime 重验 release 内 generated artifacts 与 manifest，不虚称重新验证 bundle 外研究网页或人工 review 原文件。

## 当前基线

现有能力：

- `pulsestock/news/source_rating_archive_catalog.py`：文章身份、全局去重、点时文章快照。
- `pulsestock/news/decision_evidence.py`：`NewsWorkflowManifest`、`NewsEligibilitySnapshot`、`build_news_eligibility_snapshot()`。
- `pulsestock/pipeline.py`：`build_latest_ranking()`、H18 模型、sector cap 和 `with_overlays=False`。
- `pulsestock/features.py`：18 个 `cs_rank_*` 横截面特征；这些特征必须继续以完整 active universe 计算。

聚焦基线：

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_news_decision_evidence.py tests/test_pipeline.py tests/test_selection.py tests/test_research_archive.py tests/test_stock_catalog_runtime.py -q
```

当前结果：43 项通过（仅证明整改时的现有代码基线未回归，不代表本计划中的未来实现已经完成）。

## Gate S/P 与四个验收里程碑

```text
Gate S：先同步本阶段 scoped Spec；在实现开始前消除单 cutoff、CSV eligibility 和旧目录冲突
  Task S0 Spec、主计划和本计划 identity/范围同步

Gate P：先建立共享类型与研究目录；后续 Task 只消费，不重复定义
  Task P0 workflow_primitives/event_types concrete base types
    → Task 5 rule/tag/actor/source catalogs + event-discovery query catalog

里程碑 0：先建立真实、点时、可回放的输入链
  Task 0A 追加式 archive observation 与点时 decision snapshot
    → Task 0U 预采集 canonical universe/issuer identity snapshot
    → Task 0B NewsAPI Everything 双通道 bounded adapter 与 query receipts（同时依赖 Task 5 query catalog）
    → Task 0C entity/event annotation preparation

里程碑 A：先完成连接
  Task 1 冻结新闻候选池
    → Task 2 candidate-aware H18 ranking
    → Task 3 不可变 Top50 工件
    → Task 0D 不可覆盖的 V1 workflow input bundle
    → Task 4 argparse CLI 与连接验收

里程碑 B：再完成研究事件合同
  Task 5 已冻结的 152 条规则 + 84 项来源目录
    → Task 6 点时股票标签暴露与 effect/event 级标签影响

里程碑 C：最后闭合版本化工件与失败矩阵
  Task 7 多事件 annotation/evidence
    → Task 8 研究条件化资格矩阵
    → Task 9 全量验收与文档状态
```

Gate S/P 未通过时不得开始里程碑 0 的实现。里程碑 0 未通过时，A/B/C 只能使用明确标记为 synthetic 的 fixture 验证组件，任何状态都不得写成真实 READY。里程碑 A 通过只表示 eligibility 已接入筛选；里程碑 B 通过只表示事件目录、点时暴露与标签影响已接通；里程碑 C 通过才表示“新闻事件 → 标签影响 → 股票资格 → Top50”的 V2 工件、失败矩阵与总验收闭合。四个状态分开记录，均不代表新闻策略具有增量收益。

## 独立实施与复核单元

下表是实际执行边界；后文较长 Task 是导航章节，不授权把多个单元合成一次大改。每个单元遵循“写定向失败测试 → 运行确认 RED → 只实现该接口 → 运行该单元测试 → 记录 verifier/hash 证据”，通过后才进入下一行：

| 单元 | 唯一交付物 | 独立验收 |
|---|---|---|
| S00 | scoped Spec 与主计划前置同步 | 文档 exact-term/目录/cutoff 检查 |
| P00 | shared primitives/event Enum/public re-export | `test_news_contract_types.py` |
| U01 | append-only archive observations | `test_research_archive.py -k append_only` |
| U02 | point-in-time ArchiveDecisionSnapshotV2 | `test_source_rating_archive_catalog.py -k historical_cutoff` |
| U02U | pre-collection canonical universe/issuer snapshot | `test_news_universe_snapshot.py` |
| U03 | deterministic rule/tag/actor/source/discovery-query catalogs | `test_news_event_rule_catalog.py` |
| U04 | NewsAPI dual-channel bounded provider | `test_news_bounded_provider.py` |
| U05 | receipt→occurrence collection/query snapshot | `test_news_query_receipts.py` |
| U06 | entity/event annotation preparation | `test_news_annotation_prepare.py` |
| U07 | RankingInputSnapshot/reference/scorable predicate | `test_pipeline.py -k ranking_input` |
| U08 | V1 workflow manifest + immutable exact-ten input bundle | `test_news_workflow_prepare.py -k v1` |
| U09 | V1 candidate and Top50 concrete artifacts | `test_news_selection_bridge.py -k v1` |
| U10 | V1 CLI/failure package | `test_cli.py -k news_conditioned_top50_v1` |
| U11 | canonical stock-tag/exposure/relationship snapshots | `test_stock_catalog_runtime.py -k exposure` |
| U12 | effect/event-level tag impact、coverage 和 contextual verifier | `test_news_tag_impact.py` |
| U13 | V2 exact-nineteen bundle writer/reader | `test_news_workflow_prepare.py -k v2_bundle` |
| U14 | V2 concrete schema/builders/failures | `test_news_decision_evidence.py -k v2_contract` |
| U15 | V2 CLI exact state/file matrix | `test_cli.py -k news_conditioned_top50_v2` |
| U16 | eligibility matrix and ranking bridge | `test_news_decision_evidence.py tests/test_news_selection_bridge.py` |
| U17 | success/failure workflow probes | `test_news_workflow_probe.py` |
| U18 | full regression、compileall、Spec/status verification | Task 9 commands |

一个单元不得同时创建下一个单元的类型或 writer；共享类型必须在表中最早拥有它的单元定义并由后续单元只读消费。这样避免 Task 1/4/6/7 再次出现“一步同时改 schema、builder、CLI 和 package”的不可审查状态。

## 文件结构

| 文件 | 动作 | 单一职责 |
|---|---|---|
| `pulsestock/news/workflow_primitives.py` | Create | 无业务依赖的 canonical JSON/hash、UTC/finite/domain validators、canonical URL 和 Windows no-clobber file/directory rename |
| `pulsestock/news/workflow_contracts.py` | Create | V1/V2 workflow manifest 的纯字段 concrete contracts；不导入 archive/query/tag/decision modules |
| `pulsestock/news/workflow_manifest.py` | Create | manifest V1/V2 builders和 contextual verifiers；可依赖各 leaf snapshots，但不被 leaf modules导入 |
| `pulsestock/news/universe_snapshot.py` | Create | 在 provider 前冻结 canonical/IVV active universe、IssuerId/CIK/share-class identity 与 strict I/O |
| `pulsestock/news/bounded_provider.py` | Create | `BoundedNewsProviderV1` protocol、NewsAPI Everything `/v2/everything` adapter、分页终止和 cap-exhaustion 证明；API key 仅通过显式注入，不写入 artifact |
| `pulsestock/news/query_receipts.py` | Create | query/receipt、provider page audit、checkpoint、occurrence binding、snapshot I/O 与 contextual validation |
| `pulsestock/news/annotation_prepare.py` | Create | 从冻结文章和 immutable review packet 生成 per-symbol/issuer binding、event cluster、typed semantic evidence 与 human approval |
| `pulsestock/news/workflow_prepare.py` | Create | 一次性构造 content-addressed inputs bundle、exclusive-create writers 和 input manifest |
| `scripts/build_event_tag_catalog_v1.py` | Create | 从七份研究、taxonomy 与 accepted modifier map 确定性生成 rules/effects/actor-effects/sources/discovery queries/manifest |
| `scripts/export_event_modifier_scope_review.py` | Create | 逐 occurrence 导出无默认分类的 modifier review queue |
| `scripts/export_event_actor_effect_review.py` | Create | 从 actor-selector occurrences 和显式 corporate issuer legs 导出无默认方向的 actor-effect review queue |
| `scripts/check_news_workflow_docs.py` | Create | 在 Gate S 和 Task 9 验证 Spec/plan cutoff、目录、query 通道和范围无 drift |
| `pulsestock/news/selection_bridge.py` | Create | 冻结候选池、调用 H18、输出不可变 Top50 工件 |
| `pulsestock/ranking_scope.py` | Create | 冻结 ranking input、active universe、候选范围、canonical payload、SHA-256 和 verifier |
| `pulsestock/pipeline.py` | Modify | 支持候选池内评分，但保持完整 universe 的特征参考 |
| `pulsestock/news/__init__.py` | Modify | 公开连接 API 和事件合同 API |
| `pulsestock/news/workflow_io.py` | Create | 最后组装的 strict union dispatch facade；只导入 leaf readers，不被任何 leaf module 导入 |
| `pulsestock/news/source_rating_archive_catalog.py` | Modify | 导出/验证唯一 catalog 派生的冻结 article 与 final source-rating decision snapshots |
| `pulsestock/research_archive.py` | Modify | 保存逐 symbol 查询 receipt、请求覆盖窗口和可审计 query run manifest |
| `pulsestock/cli.py` | Modify | argparse 本地命令，输出 research/paper 工件 |
| `tests/test_news_selection_bridge.py` | Create | 候选池、Top50、hash、不可变性和失败关闭测试 |
| `tests/test_pipeline.py` | Modify | 特征参考不漂移、候选过滤和池外不补数测试 |
| `tests/test_cli.py` | Modify | `cli.main(argv)` 和 command 函数测试 |
| `data/news/releases/<catalog_release_id>/event_tag_rules_v1.csv` | Create | 152 条规范化研究规则 |
| `data/news/releases/<catalog_release_id>/event_tag_effects_v1.csv` | Create | 522 条逐 rule/tag 方向与激活关系 |
| `data/news/releases/<catalog_release_id>/event_actor_effects_v1.csv` | Create | actor selector/role 的方向、激活、modifier 与 cardinality 合同 |
| `data/news/event_actor_effect_review_v1.csv` | Create | 63 行 actor-effect 人工语义复核输入；generator 不补默认值 |
| `data/news/releases/<catalog_release_id>/event_tag_sources_v1.csv` | Create | 84 项统一来源目录，解析 81 个实际被规则引用的 S/N evidence IDs |
| `data/news/event_modifier_scope_v1.csv` | Create | 人工复核后的逐 rule/effect modifier event/stock scope；禁止默认猜测 |
| `data/news/releases/<catalog_release_id>/event_discovery_queries_v1.json` | Create | 宏观、行业和主题 query definitions；与逐股查询分开 hash-bound |
| `data/news/releases/<catalog_release_id>/event_tag_manifest_v1.json` | Create | rules、effects、sources、taxonomy、research/review hashes和release identity |
| `pulsestock/news/event_rule_catalog.py` | Create | 严格加载规则和证据，不评分 |
| `pulsestock/news/event_types.py` | Create | 共享事件、方向、角色和影响基础 Enum |
| `pulsestock/news/tag_impact.py` | Create | 冻结 stock-tag 暴露、事件标签方向和受影响股票 |
| `pulsestock/stock_catalog_runtime.py` | Modify | 从显式 canonical manifest 验证股票范围，并为指定 release 冻结 `stock_tag_edges` snapshot |
| `pulsestock/news/decision_evidence.py` | Modify | 多事件 annotation/evidence、catalog hash 和资格矩阵 |
| `tests/test_news_event_rule_catalog.py` | Create | 规则、证据、覆盖和传播护栏测试 |
| `tests/test_news_tag_impact.py` | Create | 战争/和谈及跨行业标签传播、点时身份和失败关闭测试 |
| `tests/test_news_workflow_probe.py` | Create | 60 候选成功与 50→49 可评分失败的可重放端到端 probe |
| `tests/test_news_bounded_provider.py` | Create | NewsAPI from/to、100/page、totalResults、终页、截断、错误和 secret-redaction 测试 |
| `tests/test_news_query_receipts.py` | Create | receipt→occurrence、FAILED/STALE、collection timeline、archive/page-audit hash 和篡改测试 |
| `tests/test_news_annotation_prepare.py` | Create | per-symbol relevance、actor roles、event time、人工/model 输入失败关闭测试 |
| `tests/test_news_workflow_prepare.py` | Create | immutable input bundle、raw manifest bytes、exclusive-create 与 replay 测试 |
| `tests/test_news_contract_types.py` | Create | shared Enum、TypeAlias 顺序和 import-cycle 测试 |
| `tests/test_news_universe_snapshot.py` | Create | pre-collection universe、issuer/share-class、raw hashes 和 no-current-pointer 测试 |
| `tests/test_news_workflow_docs.py` | Create | scoped Spec/plan exact-term、目录和范围 drift 测试 |
| `tests/test_stock_catalog_runtime.py` | Modify | 显式 canonical manifest 的 universe/stock-tag snapshot、release/hash/cutoff 测试 |
| `tests/test_news_decision_evidence.py` | Modify | 多事件、actor、surprise 和资格测试 |
| `docs/superpowers/specs/2026-08-24-complete-research-workflow-design.md` | Modify | 记录真实接口与完成边界 |
| `docs/superpowers/plans/2026-08-24-complete-research-workflow.md` | Modify | 只在验收后更新 Task 3 状态 |

---

## Gate S：先同步权威 Spec

### Task S0：在任何代码任务前同步 scoped Spec 和主计划

**Files:**

- Modify: `docs/superpowers/specs/2026-08-24-complete-research-workflow-design.md`
- Modify: `docs/superpowers/plans/2026-08-24-complete-research-workflow.md`
- Create: `scripts/check_news_workflow_docs.py`
- Create: `tests/test_news_workflow_docs.py`

**Interfaces:**

- Consumes: 本整改计划的 scope、五时点、双查询通道、V1/V2 bundle 和失败矩阵。
- Produces: 实施期间唯一权威的 scoped Spec；Top15、Top5、持仓、监控和执行继续明确 pending。

- [ ] **Step 1: 写文档合同检查脚本的失败断言**

检查主 Spec 必须包含五时点、`CanonicalUniverseSnapshotV1`、`ProviderAuditBundleV1`、`ReviewApproval`、`SourceRatingDecisionSnapshotV1`、`ValidatedRankingCandidateScope`、`SYMBOL_DIRECT`、`EVENT_DISCOVERY`、V1 10/V2 19 keys、根部 manifest/inputs/derived 和 JSON eligibility；必须拒绝单一 cutoff、TAG_SNAPSHOT_INVALID、WRONG_ENTITY、权威 eligibility CSV及本阶段外 Top15/Top5/持仓。

- [ ] **Step 2: 运行检查并确认当前 Spec 失败**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' scripts/check_news_workflow_docs.py --spec docs/superpowers/specs/2026-08-24-complete-research-workflow-design.md --plan docs/superpowers/plans/2026-08-24-news-to-screening-connection.md
```

Expected: FAIL，报告旧单 cutoff、CSV eligibility 和本阶段外目录。

- [ ] **Step 3: 只同步本阶段权威合同**

Spec 保留长期工作流，但本阶段单列 `news_to_top50_scope`；目录、五时点、query/occurrence、event/tag、V1/V2 schema和paper-only边界逐字一致。

- [ ] **Step 4: 重跑文档合同检查**

Expected: PASS；后续 Task 引用的 Spec 不再与本计划冲突。

## Gate P：共享类型与唯一所有者

### Task P0：先创建 workflow/event 基础类型和 I/O 空壳

**Files:**

- Create: `pulsestock/news/event_types.py`
- Create: `pulsestock/news/workflow_primitives.py`
- Modify: `pulsestock/news/__init__.py`
- Create: `tests/test_news_contract_types.py`
- Modify: `tests/test_news_decision_evidence.py`

**Interfaces:**

- Consumes: Task S0 已同步 Spec。
- Produces: 后续 Task 唯一复用的 event/query/rating/eligibility Enum、`ReviewStatus` 和无业务依赖的 canonical primitives；本 Task 不定义任何业务 snapshot 或 facade reader。

- [ ] **Step 1: 写 shared Enum 和 import-cycle 失败测试**

```python
def test_shared_event_types_are_complete_and_import_without_cycles():
    assert {role.value for role in ActorRole} == {
        "ISSUER", "ACQUIRER", "TARGET", "VICTIM", "COMPETITOR",
        "DEFENDANT", "PLAINTIFF", "IMPORTER", "SUPPLIER", "SUBSTITUTE",
        "COUNTERPARTY", "PAYER", "PROVIDER", "CUSTOMER", "OPERATOR",
        "STATE_ACTOR", "GOVERNMENT", "REGULATOR",
    }
    assert news.EventDirection is event_types.EventDirection
```

- [ ] **Step 2: 运行测试确认 RED**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_news_contract_types.py -q
```

- [ ] **Step 3: 创建最小 concrete types 和 canonical helpers**

exact values 冻结为：`EventDirection={POSITIVE,NEGATIVE,NEUTRAL,MIXED,UNRESOLVED}`、`EntityRelevance={DIRECT,RELATED,AMBIGUOUS,UNRELATED}`、`EventMateriality={MATERIAL,NON_MATERIAL,UNKNOWN}`、`SurpriseStatus={CONFIRMED,NOT_CONFIRMED,UNKNOWN}`、`ImpactBasis={DIRECT_MENTION,TAG_EXPOSURE,ACTOR_EFFECT,VERIFIED_RELATIONSHIP}`、`ReviewStatus={ACCEPTED,REJECTED,PENDING}`、`SourceRatingStatus={FINAL,UNPUBLISHED,UNRATED}`、`NewsEligibility={PASS_CATALYST,PASS_CLEAR,REVIEW_REQUIRED,EXCLUDE_EVENT_RISK,DATA_INVALID}`、`NewsQueryStatus={COMPLETE_WITH_NEWS,COMPLETE_NO_NEWS,FAILED,STALE}`，以及上方 exact ActorRole集。旧 token WRONG_ENTITY改为 UNRELATED；不得新增同义 value。`pulsestock.news` 必须 re-export同一 class object，测试使用 `is`。

`workflow_primitives.py` 是唯一 canonical owner：UTF-8、exact schema key set（不把 dataclass field order误称为 JSON key order）、sorted-key compact JSON、UTC `Z` datetime、有限 int/float/Decimal、Path→validated POSIX-relative string、tuple/list、按显式 owner 排序后的 set/frozenset、SHA-256、`canonicalize_article_url()` 和 no-clobber rename。URL 规则固定为：lowercase scheme/IDNA host、去 fragment/default port、保留 path case、规范 dot segments、保留并按 `(key,value)` 排序全部 query pairs，不删除 tracking 参数。所有 domain modules 导入 primitives；primitives/event_types 不导入任何 domain module。`workflow_io.py` 直到 concrete types 都存在后才作为 leaf-reader facade 创建。

exclusive publish 统一抽取现有 `pulsestock.cli._rename_package_without_overwrite()` 的语义为 `rename_file_without_overwrite()`/`rename_directory_without_overwrite()`；Windows 使用不覆盖目标的 `os.rename`，冲突抛 typed error。测试启动两个 writer 竞争同一目标，恰好一个成功、失败者不修改 final bytes；异常后只允许清理本次随机 staging。

- [ ] **Step 4: 重跑测试并确认 PASS**

---

## 里程碑 0：真实新闻输入与点时冻结

### Task 0A：修复 archive observation，并导出真正点时的 decision snapshot

**Files:**

- Modify: `pulsestock/research_archive.py`
- Modify: `pulsestock/news/source_rating_archive_catalog.py`
- Modify: `tests/test_research_archive.py`
- Modify: `tests/test_source_rating_archive_catalog.py`

**Interfaces:**

- Consumes: 现有 Yahoo/未来 bounded provider 解析后的 article observations；Yahoo 仍不能产生 COMPLETE receipt。
- Produces: `archive_occurrence_id()`、append-only observation merge、点时 `ArchiveDecisionSnapshot`、`SourceRatingDecisionSnapshotV1` 及其 module-owned strict I/O。

- [ ] **Step 1: 写 append-only observation 的失败测试**

测试同一 URL/上游 ID 在 `t1` 与 `t2` 重抓：原 JSONL bytes 必须仍是新文件的完整前缀；第二次只追加同 occurrence ID、`ingested_at_utc=t1,seen_at_utc=t2` 的 observation，标题或 publisher identity 改变时追加新 content version/occurrence ID；历史 `t1` cutoff 的 snapshot hash 在 refresh 后保持不变。

- [ ] **Step 2: 运行 archive 测试确认 RED**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_research_archive.py tests/test_source_rating_archive_catalog.py -k "append_only or historical_cutoff" -q
```

Expected: FAIL，现有 `_merge_jsonl()` 会用新 row 覆盖旧 observation。

- [ ] **Step 3: 实现稳定 occurrence identity 和 append-only merge**

```python
def archive_occurrence_id(
    article_key: str,
    occurrence: ArchiveArticleOccurrence,
) -> str:
    """SHA-256 of canonical article/source/symbol/title/link/published/first-ingested identity."""

def merge_article_observations(
    existing: Sequence[Mapping[str, object]],
    incoming: Sequence[Mapping[str, object]],
) -> tuple[Mapping[str, object], ...]:
    """Return existing rows plus append-only seen/content-version rows; never rewrite."""
```

occurrence canonical payload exact fields 为 `article_key,publisher_source_id,publisher_display_name,publisher_normalized_name,primary_symbol,related_symbols,title,canonical_url,published_at_utc,ingested_at_utc`；完整三字段 `PublisherIdentity` 和 canonical URL 都进入 identity，任一变化产生新 content version/occurrence ID。provider 原始 source id/name 只保存在 provider audit，必须经 archive publisher resolver 转成上述 canonical identity，禁止把 nullable provider source id 直接当 archive source id。新增 concrete `ArchiveOccurrenceObservationV1(article_key,occurrence_id,occurrence,seen_at_utc)` journal row；同 identity 的重复 observation保留首次 ingestion，只追加新 `seen_at_utc`。decision builder 先按 occurrence ID 强制 identity fields 完全相同，再输出一个 unique occurrence。legacy source-rating catalog 的 malformed-ratio 策略不变；formal preparation 要求 journal `malformed_rows == 0`。

- [ ] **Step 4: 写 point-in-time decision snapshot 的失败测试**

fixture 同时包含窗口前、窗口内、`news_content_cutoff_utc` 后发布、`collection_frozen_at_utc` 后 ingestion/seen 的 occurrences；断言 snapshot 物理上只保留合格 occurrence，且内嵌 cutoff observation rows 足以重算 upstream observation-set hash。

- [ ] **Step 5: 实现点时 snapshot builder 和 exact schema**

```python
@dataclass(frozen=True)
class ArchiveDecisionPublisher:
    source_id: str
    display_name: str
    normalized_name: str

@dataclass(frozen=True)
class ArchiveDecisionOccurrence:
    occurrence_id: str
    publisher_identity: ArchiveDecisionPublisher
    publisher: str
    primary_symbol: str | None
    related_symbols: tuple[str, ...]
    title: str
    link: str
    published_at_utc: datetime
    ingested_at_utc: datetime

@dataclass(frozen=True)
class ArchiveDecisionArticle:
    article_key: str
    occurrences: tuple[ArchiveDecisionOccurrence, ...]

@dataclass(frozen=True)
class ArchiveDecisionSnapshotV2:
    schema_version: Literal["archive-decision-snapshot-v2"]
    upstream_observation_set_hash_at_collection_freeze: str
    article_window_started_at_utc: datetime
    news_content_cutoff_utc: datetime
    collection_frozen_at_utc: datetime
    artifact_created_at_utc: datetime
    cutoff_observations: tuple[ArchiveOccurrenceObservationV1, ...]
    articles: tuple[ArchiveDecisionArticle, ...]
    article_snapshot_hash: str
    snapshot_hash: str

ArchiveDecisionSnapshot: TypeAlias = ArchiveDecisionSnapshotV2

def build_archive_decision_snapshot(
    observations: Sequence[ArchiveOccurrenceObservationV1],
    *,
    article_window_started_at_utc: datetime,
    news_content_cutoff_utc: datetime,
    collection_frozen_at_utc: datetime,
    artifact_created_at_utc: datetime,
) -> ArchiveDecisionSnapshot: ...
```

serialized schema key set 与上述字段完全一致；publisher identity 保存完整三字段。`cutoff_observations` 只含 `seen_at_utc <= collection_frozen_at_utc` 的规范化 rows，按 `(article_key,occurrence_id,seen_at_utc)` 排序，`upstream_observation_set_hash_at_collection_freeze` 必须从 bundle 内这些 rows 重算；因此 append 后重建旧 collection freeze 得到同一 hash。当前全量 catalog hash 不进入 payload。null published/ingested observation 可留在上游，但 decision builder 必须排除。reader/verifier强制 occurrence 全局唯一并验证 `news_content_cutoff_utc <= collection_frozen_at_utc <= artifact_created_at_utc`。

同一 Task 增加 `SourceRatingDecisionSnapshotV1(schema_version,information_cutoff_utc,artifact_created_at_utc,generation,records,snapshot_hash)`；每条 record 保存 canonical `source_id`、`status=FINAL|UNPUBLISHED|UNRATED`、final rating/value、`rating_known_at_utc`、上游 final rating snapshot hash。builder 只接受 `status=final` 且 `rating_known_at_utc <= information_cutoff_utc` 的版本，缺失显式写 UNPUBLISHED；reader 重算 exact source set/hash。eligibility/manifest/bundle 后续必须显式传入该 snapshot，禁止运行时从 current rating pointer 查询。

- [ ] **Step 6: 运行 Task 0A 验收**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_research_archive.py tests/test_source_rating_archive_catalog.py -q
```

Expected: PASS；重复 refresh 不改变历史 cutoff 结果，任一 nested 字段或 cutoff/hash 篡改均失败。

### Task 0U：在 provider 前冻结 canonical universe 与 issuer/share-class identity

**Files:**

- Create: `pulsestock/news/universe_snapshot.py`
- Create: `tests/test_news_universe_snapshot.py`
- Modify: `pulsestock/stock_catalog_runtime.py`
- Modify: `tests/test_stock_catalog_runtime.py`

**Interfaces:**

- Consumes: 显式 canonical manifest/stock-pool artifact、显式 IVV universe source和 `universe_captured_at_utc`；不读取 active pointer。
- Produces: 唯一 explicit `load_stock_catalog_from_manifest()` 和 `CanonicalUniverseSnapshotV1`，供 Task 0B、0C、1、4、6、7 共用。

- [ ] **Step 1: 先写 RED 测试**

测试 current baseline 能从 400 条 IVV rows 与 canonical release 得到 397 条有序 active rows；篡改 manifest/raw SHA、duplicate symbol、缺 `IssuerId/CIK/IdentityStatus`、unverified identity、share-class issuer 映射或调用 active pointer 都失败。另证明 GOOG/GOOGL 等相同 verified IssuerId 可被稳定分组但 symbol identity 仍独立。

- [ ] **Step 2: 运行并确认 RED**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_news_universe_snapshot.py -q
```

- [ ] **Step 3: 实现 exact snapshot 与 verifier**

```python
def load_stock_catalog_from_manifest(
    settings: Settings,
    manifest_path: str | Path,
    *,
    stock_pool_path: str | Path,
) -> ActiveStockCatalog: ...

@dataclass(frozen=True)
class CanonicalUniverseRowV1:
    universe_rank: int
    symbol: str
    issuer_name: str
    issuer_id: str
    cik: str
    identity_status: Literal["verified"]
    sector: str
    can_buy: bool

@dataclass(frozen=True)
class CanonicalUniverseSnapshotV1:
    schema_version: Literal["canonical-universe-snapshot-v1"]
    canonical_release: str
    universe_captured_at_utc: datetime
    artifact_created_at_utc: datetime
    canonical_manifest_raw_sha256: str
    canonical_stock_pool_raw_sha256: str
    ivv_universe_raw_sha256: str
    ivv_normalized_rows_hash: str
    rows: tuple[CanonicalUniverseRowV1, ...]
    symbol_list_hash: str
    issuer_projection_hash: str
    snapshot_hash: str
```

rows 是 IVV source 与 canonical `CanBuy/IsOperatingEquity` 的有序交集；正式 query count 动态为 `len(rows)+len(discovery definitions)`。issuer-level actor 只能绑定 verified IssuerId，再确定性投影到同 snapshot 的全部 share classes；缺/冲突 identity 进入 REVIEW，不允许按公司名称猜测。

- [ ] **Step 4: 回读并确认 PASS**

snapshot writer/reader/contextual verifier 位于本 module；任何下游不得重建 active universe 或重新读取 mutable IVV/canonical inputs。

### Task 0B：实现双查询通道 bounded provider 和 receipt→occurrence 关系

**Files:**

- Create: `pulsestock/news/bounded_provider.py`
- Create: `pulsestock/news/query_receipts.py`
- Create: `tests/test_news_bounded_provider.py`
- Create: `tests/test_news_query_receipts.py`
- Modify: `pulsestock/research_archive.py`

**Interfaces:**

- Consumes: 显式注入的 NewsAPI key、Task 5 的冻结 `EventDiscoveryQueryCatalogV1`、Task 0U 已验证 `CanonicalUniverseSnapshotV1`、`article_window_started_at_utc/news_content_cutoff_utc` 和调用方注入的 clock/deadline；不读取 stock active pointer。
- Produces: `ProviderCapabilitySnapshotV1`、`ProviderAuditBundleV1`、concrete `BoundedQueryResultV1`、可恢复 checkpoint、`NewsCollectionRunSnapshotV1`、`NewsQuerySnapshotV2` 和 query-level strict receipts；不在 URL、文件、日志、异常或 hash payload 中保存 key。

- [ ] **Step 1: 写双通道 query-definition 失败测试**

逐股 definition exact kind 为 `SYMBOL_DIRECT`，definition ID/symbol 集必须与 Task 0U rows 一一相等；definition 同时绑定 `issuer_id/cik/identity_status`，query text 只由规范化 `Symbol + IssuerName` 生成。sector 只作消歧 metadata。事件 definition exact kind 为 `EVENT_DISCOVERY`，query text、rule clauses 和 `rule_ids` 必须来自 Task 5 冻结 catalog。唯一顺序固定为 Task 0U symbol order 的全部 direct definitions，随后为 discovery query ID 升序。测试证明只含 `ceasefire/sanctions`、不含 ticker/company 的文章能进入 event annotation，但不能满足任一股票 direct binding。

- [ ] **Step 2: 写 provider 分页和 secret-redaction 失败测试**

fake HTTP 依次返回 `totalResults=201` 的 100/100/1 条 pages；断言每页 audit 保存去密钥 request、page number、status、normalized response envelope、ordered result hashes、terminal marker 和 raw SHA。正式 key 只通过 `X-Api-Key` 或 `Authorization` header，query string、异常和 artifact 中出现 key 必须测试失败。另测 totalResults 变化、空中间页、重复 page、duplicate result、429、cap、tier容量、内容延迟、timeout、deadline、checkpoint crash/reload 和 fake/real origin 混用；能力不足 preflight HTTP 调用为 0。

- [ ] **Step 3: 运行 provider 测试确认 RED**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_news_bounded_provider.py -q
```

Expected: FAIL，双通道 query/result schema 尚不存在。

- [ ] **Step 4: 定义 concrete query/result protocol**

```python
@dataclass(frozen=True)
class NewsQueryDefinitionV1:
    query_id: str
    query_kind: Literal["SYMBOL_DIRECT", "EVENT_DISCOVERY"]
    symbol: str | None
    issuer_id: str | None
    cik: str | None
    rule_ids: tuple[str, ...]
    query_text: str
    language: Literal["en"]
    sort_by: Literal["publishedAt"]
    page_size: Literal[100]
    query_definition_hash: str

@dataclass(frozen=True)
class ProviderNormalizedResultV1:
    provider_result_hash: str
    provider_result_id: str | None
    provider_source_id: str | None
    provider_source_name: str
    title: str
    url: str
    published_at_utc: datetime
    content_fingerprint: str

@dataclass(frozen=True)
class ProviderResultBindingV1:
    provider_result_hash: str
    provider_result_id: str | None
    occurrence_id: str
    publisher_source_id: str
    publisher_display_name: str
    publisher_normalized_name: str

@dataclass(frozen=True)
class ProviderPageAuditV1:
    query_id: str
    page_number: int
    request_without_secret: Mapping[str, object]
    requested_at_utc: datetime
    completed_at_utc: datetime
    http_status: int
    provider_total_results: int | None
    normalized_response_envelope: Mapping[str, object]
    ordered_provider_result_hashes: tuple[str, ...]
    terminal_page: bool
    response_sha256: str

@dataclass(frozen=True)
class ProviderAuditBundleV1:
    schema_version: Literal["provider-audit-bundle-v1"]
    origin: Literal["SYNTHETIC_TEST", "REAL_PROVIDER"]
    capability_snapshot_hash: str
    pages: tuple[ProviderPageAuditV1, ...]
    bundle_hash: str

@dataclass(frozen=True)
class BoundedQueryResultV1:
    status: NewsQueryStatus
    provider_total_results: int | None
    page_audits: tuple[ProviderPageAuditV1, ...]
    normalized_results: tuple[ProviderNormalizedResultV1, ...]
    error_code: str | None

class BoundedNewsProviderV1(Protocol):
    def query(
        self,
        definition: NewsQueryDefinitionV1,
        *,
        window_started_at_utc: datetime,
        content_cutoff_utc: datetime,
        request_timeout_seconds: float,
        deadline_utc: datetime,
    ) -> BoundedQueryResultV1: ...

class NewsApiEverythingProviderV1:
    endpoint = "https://newsapi.org/v2/everything"
    page_size = 100
```

`query_definition_hash` 覆盖除自身外的全部 fields；direct 固定 `symbol/issuer_id/cik!=null,rule_ids=()`，discovery 固定三者 null 且 `rule_ids` 为有序非空 tuple。任何 kind/identity/rule/text/request parameter 不一致都在网络调用前失败。

`ProviderPageAuditV1.request_without_secret` exact keys 为 `q,from,to,language,sortBy,pageSize,page`；`normalized_response_envelope` exact keys 为 `status,totalResults,articles`，article保留 provider id/source name/title/url/publishedAt/description/content snippet 的规范化值及各字段hash。response SHA覆盖整个envelope，page audit hash覆盖request/times/status/envelope/result order/terminal marker。terminal page只能由 `returned_so_far == totalResults` 或 documented empty terminal在无中间缺页时推出；verifier必须从pages重建receipt，不能信任receipt自报count。

`content_fingerprint` 固定为规范化 `title + canonical URL` 的 SHA-256；provider page audit 另保存 API 返回的 description/content snippet，不能把缺少完整正文说成已获取全文。`provider_result_hash` 覆盖 provider/version、raw provider source fields、provider result id、canonical URL、title、description/content snippet hashes 和 published time；写入 archive 后，binding 再保存 resolver 返回的完整 canonical publisher identity，contextual verifier 同时验证 provider result 与 archive occurrence。`result_binding_list_hash` 覆盖 binding 全字段。重复 result、totalResults 变化或不同页相同 response hash 均 FAILED。adapter 只声称 `NEWSAPI_EVERYTHING_EN_QUERY_V1` provider scope completeness，不声称全互联网或事务型快照。

- [ ] **Step 5: 定义 generic receipt、完整 collection run 和 final snapshot**

```python
@dataclass(frozen=True)
class ProviderCapabilitySnapshotV1:
    schema_version: Literal["provider-capability-snapshot-v1"]
    provider: Literal["newsapi-everything-v1", "yahoo-unbounded"]
    origin: Literal["SYNTHETIC_TEST", "REAL_PROVIDER"]
    adapter_version: str
    provider_tier: str
    capability_source_url: str
    normalized_capability_evidence: Mapping[str, object]
    capability_evidence_sha256: str
    observed_at_utc: datetime
    request_timeout_seconds: float
    max_run_duration_seconds: float
    max_requests_per_run: int | None
    max_requests_per_day: int | None
    max_requests_per_month: int | None
    max_results_per_query: int | None
    max_page_size: int
    max_concurrency: int
    minimum_inter_request_seconds: float
    p95_request_latency_seconds: float
    content_delay_seconds: int
    supports_from_to_window: bool
    supports_total_results: bool
    snapshot_hash: str

@dataclass(frozen=True)
class NewsQueryReceiptV2:
    query_id: str
    query_kind: Literal["SYMBOL_DIRECT", "EVENT_DISCOVERY"]
    symbol: str | None
    rule_ids: tuple[str, ...]
    query_text: str
    status: NewsQueryStatus
    query_started_at_utc: datetime | None
    completed_at_utc: datetime | None
    requested_from_utc: datetime
    requested_through_utc: datetime
    covered_from_utc: datetime | None
    covered_through_utc: datetime | None
    coverage_scope: str | None
    provider_total_results: int | None
    returned_result_count: int
    page_count: int
    result_bindings: tuple[ProviderResultBindingV1, ...]
    result_binding_list_hash: str
    page_audit_hashes: tuple[str, ...]
    query_definition_hash: str
    coverage_proven: bool
    error_code: str | None

@dataclass(frozen=True)
class NewsCollectionRunSnapshotV1:
    schema_version: Literal["news-collection-run-v1"]
    run_id: str
    provider: Literal["newsapi-everything-v1", "yahoo-unbounded"]
    provider_capability: ProviderCapabilitySnapshotV1
    canonical_universe_snapshot_hash: str
    query_catalog_hash: str
    canonical_symbol_list_hash: str
    event_discovery_query_catalog_hash: str
    planned_query_count: int
    terminal_receipt_count: int
    attempted_query_count: int
    completed_provider_query_count: int
    request_count: int
    article_window_started_at_utc: datetime
    news_content_cutoff_utc: datetime
    run_started_at_utc: datetime | None
    run_completed_at_utc: datetime
    deadline_utc: datetime
    checkpoint_manifest_hash: str
    records: tuple[NewsQueryReceiptV2, ...]
    provider_audit_bundle: ProviderAuditBundleV1
    snapshot_hash: str

@dataclass(frozen=True)
class NewsQuerySnapshotV2:
    schema_version: Literal["news-query-snapshot-v2"]
    collection_frozen_at_utc: datetime
    artifact_created_at_utc: datetime
    archive_decision_snapshot_hash: str
    collection_run: NewsCollectionRunSnapshotV1
    collection_run_snapshot_hash: str
    snapshot_hash: str
```

`run_id` 是 preflight 前生成并注入的 lowercase UUIDv4，同一次 invocation 全程不变且不可复用；checkpoint 位于调用方显式、previously-nonexistent run staging directory，以 run ID 和 query catalog hash 绑定。每页原子追加 page audit/checkpoint manifest；resume 必须重验 capability/query/page hashes。全部 snapshot hash 只排除各自 self-hash，禁止 self-reference。

- [ ] **Step 6: 实现 exact status、capacity 和 stop-loss 矩阵**

`COMPLETE_NO_NEWS ⇔ returned_result_count == 0`；`COMPLETE_WITH_NEWS ⇔ returned_result_count > 0`。两类 COMPLETE 都要求 coverage scope 非空、error null、`covered_from==requested_from`、`covered_through==requested_through`、所有 result published time 位于闭区间、`provider_total_results == returned_result_count == len(result_bindings)`、binding hash 重算相同、`page_count == len(page_audit_hashes)`，且 audit pages 可重建相同有序结果和 terminal page。FAILED 要求 coverage false、error 非空、无 result bindings；partial page audit 可保留但不得进入 archive evidence。STALE 只能由原 COMPLETE receipt在最终 workflow verifier 中按 `information_cutoff_utc-completed_at_utc > 900s` 派生。

collection run records 必须与冻结 query catalog IDs/order 完全一致，`planned_query_count == terminal_receipt_count == len(records)`；`planned_query_count == len(canonical_universe.rows)+len(discovery definitions)`。当前 release 基线应是 397+12=409，但 verifier 使用动态值，禁止硬编码。`request_count == sum(page_count)`。query catalog payload覆盖全部 definitions、canonical universe snapshot/symbol/issuer projection hashes、discovery catalog、provider/capability、request parameters 和 window endpoints。

preflight 必须验证 provider tier evidence、from/to、totalResults、正数 timeout/duration/concurrency/latency/rate bounds，以及 content delay。保守 page request 上界和 `full_catalog_worst_case_duration` 都必须计算；任一 daily/monthly/run quota 或 duration不足时零网络并写 `PROVIDER_CAPACITY_INSUFFICIENT`。按当前409 queries且每query仅1页的理论下限：Developer 100/day+24h delay连一轮都不够；Business 250,000/月约20轮/日（约72分钟一轮）；Advanced 2,000,000/月约163轮/日（约8.8分钟一轮），分页后更慢。因此只有 capability实测同时满足完整一轮≤900秒、配额和review SLA才能称 realtime READY。每个HTTP调用使用 `min(request_timeout_seconds,deadline-now)`；timeout/deadline后当前query FAILED、未开始项 STOP_LOSS_NOT_ATTEMPTED，checkpoint可回读。attempted receipt满足 `requested_through==news_content_cutoff <= query_started <= completed <= run_completed == collection_frozen_at_utc <= artifact_created_at_utc`；禁止把final decision cutoff写入collection snapshot。

真实 full run 前先用 3 个 `SYMBOL_DIRECT` definitions 加 Q01/Q03 两个 `EVENT_DISCOVERY` definitions 做五-query 端到端 probe，记录每阶段页数、请求时长和 archive bindings；只有全部阶段有可验证 artifact 且最坏时长/请求量不超过 provider capability 才启动全 catalog。真实 probe/full run 均需用户另行授权 API key、账户容量与网络调用；本计划整改和单元测试不读取现有凭证。

- [ ] **Step 7: 绑定 append-only archive 与点时 decision snapshot**

```python
def build_news_query_snapshot(
    collection_run: NewsCollectionRunSnapshotV1,
    *,
    archive_snapshot: ArchiveDecisionSnapshot,
    artifact_created_at_utc: datetime,
) -> NewsQuerySnapshotV2: ...
```

每个 normalized result 必须先经 publisher resolver 写 append-only journal，再形成 binding。final snapshot 嵌入完整 collection run、page audit bundle 和 checkpoint manifest hash，不能只保留 run ID。contextual verifier 逐条证明 occurrence 存在于同一 archive snapshot、完整 publisher identity/provider-result/occurrence/binding hashes 一致，且 archive 的 `collection_frozen_at_utc == run_completed_at_utc`。`SYMBOL_DIRECT` receipt 只可供相同 symbol direct evidence；只有 `EVENT_DISCOVERY` receipt 可启动跨股票 tag propagation。旧 archive 或仅由 direct receipt 返回的 occurrence 不得被重新解释为 propagated evidence。

- [ ] **Step 8: 运行 Task 0B 验收**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_news_bounded_provider.py tests/test_news_query_receipts.py tests/test_research_archive.py -q
```

Expected: PASS；Yahoo 只能产生 `FAILED/UNBOUNDED_PROVIDER`；合成 NewsAPI 三页 direct/discovery 查询均可形成 provider-scope COMPLETE；宏观文章可进入 event evidence 但不能伪造 direct symbol binding；缺页、result binding/article 不匹配、capacity 和 stop-loss 状态均可诚实回读。

### Task 0C：生成可审计的 entity/event annotation snapshot

**Files:**

- Create: `pulsestock/news/annotation_prepare.py`
- Create: `tests/test_news_annotation_prepare.py`

**Interfaces:**

- Consumes: ArchiveDecisionSnapshot、NewsQuerySnapshotV2、Task 0U CanonicalUniverseSnapshotV1、Task 5 EventRuleCatalog、严格 immutable reviewed evidence packet；本版本不在 CLI 内调用模型。
- Produces: `NewsEventAnnotationSnapshotV2`，内嵌 review packet/approval、per-symbol/issuer binding、event-cluster ledger、typed event attributes、surprise evidence 和多 actor/event time。

- [ ] **Step 1: 写 entity relevance 和 event-time 失败测试**

覆盖 exact `DIRECT/RELATED/AMBIGUOUS/UNRELATED`、同 article 多 symbol、多股类 issuer 投影、多事件、多 actor、缺 event known time、cutoff 后 review、未知 symbol 和重复 identity；UNRELATED/AMBIGUOUS 不得被 occurrence 的 primary/related symbol 自动覆盖。

- [ ] **Step 2: 运行 annotation 测试确认 RED**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_news_annotation_prepare.py -q
```

Expected: FAIL，现有 planned V2 schema 不包含 entity binding 或 event time。

- [ ] **Step 3: 定义 exact annotation types**

```python
@dataclass(frozen=True)
class ReviewApproval:
    reviewer_id: str
    reviewed_at_utc: datetime
    status: Literal["ACCEPTED", "REJECTED", "PENDING"]
    rubric_hash: str
    evidence_hash: str

@dataclass(frozen=True)
class ReviewedEvidenceSpanV1:
    article_key: str
    occurrence_id: str
    field: Literal["title", "description", "content_snippet", "licensed_excerpt"]
    normalized_text: str
    start_offset: int
    end_offset: int
    span_sha256: str

@dataclass(frozen=True)
class EventAttributeAssertionV1:
    dimension: str
    operator: Literal["EQ", "IN", "GE", "LE", "BETWEEN"]
    value: str | float
    upper_value: str | float | None
    unit: str | None
    object_id: str | None
    geography: str | None
    known_at_utc: datetime
    evidence_span_sha256: str

@dataclass(frozen=True)
class SurpriseEvidenceV1:
    component: str
    actual_value: float
    consensus_value: float
    unit: str
    consensus_observed_at_utc: datetime
    consensus_published_at_utc: datetime | None
    source_artifact_sha256: str
    evidence_span_sha256: str

@dataclass(frozen=True)
class ArticleEntityBinding:
    article_key: str
    occurrence_id: str
    symbol: str
    issuer_id: str
    cik: str
    relevance: EntityRelevance
    entity_role: str
    basis: str

@dataclass(frozen=True)
class EventActor:
    actor_entity_id: str
    symbol: str | None
    actor_selector: str
    actor_role: ActorRole
    observed_direction: EventDirection
    relationship_evidence_id: str | None

@dataclass(frozen=True)
class EventObject:
    selector: str
    value: str
    review_context_only: Literal[True]

@dataclass(frozen=True)
class NewsEventAnnotation:
    event_instance_id: str
    event_cluster_id: str
    article_key: str
    evidence_occurrence_ids: tuple[str, ...]
    rule_id: str
    event_observed_direction: EventDirection
    event_occurred_at_utc: datetime | None
    known_at_utc: datetime
    effective_at_utc: datetime | None
    actors: tuple[EventActor, ...]
    objects: tuple[EventObject, ...]
    materiality: EventMateriality
    surprise_status: SurpriseStatus
    surprise_evidence: SurpriseEvidenceV1 | None
    confirmed: bool
    novel: bool
    event_attributes: tuple[EventAttributeAssertionV1, ...]

@dataclass(frozen=True)
class EventClusterRecordV1:
    event_cluster_id: str
    member_occurrence_ids: tuple[str, ...]
    merge_split_basis: str
    approval: ReviewApproval

@dataclass(frozen=True)
class NewsEventAnnotationSnapshotV2:
    schema_version: Literal["news-event-annotation-snapshot-v2"]
    annotation_mode: Literal["human_review", "external_model_candidate"]
    review_schema_version: str
    review_approval: ReviewApproval
    review_packet_sha256: str
    reviewed_evidence_spans: tuple[ReviewedEvidenceSpanV1, ...]
    event_clusters: tuple[EventClusterRecordV1, ...]
    canonical_universe_snapshot_hash: str
    archive_decision_snapshot_hash: str
    query_snapshot_hash: str
    review_completed_at_utc: datetime
    artifact_created_at_utc: datetime
    entity_bindings: tuple[ArticleEntityBinding, ...]
    annotations: tuple[NewsEventAnnotation, ...]
    snapshot_hash: str
```

严格时间链为 `collection_frozen_at_utc <= review_approval.reviewed_at_utc <= review_completed_at_utc <= artifact_created_at_utc`；最终 workflow 再验证 `review_completed_at_utc <= information_cutoff_utc`。禁止要求 review 在 collection freeze 之前完成或回填时间。每个 binding/event 必须绑定 exact receipt occurrence和至少一个 reviewed evidence span；API query 可能命中 description/content，因此 title-only packet 不可接受。full-text 若因许可未取得，必须显式标 `content_scope=NEWSAPI_FIELDS_ONLY`，不能声称审阅全文。

`event_cluster_id` 来自 human-approved cluster ledger；`event_instance_id=sha256(event_cluster_id,rule_id,occurred/effective time,canonical actors,objects)`，不同文章报道同一事件必须先 merge 或明确 split。issuer actor 绑定 verified IssuerId 并投影到同 Task 0U snapshot 的 share classes；名称猜测或 identity 未验证只能 REVIEW。`surprise_status=CONFIRMED` 必须有完整 `SurpriseEvidenceV1`，否则强制 UNKNOWN/REVIEW。event modifier 不再是 token tuple，而是 typed assertions；object仍是 review context，除非 catalog/exposure 明确提供同维度 comparator。

只有 `review_approval.status=ACCEPTED`、evidence/rubric hash 匹配且 reviewer_id 不等于任何 model/provider identity 时，annotation 才可进入自动 eligibility；external model candidate、PENDING 或自我批准一律 `ANNOTATION_REVIEW_REQUIRED`，不得伪造成 completed review。

- [ ] **Step 4: 实现 file-backed preparation**

```python
def prepare_news_event_annotation_snapshot(
    packet_path: str | Path,
    *,
    archive_snapshot: ArchiveDecisionSnapshot,
    query_snapshot: NewsQuerySnapshotV2,
    event_catalog: EventRuleCatalog,
    canonical_universe_snapshot: CanonicalUniverseSnapshotV1,
    information_cutoff_utc: datetime,
) -> NewsEventAnnotationSnapshotV2: ...
```

packet 缺失、未完成、无 accepted human approval、schema/rubric/evidence hash 不匹配、title/description/content evidence 不足或任一 article/entity/event/issuer/cluster 不可关联时显式 `ANNOTATION_INVALID`；不得创建 neutral 占位 annotation。

- [ ] **Step 5: 运行 Task 0C 验收**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_news_annotation_prepare.py tests/test_news_decision_evidence.py -q
```

Expected: PASS；wrong-entity/ambiguous、事件时间和多主体证据均可回放。

### Task 0D：创建不可覆盖的统一 workflow input bundle

**Files:**

- Create: `pulsestock/news/workflow_prepare.py`
- Create: `tests/test_news_workflow_prepare.py`
- Modify: `pulsestock/cli.py`

**Interfaces:**

- Consumes: Task 1 已验证的 `NewsWorkflowManifestV1/RankingInputSnapshot`、Task 0U canonical universe、显式 canonical manifest/stock pool、model、archive/query/annotation/source-rating snapshots；event/tag inputs 只在 Task 7 V2 扩展加入。
- Produces: `prepare-news-workflow-inputs` 的 V1 exact-ten 模式、`WorkflowInputBundleManifestV1` 和 previously-nonexistent content-addressed directory；V2 exact-nineteen 扩展由 Task 7 完成。

- [ ] **Step 1: 写 immutable bundle 失败测试**

断言 manifest raw bytes 和每个输入被复制到 `inputs/`，hash 为复制后 raw bytes；删除/替换原路径后仍可 replay。目标存在、同名不同内容、临时写中断、active pointer 切换，以及 manifest 所引用的 canonical stock-pool artifact 不在其声明 release directory 时均失败且不留下正式目录。manifest 文件自身允许位于当前项目的 `data/stocks/` active path；不得错误要求 manifest 文件位于 release 子目录。
另加 two-writer race：两个不同 staging 同时提升同一 `{signal_date}/{workflow_id}`，恰好一个成功，失败者不得修改任何 final bytes；不得在逐文件 copy 后逐个“提升”正式 basenames。

- [ ] **Step 2: 运行 preparation 测试确认 RED**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_news_workflow_prepare.py -q
```

Expected: FAIL，当前只有 derived-output writer。

- [ ] **Step 3: 实现统一 exclusive-create writer**

```python
@dataclass(frozen=True)
class WorkflowPreparationRequestV1:
    signal_date: str
    workflow_manifest_path: Path
    canonical_stock_manifest_path: Path
    canonical_stock_pool_path: Path
    canonical_universe_path: Path
    ranking_input_path: Path
    model_artifact_path: Path
    archive_decision_path: Path
    news_query_path: Path
    news_annotation_path: Path
    source_rating_path: Path

@dataclass(frozen=True)
class WorkflowInputBundleManifestV1:
    schema_version: Literal["workflow-input-bundle-v1"]
    workflow_id: str
    signal_date: str
    artifact_created_at_utc: datetime
    input_file_names: Mapping[str, str]
    input_sha256: Mapping[str, str]
    bundle_hash: str

def write_new_immutable_file(path: Path, data: bytes) -> str: ...

def prepare_news_workflow_inputs(
    request: WorkflowPreparationRequestV1,
    *,
    output_root: Path,
) -> WorkflowInputBundleManifestV1: ...
```

V1 mapping exact keys 为 `workflow_manifest,canonical_stock_manifest,canonical_stock_pool,canonical_universe,ranking_input,model_artifact,archive_decision,news_query,news_annotation,source_rating`。universe 必须同时绑定 canonical raw files、IVV rows和 issuer projection；source rating 必须覆盖本 workflow evidence source set。file names 只能是 `inputs/` basename，禁止绝对路径和 `..`；reader 只接受 V1 literal，Task 7 后升级 strict union。

writer 对 staging 内每个 file flush+fsync，再 fsync staging directory，最后只调用 P0 `rename_directory_without_overwrite()` 一次提升整个目录；任何 final target 已存在即失败。workflow ID 按 manifest 的 exact `workflow_identity_payload` 重算，payload 明确排除 workflow_id/bundle/output fields。`bundle_hash` 独立覆盖 schema、workflow ID、signal date、全部 bundle-local names/raw hashes 和 artifact created time。

`request.signal_date` 必须等于 workflow manifest 的 `signal_session_date`，且 path segment 只能是 canonical `YYYY-MM-DD`；workflow ID 必须是 64 位 lowercase SHA-256 hex，二者都不得直接采用未经校验的路径文本。

最终目录 exact layout 为 `{signal_date}/{workflow_id}/input_bundle_manifest.json`、`{signal_date}/{workflow_id}/inputs/<exact input files>`；后续 CLI 的 `--input-bundle` 指向根部 manifest，derived writer 只写 sibling `derived/`。bundle reader 必须把每个 basename 解析到同一 workflow 目录的 `inputs/`，并在打开前做 resolved-path containment 检查。

- [ ] **Step 4: 增加 preparation CLI**

`prepare-news-workflow-inputs` 只读取显式路径并写输入包；不调用 Yahoo/NewsAPI、模型 annotation、catalog sync、行情刷新或执行引擎。网络 collection 和 annotation review 是先行独立动作。

- [ ] **Step 5: 运行 Task 0D 验收**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_news_workflow_prepare.py tests/test_cli.py -k "prepare_news_workflow or immutable_bundle" -q
```

Expected: PASS；原输入消失后 bundle 仍可完全回读，任一覆盖尝试失败，输入包中不存在 API key、账户信息或 execution intent。

---

## 里程碑 A：先完成新闻与筛选连接

### Task 1：冻结 catalog article/ranking 输入并从 NewsEligibilitySnapshot 生成候选池

**Files:**

- Create: `pulsestock/news/selection_bridge.py`
- Create: `pulsestock/ranking_scope.py`
- Create: `pulsestock/news/workflow_contracts.py`
- Create: `pulsestock/news/workflow_manifest.py`
- Create: `tests/test_news_selection_bridge.py`
- Modify: `pulsestock/news/decision_evidence.py`
- Modify: `pulsestock/news/__init__.py`
- Modify: `tests/test_news_decision_evidence.py`

**Interfaces:**

- Consumes: Task 0 的 archive/query/accepted V2 annotation/source-rating snapshots、Task 0U canonical universe、冻结 price/fundamental/model config。
- Produces: ranking/candidate contracts、`workflow_contracts.NewsWorkflowManifestV1`、`workflow_manifest` 中唯一 V1 builder/verifier、strict V1 annotation/eligibility和 projection。Task 0D/4只消费这些接口。

- [ ] **Step 1: 写 Task 0 snapshot 的消费边界测试**

Task 1 不再定义或重建 archive snapshot。测试把同一上游 catalog 分别构造为两个不同 cutoff 的 Task 0 snapshots，断言 eligibility 只消费调用方传入的 `ArchiveDecisionSnapshot`，不能回读全量 catalog、archive root 或 current pointer。

- [ ] **Step 2: 运行消费边界测试确认 RED**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_news_decision_evidence.py -k "decision_snapshot_only" -q
```

Expected: FAIL，现有 builder 仍接受全量 `ArchiveCatalogSnapshot`。

- [ ] **Step 3: 收紧 formal eligibility 输入**

在实现下列任何 schema 前，先写并运行 `v1_manifest_exact_identity_payload`、`v1_annotation_requires_accepted_packet`、`source_rating_snapshot_required`、`canonical_universe_relation` 四组测试并确认 RED。类型代码块是目标合同，不授权跳过 RED checkpoint。

formal `build_news_eligibility_snapshot_v1()` required 参数直接接收 `ArchiveDecisionSnapshot,NewsQuerySnapshotV2,NewsDecisionAnnotationSnapshotV1,SourceRatingDecisionSnapshotV1`；禁止裸 records/annotations、全量 catalog或 current rating pointer。UNPUBLISHED/UNRATED directional article只能使该 symbol REVIEW；旧 helper可保留独立 legacy adapter，但 CLI/probe不得调用。

本 Task 先把现有具体类重命名为 `NewsWorkflowManifestV1`，并定义 `NewsWorkflowManifest: TypeAlias = NewsWorkflowManifestV1`；不得使用“现有字段再追加”的隐式 key 集。serialized exact keys 按下列顺序固定，所有字段都无 dataclass 默认值，由唯一 builder 写入常量：

```text
schema_version,canonical_release,canonical_symbols,canonical_manifest_hash,
symbol_list_hash,canonical_universe_snapshot_hash,universe_captured_at_utc,
issuer_projection_hash,rankable_symbols,rankable_symbol_list_hash,
ranking_input_snapshot_hash,ranking_config_hash,
archive_decision_snapshot_hash,archive_article_snapshot_hash,
article_window_started_at_utc,news_content_cutoff_utc,collection_frozen_at_utc,
review_completed_at_utc,information_cutoff_utc,
article_lookback_seconds,query_max_age_seconds,
news_query_run_id,news_collection_run_snapshot_hash,news_query_catalog_hash,
news_query_snapshot_hash,news_annotation_snapshot_hash,
source_rating_snapshot_hash,
news_taxonomy_version,human_review_schema_version,ai_selection_prompt_version,
cost_risk_rule_version,signal_session_date,market_timezone,
regular_session_close_local,feature_pipeline_version,model_id,model_sha256,
source_rating_generation,execution_enabled,execution_mode,max_positions,
model_horizon_days,artifact_created_at_utc,workflow_id
```

builder 固定 `article_lookback_seconds=259200,query_max_age_seconds=900,market_timezone="America/New_York",regular_session_close_local="16:00:00",feature_pipeline_version="h18-feature-pipeline-v1",execution_enabled=false,execution_mode="paper",max_positions=3,model_horizon_days=18`；source rating generation 从已验证 snapshot复制，不能硬编码 UNPUBLISHED。时间链必须满足全局五时点和 freshness 门。`workflow_identity_payload` exact keys 等于上述 manifest keys 去掉 `workflow_id,artifact_created_at_utc`；只有该 payload 进入 workflow ID。fixture 必须经 builder 创建，手写 dict 只用于负向 exact-key/self-reference 测试。

V1 manifest 的 builder/verifier 在本 Task 定义，解决 Task 0D/4 的前置依赖：

```python
def build_news_workflow_manifest_v1(
    *,
    canonical_universe_snapshot: CanonicalUniverseSnapshotV1,
    canonical_scope: CanonicalRankingScope,
    ranking_input_snapshot: RankingInputSnapshot,
    model_artifact_path: str | Path,
    archive_snapshot: ArchiveDecisionSnapshot,
    query_snapshot: NewsQuerySnapshotV2,
    annotation_snapshot: NewsDecisionAnnotationSnapshotV1,
    source_rating_snapshot: SourceRatingDecisionSnapshotV1,
    news_taxonomy_version: str,
    ai_selection_prompt_version: str,
    cost_risk_rule_version: str,
) -> NewsWorkflowManifestV1: ...

def verify_news_workflow_inputs_v1(
    manifest: NewsWorkflowManifestV1,
    *,
    canonical_universe_snapshot: CanonicalUniverseSnapshotV1,
    canonical_scope: CanonicalRankingScope,
    ranking_input_snapshot: RankingInputSnapshot,
    model_artifact_path: str | Path,
    archive_snapshot: ArchiveDecisionSnapshot,
    query_snapshot: NewsQuerySnapshotV2,
    annotation_snapshot: NewsDecisionAnnotationSnapshotV1,
    source_rating_snapshot: SourceRatingDecisionSnapshotV1,
) -> None: ...
```

builder 从已验证 snapshots 复制五时点/session/model/canonical/issuer/rankable/query/rating identities并固定安全常量；verifier 重算 workflow identity payload、embedded provider audit/collection/archive observation relation、rating source set和 model raw SHA。Task 0D 只能复制该 manifest，Task 4 只能 contextual-verify。

本 Task 同时建立持久化 eligibility 的 v1 schema identity；现有无版本 dataclass 不再作为正式 I/O 类型：

```python
@dataclass(frozen=True)
class NewsEligibilitySnapshotV1:
    schema_version: Literal["news-eligibility-snapshot-v1"]
    workflow_id: str
    state: WorkflowState
    records: Mapping[str, NewsEligibilityRecord]
    eligible_symbols: tuple[str, ...]
    source_rating_status: SourceRatingStatus
    source_rating_generation: str
    snapshot_hash: str

NewsEligibilitySnapshot: TypeAlias = NewsEligibilitySnapshotV1

@dataclass(frozen=True)
class NewsDecisionAnnotationSnapshotV1:
    schema_version: Literal["news-annotation-snapshot-v1"]
    annotation_schema_version: str
    archive_decision_snapshot_hash: str
    query_snapshot_hash: str
    upstream_review_packet_sha256: str
    upstream_review_approval_hash: str
    review_completed_at_utc: datetime
    artifact_created_at_utc: datetime
    annotations: tuple[NewsDecisionAnnotation, ...]
    snapshot_hash: str

def build_news_decision_annotation_snapshot_v1(
    accepted_annotation_snapshot: NewsEventAnnotationSnapshotV2,
    *,
    archive_snapshot: ArchiveDecisionSnapshot,
    query_snapshot: NewsQuerySnapshotV2,
) -> NewsDecisionAnnotationSnapshotV1: ...

def read_news_decision_annotation_snapshot(
    path: str | Path,
) -> NewsDecisionAnnotationSnapshotV1: ...

def write_news_decision_annotation_snapshot(
    snapshot: NewsDecisionAnnotationSnapshotV1,
    path: str | Path,
) -> None: ...
```

V1 annotation 只能从 Task 0C 已 accepted、已验证且 file-backed 的 V2 review snapshot确定性投影，不能接裸 sequence；投影保存 upstream review packet/approval hash，丢弃 V1 不理解的 event字段但不能生成新语义。reader/writer 位于 `decision_evidence.py`，旧无版本 JSON 只能作负向 fixture。Task 7 定义独立 V2 eligibility，不能给 V1 dataclass追加 optional fields。

Task 0U 已唯一拥有 explicit manifest loader；Task 1 formal path不调用它重建 universe，只消费 Task 0U snapshot。

本 Task 同时唯一拥有后续 V1 manifest builder 使用的关系类型：

```python
@dataclass(frozen=True)
class CanonicalRankingScope:
    release_id: str
    observed_at_utc: datetime
    manifest_path: Path
    canonical_manifest_hash: str
    stock_pool_artifact_sha256: str
    canonical_universe_snapshot_hash: str
    issuer_projection_hash: str
    canonical_symbols: tuple[str, ...]
    symbol_list_hash: str
    rankable_symbols: tuple[str, ...]
    rankable_symbol_list_hash: str

def build_canonical_ranking_scope(
    canonical_universe_snapshot: CanonicalUniverseSnapshotV1,
    ranking_input_snapshot: RankingInputSnapshot,
) -> CanonicalRankingScope: ...

def verify_canonical_ranking_scope(
    scope: CanonicalRankingScope,
    *,
    manifest: NewsWorkflowManifestV1 | None,
    ranking_input_snapshot: RankingInputSnapshot,
) -> None: ...
```

pre-manifest preparation 以 `manifest=None` 验证 canonical/ranking relation 并构造 scope；manifest builder 随后复制该 scope identities。Task 4 回读正式 manifest 时以非 null manifest 再做 contextual verifier。这样没有“构造 manifest 必须先有 manifest”的循环。

Task 0U preparation 复用现有 `_resolve_release_artifact()`/`_validate_stock_pool()`；Task 1/2/4 formal path只验证 bundle-local raw artifacts与 Task 0U snapshot identities，禁止回退 active pointer/release directory或再次执行 IVV∩canonical 交集。测试覆盖 artifact SHA、行数、duplicate、CanBuy/operating identity和路径逃逸。

`decision_config_from_manifest(manifest)` 固定返回 `NewsDecisionConfig(minimum_pool_size=50, article_lookback=timedelta(seconds=manifest.article_lookback_seconds), query_max_age=timedelta(seconds=manifest.query_max_age_seconds))`；Milestone A/B formal path 都必须显式传入该结果，禁止依赖 `NewsDecisionConfig()` 的 mutable defaults。

- [ ] **Step 4: 定义完整、可回读的 RankingInputSnapshot 合同**

**U07 mandatory RED checkpoint：**先在 `tests/test_pipeline.py` 写 exact schema/source-manifest/read-only fundamental/canonical-universe relation/cutoff tests，运行 `-k ranking_input` 确认因类型或参数不存在而 RED；只有记录 RED 后才实现下面类型。类型与 I/O 均位于 `pulsestock/ranking_scope.py`，不导入 facade：

```python
@dataclass(frozen=True)
class SourceFileDigestV1:
    logical_name: str
    source_artifact_id: str
    raw_sha256: str

@dataclass(frozen=True)
class RankingSourceManifestV1:
    schema_version: Literal["ranking-source-manifest-v1"]
    canonical_universe_snapshot_hash: str
    price_files: tuple[SourceFileDigestV1, ...]
    fundamental_files: tuple[SourceFileDigestV1, ...]
    prepared_fundamental_cache_sha256: str | Literal["DISABLED"]
    config_source_sha256: str
    manifest_hash: str

@dataclass(frozen=True)
class FrozenRankingConfig:
    horizon_days: int
    regression_weight: float
    probability_weight: float
    target_top_quantile: float
    top_primary: int
    max_sector_weight: float
    require_validated_model_for_trade: bool
    minimum_validation_rank_ic: float
    minimum_validation_net_excess_return: float
    with_chronos: bool
    with_overlays: bool
    research_features_enabled: bool
    excluded_symbols: tuple[str, ...]

@dataclass(frozen=True)
class ModelUniverseSourceRow:
    universe_rank: int
    symbol: str
    name: str
    sector: str
    weight: float

@dataclass(frozen=True)
class RankingUniverseRow:
    universe_rank: int
    symbol: str
    sector: str
    can_buy: bool

@dataclass(frozen=True)
class FrozenFeatureRow:
    signal_session_date: str
    reference_rank: int
    symbol: str
    sector: str
    can_buy: bool
    canonical_can_buy: bool
    price_data_status: str
    fundamental_data_status: str
    feature_row_complete: bool
    feature_values: tuple[float | None, ...]

@dataclass(frozen=True)
class RankingInputSnapshot:
    schema_version: Literal["ranking-input-snapshot-v1"]
    information_cutoff_utc: datetime
    signal_session_date: str
    market_timezone: str
    regular_session_close_local: str
    benchmark_symbol: str
    canonical_release: str
    canonical_manifest_hash: str
    canonical_universe_snapshot_hash: str
    issuer_projection_hash: str
    ranking_source_manifest: RankingSourceManifestV1
    ranking_source_manifest_hash: str
    universe_source_rows_hash: str
    feature_pipeline_version: str
    feature_columns: tuple[str, ...]
    feature_columns_hash: str
    model_id: str
    model_sha256: str
    resolved_config: FrozenRankingConfig
    ranking_config_hash: str
    universe_source_rows: tuple[ModelUniverseSourceRow, ...]
    universe_rows: tuple[RankingUniverseRow, ...]
    feature_rows: tuple[FrozenFeatureRow, ...]
    feature_reference_universe_hash: str
    scoring_matrix_hash: str
    sector_metadata_hash: str
    snapshot_hash: str
```

`universe_source_rows/universe_rows` 必须逐字段等于 Task 0U snapshot 的 IVV normalized/active rows，不再重做交集。`RankingSourceManifestV1` 列出每个实际读取的 price、每个 `companies/*/sec/fundamentals.parquet`、prepared cache和 config raw SHA；mtime 不得作为身份。`feature_rows` exact keys 是 benchmark + universe rows；非有限值规范为 JSON null。formal scorable predicate、reference/scoring/sector hashes和 frozen H18 config 规则保持不变。source manifest 是 preparation provenance trust boundary；formal replay只读 frozen rows，不宣称在缺原文件时重验 raw content。

固定 I/O：

```python
write_ranking_input_snapshot(snapshot: RankingInputSnapshot, path: str | Path) -> None
read_ranking_input_snapshot(path: str | Path) -> RankingInputSnapshot
verify_ranking_input_snapshot(snapshot: RankingInputSnapshot) -> None
ranking_input_rows_to_frame(
    snapshot: RankingInputSnapshot,
    *,
    row_scope: Literal["reference", "formal_scorable"],
) -> pd.DataFrame

def is_formal_scorable(row: FrozenFeatureRow) -> bool:
    return row.feature_row_complete and row.price_data_status == "COMPLETE"

def hash_candidate_payload(payload: Mapping[str, object]) -> str: ...

def build_ranking_identity_context(
    snapshot: RankingInputSnapshot,
) -> Mapping[str, object]: ...
```

`hash_candidate_payload()` 只是对 `workflow_primitives.canonical_sha256()` 的 typed wrapper，不拥有第二套 serializer。`build_ranking_identity_context()` exact keys 不变并返回 MappingProxyType。`file_sha256()` 只从 workflow_primitives 导入。

reader/verifier 必须重算 source-manifest/ranking/config/feature/reference/scoring/sector/snapshot hashes，校验 exact keys、Task 0U identity、H18/model/session cutoff，并拒绝 cutoff 后 rows或 column reorder。Task 4 对 bundle-local model重算 raw SHA；其他 raw sources只在 preparation 时验证，formal replay不回读 mutable paths。

- [ ] **Step 5: 写候选池合同测试**

```python
def test_candidate_snapshot_is_exact_ordered_pass_subset(manifest, ready_snapshot):
    candidate = build_news_screening_candidate_snapshot_v1(
        manifest=manifest,
        eligibility_snapshot=ready_snapshot,
    )

    assert candidate.workflow_id == manifest.workflow_id
    assert candidate.eligibility_snapshot_hash == ready_snapshot.snapshot_hash
    assert candidate.symbols == tuple(
        symbol
        for symbol in ready_snapshot.eligible_symbols
        if symbol in set(manifest.rankable_symbols)
    )
    assert len(candidate.symbols) >= 50
    assert len(candidate.symbols) == len(set(candidate.symbols))
    assert all(
        ready_snapshot.records[symbol].eligibility
        in {NewsEligibility.PASS_CATALYST, NewsEligibility.PASS_CLEAR}
        for symbol in candidate.symbols
    )
```

- [ ] **Step 6: 写失败关闭测试**

覆盖以下独立用例：

```text
workflow_id mismatch
NEWS_INVALID
NEWS_POOL_INSUFFICIENT
49 eligible symbols
duplicate symbol
symbol outside manifest canonical_symbols
rankable_symbols not an ordered subset of canonical_symbols
rankable_symbol_list_hash mismatch
REVIEW_REQUIRED mixed into eligible_symbols
modified eligible order with stale snapshot_hash
```

每个用例都必须抛出 `ValueError`，不得产生候选池。

- [ ] **Step 7: 运行测试确认接口不存在**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_news_selection_bridge.py -q
```

Expected: FAIL because `selection_bridge.py` does not exist.

- [ ] **Step 8: 实现不可变候选池合同**

`NewsScreeningCandidateSnapshotV1`、`hash_candidate_payload()` 和 V1 verifier 位于 `pulsestock/ranking_scope.py`；新闻专用 builder 位于 `selection_bridge.py`：

```python
@dataclass(frozen=True)
class NewsScreeningCandidateSnapshotV1:
    schema_version: Literal["news-screening-candidate-v1"]
    workflow_id: str
    eligibility_schema_version: Literal["news-eligibility-snapshot-v1"]
    eligibility_snapshot_hash: str
    rankable_symbol_list_hash: str
    symbols: tuple[str, ...]
    symbol_list_hash: str
    candidate_pool_hash: str


def build_news_screening_candidate_snapshot_v1(
    *,
    manifest: NewsWorkflowManifestV1,
    eligibility_snapshot: NewsEligibilitySnapshotV1,
) -> NewsScreeningCandidateSnapshotV1:
    verify_news_eligibility_snapshot(eligibility_snapshot, manifest=manifest)
    if eligibility_snapshot.workflow_id != manifest.workflow_id:
        raise ValueError("eligibility workflow_id does not match manifest")
    if eligibility_snapshot.state is not WorkflowState.NEWS_READY:
        raise ValueError("eligibility snapshot must be NEWS_READY")
    rankable = set(manifest.rankable_symbols)
    symbols = tuple(
        symbol for symbol in eligibility_snapshot.eligible_symbols if symbol in rankable
    )
    if len(symbols) < 50:
        raise ValueError("news candidate pool contains fewer than 50 symbols")
    if len(symbols) != len(set(symbols)):
        raise ValueError("news candidate pool contains duplicate symbols")
    if not set(symbols).issubset(set(manifest.canonical_symbols)):
        raise ValueError("news candidate pool is outside canonical symbols")
    pass_states = {NewsEligibility.PASS_CATALYST, NewsEligibility.PASS_CLEAR}
    if any(eligibility_snapshot.records[symbol].eligibility not in pass_states for symbol in symbols):
        raise ValueError("news candidate pool contains a non-pass symbol")
    symbol_list_hash = hash_symbol_list(symbols)
    payload = {
        "schema_version": "news-screening-candidate-v1",
        "workflow_id": manifest.workflow_id,
        "eligibility_schema_version": eligibility_snapshot.schema_version,
        "eligibility_snapshot_hash": eligibility_snapshot.snapshot_hash,
        "rankable_symbol_list_hash": manifest.rankable_symbol_list_hash,
        "symbols": symbols,
        "symbol_list_hash": symbol_list_hash,
    }
    return NewsScreeningCandidateSnapshotV1(
        schema_version="news-screening-candidate-v1",
        workflow_id=manifest.workflow_id,
        eligibility_schema_version=eligibility_snapshot.schema_version,
        eligibility_snapshot_hash=eligibility_snapshot.snapshot_hash,
        rankable_symbol_list_hash=manifest.rankable_symbol_list_hash,
        symbols=symbols,
        symbol_list_hash=symbol_list_hash,
        candidate_pool_hash=hash_candidate_payload(payload),
    )
```

candidate schema version 固定为 `news-screening-candidate-v1`，并进入 candidate payload。拆分两个不能混用的 verifier：

```python
verify_news_screening_candidate_snapshot_v1(
    snapshot: NewsScreeningCandidateSnapshotV1,
) -> None

verify_news_screening_candidate_against_inputs_v1(
    snapshot: NewsScreeningCandidateSnapshotV1,
    *,
    manifest: NewsWorkflowManifestV1,
    eligibility_snapshot: NewsEligibilitySnapshotV1,
) -> None
```

intrinsic verifier 只重算 `symbol_list_hash/candidate_pool_hash` 并验证 tuple/duplicates/schema；v1 要求 `eligibility_schema_version="news-eligibility-snapshot-v1"`。不得声称能从单个 hash 重算 rankable universe。contextual verifier 先调用 intrinsic verifier，再重算 manifest rankable hash、验证 workflow/eligibility identities，并证明 symbols 恰好是 eligibility PASS symbols 与 manifest rankable symbols 的有序交集。bridge、CLI 写后回读和 package probe 必须调用 contextual verifier；pipeline 因没有 eligibility context，只调用 intrinsic verifier后再与已解析 `resolved_rankable_symbols` 比较。`verify_news_eligibility_snapshot(snapshot, *, manifest)` 必须使用与 builder 相同的 canonical payload重算 hash，并验证 records keys 恰好等于 manifest canonical symbols、eligible symbols 恰好是其中 PASS 状态的有序子集。不要在 bridge 复制第二套 eligibility hash 算法。

- [ ] **Step 9: 验证 deterministic replay**

同一 manifest 和 snapshot 重复构造两次，所有字段和 hash 必须完全相同；调换 eligible 顺序必须改变 hash。

- [ ] **Step 10: 运行 Task 1 测试**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_news_selection_bridge.py -q
```

Expected: PASS for ready、invalid、insufficient、duplicate、outside 和 deterministic cases.

---

### Task 2：让 H18 在已验证候选范围内评分，同时保持完整横截面参考

**Files:**

- Modify: `pulsestock/ranking_scope.py`
- Modify: `pulsestock/pipeline.py`
- Modify: `pulsestock/selection.py`
- Modify: `tests/test_pipeline.py`
- Modify: `tests/test_selection.py`

**Interfaces:**

- Consumes: `candidate_scope: ValidatedRankingCandidateScope | None`、formal candidate mode required `RankingInputSnapshot` 和显式 model artifact；pipeline 不直接接受 V1/V2 persisted candidate dataclass。V1/V2 bridge 必须先完成 contextual verifier，再投影为该 version-neutral scope。
- Produces: candidate-scoped ranking 或携带已完成 identity context 的 `CandidateRankingError`；横截面特征来自 cutoff 时冻结的完整 reference baseline，并携带真实 ranking-input、reference、candidate 和 model artifact 身份。

- [ ] **Step 1: 写“特征参考不漂移”测试**

测试用 60 个候选、20 个池外 active symbol 和 benchmark。在固定 cutoff 调用 `build_ranking_input_snapshot()`，再与使用相同 cutoff 截断的 legacy full-universe baseline 比较；monkeypatch `score_rows()` 捕获 formal candidate mode 传入行，对同一候选逐列断言 artifact `feature_columns` 完全相等：

```python
pd.testing.assert_frame_equal(
    baseline_candidate_rows[artifact.feature_columns].sort_index(axis=1),
    conditioned_rows[artifact.feature_columns].sort_index(axis=1),
    check_exact=True,
)
assert set(conditioned_rows["Symbol"]) == set(candidate_scope.symbols)
assert "OUTSIDE" not in conditioned_rows["Symbol"].tolist()
assert ranking_input.signal_session_date == expected_last_closed_benchmark_session
assert all(pd.Timestamp(row.signal_session_date) <= pd.Timestamp(expected_session) for row in ranking_input.feature_rows)
```

另加 cutoff 泄漏负向测试：价格文件包含 cutoff 后一个 session，snapshot builder 必须选择 cutoff 前最后一个 benchmark session；把 `signal_session_date` 或任一 feature row 改到 cutoff 后并保留旧 hash时 reader/verifier 必须失败。测试再修改原始 price/universe/fundamental/config 文件的 fixture 副本，确认正式 ranking 只读 snapshot、输出不变且这些 mutable loader 调用次数为 0。

- [ ] **Step 2: 写不足 50 个可评分候选和身份篡改测试**

```python
with pytest.raises(CandidateRankingError, match="fewer than 50 scorable candidates"):
    build_latest_ranking(
        settings,
        None,
        with_chronos=False,
        horizon_days=18,
        with_overlays=False,
        candidate_scope=validated_scope_with_50_symbols,
        ranking_input_snapshot=snapshot_where_one_of_50_candidates_has_no_complete_features,
        model_artifact_path=actual_model_path,
    )

with pytest.raises(CandidateRankingError, match="candidate_pool_hash"):
    build_latest_ranking(
        settings,
        None,
        with_chronos=False,
        horizon_days=18,
        with_overlays=False,
        candidate_scope=dataclasses.replace(validated_scope_with_50_symbols, candidate_pool_hash="a" * 64),
        ranking_input_snapshot=valid_ranking_input,
        model_artifact_path=actual_model_path,
    )
```

第一个 fixture 必须有 50 个合法候选，只有 49 个形成 complete latest rows；不能传入 49-symbol scope，否则会先命中候选合同错误。

另加 `exclude_from_ranking` 负向用例：把 candidate scope 的 `rankable_symbol_list_hash` 替换成不含配置排除项的伪造 hash，或直接把排除项塞回 `symbols`，pipeline 必须在 `score_rows()` 前失败；不得静默过滤后继续。

- [ ] **Step 3: 运行测试确认当前接口缺失**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_pipeline.py -q
```

Expected: FAIL with unexpected `candidate_scope` argument.

- [ ] **Step 4: 定义无循环依赖的候选范围和严格 validator**

persisted V1/V2 candidate concrete types 分别由其 owner 定义；`ranking_scope.py` 只定义 pipeline projection：

```python
@dataclass(frozen=True)
class ValidatedRankingCandidateScope:
    source_schema_version: Literal["news-screening-candidate-v1", "news-screening-candidate-v2"]
    workflow_id: str
    eligibility_snapshot_hash: str
    tag_impact_snapshot_hash: str | None
    rankable_symbol_list_hash: str
    symbols: tuple[str, ...]
    symbol_list_hash: str
    candidate_pool_hash: str

def project_validated_candidate_scope_v1(...)->ValidatedRankingCandidateScope: ...
def project_validated_candidate_scope_v2(...)->ValidatedRankingCandidateScope: ...
```

两个 projector required manifest+eligibility+candidate（V2 另需 tag impact），先调用对应 contextual verifier；pipeline 无权自行投影或接受 persisted snapshot。`build_latest_ranking()` 增加：

```python
candidate_scope: ValidatedRankingCandidateScope | None = None
ranking_input_snapshot: RankingInputSnapshot | None = None
model_artifact_path: str | Path | None = None
```

legacy mode 保持 `prices: pd.DataFrame` 且 `candidate_scope/ranking_input_snapshot/model_artifact_path` 三者全为 `None`，继续按原配置定位模型；formal candidate mode 必须 `prices is None` 且三者全都非 `None`。入口先验证这个 exact all-or-none matrix，再解析任何输入；任何部分组合、formal `horizon_days is None`、`horizon_days != 18`、`with_chronos != False` 或 `with_overlays != False` 都抛 `CandidateRankingError(state=RANKING_INVALID, failed_stage="candidate_scope", reason_codes=("FORMAL_MODE_ARGUMENT_MATRIX_INVALID",), context=None)`，禁止原始 `None` 绕过 H18。`ScreeningState` 在无新闻依赖的 `ranking_scope.py` 定义，供 pipeline、bridge 和 CLI failure schema 共用，避免 pipeline 反向依赖 `selection_bridge.py`：

```python
class ScreeningState(str, Enum):
    TOP50_READY = "TOP50_READY"
    INPUT_INVALID = "INPUT_INVALID"
    NEWS_NOT_READY = "NEWS_NOT_READY"
    RANKING_POOL_INSUFFICIENT = "RANKING_POOL_INSUFFICIENT"
    RANKING_INVALID = "RANKING_INVALID"

@dataclass(frozen=True)
class RankingIdentityContext:
    ranking_input_snapshot_hash: str
    ranking_config_hash: str
    feature_reference_date: str
    feature_reference_universe_hash: str
    feature_reference_universe_size: int
    scoring_matrix_hash: str
    sector_metadata_hash: str
    model_id: str
    model_sha256: str
    model_horizon_days: int

class CandidateRankingError(ValueError):
    state: ScreeningState
    failed_stage: Literal["candidate_scope", "model_identity", "ranking_pool", "ranking_output"]
    reason_codes: tuple[str, ...]
    context: RankingIdentityContext | None
```

`CandidateRankingError.__init__` 保存 typed stage/context。candidate_scope 可无 context；其他三 stage 必须携带 `RankingIdentityContext`。bridge只消费 typed error，不解析文字。V2 failure schema必须复用这些 exact stage names，禁止另造 `candidate_pool/top50` 同义 stage。

pipeline formal path 的参数矩阵、candidate/ranking-input intrinsic 校验和池外 symbol 校验都必须在 stage boundary 把底层 `ValueError/OSError` 规范为上述 typed error；不得让普通异常越过 `build_latest_ranking()`。V1 CLI pre-pipeline 输入读取由 `ScreeningInputFailureSnapshotV1` 表达，两种失败域不得混用。

validator 使用解析后的 model config：

```python
def _validate_candidate_scope(
    *,
    candidate_scope: ValidatedRankingCandidateScope | None,
    with_chronos: bool,
    with_overlays: bool,
    resolved_horizon_days: int,
    top_primary: int,
    resolved_rankable_symbols: Sequence[str],
    ranking_input_snapshot: RankingInputSnapshot | None,
) -> ValidatedRankingCandidateScope | None:
    if candidate_scope is None:
        return None
    try:
        verify_validated_ranking_candidate_scope(candidate_scope)
    except ValueError as exc:
        raise CandidateRankingError(
            str(exc), state=ScreeningState.RANKING_INVALID,
            failed_stage="candidate_scope", reason_codes=("CANDIDATE_SCOPE_INVALID",),
            context=None,
        ) from exc
    if ranking_input_snapshot is None:
        raise CandidateRankingError(
            "candidate mode requires a frozen ranking input",
            state=ScreeningState.RANKING_INVALID, failed_stage="candidate_scope",
            reason_codes=("FORMAL_MODE_ARGUMENT_MATRIX_INVALID",), context=None,
        )
    try:
        verify_ranking_input_snapshot(ranking_input_snapshot)
    except ValueError as exc:
        raise CandidateRankingError(
            str(exc), state=ScreeningState.RANKING_INVALID,
            failed_stage="candidate_scope", reason_codes=("RANKING_INPUT_INVALID",),
            context=None,
        ) from exc
    if with_chronos or with_overlays or resolved_horizon_days != 18:
        raise CandidateRankingError(
            "candidate mode requires H18 without Chronos or overlays",
            state=ScreeningState.RANKING_INVALID, failed_stage="candidate_scope",
            reason_codes=("FORMAL_MODE_ARGUMENT_MATRIX_INVALID",), context=None,
        )
    frozen = ranking_input_snapshot.resolved_config
    if top_primary != 50 or frozen.top_primary != 50:
        raise CandidateRankingError(
            "candidate mode requires model.top_primary=50",
            state=ScreeningState.RANKING_INVALID, failed_stage="candidate_scope",
            reason_codes=("TOP_PRIMARY_NOT_50",), context=None,
        )
    expected_rankable_hash = hash_symbol_list(tuple(resolved_rankable_symbols))
    if candidate_scope.rankable_symbol_list_hash != expected_rankable_hash:
        raise CandidateRankingError(
            "candidate rankable universe does not match resolved config",
            state=ScreeningState.RANKING_INVALID, failed_stage="candidate_scope",
            reason_codes=("RANKABLE_UNIVERSE_MISMATCH",), context=None,
        )
    if not set(candidate_scope.symbols).issubset(set(resolved_rankable_symbols)):
        raise CandidateRankingError(
            "candidate scope contains exclude_from_ranking symbols",
            state=ScreeningState.RANKING_INVALID, failed_stage="candidate_scope",
            reason_codes=("CANDIDATE_OUTSIDE_RANKABLE_UNIVERSE",), context=None,
        )
    return candidate_scope
```

legacy mode 继续先执行 `model_config_for_horizon(settings, horizon_days)`。formal mode 不读取 current model config。修改现有 `selection.apply_primary_sector_cap(frame,top_n,max_sector_weight,score_column="model_score",*,allow_backfill: bool=True)`；legacy 保持默认 true，formal 显式 false。严格 cap 后不足 50 行抛 typed `CandidateRankingError`，不得从 remainder 补足。禁止再引入不存在的 `apply_sector_cap` 名称。

- [ ] **Step 5: 从本地点时输入一次性构造完整 RankingInputSnapshot**

固定 builder：

```python
build_ranking_input_snapshot(
    settings: Settings,
    *,
    canonical_universe_snapshot: CanonicalUniverseSnapshotV1,
    prepared_fundamental_snapshot_path: str | Path | None,
    information_cutoff_utc: datetime,
    model_artifact_path: str | Path,
    model_id: str,
    expected_model_sha256: str,
    feature_pipeline_version: str,
) -> RankingInputSnapshot
```

builder 是唯一允许读取本地 price/config/prepared fundamental artifacts 的 preparation 入口；它不刷新网络、不调用会写 cache 的 `load_or_build_fundamental_events()`，也不重建 universe。若 research features 开启，调用方必须先用独立 preparation command 生成不可覆盖的 fundamental snapshot/source manifest；ranking builder只读该显式文件。它逐字段验证 Task 0U rows，根据 benchmark 实际 rows选择 cutoff前最后 session，截断价格后对完整 active universe+benchmark构造 feature frame。snapshot保存 `RankingSourceManifestV1`、resolved config和 model SHA；禁止在 feature frame 前过滤候选。

- [ ] **Step 6: formal mode 只从冻结 feature rows 过滤候选并评分**

先从已验证 `RankingInputSnapshot.universe_rows` 和 snapshot-bound exclude list 构造保持 universe 顺序的 `resolved_rankable_symbols`；其 hash 必须与 manifest/candidate 相同。formal mode 先读取显式 `model_artifact_path` 并重算 SHA-256，pipeline 要求它等于 snapshot 绑定值，再从该路径加载模型；bridge 另行要求它等于 workflow manifest 绑定值。不得从 current config 推断 artifact path。formal mode 不调用 `_active_model_universe()`、`load_validated_prices()`、`load_or_build_fundamental_events()`、`enrich_company_metadata()` 或 `load_binance_stock_pool()`；Sector/CanBuy 只来自 frozen universe rows。然后才执行：

```python
resolved_rankable_symbols = tuple(
    row.symbol
    for row in ranking_input_snapshot.universe_rows
    if row.symbol not in set(ranking_input_snapshot.resolved_config.excluded_symbols)
    and row.symbol != ranking_input_snapshot.benchmark_symbol
)
validated_scope = _validate_candidate_scope(
    candidate_scope=candidate_scope,
    with_chronos=with_chronos,
    with_overlays=with_overlays,
    resolved_horizon_days=ranking_input_snapshot.resolved_config.horizon_days,
    top_primary=ranking_input_snapshot.resolved_config.top_primary,
    resolved_rankable_symbols=resolved_rankable_symbols,
    ranking_input_snapshot=ranking_input_snapshot,
)
if validated_scope is not None:
    outside = sorted(set(validated_scope.symbols) - set(resolved_rankable_symbols))
    if outside:
        raise CandidateRankingError(
            f"candidate symbols are outside active universe: {outside}",
            state=ScreeningState.RANKING_INVALID, failed_stage="candidate_scope",
            reason_codes=("CANDIDATE_OUTSIDE_RANKABLE_UNIVERSE",), context=None,
        )
    latest = ranking_input_rows_to_frame(
        ranking_input_snapshot,
        row_scope="formal_scorable",
    )
    latest = latest.loc[latest["Symbol"].isin(validated_scope.symbols)].copy()
    if len(latest) < 50:
        raise CandidateRankingError(
            "fewer than 50 scorable candidates",
            state=ScreeningState.RANKING_POOL_INSUFFICIENT,
            failed_stage="ranking_pool",
            reason_codes=("FEWER_THAN_50_SCORABLE_CANDIDATES",),
            context=build_ranking_identity_context(ranking_input_snapshot),
        )
```

然后才调用 `score_rows()`；其 percentile 和原始分数排名是候选池条件化结果。

- [ ] **Step 7: 记录真实 reference、candidate 和 model artifact 身份**

```text
feature_reference_date = ranking_input_snapshot.signal_session_date
feature_reference_universe_hash = signal session 上完整 reference row exact fields 的 canonical hash
feature_reference_universe_size = 上述 frame 的 unique Symbol 数（含 benchmark）
ranking_input_snapshot_hash / ranking_config_hash / scoring_matrix_hash / sector_metadata_hash
candidate_pool_hash / candidate_pool_size
ranking_scope = NEWS_ELIGIBLE
model_artifact_sha256 = 实际 artifact file SHA-256
```

reference frame 按 `reference_rank,symbol` 排序，NaN 规范为 JSON null；它包含 rank 0 benchmark、全部 universe rows、完整 feature tuple 及三项状态。formal scoring frame 只含 `is_formal_scorable=True` 的候选。两者分别由 `row_scope` 显式选择，禁止共用模糊 `complete_only` 开关。

- [ ] **Step 8: 运行 pipeline/selection 测试**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_pipeline.py tests/test_selection.py -q
```

Expected: PASS；legacy 调用不变、formal mode 不读取 mutable inputs、cutoff 后价格不进入 snapshot、H18/weights/Top50/sector cap 被强制、`exclude_from_ranking` 与池外股票都不进入 `score_rows()`、rankable hash 必须匹配、reference/scoring/config/sector hash 对相应输入变化敏感。

---

### Task 3：生成身份绑定、真正不可变的条件化 Top50 工件

**Files:**

- Modify: `pulsestock/news/selection_bridge.py`
- Modify: `tests/test_news_selection_bridge.py`

**Interfaces:**

- Consumes: `Settings`、`RankingInputSnapshot`、显式 model artifact path、`NewsWorkflowManifestV1`、`NewsEligibilitySnapshotV1`，以及 Task 2 在 `ranking_scope.py` 定义的 `ScreeningState`。
- Produces: V1 candidate persisted snapshot及其 verified projection、`Top50Row`、READY 专用 `NewsConditionedTop50SnapshotV1`、失败专用 `ScreeningFailureSnapshotV1`、两类 verifier和导出函数。

- [ ] **Step 1: 写 Top50 集合、双排名和模型 SHA 测试**

```python
output = build_news_conditioned_top50_v1(
    settings=settings,
    ranking_input_snapshot=ranking_input_snapshot,
    model_artifact_path=actual_model_path,
    manifest=manifest_with_actual_model_sha,
    eligibility_snapshot=ready_snapshot,
)
assert output.state is ScreeningState.TOP50_READY
assert len(output.rows) == 50
assert tuple(row.top50_selection_rank for row in output.rows) == tuple(range(1, 51))
assert len({row.symbol for row in output.rows}) == 50
assert {row.symbol for row in output.rows}.issubset(set(ready_snapshot.eligible_symbols))
assert output.model_sha256 == file_sha256(actual_model_path)
```

另造 sector-cap 改变顺序的 fixture，断言至少一行 `conditional_model_rank != top50_selection_rank`。`conditional_model_rank` 映射 pipeline 的 `raw_model_rank`（候选池内纯模型分排名）；`top50_selection_rank` 映射 sector-cap 后 `model_rank`。

- [ ] **Step 2: 写不可变性、canonical hash 和篡改测试**

```python
with pytest.raises(dataclasses.FrozenInstanceError):
    output.rows[0].conditional_model_score = 0.0
with pytest.raises(TypeError):
    output.news_records[output.rows[0].symbol] = object()
verify_news_conditioned_top50_snapshot_v1(output)
with pytest.raises(ValueError, match="snapshot_hash"):
    verify_news_conditioned_top50_snapshot_v1(
        dataclasses.replace(output, rows=output.rows[:-1])
    )
```

builder 和 `__post_init__()` 必须将 `rows/reason_codes/news_reason_codes/news_article_keys` 强制转为 tuple，将 mapping 包为 `MappingProxyType`；不得暴露 DataFrame、list 或 dict。

- [ ] **Step 3: 定义状态、不可变行和完整快照**

`ScreeningState` 直接从 `pulsestock.ranking_scope` 导入，不在 bridge 重复定义。snapshot 合同为：

```python
@dataclass(frozen=True)
class Top50Row:
    symbol: str
    top50_selection_rank: int
    conditional_model_rank: int
    conditional_model_score: float
    legacy_full_universe_rank: int | None
    sector: str
    canonical_can_buy: bool
    price_data_status: str
    fundamental_data_status: str
    feature_row_complete: bool
    model_validation_passed: bool
    trade_allowed: bool
    news_eligibility: str
    news_reason_codes: tuple[str, ...]
    news_article_keys: tuple[str, ...]

@dataclass(frozen=True)
class NewsConditionedTop50SnapshotV1:
    schema_version: Literal["news-conditioned-top50-v1"]
    workflow_id: str
    state: ScreeningState
    eligibility_schema_version: Literal["news-eligibility-snapshot-v1"]
    eligibility_snapshot_hash: str
    candidate_pool_hash: str
    candidate_pool_size: int
    feature_reference_date: str
    feature_reference_universe_hash: str
    feature_reference_universe_size: int
    ranking_input_snapshot_hash: str
    ranking_config_hash: str
    scoring_matrix_hash: str
    sector_metadata_hash: str
    ranking_scope: str
    model_id: str
    model_sha256: str
    model_horizon_days: int
    rows: tuple[Top50Row, ...]
    news_records: Mapping[str, NewsEligibilityRecord]
    reason_codes: tuple[str, ...]
    snapshot_hash: str

@dataclass(frozen=True)
class ScreeningFailureSnapshotV1:
    schema_version: Literal["screening-failure-v1"]
    workflow_id: str
    state: ScreeningState
    failed_stage: Literal["news", "candidate_scope", "model_identity", "ranking_pool", "ranking_output"]
    eligibility_snapshot_hash: str
    candidate_pool_hash: str | None
    ranking_input_snapshot_hash: str | None
    ranking_config_hash: str | None
    scoring_matrix_hash: str | None
    sector_metadata_hash: str | None
    feature_reference_date: str | None
    feature_reference_universe_hash: str | None
    feature_reference_universe_size: int | None
    model_id: str | None
    model_sha256: str | None
    model_horizon_days: int | None
    reason_codes: tuple[str, ...]
    snapshot_hash: str
```

正式路径固定 `legacy_full_universe_rank=None`，该字段仅保留历史实验兼容；不得为填充它重新运行 full-universe scoring。任何非 null 值使 formal Top50 verifier 失败。

READY schema version 固定为 `news-conditioned-top50-v1`；行字段与 trade_allowed 规则保持冻结合同。`build_news_conditioned_top50_v1()` 返回 `NewsConditionedTop50SnapshotV1 | ScreeningFailureSnapshotV1`；不得用空字符串、全零 hash 或伪造字段承载失败。

- [ ] **Step 4: 定义 Top50 canonical payload 和 verifier**

固定两个不能混用的 verifier：

```python
verify_news_conditioned_top50_snapshot_v1(
    snapshot: NewsConditionedTop50SnapshotV1,
) -> None

verify_news_conditioned_top50_against_inputs_v1(
    snapshot: NewsConditionedTop50SnapshotV1,
    *,
    manifest: NewsWorkflowManifestV1,
    eligibility_snapshot: NewsEligibilitySnapshotV1,
    candidate_snapshot: NewsScreeningCandidateSnapshotV1,
    ranking_input_snapshot: RankingInputSnapshot,
    model_artifact_path: str | Path,
) -> None
```

intrinsic verifier 只重算本对象 canonical hash、行顺序、schema 和不可变结构；contextual verifier 再证明 workflow/eligibility/candidate/ranking/model hashes、Top50 subset 和逐 symbol 数据状态。READY payload exact keys 为 READY snapshot 除 `snapshot_hash` 外的全部字段；rows 按 `top50_selection_rank`，`news_records` exact keys 必须恰好等于 Top50 的 50 个 symbols。失败 payload 使用独立 schema `screening-failure-v1` 和 `ScreeningFailureSnapshotV1`。reader 必须按 `schema_version` 分派，禁止把失败对象解析成 READY 对象。

- [ ] **Step 5: 实现 bridge 严格调用与字段映射**

```python
candidate = build_news_screening_candidate_snapshot_v1(
    manifest=manifest,
    eligibility_snapshot=eligibility_snapshot,
)
verify_news_screening_candidate_against_inputs_v1(
    candidate,
    manifest=manifest,
    eligibility_snapshot=eligibility_snapshot,
)
validated_candidate = project_validated_candidate_scope_v1(
    candidate,
    manifest=manifest,
    eligibility_snapshot=eligibility_snapshot,
)
ranking = build_latest_ranking(
    settings,
    None,
    with_chronos=False,
    horizon_days=18,
    with_overlays=False,
    candidate_scope=validated_candidate,
    ranking_input_snapshot=ranking_input_snapshot,
    model_artifact_path=model_artifact_path,
)
top50_frame = ranking.head(50).copy()
```

`build_news_conditioned_top50_v1()` 的 required keyword-only 参数必须包含 `model_artifact_path: str | Path`。bridge 必须先调用 V1 candidate contextual verifier，再验证 model/ranking/candidate identities。字段映射固定为：

```text
Symbol -> symbol
model_rank -> top50_selection_rank
raw_model_rank -> conditional_model_rank
model_score -> conditional_model_score
Sector -> sector
```

新闻字段只做左连接展示，不参与排序或模型分。

- [ ] **Step 6: 写失败状态测试**

NEWS_NOT_READY、少于 50 个可评分候选、模型 SHA/H18/release mismatch、重复 symbol、非有限 model score、selection rank 非 1..50、symbol 越出 eligible set 均生成相应失败 snapshot，且失败 snapshot 自身仍有可验证 hash。字段矩阵固定为：

```text
NEWS_NOT_READY / failed_stage=news:
  eligibility_snapshot_hash required
  candidate/ranking-input/config/reference/model fields = null

RANKING_POOL_INSUFFICIENT / failed_stage=ranking_pool:
  eligibility + candidate + ranking-input + config + reference + model identities required

RANKING_INVALID / failed_stage=candidate_scope:
  eligibility + candidate required
  ranking-input/config/reference/model identities = null

RANKING_INVALID / failed_stage=model_identity|ranking_output:
  eligibility + candidate + ranking-input + config + reference + model identities required
```

`RANKING_POOL_INSUFFICIENT` 和 `model_identity/ranking_output` 必须直接消费 `CandidateRankingError.context`，禁止 bridge 重算或猜测。verifier 必须逐 state/stage 执行以上 required/null 矩阵；失败类型不含 `rows` 或 `news_records` 字段。

- [ ] **Step 7: 实现纯导出函数并运行测试**

`top50_rows_to_frame(rows: Sequence[Top50Row]) -> pd.DataFrame` 只从不可变 rows 创建新 DataFrame，列名与 dataclass 字段一致；不得把 DataFrame 存回 snapshot。

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_news_selection_bridge.py tests/test_pipeline.py -q
```

Expected: PASS；snapshot/hash deterministic、模型 SHA 真实绑定、双排名语义清楚、READY 恰好 50。

---

### Task 4：使用项目现有 argparse 增加可实际读取冻结输入的本地命令

**Files:**

- Modify: `pulsestock/cli.py`
- Modify: `pulsestock/news/selection_bridge.py`
- Modify: `pulsestock/ranking_scope.py`
- Modify: `pulsestock/research_archive.py`
- Modify: `tests/test_cli.py`
- Modify: `tests/test_research_archive.py`
- Modify: `tests/test_news_decision_evidence.py`
- Modify: `tests/test_news_selection_bridge.py`
- Modify: `pulsestock/news/__init__.py`
- Create: `tests/test_news_workflow_probe.py`

**Interfaces:**

- Consumes: root `--config` 只提供安全配置和项目 root，subcommand 只接收 Task 0D `--input-bundle` 与不存在的 `--output`；所有实际输入从 bundle-local paths 回读。
- Produces: Task 1 已拥有的 `CanonicalRankingScope`/`NewsDecisionAnnotationSnapshotV1` 与 Task 0 已拥有的 `NewsQuerySnapshotV2` 的 CLI 编排和 I/O 调用、Task 4 自有 `ScreeningInputFailureSnapshotV1`、五个 Milestone A derived 工件；不在本 Task 重定义前三类类型，不刷新新闻、不产生 execution intent。

`--input-bundle` 必须指向 workflow 根目录的 `input_bundle_manifest.json`；`--output` resolved path 必须恰好等于其 sibling `derived/` 且调用前不存在，其他任意路径（包括另一个 workflow、父目录或绝对外部目录）均拒绝。这样 input/derived 不能被跨 workflow 错误拼接。

- [ ] **Step 1: 定义并测试严格输入 loader**

`pulsestock/stock_catalog_runtime.py` 提供：

`build_canonical_ranking_scope()`、`verify_canonical_ranking_scope()` 和 `CanonicalRankingScope` 均由 Task 1 定义；Task 4 只导入并调用。

CLI回读并 contextual-verify bundle-local canonical raw files与 Task0U snapshot，不调用 loader重建交集。`build_canonical_ranking_scope()`证明 RankingInput universe rows逐字段等于 Task0U rows，再排除benchmark/config exclusions得到rankable symbols；禁止把3,394 membership当active universe或读取active pointer。

Task 4 直接调用各 owner module 的 leaf readers；V1 manifest builder/verifier 从 Task 1 导入，不在 CLI 重复定义。最终 cross-version `workflow_io.py` facade 只在 Task 7 concrete types 全部存在后创建：

```python
write_news_workflow_manifest(manifest: NewsWorkflowManifestV1, path: str | Path) -> None
load_news_workflow_manifest(path: str | Path) -> NewsWorkflowManifestV1
read_ranking_input_snapshot(path: str | Path) -> RankingInputSnapshot
read_news_query_snapshot(path: str | Path) -> NewsQuerySnapshotV2
write_news_query_snapshot(snapshot: NewsQuerySnapshotV2, path: str | Path) -> None
```

Task 0 已定义 `NewsQuerySnapshotV2` 和 strict receipts；本 Task 禁止再次定义另一套 query schema。Milestone A 仅保留现有人工 annotation 的明确 V1 类型和 V1 input failure：

```python
@dataclass(frozen=True)
class ScreeningInputFailureSnapshotV1:
    schema_version: Literal["screening-input-failure-v1"]
    workflow_id: str
    state: Literal[ScreeningState.INPUT_INVALID]
    failed_stage: Literal["canonical_stock_manifest", "canonical_stock_pool", "canonical_universe", "ranking_input", "canonical_ranking_relation", "model_artifact", "archive_decision", "news_query", "news_annotation", "source_rating"]
    verified_input_snapshot_sha256: Mapping[str, str]
    reason_codes: tuple[str, ...]
    snapshot_hash: str
```

各 leaf `read_*()` 只做 intrinsic schema/hash；最终 `workflow_io.py` facade只按 schema literal dispatch。`verify_news_workflow_inputs_v1()` 验证 canonical universe/issuer、provider audit→archive observation、五时点、accepted annotation packet、source-rating snapshot、ranking relation和 model raw SHA；`review_completed_at <= information_cutoff <= artifact_created_at`。损坏 receipt是 INPUT_INVALID；合法 FAILED/STALE进入 NEWS_NOT_READY。

V1 failed_stage exact allowlist 为 `canonical_stock_manifest|canonical_stock_pool|canonical_universe|ranking_input|canonical_ranking_relation|model_artifact|archive_decision|news_query|news_annotation|source_rating`。验证顺序与 V1 exact 10 keys一致，只在 ranking input后插入 relation pseudo-stage；mapping只含已验证真实 input keys。

Task 1 manifest builder从已验证 snapshots复制五时点/session/model/universe/issuer/rating/query identities，固定 safety constants；source rating generation来自 snapshot。Task 4回读并重建非自引用 workflow identity payload；手写 manifest只允许负向 fixture。

负向测试逐项篡改 canonical/ranking/model/archive identities、五时点、query freshness/coverage、occurrence/page-audit/archive relation、annotation/rating hashes。每项单独失败。

- [ ] **Step 2: 写 command 函数测试**

```python
args = argparse.Namespace(
    config=str(config_path),
    input_bundle=str(input_bundle_path),
    output=str(output_path),
)
assert cli.command_news_conditioned_top50(args) == 0
```

成功输出目录恰好包含：

```text
news_eligibility_snapshot.json
candidate_pool.json
conditional_top50.csv
conditional_top50_manifest.json
status.json
```

原计划的 `news_conditioned_top50*` 名称废止；上面五件套是完整工作流目录内的 **Milestone A derived subpackage**，不得替换主 Spec 中的 workflow/input/query/article 及后续阶段工件。嵌套 eligibility evidence 使用 JSON，不强行扁平化为 CSV。

- [ ] **Step 3: 写 argparse main 测试**

```python
exit_code = cli.main(
    [
        "--config", str(config_path),
        "news-conditioned-top50",
        "--input-bundle", str(input_bundle_path),
        "--output", str(output_path),
    ]
)
assert exit_code == 0
```

`--config` 只属于 root parser，必须位于 subcommand 之前；禁止在子 parser 再定义同名参数。项目入口是 `argparse`，禁止 Typer/Click runner。

- [ ] **Step 4: 运行 CLI 测试确认命令缺失**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_cli.py -q
```

Expected: FAIL because subparser and command function do not exist.

- [ ] **Step 5: 按现有 handler 协议注册子命令**

```python
news_top50 = subparsers.add_parser(
    "news-conditioned-top50",
    help="build a paper-only H18 Top50 inside a frozen news eligibility pool",
)
news_top50.add_argument("--input-bundle", required=True)
news_top50.add_argument("--output", required=True)
news_top50.set_defaults(handler=command_news_conditioned_top50)
```

- [ ] **Step 6: 实现只读编排和原子输出**

```text
load settings + assert_execution_disabled
→ read WorkflowInputBundleManifestV1 and verify exact ten files/raw hashes
→ load strict workflow manifest from bundle
→ load bundle-local canonical manifest/stock-pool/ranking/model/article/query/annotation inputs
→ build/verify canonical-ranking relation
→ run verify_news_workflow_inputs_v1() once
→ build NewsEligibilitySnapshotV1 with decision_config_from_manifest(manifest)
→ build candidate snapshot
→ build NewsConditionedTop50SnapshotV1 from RankingInputSnapshot + explicit model artifact; prices=None
→ serialize to a new sibling temporary directory
→ verify every artifact hash and exact file list
→ atomic rename to previously non-existent output path
```

不得调用任何刷新或执行入口。输出目录已存在时拒绝。V1 pre-eligibility failure 写 `ScreeningInputFailureSnapshotV1`，eligibility 后失败写 `ScreeningFailureSnapshotV1`；V1 成功包恰好五个文件。Task 7 的 V2 writer 使用独立六件套和 failure matrix。

writer/reader 签名固定为：

```python
write_news_eligibility_snapshot(snapshot: NewsEligibilitySnapshot, path: str | Path) -> None
read_news_eligibility_snapshot(path: str | Path) -> NewsEligibilitySnapshot
write_candidate_snapshot(snapshot: NewsScreeningCandidateSnapshotV1, path: str | Path) -> None
read_candidate_snapshot(path: str | Path) -> NewsScreeningCandidateSnapshotV1
write_conditional_top50_csv(rows: Sequence[Top50Row], path: str | Path) -> str
read_conditional_top50_csv(path: str | Path) -> tuple[Top50Row, ...]
build_conditional_top50_manifest_v1(snapshot: NewsConditionedTop50SnapshotV1, csv_sha256: str) -> ConditionalTop50ManifestV1
write_conditional_top50_manifest(manifest: ConditionalTop50ManifestV1, path: str | Path) -> None
read_conditional_top50_manifest(path: str | Path) -> ConditionalTop50ManifestV1
write_news_workflow_status(status: NewsWorkflowStatus, path: str | Path) -> None
read_news_workflow_status(path: str | Path) -> NewsWorkflowStatus
```

`ConditionalTop50ManifestV1` 与 `NewsWorkflowStatusV1` 都是 frozen dataclass；前者 exact fields 为 `schema_version,top50_snapshot,conditional_top50_csv_sha256`，后者 exact fields 与下文 `status.json` keys 相同。

```python
@dataclass(frozen=True)
class ConditionalTop50ManifestV1:
    schema_version: Literal["conditional-top50-manifest-v1"]
    top50_snapshot: NewsConditionedTop50SnapshotV1
    conditional_top50_csv_sha256: str

@dataclass(frozen=True)
class NewsWorkflowStatusV1:
    schema_version: Literal["news-workflow-status-v1"]
    state: ScreeningState
    workflow_id: str
    reason_codes: tuple[str, ...]
    screening_failure: ScreeningInputFailureSnapshotV1 | ScreeningFailureSnapshotV1 | None
    input_snapshot_sha256: Mapping[str, str]
    artifact_sha256: Mapping[str, str]
    execution_enabled: bool
    execution_mode: str
```

`NewsWorkflowStatus: TypeAlias = NewsWorkflowStatusV1` 在 Milestone A 生效；v1 `state` allowlist 恰好为 `TOP50_READY|INPUT_INVALID|NEWS_NOT_READY|RANKING_POOL_INSUFFICIENT|RANKING_INVALID`，并由 state/stage 矩阵决定 `screening_failure` 的具体 union 分支。reader 禁止接受自由字符串或未知状态。Task 7 定义独立 v2 status/manifest schema，不能沿用 v1 literal。

`conditional_top50.csv` 使用 UTF-8 **无 BOM**、LF (`\n`)、不写 index；header 严格按 `Top50Row` 字段顺序；bool 写 `true/false`，`None` 写空字段，float 使用 `format(value, ".17g")` 且拒绝非有限值，tuple 使用 `json.dumps(value, ensure_ascii=False, separators=(",", ":"))`。writer 返回最终 raw bytes SHA-256；`read_conditional_top50_csv()` 拒绝 BOM、CRLF、列重排、额外列和非 canonical 单元格，并要求读回 tuple 与 snapshot rows 完全相等。

`conditional_top50_manifest.json`/`status.json` schemas不变。READY/NEWS/RANKING 的 `input_snapshot_sha256` exact keys等于 V1 exact 10 keys；model值为实际 raw SHA。INPUT_INVALID只允许已验证前缀且与 nested mapping相等。artifact mapping只覆盖实际文件；writer回读验证后返回。

V1 state/file matrix 固定为：

| state | exact derived files（除 status 外） | nested failure |
|---|---|---|
| manifest intrinsic invalid | 无，命令返回 1 且不创建 `derived/` | 无 status |
| `INPUT_INVALID` | 无 | `ScreeningInputFailureSnapshotV1` |
| `NEWS_NOT_READY` | `news_eligibility_snapshot.json` | `ScreeningFailureSnapshotV1(failed_stage="news")` |
| `RANKING_POOL_INSUFFICIENT` | `news_eligibility_snapshot.json,candidate_pool.json` | `ScreeningFailureSnapshotV1(failed_stage="ranking_pool")` |
| `RANKING_INVALID` | 只允许已完成并通过 contextual verifier 的 eligibility/candidate 前缀 | `ScreeningFailureSnapshotV1` 的对应 strict stage |
| `TOP50_READY` | `news_eligibility_snapshot.json,candidate_pool.json,conditional_top50.csv,conditional_top50_manifest.json` | null |

eligibility 本身少于 50 时必须产生 `NEWS_NOT_READY`，不得创建伪 candidate；只有 candidate 已合法且 formal-scorable 少于 50 才是 `RANKING_POOL_INSUFFICIENT`。每一行都由 exact-file verifier 证明，失败状态不得保留临时 CSV/manifest。

- [ ] **Step 7: 验证无执行和刷新副作用**

测试 monkeypatch 并断言以下入口调用次数为 0：

```text
AutomatedExecutionEngine
forecast_candidates
apply_market_overlays
load_validated_prices
load_or_build_fundamental_events
load_binance_stock_pool
任何 ExecutionLedger 写入
ArchivePublisherCatalog.sync_profiles
任何 network/news refresh 入口
```

本 Step 在 `tests/test_cli.py` 必须定义并通过 exact node ID `test_news_conditioned_top50_preserves_paper_only_safety_and_ignores_mutable_ranking_config`；fixture 读取实际安全配置，篡改 mutable ranking config 副本，并证明 formal CLI 仍只消费 frozen config且上述入口全部为 0。Task 9 只重跑该既有测试。

- [ ] **Step 8: 运行里程碑 A 聚焦验收**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_news_decision_evidence.py tests/test_news_selection_bridge.py tests/test_pipeline.py tests/test_selection.py tests/test_cli.py -q
```

验收必须同时满足：Top50 恰好 50 且唯一、`Top50 ⊆ candidate = PASS ∩ rankable`（由 contextual verifier 重放证明）、只有候选进入 `score_rows()`、frozen feature values 与 cutoff reference 完全一致、signal session close `<= cutoff`、池外补数为 0、canonical/ranking/scoring/config/sector/article/query/annotation/model hashes 真实匹配、H18、overlay/Chronos 均关闭、mutable ranking/execution/refresh loader 调用为 0。

达到以上条件后，只能称 `Milestone A engineering connection complete`。Milestone B 会扩展 manifest/annotation 并重新生成 workflow/artifacts，但保持 bridge/pipeline 边界；不得复用 Milestone A 的 workflow ID 或 hash。

---

## 里程碑 B：把研究转为“事件 → 标签方向”的点时影响合同

### Task 5：建立 152 条规则、522 条标签关系和 84 项来源目录

**Files:**

- Create: `data/news/releases/<catalog_release_id>/event_tag_rules_v1.csv`
- Create: `data/news/releases/<catalog_release_id>/event_tag_effects_v1.csv`
- Create: `data/news/releases/<catalog_release_id>/event_actor_effects_v1.csv`
- Create: `data/news/event_actor_effect_review_v1.csv`
- Create: `data/news/releases/<catalog_release_id>/event_tag_sources_v1.csv`
- Create: `data/news/event_modifier_scope_v1.csv`
- Create: `data/news/releases/<catalog_release_id>/event_discovery_queries_v1.json`
- Create: `data/news/releases/<catalog_release_id>/event_tag_manifest_v1.json`
- Create: `scripts/build_event_tag_catalog_v1.py`
- Create: `scripts/export_event_modifier_scope_review.py`
- Create: `scripts/export_event_actor_effect_review.py`
- Create: `pulsestock/news/event_rule_catalog.py`
- Create: `tests/test_news_event_rule_catalog.py`

**Interfaces:**

- Consumes: Research Basis 的 7 个文件，以及 exact taxonomy paths `data/taxonomy/industry_taxonomy.yaml`、`data/taxonomy/theme_taxonomy.yaml`、`data/taxonomy/value_chain_taxonomy.yaml`；不得扫描或猜测其他 YAML。
- Produces: deterministic generator、人工复核且 coverage-complete 的 modifier-scope/actor mappings、`EventRuleCatalog`、`EventDiscoveryQueryCatalogV1`、`EventRule`、`EventTagEffect`、`EventActorEffect`、`EventSource`、`load_event_rule_catalog()` 和全部 catalog SHA-256。

固定入口为 `load_event_rule_catalog(manifest_path: str | Path, *, catalog_paths: Mapping[str, str | Path]) -> EventRuleCatalog`；`catalog_paths` exact keys 为 `event_tag_rules,event_tag_effects,event_actor_effects,event_tag_sources,event_discovery_queries`，每个显式文件的 basename/raw SHA 必须与 manifest 相符。正式路径只传 bundle-local 文件，不允许 loader 根据 project root/current working directory 自行寻找 catalog；preparation/generator 测试也必须显式传五个路径。

**U03 mandatory RED checkpoint：**在实现任何 generator/loader前，先写 exact counts/columns、review approval、effect grade、rule-clause recall、release identity和atomic publish race tests，运行 `tests/test_news_event_rule_catalog.py`确认RED。下列schema是目标合同，不授权先实现后补测试。

- [ ] **Step 1: 固定统一规则和标签关系 schema**

`event_tag_rules_v1.csv` exact columns：

```text
rule_id,event_class,event_family,event_subtype,trigger_example,research_direction_prior,direction_prior,economic_mechanism,event_modifiers,stock_exposure_predicates,actor_selectors,object_selectors,research_propagation_scope,direct_scope,relationship_scope,default_horizon,evidence_ids,evidence_grade,implementation_status,source_dataset
```

`event_tag_effects_v1.csv` 一行只表示一个 rule/tag 关系，exact columns：

```text
effect_id,rule_id,tag_code,effect_role,direction_prior,direction_basis,activation_policy,event_required_modifiers,stock_exposure_predicates,modifier_basis,direct_scope,relationship_scope,evidence_ids,evidence_grade,automation_policy,implementation_status
```

`automation_policy ∈ {AUTO_ELIGIBILITY,REVIEW_ONLY}`。effect grade 必须由本 effect 的 evidence IDs 和 rule grade 取保守最低值，不得默认继承高等级；`C/UNSPECIFIED` 固定 REVIEW_ONLY。

`event_actor_effects_v1.csv` exact columns：

```text
actor_effect_id,rule_id,selector,actor_role,direction_prior,direction_basis,
activation_policy,event_required_modifiers,stock_exposure_predicates,
selector_group_id,selector_cardinality,relationship_requirement,
evidence_ids,evidence_grade,automation_policy,implementation_status
```

actor effect 没有 accepted A/B evidence 时只能 REVIEW_ONLY。

`selector_cardinality ∈ {required_all,required_any,optional}`；`relationship_requirement ∈ {named_in_article,verified_counterparty,none}`。`effect_role ∈ {direct,propagated,value_chain}`；`activation_policy ∈ {direct_confirmed,modifier_confirmed,review_only}`。`mixed_positive/mixed_negative → MIXED`、`unknown → UNRESOLVED`。annotation 的 observed direction 不得替代 actor-effect prior；冲突时 REVIEW。

- [ ] **Step 2: 固定两份研究矩阵的机械归一化**

旧 `R001-R082` 与新 `G001-G070` 都只有以 `PT.` 开头的 token 生成 taxonomy effects：R `primary_tags → direct`、`secondary_tags → propagated`，G `direct_tags/value_chain_stages` 按源角色生成。所有非 taxonomy token 必须进入 actor/object coverage；`NONE` 是唯一 structural sentinel。R 不再统一写成 `sector_conditioned`，而由 Step 4 的 rule-level 表决定。

```text
actor_selectors = ISSUER_ONLY;ACQUIRER;TARGET;DEFENDANT;PLAINTIFF;
                  DIRECT_IMPORTERS;DIRECT_SUPPLIERS;DOMESTIC_SUBSTITUTES;
                  NAMED_COUNTERPARTY;NAMED_PAYERS;NAMED_SUPPLIER;PROVIDERS;
                  VERIFIED_CUSTOMERS;VERIFIED_SUPPLIERS_CUSTOMERS;
                  VICTIM_STOCK;GENERIC_COMPETITOR;AFFECTED_OPERATOR;
                  COMPETITOR_WITH_SPARE_CAPACITY
object_selectors = PRODUCTS;EXPORT_ORIENTED_EXPOSURE;REGULATED_SECTOR_EXPOSURE;
                   LOCATION_EXPOSURE;RELEVANT_REIT_INDUSTRY
```

旧 R 的 8 个非 PT token exact mapping 固定为：

```text
export_oriented_tags             -> object EXPORT_ORIENTED_EXPOSURE
regulated_sector_tags            -> object REGULATED_SECTOR_EXPOSURE
victim_stock_tag                 -> actor VICTIM_STOCK
generic_competitor_negative      -> actor GENERIC_COMPETITOR
affected_operator_tag            -> actor AFFECTED_OPERATOR
competitor_with_spare_capacity   -> actor COMPETITOR_WITH_SPARE_CAPACITY
location_exposed_stock_tags      -> object LOCATION_EXPOSURE
relevant_REIT_industry_tag       -> object RELEVANT_REIT_INDUSTRY
NONE                             -> structural empty value-chain stage（不生成 effect/selector）
```

actor selector 必须生成经人工复核的 `EventActorEffect`，不能只靠 annotation 自报方向。五个 object-selector occurrences 在当前图没有 verified object→stock exposure edge，只保留语义并强制 `review_context_only`；它们不生成 ObjectEffect、不参与 required-all/required-any activation。特别是 G068 的自动 required-any 只允许 NAMED_PAYERS 与 PROVIDERS actor paths，PRODUCTS 只能触发 `REVIEW_REQUIRED(OBJECT_CONTEXT_ONLY)`。`NONE` 恰好出现 15 次。`effect_id=f"{rule_id}::{effect_role}::{tag_code}"`，`actor_effect_id=f"{rule_id}::actor::{selector}::{actor_role}"`；两类 ID 都必须唯一、确定。

计数必须固定为：152 rules；只按源 CSV 中 `PT.*` 关系展开得到 522 effects（240 direct、178 propagated、104 value-chain）。另外 49 个非 PT token occurrences（R 8 个、G 41 个）必须完整映射为 44 个 actor-selector occurrences 与 5 个 object-selector occurrences；15 个 G `NONE` 进入 structural-sentinel coverage，三者都不计入 effects。loader/test 必须断言“全部 586 个源 token occurrences = 522 taxonomy effects ∪ 49 mapped selectors ∪ 15 exact structural sentinels”，剩余集合为空。`R` 和 `G` ID 分别连续验证，不能把两种前缀误判为一个连续序列。

- [ ] **Step 3: 导出完整 modifier-scope review queue**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' scripts/export_event_modifier_scope_review.py --project-root 'D:\PulseTrade' --output 'D:\PulseTrade\outputs\plan_probes\event_modifier_scope_review.csv'
```

exporter 一行一个 `(rule_id,effect_id_or_rule,modifier)` occurrence，保留 research sentence、mechanism、effect tag 和 evidence IDs；禁止自动填写 scope。测试重算 669 个 source modifier occurrences，并证明 queue 无丢失、重复或整句 predicate。

- [ ] **Step 4: 完成人工 scope review 并让 validator 失败关闭**

reviewer 将每行标成 `event` 或 `stock`，填写 basis 和完整 `ReviewApproval` 字段，保存为 `data/news/event_modifier_scope_v1.csv`。validator 要求 exporter key 集 exact equal；任何空 scope、默认值、非 ACCEPTED、reviewer/rubric/evidence hash 缺失、extra/missing row 都失败。

- [ ] **Step 5: 固定方向与激活策略，覆盖战争/和谈例子**

禁止用 allowlist/default 猜 scope。`event_modifier_scope_v1.csv` exact columns 为 `rule_id,effect_id_or_rule,modifier,scope,basis,evidence_ids,reviewer_id,reviewed_at_utc,review_status,rubric_hash,evidence_hash`；每个源 occurrence 恰好一条 ACCEPTED mapping。modifier 在 runtime 必须解析为 Task 0C typed `EventAttributeAssertionV1` 的 dimension/operator/value/unit/object/geography；仅 token 名相同不能判 satisfied。无法形成稳定 comparator 的 rule/effect 固定 REVIEW_ONLY。

direct effects 继承规范化 rule direction；event attributes由 annotation typed evidence确认，stock predicates由 `(symbol,definition_kind,definition_id,predicate_dimension)` assertions与event operands显式比较。缺失/单位或地域对象不匹配时 activation false并REVIEW。propagated/value-chain默认UNRESOLVED/REVIEW_ONLY。

```text
R020 + PT.IND.AEROSPACE_DEFENSE -> negative + modifier_confirmed
event required modifiers = credibility;sanctions
stock exposure predicates = procurement_backlog
direction_basis = research_text_override

R020 + PT.SEC.ENERGY             -> negative + modifier_confirmed
event required modifiers = credibility;sanctions
stock exposure predicates = supply_restoration
direction_basis = research_text_override
modifier_basis = effect_specific_reviewed_mapping
```

因此 R019 的 `budget` 是 event-level；只有某只军工股自身的 `defense_revenue/contract_eligibility/export_license` exposure 全部通过时才可产生 active positive。R020 的 `credibility/sanctions` 是 event-level；防务 effect 只检查 `procurement_backlog`，能源 effect 只检查 `supply_restoration`，航空/酒店等其他 effect 不得继承这两项 stock predicates。缺任何本 effect 所需条件时 REVIEW，不能自动改变模型分。

- [ ] **Step 6: 固定旧 R 规则 rule-level event-class/scope 映射**

默认仅 `monetary_credit/macro_trade/geopolitical` 中不依赖具名主体的规则为 `macro/sector_conditioned`，其余旧规则默认 `sector/sector_conditioned`；以下 exact override 必须应用，禁止 family-wide 覆盖它们：

```text
R005,R010 -> corporate/direct_only
R041,R043,R046,R047 -> corporate/direct_only
R050,R051,R052,R053,R056 -> corporate/direct_only
R060,R062,R064 -> corporate/direct_only
R071,R074,R078,R080,R081,R082 -> corporate/direct_only
```

这些规则的 taxonomy effects 只保留 audit/review，不能消费 sector/industry/theme edge。若将来需要“行业整体临床成功率”“全行业 capex”等 aggregate 事件，必须创建新 rule ID，不得让 annotation 自报 scope 绕过该表。固定负向测试要给每条 override 人为添加 accepted industry edge，并证明仍只影响 named actor。

- [ ] **Step 7: 导出并完成人工 actor-effect 角色方向与 selector 分组**

先运行机械 exporter；它只展开 44 个源 actor-selector occurrences、`VERIFIED_SUPPLIERS_CUSTOMERS` 的第二 role，以及 Step 6 已冻结 corporate override 所需的 18 个显式 issuer legs，生成 63 行 review queue，不填 direction/cardinality 默认值：

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' scripts/export_event_actor_effect_review.py --project-root 'D:\PulseTrade' --output 'D:\PulseTrade\outputs\plan_probes\event_actor_effect_review_queue.csv'
```

queue exact columns 在原字段后追加 `reviewer_id,reviewed_at_utc,rubric_hash,evidence_hash`。exporter 只能预填 identity/source/context；semantic/approval fields 初始为空。最终 63 行均须 human `review_status=ACCEPTED` 且 approval hashes 可重算；external-model identity 不能作为 reviewer。generator只消费 accepted rows，任何 collision/空/extra/missing/unreviewed row 失败。

不再由少数示例加默认值推断其余行。每个源 actor-selector occurrence 必须覆盖至少一行；每行均带 evidence IDs。generator 只规范化 accepted rows 为 `event_actor_effects_v1.csv`、验证和写 manifest，禁止补默认 role/direction。固定验收至少逐条覆盖：`R047 VICTIM→NEGATIVE`、`R056 ISSUER→POSITIVE/GENERIC_COMPETITOR→NEGATIVE`、`R074 OPERATOR→NEGATIVE/COMPETITOR→POSITIVE optional`、`G007 TARGET→POSITIVE/ACQUIRER→MIXED`。G007 双主体 `required_all`；G066 direct importer/domestic substitute/verified network 是三个独立 `required_any` actor paths；G068 只有 payer/provider actor paths，PRODUCTS 保持 review context；verified customer/supplier 必须 `relationship_requirement=verified_counterparty`，当前无关系 snapshot 时 REVIEW。loader 断言 44 个源 selector occurrences 全覆盖、63 actor-effect identities 唯一且没有 synthesized fallback。另在 catalog 中固定 `context_actor_selectors={STATE_CONTEXT,GOVERNMENT_CONTEXT,REGULATOR_CONTEXT}`；它们不是 actor effects、不计入 44/63，只允许无 symbol 宏观上下文。

- [ ] **Step 8: 固定 20 种研究传播文本映射**

复合研究 scope 不再压扁成单一值；exact mapping 输出 `(direct_scope,relationship_scope)`：

```text
direct_counterparties                 -> (named_actors,none)
direct_only                           -> (named_actors,none)
direct_only_no_sector_propagation     -> (named_actors,none)
direct_only_no_vendor_basket          -> (named_actors,none)
direct_only_then_verified_vendor      -> (named_actors,verified_network_only)
direct_sector                         -> (sector_conditioned,none)
direct_sector_then_verified_chain     -> (sector_conditioned,verified_chain_only)
direct_then_hr_bpo                    -> (named_actors,verified_network_only)
direct_then_lender                    -> (named_actors,verified_network_only)
direct_then_payment_chain             -> (named_actors,verified_network_only)
direct_then_selective_peer            -> (named_actors,verified_network_only)
direct_then_tenant                    -> (named_actors,verified_network_only)
direct_then_verified_chain            -> (named_actors,verified_chain_only)
direct_then_verified_supplier         -> (named_actors,verified_network_only)
named_actor_then_verified_chain       -> (named_actors,verified_chain_only)
named_actor_then_verified_supplier    -> (named_actors,verified_network_only)
sector_conditioned                    -> (sector_conditioned,none)
verified_chain_only                   -> (none,verified_chain_only)
verified_direct_and_network           -> (named_actors,verified_network_only)
verified_network_only                 -> (none,verified_network_only)
```

未知 scope 必须使 catalog 加载失败。G063 必须同时保留 direct sector leg 与 verified chain leg；G066/G068 必须先保留 named actor leg，再独立检查 relationship leg，缺 relationship 只能让该 leg REVIEW，不能抹掉已满足的 direct leg。

- [ ] **Step 9: 创建统一来源目录并区分 catalog 与引用**

`event_tag_sources_v1.csv` exact columns 为 `source_id,title,publisher_or_venue,url,source_type,coverage,evidence_grade`。合并 `S01-S22` 和 `N01-N62` 共 84 个来源；旧 catalog 的 `used_for` 原样映射到 `coverage` 且 `evidence_grade=UNSPECIFIED`，新 catalog 的 `coverage/evidence_grade` 原样保留。source grade 合法值为 `{A,B,UNSPECIFIED}`，rule grade 合法值为 `{A,B,C}`。规则实际引用 81 个唯一 ID，允许但必须显式记录未引用集合恰为 `{N04,N06,N07}`。验收用语固定为“84 个来源目录项、81 个被引用 evidence IDs”，不得称为 84 个已引用证据。

- [ ] **Step 10: 创建宏观/行业事件发现 query catalog**

`event_discovery_queries_v1.json` exact top-level keys 为 `schema_version,definitions,rule_query_mapping,rule_clauses,recall_corpus_sha256,catalog_hash`；每条 rule clause 保存 rule ID、positive trigger terms、near-negative terms和 query IDs。`tests/fixtures/news_event_discovery_recall_v1.json` 是人工 accepted 的逐 rule正例/近邻负例 corpus；generator 必须在发布前达到 100% required-rule positive recall 且 near-negative 不得映射到自动事件结论。catalog hash 覆盖前五个非自引用 fields。

```text
Q01_GEOPOLITICAL_CONFLICT = (war OR invasion OR "military strike" OR "armed conflict" OR mobilization OR "missile attack")
Q02_GEOPOLITICAL_DEESCALATION = (ceasefire OR "peace talks" OR armistice OR "peace agreement" OR "sanctions relief")
Q03_MONETARY_CREDIT = ("Federal Reserve" OR FOMC OR "interest rate" OR CPI OR PCE OR payroll OR wages OR employment OR "credit conditions")
Q04_FISCAL_REGULATORY = (tariff OR subsidy OR regulation OR antitrust OR strike OR "labor action" OR "government spending" OR "industrial policy")
Q05_ENERGY_COMMODITIES = (oil OR natural gas OR OPEC OR pipeline OR refinery OR "energy supply")
Q06_SEMICONDUCTORS = (semiconductor OR chip OR foundry OR lithography OR HBM OR DRAM OR "advanced packaging" OR "AI accelerator" OR quantum)
Q07_COMMUNICATIONS = (telecom OR 5G OR broadband OR spectrum OR satellite OR "network equipment" OR "data center" OR "network bandwidth")
Q08_FINANCIALS = (bank OR banking OR insurer OR credit OR liquidity OR payments OR bitcoin OR crypto OR hashrate)
Q09_CYBERSECURITY = (cyberattack OR ransomware OR "data breach" OR cybersecurity OR "critical infrastructure")
Q10_HEALTHCARE = (FDA OR drug approval OR clinical trial OR Medicare OR healthcare regulation OR biotech)
Q11_CONSUMER_TRANSPORT = (airline OR travel OR hotel OR shipping OR logistics OR "consumer demand" OR advertising OR media OR content)
Q12_CLIMATE_DISASTER = (hurricane OR earthquake OR wildfire OR flood OR drought OR "extreme weather")
```

generator 将每个需发现 rule 显式映射到至少一个 query，并运行 corpus gate，特别覆盖 CPI/PCE、payroll/wages、strike、HBM/DRAM、advanced packaging、Bitcoin/hashrate、quantum、advertising/content 和 data-center/network bandwidth。query text 强制 UTF-8 `<=500`；仅“mapping 非空”不算验收通过。

- [ ] **Step 11: 写两个空目录的确定性失败测试**

测试分别生成到两个 previously-nonexistent temporary directories，要求四份 catalog、modifier coverage report、discovery query catalog 和 manifest 逐字节相同；手工改任一文件后 loader 因 manifest SHA 不匹配失败。

- [ ] **Step 12: 分别实现 rules/effects、actor、source/query 和 manifest writers**

每个 writer 是独立函数并有定向 test：`build_rule_and_effect_rows()`、`validate_actor_effect_rows()`、`build_source_rows()`、`build_event_discovery_queries()`、`write_event_tag_manifest()`。禁止一个函数同时扫描输入、分类 modifier、推断 actor direction 和发布正式目录。

- [ ] **Step 13: 先运行两个临时目录确定性 probe**

`scripts/build_event_tag_catalog_v1.py` 是唯一生成入口；输入路径固定为 Research Basis 七个文件和三份 taxonomy。CSV 使用 UTF-8 无 BOM、LF、RFC4180 quoting、固定 header/row sort；JSON 使用 UTF-8、sorted keys、compact separators。重复运行到两个空目录必须得到逐字节相同文件。手工编辑 generated CSV 后 loader 必须因 manifest SHA 不匹配失败。

```powershell
$probeA = Join-Path ([System.IO.Path]::GetTempPath()) ('pulsetrade-event-tag-a-' + [guid]::NewGuid().ToString('N'))
$probeB = Join-Path ([System.IO.Path]::GetTempPath()) ('pulsetrade-event-tag-b-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -LiteralPath $probeA | Out-Null
New-Item -ItemType Directory -LiteralPath $probeB | Out-Null
& 'D:\PulseTrade\.venv\Scripts\python.exe' scripts/build_event_tag_catalog_v1.py --project-root 'D:\PulseTrade' --modifier-scope 'D:\PulseTrade\data\news\event_modifier_scope_v1.csv' --actor-effect-review 'D:\PulseTrade\data\news\event_actor_effect_review_v1.csv' --output-dir $probeA
& 'D:\PulseTrade\.venv\Scripts\python.exe' scripts/build_event_tag_catalog_v1.py --project-root 'D:\PulseTrade' --modifier-scope 'D:\PulseTrade\data\news\event_modifier_scope_v1.csv' --actor-effect-review 'D:\PulseTrade\data\news\event_actor_effect_review_v1.csv' --output-dir $probeB
```

Expected: `152 rules,522 tag effects,63 actor effects,84 sources,12 discovery queries`。63 的构成为 44 个源 actor-selector occurrences、`VERIFIED_SUPPLIERS_CUSTOMERS` 拆成第二个 role 增加 1 行、18 个经人工复核并显式写入 catalog 的 `ISSUER_ONLY` effects；后者恰好是 17 条原本无 actor selector 的 corporate overrides，加上需要同时表达“issuer positive / generic competitor negative”的 R056 issuer leg。它们不是 generator runtime fallback。R047 已有 VICTIM，R074 已有 OPERATOR/COMPETITOR，不再重复增加 issuer；loader/test 必须逐项证明该分解。

- [ ] **Step 14: 创建 manifest 和 frozen catalog 类型**

manifest exact top-level keys：

```text
catalog_version,catalog_release_id,rule_count,effect_count,actor_effect_count,source_count,referenced_source_count,discovery_query_count,
sector_count,industry_count,theme_count,value_chain_stage_count,
rules_sha256,effects_sha256,actor_effects_sha256,sources_sha256,
modifier_scope_sha256,actor_effect_review_sha256,discovery_queries_sha256,
industry_taxonomy_sha256,theme_taxonomy_sha256,value_chain_taxonomy_sha256,
research_inputs,taxonomy_inputs
```

`research_inputs` 保存 Research Basis 7 个相对路径/SHA；`taxonomy_inputs` 只保存三份 exact YAML 路径/SHA。定义 frozen `EventRule/EventTagEffect/EventActorEffect/EventSource/EventRuleCatalog`。`event_rule_catalog_hash=rules_sha256`、`event_tag_effect_catalog_hash=effects_sha256`、`event_actor_effect_catalog_hash=actor_effects_sha256`、`event_source_catalog_hash=sources_sha256`；同时分别保留两份 review raw SHA、discovery JSON raw SHA 与其内部 canonical catalog hash，不得混称。

`catalog_release_id` 是 manifest identity payload（排除 catalog_release_id自身）SHA-256；release directory basename必须等于该值。manifest只记录相对 basenames，不记录staging/final绝对路径。

```python
@dataclass(frozen=True)
class EventRule:
    rule_id: str
    event_class: str
    event_family: str
    event_subtype: str
    trigger_example: str
    research_direction_prior: str
    direction_prior: EventDirection
    economic_mechanism: str
    event_modifiers: tuple[str, ...]
    stock_exposure_predicates: tuple[str, ...]
    actor_selectors: tuple[str, ...]
    object_selectors: tuple[str, ...]
    research_propagation_scope: str
    direct_scope: str
    relationship_scope: str
    default_horizon: str
    evidence_ids: tuple[str, ...]
    evidence_grade: str
    implementation_status: str
    source_dataset: str

@dataclass(frozen=True)
class EventTagEffect:
    effect_id: str
    rule_id: str
    tag_code: str
    effect_role: str
    direction_prior: EventDirection
    direction_basis: str
    activation_policy: str
    event_required_modifiers: tuple[str, ...]
    stock_exposure_predicates: tuple[str, ...]
    modifier_basis: str
    direct_scope: str
    relationship_scope: str
    evidence_ids: tuple[str, ...]
    evidence_grade: str
    automation_policy: Literal["AUTO_ELIGIBILITY", "REVIEW_ONLY"]
    implementation_status: str

@dataclass(frozen=True)
class EventActorEffect:
    actor_effect_id: str
    rule_id: str
    selector: str
    actor_role: ActorRole
    direction_prior: EventDirection
    direction_basis: str
    activation_policy: str
    event_required_modifiers: tuple[str, ...]
    stock_exposure_predicates: tuple[str, ...]
    selector_group_id: str
    selector_cardinality: str
    relationship_requirement: str
    evidence_ids: tuple[str, ...]
    evidence_grade: str
    automation_policy: Literal["AUTO_ELIGIBILITY", "REVIEW_ONLY"]
    implementation_status: str

@dataclass(frozen=True)
class EventSource:
    source_id: str
    title: str
    publisher_or_venue: str
    url: str
    source_type: str
    coverage: str
    evidence_grade: str

@dataclass(frozen=True)
class EventDiscoveryQueryDefinitionV1:
    query_id: str
    rule_families: tuple[str, ...]
    query_text: str
    language: Literal["en"]
    sort_by: Literal["publishedAt"]
    page_size: Literal[100]

@dataclass(frozen=True)
class EventDiscoveryQueryCatalogV1:
    schema_version: Literal["event-discovery-query-catalog-v1"]
    definitions: tuple[EventDiscoveryQueryDefinitionV1, ...]
    rule_query_mapping: Mapping[str, tuple[str, ...]]
    rule_clauses: Mapping[str, tuple[str, ...]]
    recall_corpus_sha256: str
    catalog_hash: str

@dataclass(frozen=True)
class EventRuleCatalog:
    version: str
    rules: Mapping[str, EventRule]
    effects: Mapping[str, EventTagEffect]
    actor_effects: Mapping[str, EventActorEffect]
    sources: Mapping[str, EventSource]
    discovery_queries: EventDiscoveryQueryCatalogV1
    context_actor_selectors: frozenset[str]
    known_sectors: frozenset[str]
    known_industries: frozenset[str]
    known_themes: frozenset[str]
    known_value_chain_stages: frozenset[str]
    event_rule_catalog_hash: str
    event_tag_effect_catalog_hash: str
    event_actor_effect_catalog_hash: str
    event_source_catalog_hash: str
    modifier_scope_sha256: str
    actor_effect_review_sha256: str
    discovery_queries_sha256: str
    event_discovery_query_catalog_hash: str
    event_tag_manifest_sha256: str
```

- [ ] **Step 15: 发布到权威 data/news 目录**

只有两个临时目录逐字节一致且 tests 通过后，generator 才允许创建 `data/news/releases/<catalog_release_id>.staging-<uuid>/`，在其中生成并回读完整 release，fsync 后一次调用 `rename_directory_without_overwrite()` 提升为 `data/news/releases/<catalog_release_id>/`。禁止逐 basename 提升；崩溃只能留下可识别 staging，不会留下半个 final release。runtime/preparation 始终接显式 release manifest/path，不更新 active pointer。两个 writer 竞争同 release 的测试必须恰好一方成功。

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' scripts/build_event_tag_catalog_v1.py --project-root 'D:\PulseTrade' --modifier-scope 'D:\PulseTrade\data\news\event_modifier_scope_v1.csv' --actor-effect-review 'D:\PulseTrade\data\news\event_actor_effect_review_v1.csv' --release-root 'D:\PulseTrade\data\news\releases' --exclusive-publish
```

- [ ] **Step 16: 实现严格 loader 并运行测试**

generator/publish 验证两份人工复核输入的 approval/raw SHA 与 coverage；runtime只接收 explicit immutable release 的 manifest、四份 generated CSV 和 discovery JSON。该 release 是 accepted human-review 后的 content-addressed trust boundary：runtime重验 release内文件/hash/schema/count/foreign keys/effect grade/automation policy/query corpus hash和护栏，但不回读或宣称重新验证 bundle外研究网页、taxonomy或 review原文件。需要更高层 raw provenance audit 时使用 release manifest记录的源 hashes另行审计，不改变 formal screening replay。

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_news_event_rule_catalog.py -q
```

Expected: 152 rules、522 PT effects、63 actor effects、8/8 legacy non-PT selectors、15/15 structural `NONE` sentinels、84 sources、81 referenced IDs、12 discovery queries、全部需发现 rule 有 mapping、11/11 sectors、118/118 industries、14/14 themes、43/43 stages，且 G063 保持 `mixed` 并保留 direct/relationship 双 leg。

---

### Task 6：加载点时股票标签并构造标签影响快照

**Files:**

- Create: `pulsestock/news/tag_impact.py`
- Modify: `pulsestock/news/workflow_contracts.py`
- Modify: `pulsestock/news/workflow_manifest.py`
- Modify: `pulsestock/news/decision_evidence.py`
- Modify: `pulsestock/stock_catalog_runtime.py`
- Create: `tests/test_news_tag_impact.py`
- Modify: `tests/test_news_decision_evidence.py`
- Modify: `tests/test_stock_catalog_runtime.py`
- Modify: `pulsestock/news/__init__.py`

**Interfaces:**

- Consumes: Task 0 archive/query/annotation/source-rating、Task 0U canonical universe、Task 1 ranking/model identities、EventRuleCatalog、显式 stock-tag source、typed reviewed stock exposure和 V1 empty-only relationship snapshots。
- Produces: `workflow_contracts.NewsWorkflowManifestV2`、`workflow_manifest` 唯一 V2 builder/verifier、stock-tag/exposure/relationship/impact snapshots及 verifiers。`workflow_contracts` 只含 primitive fields，不导入 tag/decision；`workflow_manifest` 作为上层 orchestrator依赖 leaf inputs；`tag_impact` 只依赖 contracts和annotation/catalog，不导入 decision_evidence。

固定签名为：

```python
build_stock_tag_exposure_snapshot_from_manifest(
    settings: Settings,
    *,
    canonical_manifest_path: str | Path,
    stock_tag_edges_path: str | Path,
    expected_release: str,
    information_cutoff_utc: datetime,
) -> StockTagExposureSnapshot
write_stock_tag_exposure_snapshot(snapshot: StockTagExposureSnapshot, path: str | Path) -> None
read_stock_tag_exposure_snapshot(path: str | Path) -> StockTagExposureSnapshot
verify_stock_tag_exposure_snapshot(snapshot: StockTagExposureSnapshot) -> None
read_stock_exposure_snapshot(path: str | Path) -> StockExposureSnapshotV1
read_verified_relationship_snapshot(path: str | Path) -> VerifiedRelationshipSnapshotV1
build_stock_exposure_snapshot_from_reviewed_file(
    path: str | Path,
    *,
    canonical_release: str,
    canonical_symbols: Sequence[str],
    information_cutoff_utc: datetime,
) -> StockExposureSnapshotV1
build_empty_verified_relationship_snapshot(
    *,
    canonical_release: str,
    information_cutoff_utc: datetime,
) -> VerifiedRelationshipSnapshotV1

build_news_tag_impact_snapshot(
    *,
    manifest: NewsWorkflowManifestV2,
    archive_snapshot: ArchiveDecisionSnapshot,
    query_snapshot: NewsQuerySnapshotV2,
    annotation_snapshot: NewsEventAnnotationSnapshotV2,
    event_catalog: EventRuleCatalog,
    stock_tag_snapshot: StockTagExposureSnapshot,
    stock_exposure_snapshot: StockExposureSnapshotV1,
    relationship_snapshot: VerifiedRelationshipSnapshotV1,
) -> NewsTagImpactSnapshotV2
write_news_tag_impact_snapshot(snapshot: NewsTagImpactSnapshotV2, path: str | Path) -> None
read_news_tag_impact_snapshot(path: str | Path) -> NewsTagImpactSnapshotV2
verify_news_tag_impact_snapshot(snapshot: NewsTagImpactSnapshotV2) -> None
verify_news_tag_impact_against_inputs(
    snapshot: NewsTagImpactSnapshotV2,
    *,
    manifest: NewsWorkflowManifestV2,
    archive_snapshot: ArchiveDecisionSnapshot,
    query_snapshot: NewsQuerySnapshotV2,
    annotation_snapshot: NewsEventAnnotationSnapshotV2,
    event_catalog: EventRuleCatalog,
    stock_tag_snapshot: StockTagExposureSnapshot,
    stock_exposure_snapshot: StockExposureSnapshotV1,
    relationship_snapshot: VerifiedRelationshipSnapshotV1,
) -> None
```

stock-tag loader 位于 `stock_catalog_runtime.py`，impact builders/readers/writers/verifiers 全部位于 `tag_impact.py`；它们只导入 primitives/contracts，不导入 decision facade。CLI 不复制序列化或 hash。

**U11/U12 mandatory RED checkpoint：**在实现下列 manifest/exposure/impact types 前，先写完 stock-tag integrity、typed comparator、approval、effect寻址、coverage producer、direct-vs-discovery、state matrix和 contextual verifier tests，运行 `test_stock_catalog_runtime.py -k exposure` 与 `test_news_tag_impact.py` 确认 RED；后文 Step 8 只补齐预先写好的 tests 到 PASS，不得实现后再发明验收。

- [ ] **Step 1: 定义独立 v2 workflow manifest/builder/verifier，并只消费共享事件枚举**

不得修改 `NewsWorkflowManifestV1` 或向它追加 optional 字段。本 Task 新增独立 concrete `NewsWorkflowManifestV2`，serialized exact keys 按下列顺序完整固定，不能在实现时由 V1 dataclass 反射拼接：

```text
schema_version,canonical_release,canonical_symbols,canonical_manifest_hash,
symbol_list_hash,canonical_universe_snapshot_hash,universe_captured_at_utc,
issuer_projection_hash,rankable_symbols,rankable_symbol_list_hash,
ranking_input_snapshot_hash,ranking_config_hash,
archive_decision_snapshot_hash,archive_article_snapshot_hash,
article_window_started_at_utc,news_content_cutoff_utc,collection_frozen_at_utc,
review_completed_at_utc,information_cutoff_utc,
article_lookback_seconds,query_max_age_seconds,
news_query_run_id,news_collection_run_snapshot_hash,news_query_catalog_hash,
news_query_snapshot_hash,news_annotation_snapshot_hash,
source_rating_snapshot_hash,
news_taxonomy_version,human_review_schema_version,ai_selection_prompt_version,
cost_risk_rule_version,signal_session_date,market_timezone,
regular_session_close_local,feature_pipeline_version,model_id,model_sha256,
source_rating_generation,execution_enabled,execution_mode,max_positions,
model_horizon_days,event_rule_catalog_version,event_rule_catalog_hash,
event_tag_effect_catalog_hash,event_actor_effect_catalog_hash,
event_source_catalog_hash,event_discovery_query_catalog_hash,event_tag_manifest_sha256,stock_tag_release,
stock_tag_observed_at_utc,stock_tag_artifact_sha256,stock_tag_snapshot_hash,
stock_exposure_snapshot_hash,relationship_snapshot_hash,
tag_coverage_policy_version,artifact_created_at_utc,workflow_id
```

全部字段无默认值；V2 `workflow_identity_payload` 同 V1 原则，明确排除 `workflow_id,artifact_created_at_utc`。builder固定安全常量，验证五时点、source rating、universe/issuer、stock-tag/exposure/relationship cutoff。两种 concrete dataclass不继承；strict reader按 literal分派。

本 Task 同时实现唯一 v2 builder 和 relational verifier，Task 7 只能消费，不能再次定义：

```python
build_news_workflow_manifest_v2(
    *,
    canonical_universe_snapshot: CanonicalUniverseSnapshotV1,
    canonical_scope: CanonicalRankingScope,
    ranking_input_snapshot: RankingInputSnapshot,
    model_artifact_path: str | Path,
    archive_snapshot: ArchiveDecisionSnapshot,
    query_snapshot: NewsQuerySnapshotV2,
    annotation_snapshot: NewsEventAnnotationSnapshotV2,
    source_rating_snapshot: SourceRatingDecisionSnapshotV1,
    event_tag_manifest_path: str | Path,
    event_catalog: EventRuleCatalog,
    stock_tag_snapshot: StockTagExposureSnapshot,
    stock_exposure_snapshot: StockExposureSnapshotV1,
    relationship_snapshot: VerifiedRelationshipSnapshotV1,
    news_taxonomy_version: str,
    ai_selection_prompt_version: str,
    cost_risk_rule_version: str,
) -> NewsWorkflowManifestV2

verify_news_workflow_inputs_v2(
    manifest: NewsWorkflowManifestV2,
    *,
    canonical_universe_snapshot: CanonicalUniverseSnapshotV1,
    canonical_scope: CanonicalRankingScope,
    ranking_input_snapshot: RankingInputSnapshot,
    model_artifact_path: str | Path,
    archive_snapshot: ArchiveDecisionSnapshot,
    query_snapshot: NewsQuerySnapshotV2,
    annotation_snapshot: NewsEventAnnotationSnapshotV2,
    source_rating_snapshot: SourceRatingDecisionSnapshotV1,
    event_tag_manifest_path: str | Path,
    event_catalog: EventRuleCatalog,
    stock_tag_snapshot: StockTagExposureSnapshot,
    stock_exposure_snapshot: StockExposureSnapshotV1,
    relationship_snapshot: VerifiedRelationshipSnapshotV1,
) -> None
```

builder调用shared verifier重验 workflow inputs；对仍在bundle中的 event-tag/canonical manifest重算 raw SHA。stock-tag原始edge文件不在formal bundle，因此只复制已通过preparation verifier的 `stock_tag_snapshot.artifact_sha256` 并明确标为upstream provenance，不得声称runtime重算 raw edge SHA。随后校验exposure/relationship snapshots并strict dispatch。

`EventDirection/EventMateriality/ActorRole/SurpriseStatus/ImpactBasis` 全部从 Task P0 的 `event_types.py` 导入；本 Task 禁止移动、复制或扩展 Enum。若 V2 需要新 role/value，必须先回到 Task P0 的 shared-type test 和 scoped Spec 更新，避免 Task 0C 在类型定义前引用。

- [ ] **Step 2: 定义股票标签、逐股 exposure 和 verified relationship 类型**

Task 0C 唯一定义 `ArticleEntityBinding/EventActor/NewsEventAnnotationSnapshotV2`；Task 6 不复制 annotation schema。这里只增加传播所需点时输入：

```python
@dataclass(frozen=True)
class StockTagExposure:
    edge_id: str
    symbol: str
    tag_code: str
    relationship_type: str
    direct_or_inferred: str
    confidence: float
    status: str
    basis: str

@dataclass(frozen=True)
class StockTagExposureSnapshotV2:
    schema_version: Literal["stock-tag-exposure-snapshot-v2"]
    canonical_release: str
    canonical_manifest_raw_sha256: str
    observed_at_utc: datetime
    artifact_sha256: str
    exposures: tuple[StockTagExposure, ...]
    snapshot_hash: str

StockTagExposureSnapshot: TypeAlias = StockTagExposureSnapshotV2

@dataclass(frozen=True)
class StockExposureFact:
    fact_id: str
    symbol: str
    definition_kind: Literal["TAG_EFFECT", "ACTOR_EFFECT"]
    definition_id: str
    predicate_dimension: str
    operator: Literal["EQ", "IN", "GE", "LE", "BETWEEN"]
    asserted_value: str | float
    upper_value: str | float | None
    unit: str | None
    object_id: str | None
    geography: str | None
    known_at_utc: datetime
    valid_from_utc: datetime | None
    valid_through_utc: datetime | None
    source_id: str
    evidence_sha256: str
    status: Literal["accepted", "candidate"]
    review_approval: ReviewApproval

@dataclass(frozen=True)
class VerifiedRelationship:
    relationship_id: str
    source_symbol: str
    target_symbol: str
    relationship_type: Literal["SUPPLIES_TO", "CUSTOMER_OF", "PAYS", "COUNTERPARTY_OF"]
    materiality: float
    direction_basis: str
    known_at_utc: datetime
    valid_from_utc: datetime | None
    valid_through_utc: datetime | None
    evidence_sha256: str
    status: Literal["accepted", "candidate"]

@dataclass(frozen=True)
class StockExposureSnapshotV1:
    schema_version: Literal["stock-exposure-snapshot-v1"]
    canonical_release: str
    observed_at_utc: datetime
    records: tuple[StockExposureFact, ...]
    snapshot_hash: str

@dataclass(frozen=True)
class VerifiedRelationshipSnapshotV1:
    schema_version: Literal["verified-relationship-snapshot-v1"]
    canonical_release: str
    relationship_policy_version: Literal["UNSUPPORTED_EMPTY_ONLY_V1"]
    observed_at_utc: datetime
    records: tuple[VerifiedRelationship, ...]
    snapshot_hash: str
```

Stock exposure records 按 `(symbol,definition_kind,definition_id,predicate_dimension,fact_id)` 唯一排序；definition/predicate 必须存在于对应 tag/actor effect。reviewed file 只能陈述 typed operand，不得提供可信 `satisfied` 布尔；impact builder把 event attribute 与 stock assertion按 dimension/unit/object/geography/operator显式比较后得出 activation。只有 accepted human approval且 known/valid time合格的 fact可自动使用，candidate/unapproved 只触发 REVIEW。relationship V1 仍 empty-only，禁止把 annotation role或 inferred chain转成 verified relationship。

selector 是否满足由 `EventActorEffect.selector_group_id/cardinality/relationship_requirement` 判定：required-all、required-any 和 optional 分路径验证；缺 optional 不阻断其他已满足路径。actor symbol 不在 manifest canonical symbols 时仅保留 context evidence，不得生成 `StockEventImpact`。

- [ ] **Step 3: 从显式 release 创建一次冻结 stock-tag snapshot，正式运行只读 snapshot**

snapshot preparation是raw stock-tag trust boundary：只读取显式 canonical manifest与edge path，重算raw hashes、验证exact 10列/release/count/relation，再把全部规范化 edge rows与source raw SHA写入self-contained snapshot。Task7复制snapshot；formal CLI只重算snapshot内normalized rows/hash，不回读原edge，也不虚称重验raw CSV bytes。传播只消费compatible accepted；candidate仅审计。

`StockTagExposureSnapshot.observed_at_utc <= information_cutoff_utc`。正式 CLI 只回读输入包中的 snapshot；不再声称能从已被发布器删除的旧 manifest“补建”。历史 replay 的权威是输入包内 raw manifest copy。

stock-tag snapshot builder只产出 `StockTagExposureSnapshot`。`build_tag_coverage_report(event_catalog,stock_tag_snapshot)` 由 `build_news_tag_impact_snapshot()` 内调用，因为 coverage需要同时读取 catalog effects和edges；按 `(rule_id,effect_id,tag_code,effect_role,compatible_relationship)` 记录 counts。当前基线复现 186/71 tags与522/160 effects。零 accepted coverage只产生effect/symbol级 REVIEW；stock-tag schema/hash/release/edge关系损坏在调用 impact builder前由 input verifier归为 `INPUT_INVALID`，不生成 impact snapshot。

- [ ] **Step 4: 定义标签和股票影响工件**

```python
@dataclass(frozen=True)
class NewsTagImpact:
    event_instance_id: str
    effect_id: str
    rule_id: str
    tag_code: str
    direction: EventDirection
    direction_basis: str
    activation_policy: str
    activation_satisfied: bool
    direct_scope: str
    relationship_scope: str
    catalog_horizon: str
    horizon_policy: Literal["RECOMPUTE_EACH_WORKFLOW_V1"]
    valid_through_utc: datetime | None

@dataclass(frozen=True)
class StockEventImpact:
    event_instance_id: str
    article_key: str
    symbol: str
    actor_entity_id: str | None
    actor_role: ActorRole | None
    actor_effect_id: str | None
    effect_id: str | None
    definition_kind: Literal["TAG_EFFECT", "ACTOR_EFFECT"]
    definition_id: str
    effect_role: str | None
    rule_id: str
    tag_code: str | None
    stock_tag_edge_id: str | None
    stock_exposure_fact_ids: tuple[str, ...]
    relationship_id: str | None
    impact_basis: ImpactBasis
    direction: EventDirection
    activation_satisfied: bool
    catalog_horizon: str
    horizon_policy: Literal["RECOMPUTE_EACH_WORKFLOW_V1"]
    valid_through_utc: datetime | None
    reason_codes: tuple[str, ...]

@dataclass(frozen=True)
class TagCoverageRecord:
    rule_id: str
    effect_id: str
    tag_code: str
    effect_role: str
    compatible_relationship: str
    accepted_edge_count: int
    candidate_edge_count: int
    accepted_symbol_count: int
    coverage_state: Literal["COVERED", "ZERO_ACCEPTED_REVIEW", "NOT_APPLICABLE_DIRECT_ONLY", "UNSUPPORTED_SCOPE_REVIEW"]

@dataclass(frozen=True)
class NewsTagImpactSnapshotV2:
    schema_version: Literal["news-tag-impact-snapshot-v2"]
    workflow_id: str
    state: Literal["TAG_READY"]
    reason_codes: tuple[str, ...]
    news_content_cutoff_utc: datetime
    information_cutoff_utc: datetime
    archive_decision_snapshot_hash: str
    query_snapshot_hash: str
    annotation_snapshot_hash: str
    event_rule_catalog_hash: str
    event_tag_effect_catalog_hash: str
    event_actor_effect_catalog_hash: str
    event_source_catalog_hash: str
    event_discovery_query_catalog_hash: str
    event_tag_manifest_sha256: str
    stock_tag_snapshot_hash: str
    stock_exposure_snapshot_hash: str
    relationship_snapshot_hash: str
    tag_coverage_report: tuple[TagCoverageRecord, ...]
    tag_impacts: tuple[NewsTagImpact, ...]
    stock_impacts: tuple[StockEventImpact, ...]
    snapshot_hash: str
```

tag impacts 按 `(event_instance_id,effect_id)`；stock impact identity/sort固定为 `(event_instance_id,symbol,definition_kind,definition_id,effect_id or "",effect_role or "",actor_entity_id or "",actor_role or "",impact_basis,stock_tag_edge_id or "",relationship_id or "")`，因此同 rule/tag多个 role/effect不会碰撞。reader拒绝未知 keys、重复 identity、非法 domain/hash。

- [ ] **Step 5: 实现唯一 cutoff-limited occurrence helper**

先在 `decision_evidence.py` 建立唯一 helper：

```python
eligible_article_occurrences(
    article: ArchiveDecisionArticle,
    *,
    article_window_started_at_utc: datetime,
    news_content_cutoff_utc: datetime,
    collection_frozen_at_utc: datetime,
    allowed_occurrence_ids: frozenset[str],
) -> tuple[ArchiveDecisionOccurrence, ...]
```

helper只返回闭区间 published、`ingested_at <= collection_frozen_at` 且 occurrence ID位于调用方显式 receipt binding集合的rows。direct调用传该 symbol `SYMBOL_DIRECT` IDs；propagated调用只能传 `EVENT_DISCOVERY` IDs。direct receipt永远不能启动跨股票传播。所有 URL/source/syndication复用该tuple，禁止按 article cluster混入未绑定或窗口外 occurrence。

- [ ] **Step 6: 实现 direct actor/effect 方向决议**

方向决议表固定为：

```text
direct actor stock impact = EventActorEffect.direction_prior
EventActor.observed_direction 与 actor prior 冲突 = REVIEW_REQUIRED(DIRECTION_CONFLICT)
direct/propagated/value-chain tag impact = EventTagEffect.direction_prior
EventRule.direction_prior = catalog 构造 effect 的研究 prior，不在 runtime 再覆盖 effect
NewsEventAnnotation.event_observed_direction = 事件审计字段，不直接生成 stock direction
MIXED/UNRESOLVED effect 或 actor direction = REVIEW_REQUIRED
同一股票存在 confirmed hard negative 与 positive = hard negative 优先，不净额抵消
```

- [ ] **Step 7: 实现双 leg propagation、coverage 和 V1 relationship 护栏**

先应用不可被 runtime scope 覆盖的 event-class gate：`corporate` 与 `market_technical` 永远只允许 annotation 中具名 direct actors 生成 `DIRECT_MENTION`，所有 taxonomy effects 只保留审计并写 `NOT_APPLICABLE_DIRECT_ONLY`，**不得消费任何 stock-tag edge**；`macro/sector/theme/cross_sector` 才分别执行 `direct_scope` 和 `relationship_scope` 两条 leg。effect/edge compatibility matrix 固定为：

| leg scope | effect role | 可自动使用的 accepted edge | 其他情况 |
|---|---|---|---|
| `direct_scope=named_actors` | actor effect | 只使用 annotation 中 selector/cardinality 满足的 canonical named actors | 无 actor 或 object-only 时 REVIEW |
| `direct_scope=sector_conditioned` | `direct/propagated` tag effect | `PT.SEC→PRIMARY_SECTOR`、`PT.IND→PRIMARY_INDUSTRY`、`PT.THEME→THEME_EXPOSURE` exact accepted target | `PT.VCS` 不作为 direct edge；零 accepted 为 effect-level REVIEW |
| `direct_scope=none` | 任意 | 无 direct leg | 只继续独立 relationship leg |
| `relationship_scope=verified_network_only` | named actor relationship leg | 仅未来 policy-supported accepted verified counterparty | V1 empty-only，因此该 leg REVIEW；annotation role 不能替代关系 |
| `relationship_scope=verified_chain_only` | named actor/value-chain relationship leg | 仅未来 policy-supported accepted chain | V1 empty-only，PT.VCS 只作 path context并 REVIEW |
| `relationship_scope=none` | 任意 | 不执行 relationship leg | 不影响已满足 direct leg |

`event_class=cross_sector` 按其 direct/relationship 双 leg 使用同一矩阵，不得被当成 sector 绕过 `verified_network_only/verified_chain_only`。corporate/market_technical 无论 catalog leg 写成什么都不得进入 edge matrix，例如 G018 网络安全事故只能影响具名 ISSUER；测试必须覆盖 corporate direct tag + accepted primary-industry edge 仍不传播。

未知 tag、缺 edge、scope不兼容不得创造active影响。event attributes从approved annotation读取；stock predicate只从同 symbol/definition/dimension、accepted且点时有效的 fact读取，并比较 operator/value/unit/object/geography。缺条件保留inactive并REVIEW。catalog horizon只审计，`horizon_policy=RECOMPUTE_EACH_WORKFLOW_V1`，valid through固定本次 information cutoff；不声称跨workflow expiry。

- [ ] **Step 8: 写战争、和谈和跨行业传播测试**

预写测试覆盖 typed country/product/rate/unit comparator、R019/R020逐股 facts、actor/tag definition寻址、R047/R056/R074 direct-only、G007 required-all、G066/G068分路径、effect-level coverage与empty relationship。当前71/160零覆盖报告整体仍 TAG_READY；篡改 stock-tag input在 impact前归 `INPUT_INVALID`且无 impact artifact。另测 discovery-only propagation、event cluster、review approval、known/effective、RECENT_EVENT_ONLY horizon和五时点 replay。

- [ ] **Step 9: 验证 deterministic hash**

impact payload绑定 workflow五时点及 archive/query/annotation/rule/effect/source/manifests/exposure/coverage/impacts；writer先 intrinsic回读，再 contextual重算。

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_news_tag_impact.py tests/test_stock_catalog_runtime.py -q
```

---

## 里程碑 C：闭合 V2 股票资格、版本化工件与失败矩阵

### Task 7：升级多事件 evidence，并绑定研究与股票标签身份

**Files:**

- Modify: `pulsestock/news/decision_evidence.py`
- Modify: `pulsestock/news/workflow_prepare.py`
- Create: `pulsestock/news/workflow_io.py`
- Modify: `pulsestock/pipeline.py`
- Modify: `pulsestock/news/selection_bridge.py`
- Modify: `pulsestock/ranking_scope.py`
- Modify: `pulsestock/news/__init__.py`
- Modify: `pulsestock/cli.py`
- Modify: `tests/test_news_decision_evidence.py`
- Modify: `tests/test_news_workflow_prepare.py`
- Modify: `tests/test_news_selection_bridge.py`
- Modify: `tests/test_cli.py`
- Modify: `tests/test_news_workflow_probe.py`

**Interfaces:**

- Consumes: `NewsTagImpactSnapshotV2`、Task 0/0U 的 query/entity/article/source-rating/universe evidence。
- Produces: `WorkflowInputBundleManifestV2` exact-nineteen 扩展、多事件 evidence、独立 V2 eligibility/candidate/Top50/status、V2→`ValidatedRankingCandidateScope` projector，以及六件套 CLI 包。

**U13–U15 mandatory RED checkpoint：**在Step 1前先写 V1 10/V2 19 exact bundle、strict union aliases、typed failure stage/context、V2 projection/pipeline、state/file matrix和public re-export tests并确认RED；后文类型与CLI实现只能使这些预写测试转PASS。

- [ ] **Step 1: 将 evidence/CLI/fixtures 迁移到 Task 6 的 v2 manifest，并明确 Milestone A 工件失效**

Task 6 已给出 V2完整 exact keys；builders/loaders/fixtures必须实际消费 actor-effect、typed exposure、relationship、coverage和五时点。旧 Milestone A工件不得在V2 replay。

本 Task 不新增 `TAG_SNAPSHOT_INVALID`。stock-tag/impact input integrity 在 impact builder 前使用 `ScreeningInputFailureSnapshotV2(state=INPUT_INVALID,failed_stage="stock_tag_exposure"|"tag_impact_inputs")`；成功 impact snapshot 只能 TAG_READY。

本 Task 直接调用 Task 6 已完成的 `build_news_workflow_manifest_v2()`、`verify_news_workflow_inputs_v2()` 和严格 union reader/writer；不得在 Task 7 再定义第二个 builder。CLI 必须从 bundle 显式传递 model artifact、news taxonomy、event-tag manifest、四份 catalog CSV、event-discovery query JSON 和 stock-tag snapshot，且先完成 Task 6 relational verifier 才能构造 impact/eligibility；不得把 project root 当成 catalog 数据源。

此时才在 `workflow_prepare.py` 定义 V2 输入包 concrete types，并把 preparation dispatcher 从 V1-only 升级为 strict union；不能提前在 Milestone 0 引用尚不存在的 event/exposure snapshots：

```python
@dataclass(frozen=True)
class WorkflowPreparationRequestV2:
    signal_date: str
    workflow_manifest_path: Path
    canonical_stock_manifest_path: Path
    canonical_stock_pool_path: Path
    canonical_universe_path: Path
    ranking_input_path: Path
    model_artifact_path: Path
    archive_decision_path: Path
    news_query_path: Path
    news_annotation_path: Path
    source_rating_path: Path
    event_tag_manifest_path: Path
    event_tag_rules_path: Path
    event_tag_effects_path: Path
    event_actor_effects_path: Path
    event_tag_sources_path: Path
    event_discovery_queries_path: Path
    stock_tag_exposure_path: Path
    stock_exposure_path: Path
    verified_relationship_path: Path

@dataclass(frozen=True)
class WorkflowInputBundleManifestV2:
    schema_version: Literal["workflow-input-bundle-v2"]
    workflow_id: str
    signal_date: str
    artifact_created_at_utc: datetime
    input_file_names: Mapping[str, str]
    input_sha256: Mapping[str, str]
    bundle_hash: str
```

V2 mapping exact keys 为 V1 十项再追加 `event_tag_manifest,event_tag_rules,event_tag_effects,event_actor_effects,event_tag_sources,event_discovery_queries,stock_tag_exposure,stock_exposure,verified_relationship`，共 19 项。dispatcher 仅按 request/schema literal 分派，10/19 混搭失败。provider audit、observation journal、review packet、ranking source manifest均由 owner snapshot内嵌并由 contextual verifier重算。

- [ ] **Step 2: 更新 annotation loader 并测试一文多事件**

Task 1 的 `NewsDecisionAnnotationSnapshotV1` 只保留 Milestone A 历史工程路径；V2 formal path 改用 Task 0C 的 `NewsEventAnnotationSnapshotV2`。entity bindings、actors/objects 和 events 都按其 exact identity canonical 排序。同一 article 可有多个 event，同一 G007 event 保留 TARGET/ACQUIRER 两个 actor；输入顺序不影响 hash。

- [ ] **Step 3: 把 event catalog/tag impact 接入 CLI 编排**

formal subcommand 改为只接收 Task 0D writer 经本 Task 扩展后的 V2 immutable input bundle 和一个不存在的 derived output path；禁止再次接受散落的 mutable input paths：

```python
news_top50.add_argument("--input-bundle", required=True)
news_top50.add_argument("--output", required=True)
```

```text
load WorkflowInputBundleManifestV2 and every input from bundle-local paths
→ load_event_rule_catalog(bundle event-tag manifest, catalog_paths=four bundle-local catalog CSV files + event-discovery query JSON)
→ read stock-tag / stock-exposure / verified-relationship snapshots
→ verify_news_workflow_inputs_v2(...)
→ build_news_tag_impact_snapshot(...)
→ verify_news_tag_impact_against_inputs(...)
→ build_news_eligibility_snapshot_v2(..., source_rating_snapshot)
→ build persisted V2 candidate and project_validated_candidate_scope_v2(...)
→ pipeline accepts only ValidatedRankingCandidateScope
```

V2 READY derived subpackage exact files 不变。`status.input_snapshot_sha256` exact keys 与 V2 19项完全一致，固定验证顺序为 manifest→canonical raw files→canonical universe→ranking relation/input→model→archive/query/annotation/rating→event/tag inputs。V1/V2不能混用。

- [ ] **Step 4: 定义不可重算方向的事件 evidence**

```python
@dataclass(frozen=True)
class NewsEventEvidence:
    event_instance_id: str
    event_cluster_id: str
    article_key: str
    evidence_occurrence_ids: tuple[str, ...]
    symbol: str
    rule_id: str
    event_class: str
    event_observed_direction: EventDirection
    event_occurred_at_utc: datetime | None
    known_at_utc: datetime
    effective_at_utc: datetime | None
    actors: tuple[EventActor, ...]
    objects: tuple[EventObject, ...]
    materiality: EventMateriality
    surprise_status: SurpriseStatus
    surprise_evidence: SurpriseEvidenceV1 | None
    confirmed: bool
    novel: bool
    event_attributes: tuple[EventAttributeAssertionV1, ...]
    stock_impacts: tuple[StockEventImpact, ...]
```

event class/tags/scope/impact basis 不从 annotation 复制；`stock_impacts` 必须是已验证 impact snapshot 中该 `(event_instance_id,symbol)` 的完整有序集合，禁止只取第一条或在 evidence 层重新计算方向。

- [ ] **Step 5: 定义独立 V2 eligibility snapshot**

本 Task 定义独立 v2 eligibility/candidate/Top50/status 类型，不修改 v1 concrete dataclass：

```python
@dataclass(frozen=True)
class NewsEligibilitySnapshotV2:
    schema_version: Literal["news-eligibility-snapshot-v2"]
    workflow_id: str
    state: WorkflowState
    records: Mapping[str, "NewsEligibilityRecordV2"]
    eligible_symbols: tuple[str, ...]
    source_rating_status: SourceRatingStatus
    source_rating_generation: str
    tag_impact_snapshot_hash: str
    snapshot_hash: str
```

- [ ] **Step 6: 定义独立 V2 candidate、Top50 和 status 类型**

将 Task 1/3 的旧类明确重命名为 `NewsScreeningCandidateSnapshotV1/NewsConditionedTop50SnapshotV1/ConditionalTop50ManifestV1`，并定义对应 V1 builders。V2 使用下面独立 concrete types；公共 aliases 仅供 reader 返回，不允许 builder 依赖 runtime 猜版本。

```python
@dataclass(frozen=True)
class NewsScreeningCandidateSnapshotV2:
    schema_version: Literal["news-screening-candidate-v2"]
    workflow_id: str
    eligibility_schema_version: Literal["news-eligibility-snapshot-v2"]
    eligibility_snapshot_hash: str
    tag_impact_snapshot_hash: str
    rankable_symbol_list_hash: str
    symbols: tuple[str, ...]
    symbol_list_hash: str
    candidate_pool_hash: str

@dataclass(frozen=True)
class NewsConditionedTop50SnapshotV2:
    schema_version: Literal["news-conditioned-top50-v2"]
    workflow_id: str
    state: ScreeningState
    eligibility_schema_version: Literal["news-eligibility-snapshot-v2"]
    eligibility_snapshot_hash: str
    tag_impact_snapshot_hash: str
    candidate_pool_hash: str
    candidate_pool_size: int
    feature_reference_date: str
    feature_reference_universe_hash: str
    feature_reference_universe_size: int
    ranking_input_snapshot_hash: str
    ranking_config_hash: str
    scoring_matrix_hash: str
    sector_metadata_hash: str
    ranking_scope: str
    model_id: str
    model_sha256: str
    model_horizon_days: int
    rows: tuple[Top50Row, ...]
    news_records: Mapping[str, "NewsEligibilityRecordV2"]
    reason_codes: tuple[str, ...]
    snapshot_hash: str

@dataclass(frozen=True)
class ConditionalTop50ManifestV2:
    schema_version: Literal["conditional-top50-manifest-v2"]
    top50_snapshot: NewsConditionedTop50SnapshotV2
    conditional_top50_csv_sha256: str

@dataclass(frozen=True)
class NewsWorkflowStatusV2:
    schema_version: Literal["news-workflow-status-v2"]
    state: ScreeningState
    workflow_id: str
    reason_codes: tuple[str, ...]
    screening_failure: ScreeningInputFailureSnapshotV2 | ScreeningFailureSnapshotV2 | None
    input_snapshot_sha256: Mapping[str, str]
    artifact_sha256: Mapping[str, str]
    execution_enabled: bool
    execution_mode: str
```

`build_news_screening_candidate_snapshot_v2()` 先生成 persisted V2 snapshot；`project_validated_candidate_scope_v2()` required manifest、eligibility、tag-impact、candidate，完成全部 contextual checks 后才返回 Task 2 的 version-neutral projection。`build_news_conditioned_top50_v2()` 必须把 projection 传给 pipeline；任何把 V2 dataclass直接传给 V1-only validator或 pipeline的测试都应失败。

- [ ] **Step 7: 定义 V2 failure concrete types 和 TypeAlias 顺序**

```python
@dataclass(frozen=True)
class ScreeningInputFailureSnapshotV2:
    schema_version: Literal["screening-input-failure-v2"]
    workflow_id: str
    state: Literal[ScreeningState.INPUT_INVALID]
    failed_stage: Literal["workflow_manifest", "canonical_stock_manifest", "canonical_stock_pool", "canonical_universe", "canonical_ranking_relation", "ranking_input", "model_artifact", "archive_decision", "news_query", "news_annotation", "source_rating", "event_tag_manifest", "event_catalog", "stock_tag_exposure", "stock_exposure", "verified_relationship", "tag_impact_inputs"]
    verified_input_snapshot_sha256: Mapping[str, str]
    reason_codes: tuple[str, ...]
    snapshot_hash: str

@dataclass(frozen=True)
class ScreeningFailureSnapshotV2:
    schema_version: Literal["screening-failure-v2"]
    workflow_id: str
    state: ScreeningState
    failed_stage: Literal["news_eligibility", "candidate_scope", "model_identity", "ranking_pool", "ranking_output"]
    eligibility_schema_version: Literal["news-eligibility-snapshot-v2"]
    eligibility_snapshot_hash: str | None
    tag_impact_snapshot_hash: str | None
    candidate_pool_hash: str | None
    ranking_input_snapshot_hash: str
    reason_codes: tuple[str, ...]
    context: RankingIdentityContext | None
    snapshot_hash: str
```

只有上述 V2 failure concrete types 定义完成后，才创建公共 aliases，避免 Python 3.10 在 TypeAlias 赋值时解析尚未定义的名称：

```python
NewsScreeningCandidateSnapshot: TypeAlias = NewsScreeningCandidateSnapshotV1 | NewsScreeningCandidateSnapshotV2
NewsEligibilitySnapshot: TypeAlias = NewsEligibilitySnapshotV1 | NewsEligibilitySnapshotV2
NewsConditionedTop50Snapshot: TypeAlias = NewsConditionedTop50SnapshotV1 | NewsConditionedTop50SnapshotV2
ConditionalTop50Manifest: TypeAlias = ConditionalTop50ManifestV1 | ConditionalTop50ManifestV2
ScreeningInputFailureSnapshot: TypeAlias = ScreeningInputFailureSnapshotV1 | ScreeningInputFailureSnapshotV2
ScreeningFailureSnapshot: TypeAlias = ScreeningFailureSnapshotV1 | ScreeningFailureSnapshotV2
NewsWorkflowStatus: TypeAlias = NewsWorkflowStatusV1 | NewsWorkflowStatusV2
```

V2 status serialized exact keys 与 dataclass 顺序一致；`execution_enabled/execution_mode=false/paper`。status 与 nested failure 的 `state/workflow_id/reason_codes` 必须完全相等。

- [ ] **Step 8: 固定 V2 state/file matrix 并写 projection tests**

V2 state/file matrix 固定为：

| state | exact derived files（除 status 外） | nested failure |
|---|---|---|
| manifest intrinsic invalid | 无，命令返回 1 且不创建 derived 目录 | 无 status |
| `INPUT_INVALID` | 无 | `ScreeningInputFailureSnapshotV2` |
| `NEWS_NOT_READY` | `news_tag_impact_snapshot.json,news_eligibility_snapshot.json` | `ScreeningFailureSnapshotV2(failed_stage="news_eligibility")` |
| `RANKING_POOL_INSUFFICIENT` | 上述两项加 `candidate_pool.json` | `ScreeningFailureSnapshotV2(failed_stage="ranking_pool")` |
| `RANKING_INVALID` | 只允许已完成并验证的 impact/eligibility/candidate | `ScreeningFailureSnapshotV2(failed_stage="candidate_scope"|"model_identity"|"ranking_output")` |
| `TOP50_READY` | 六件套中除 `status.json` 的五项 | null |

`artifact_sha256` 恰好覆盖实际存在的 derived files；失败不能携带不存在工件的 hash。合法 FAILED/STALE query 进入 `NEWS_NOT_READY`，只有 schema/hash/coverage claim 自相矛盾才是 `INPUT_INVALID`。

所有 eligibility/candidate/Top50/manifest/failure/status readers 先按 schema literal 分派 concrete v1/v2 类型，再执行 intrinsic verifier；禁止同一个 dataclass 接受 optional v2 fields。V2 contextual Top50 verifier required `manifest,eligibility_snapshot,tag_impact_snapshot,candidate_snapshot,ranking_input_snapshot,model_artifact_path`，验证全部 projection 和 raw identities。

- [ ] **Step 9: 实现 V1/V2 分离 builders 与 contextual verifier**

V1/V2 使用两个 concrete builders：

```python
build_news_eligibility_snapshot_v1(...) -> NewsEligibilitySnapshotV1
build_news_eligibility_snapshot_v2(
    *,
    manifest: NewsWorkflowManifestV2,
    archive_snapshot: ArchiveDecisionSnapshot,
    query_snapshot: NewsQuerySnapshotV2,
    annotation_snapshot: NewsEventAnnotationSnapshotV2,
    source_rating_snapshot: SourceRatingDecisionSnapshotV1,
    event_catalog: EventRuleCatalog,
    tag_impact_snapshot: NewsTagImpactSnapshotV2,
) -> NewsEligibilitySnapshotV2
build_news_screening_candidate_snapshot_v2(...) -> NewsScreeningCandidateSnapshotV2
project_validated_candidate_scope_v2(...) -> ValidatedRankingCandidateScope
build_news_conditioned_top50_v2(...) -> NewsConditionedTop50SnapshotV2 | ScreeningFailureSnapshotV2
```

formal V2 builder 必须先调用 query/archive/annotation/impact contextual verifiers。禁止通过 optional 参数让 V1 builder 静默进入 V2。

- [ ] **Step 10: 将 NewsArticleEvidence 改为 events tuple**

```python
@dataclass(frozen=True)
class NewsArticleEvidenceV2:
    article_key: str
    occurrence_ids: tuple[str, ...]
    entity_bindings: tuple[ArticleEntityBinding, ...]
    source_ids: tuple[str, ...]
    evidence_urls: tuple[str, ...]
    syndication_source_count: int
    syndicated: bool
    events: tuple[NewsEventEvidence, ...]

@dataclass(frozen=True)
class NewsEligibilityRecordV2:
    symbol: str
    query_status: NewsQueryStatus | None
    eligibility: NewsEligibility
    direct_article_keys: tuple[str, ...]
    propagated_article_keys: tuple[str, ...]
    reason_codes: tuple[str, ...]
    source_ratings: tuple[SourceRatingBinding, ...]
    evidence: tuple[NewsArticleEvidenceV2, ...]

    @property
    def article_keys(self) -> tuple[str, ...]:
        return tuple(sorted(set(self.direct_article_keys) | set(self.propagated_article_keys)))
```

文章 occurrences/source IDs/URLs/syndication只从传入 exact receipt IDs 的 helper派生；entity bindings按 occurrence+symbol+issuer精确相交。event occurrence IDs必须是外层非空有序子集并与 approved cluster一致。UNRELATED不进入 direct evidence，AMBIGUOUS或同 cluster binding冲突强制 REVIEW。source rating从同 bundle snapshot按 canonical publisher source ID关联；UNPUBLISHED/UNRATED directional evidence只可 REVIEW。未标注 direct 新闻使用空 events 和 `UNCLASSIFIED_ARTICLE` reason。

- [ ] **Step 11: 区分直接查询文章和标签传播文章**

每只股票的 `query_status` 只来自其唯一 `SYMBOL_DIRECT` receipt；`COMPLETE_NO_NEWS + 该 receipt result_bindings 中存在 occurrence` 是 `QUERY_NEWS_MISMATCH`。archive 中未被该 receipt 返回的文章不能触发 mismatch。由 `EVENT_DISCOVERY` receipt 返回并形成 verified tag impact 的文章只进入 `propagated_article_keys`，不伪造成 direct query 命中，也不改变该股票 direct query status。两类 key 都必须来自 ArchiveDecisionSnapshot，并满足 `[article_window_started_at_utc,news_content_cutoff_utc]` 和 ingestion freeze。

- [ ] **Step 12: 运行 evidence/CLI 测试**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_news_decision_evidence.py tests/test_news_event_rule_catalog.py tests/test_news_tag_impact.py tests/test_news_workflow_probe.py tests/test_cli.py -q
```

Expected: multi-event、v1/v2 strict dispatch、catalog/raw-manifest/stock-tag mismatch、cutoff occurrence 过滤、dedup、direct-vs-propagated query 语义、source rating 和 deterministic hash 全部通过。`tests/test_news_workflow_probe.py` 在本 Task 必须实际定义并通过 `test_ready_probe_scores_exact_60_and_emits_top50`、`test_failure_probe_50_candidates_49_scorable_fails_closed`、`test_pre_eligibility_query_hash_failure_emits_input_failure_status`；Task 9 只运行这些已存在 node IDs，不再临时创建。

---

### Task 8：按研究边界更新资格矩阵，不改变模型分

**Files:**

- Modify: `pulsestock/news/decision_evidence.py`
- Modify: `tests/test_news_decision_evidence.py`
- Modify: `tests/test_news_selection_bridge.py`

**Interfaces:**

- Consumes: validated `NewsEventEvidence/StockEventImpact`。
- Produces: 原有五种 `NewsEligibility`，分类包含 direct event、tag direction、activation 和传播证据。

- [ ] **Step 1: 写固定资格矩阵测试**

```text
G001 direct issuer positive + complete point-in-time SurpriseEvidence(actual/consensus/unit/timestamps/source hash) + typed required attributes satisfied + FINAL source rating -> PASS_CATALYST
G002 direct issuer mixed -> REVIEW_REQUIRED
G018 direct ISSUER material negative -> EXCLUDE_EVENT_RISK
G024 direct unresolved -> REVIEW_REQUIRED
G063 source direction=mixed + primary-industry edge -> REVIEW_REQUIRED
G007 TARGET positive + ACQUIRER mixed actors -> target may PASS_CATALYST; acquirer REVIEW_REQUIRED
G031 confirmed activated direct negative industry tag -> REVIEW_REQUIRED(DIRECT_NEGATIVE_TAG_IMPACT)
R019 event modifiers + accepted edge but missing per-stock exposure -> REVIEW_REQUIRED(STOCK_EXPOSURE_REQUIRED)
R019 same symbol all three stock predicates accepted and point-in-time valid; budget confirmed at event level -> PASS_CATALYST
R020 peace/defense missing event or stock predicate -> REVIEW_REQUIRED(MODIFIER_REQUIRED)
R020 same defense symbol event+stock conditions satisfied -> REVIEW_REQUIRED(CONDITIONAL_NEGATIVE_TAG_IMPACT)
R020 event_observed_direction=positive does not override defense effect direction=negative
R022/R023/R026 exact tags with zero compatible accepted coverage + named canonical actor or candidate edge -> that symbol REVIEW_REQUIRED(ZERO_ACCEPTED_COVERAGE)；无可定位 symbol 时只保留 event-level audit；有 coverage 但缺逐股 exposure -> REVIEW_REQUIRED(STOCK_EXPOSURE_REQUIRED)
G065 verified-network scope without a supported network edge -> REVIEW_REQUIRED(UNSUPPORTED_NETWORK_SCOPE)
R047 named VICTIM actor negative -> EXCLUDE_EVENT_RISK
R056 named ISSUER positive / GENERIC_COMPETITOR negative -> actor-effect specific，制药行业边不传播
R074 AFFECTED_OPERATOR negative + COMPETITOR_WITH_SPARE_CAPACITY positive -> actor-specific risk priority, no netting
R016/R028/R075/R078 unresolved object exposure without verified edge -> REVIEW_REQUIRED(UNVERIFIED_OBJECT_EXPOSURE)
article before manifest article_window_started_at_utc -> excluded from both direct and propagated evidence
query complete, no direct or propagated event -> PASS_CLEAR
```

- [ ] **Step 2: 实现风险优先分类顺序**

```text
confirmed direct actor material hard negative -> EXCLUDE_EVENT_RISK
confirmed activated direct negative tag -> REVIEW_REQUIRED（v1 不自动 hard-exclude）
validated propagated negative/conditional effect -> REVIEW_REQUIRED（v1 不自动 hard-exclude）
mixed/unresolved/unclassified/unsupported scope or edge/missing modifier/direction conflict -> REVIEW_REQUIRED
confirmed novel material positive direct actor or direct-tag effect with satisfied activation/modifiers -> PASS_CATALYST
otherwise, with complete data -> PASS_CLEAR
```

分类器只读取已寻址 impact direction；不得用 event observed direction覆盖。effect/actor `automation_policy=REVIEW_ONLY`、C/UNSPECIFIED grade、缺 SurpriseEvidence、typed comparator不成立、或 UNPUBLISHED/UNRATED directional source均先进入 REVIEW。同一股票 hard negative优先且不净额抵消。标签影响只改变 eligibility/reasons，不写 model score。

- [ ] **Step 3: 重新生成候选池并保持 ranking 边界**

候选池仍只包含 PASS_CATALYST/PASS_CLEAR。REVIEW_REQUIRED 不进入自动 Top50；这就是潜在负面标签在 v1 研究合同中的保守“减分”效果。pipeline 的评分参数与模型分语义不因研究事件变化；持久化 candidate/Top50 已按 Task 7 升为 v2 schema，用于绑定 v2 eligibility 与 tag-impact identity。

- [ ] **Step 4: 运行资格和连接回归**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_news_decision_evidence.py tests/test_news_tag_impact.py tests/test_news_selection_bridge.py tests/test_pipeline.py -q
```

Expected: 研究事件只改变 evidence/eligibility/candidate membership；同一候选输入的模型特征和模型分不变。

---

## 冻结的最终整改验收登记表（不得追加第 19 项）

后续文档验收只允许对下列 18 项判定 `PASS/FAIL`。实现阶段若代码偏离合同，记为对应条目的实现缺陷；除非用户明确改变需求或外部 provider 官方合同变化，不得新增需求项。

| ID | 冻结验收条件 | 最小证据 |
|---|---|---|
| C1 | 五时点单调、artifact time分离、workflow identity payload不含自身 | timeline/self-reference fixtures |
| C2 | Task 0U在provider前冻结universe/issuer；DAG和imports单向无环 | universe + import-cycle tests |
| C3 | V1/V2先contextual verify再投影为唯一 pipeline scope；aliases/failure stages完整 | V1/V2 projection tests |
| C4 | COMPLETE可从page audit重建；tier/rate/quota/timeout/deadline/checkpoint/full-run feasibility均preflight | provider/query receipt tests |
| C5 | review packet、evidence spans、surprise、typed attributes/exposure、event cluster/effect identity可独立审计 | annotation/tag-impact tests |
| I1 | final source-rating snapshot为正式输入；unpublished/unrated directional evidence只REVIEW | rating eligibility tests |
| I2 | 每条需发现rule有accepted clauses与正例/近邻负例recall gate | discovery recall corpus tests |
| I3 | IssuerId/CIK/IdentityStatus绑定且share-class投影确定 | universe/entity tests |
| I4 | 所有自动语义输入具有accepted human ReviewApproval；模型不得自批 | approval rejection tests |
| I5 | stock-tag损坏=INPUT_INVALID；coverage由impact builder计算；零覆盖仅effect/symbol REVIEW | coverage/state tests |
| I6 | direct receipt不传播；helper严格相交本workflow receipt occurrence IDs | direct/discovery tests |
| I7 | Enum/public re-export/canonical JSON/URL/hash只有一个owner与exact values | contract golden-vector tests |
| I8 | cutoff observations/provider audit/review packet/ranking source manifest可重算；research release trust boundary明确 | provenance/replay tests |
| I9 | workflow/catalog均whole-directory no-clobber；two-writer只有一个成功 | race/crash tests |
| I10 | 每个U单元先RED后实现；probe使用唯一临时目录 | unit execution records |
| I11 | formal ranking只读prepared fundamentals与Task0U universe；legacy full-universe rank固定null | ranking-input/Top50 tests |
| M1 | UTC闭区间、null端点、正数timeout/count、finite `[0,1]` domains exact | boundary/property tests |
| M2 | effect/actor grade与automation policy显式；C/UNSPECIFIED只REVIEW | catalog/eligibility tests |

该登记表同时冻结非交付范围：V1是72小时 `RECENT_EVENT_ONLY_V1`，不实现active-event ledger；不进入Top15、Top5、持仓、监控或执行。

### Task 9：完成全量验收和状态更新

**Files:**

- Verify: `docs/superpowers/specs/2026-08-24-complete-research-workflow-design.md`（Task S0 已完成同步，本 Task 不首次改合同）
- Modify: `docs/superpowers/plans/2026-08-24-complete-research-workflow.md`

**Interfaces:**

- Consumes: Gate S/P、Tasks 0A–0D 和 1–8 verified implementation。
- Produces: scoped Spec 无 drift 的验证证据与总计划真实完成状态；Top15 以后保持 pending。

- [ ] **Step 1: 运行聚焦测试**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_news_workflow_docs.py tests/test_news_contract_types.py tests/test_news_universe_snapshot.py tests/test_research_archive.py tests/test_source_rating_archive_catalog.py tests/test_news_bounded_provider.py tests/test_news_query_receipts.py tests/test_news_annotation_prepare.py tests/test_news_workflow_prepare.py tests/test_news_event_rule_catalog.py tests/test_news_tag_impact.py tests/test_news_decision_evidence.py tests/test_news_selection_bridge.py tests/test_news_workflow_probe.py tests/test_stock_catalog_runtime.py tests/test_pipeline.py tests/test_selection.py tests/test_cli.py -q
```

Expected: zero failures；no new skips。

- [ ] **Step 2: 运行完整测试集一次**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest -q
```

Expected: exit code 0；Windows symlink skips 只有与既有基线一致时可接受，任何新 skip 失败。

- [ ] **Step 3: 运行 compileall**

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m compileall -q pulsestock tests
```

- [ ] **Step 4: 运行 60 候选成功 probe**

工程 probe 使用 fake NewsAPI三页响应，要求 reference>60、eligible=60、score_rows=60、Top50=50；同时验证五时点、page audit/receipt occurrences、issuer/entity/review/surprise/source-rating、event/tag/typed exposure/coverage及ranking identities。

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_news_workflow_probe.py::test_ready_probe_scores_exact_60_and_emits_top50 -q
```

Expected: one test passed；fixture 回读全部 19 个 input keys，断言 V2 exact six-file list和五个 artifact keys。

- [ ] **Step 5: 运行 50 候选但仅 49 可评分的失败 probe**

要求输入 candidate scope 合法且有 50 symbols，其中一只 latest feature 不完整；结果 `RANKING_POOL_INSUFFICIENT`、Top50=0、池外补数=0、execution artifact=0。

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_news_workflow_probe.py::test_failure_probe_50_candidates_49_scorable_fails_closed tests/test_news_workflow_probe.py::test_pre_eligibility_query_hash_failure_emits_input_failure_status -q
```

Expected: two tests passed；第一个严格符合 V2 `RANKING_POOL_INSUFFICIENT` file matrix，第二个只输出 `status.json`，nested schema 为 `screening-input-failure-v2`，且不含伪造 eligibility/tag-impact hash。

- [ ] **Step 6: 记录 real-provider 外部验收门**

NewsAPI真实probe只有在用户另行授权账户/API key、网络调用和可承担的provider tier后运行；key只通过header内存注入。除授权外，还必须有 capability evidence证明完整动态query catalog在900秒、daily/monthly quota和review SLA内完成；否则即使有key也保持blocked。未满足时记录：

```text
Milestone 0 bounded-provider engineering = complete
Milestone 0 real-provider READY = blocked_external_provider_authorization_or_capability
```

禁止因为 fake HTTP tests 通过就把真实 READY 写成 complete。

- [ ] **Step 7: 用可运行测试验证配置安全边界**

```text
execution_enabled=false
execution.mode=paper
max_positions=3
horizon_days=18
top_primary=50
live authorization=absent
```

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' -m pytest tests/test_cli.py::test_news_conditioned_top50_preserves_paper_only_safety_and_ignores_mutable_ranking_config -q
```

Expected: one test passed；测试读取实际 `config.yaml` 断言上述 literal 值，并证明 formal CLI 只使用 frozen ranking config、不会修改配置文件或调用任何 execution/live authorization 入口。

- [ ] **Step 8: 验证主 Spec 无 drift，并只更新总计划完成状态**

Task S0 已在实现前完成主 Spec 同步；本步骤只运行文档 drift verifier，确认根部 manifest/inputs/derived、JSON eligibility、五时点、canonical universe/issuer、provider page audit、receipt occurrence linkage、human review/surprise/typed exposure、source rating、V1 10 keys、V2 19 keys和统一 failure stages完全一致。只有全部通过才更新状态。

```powershell
& 'D:\PulseTrade\.venv\Scripts\python.exe' scripts/check_news_workflow_docs.py --spec docs/superpowers/specs/2026-08-24-complete-research-workflow-design.md --plan docs/superpowers/plans/2026-08-24-news-to-screening-connection.md
```

Expected: PASS；任何 drift 时停止，先回到 Task S0 修改 Spec/plan 并重新走受影响单元，不得在 Task 9 临时放宽 verifier。

```text
Milestone 0 bounded-provider engineering = complete
Milestone 0 real-provider READY = complete | blocked_external_provider_authorization_or_capability
Milestone A engineering connection = complete
Milestone B research tag-impact contract = complete
Milestone C versioned artifact/failure contract = complete
news H18 incremental alpha = unverified
paper qualification = not achieved
live authorization = absent
human Top15 / AI Top5 / position / monitor / execution = pending
```

## 模型与推理强度路由

委派不是自动授权；只有用户明确允许执行和委派后才适用。

| 工作 | 执行者 | 推理强度 | 理由 |
|---|---|---:|---|
| 特征参考范围、资格矩阵、跨模块身份和最终审计 | 主流程或 `gpt-5.6-sol` | high/xhigh | 影响模型语义和失败关闭 |
| candidate-aware pipeline、bridge、argparse CLI | `gpt-5.6-terra` | high | 标准多文件实现和回归控制 |
| tag-impact 传播护栏和 direct/propagated evidence 集成 | 主流程或 `gpt-5.6-sol` | high | 涉及研究语义、点时身份和跨行业错误传播风险 |
| 152 条规则、522 条 tag effects、84 项来源和 fixtures | `luna-worker` | fixed max | 有界、机械、可严格验收 |
| 简单字段核对和文档更新 | 主流程或 `gpt-5.6-terra` | low | 不需要最高模型 |
| 最终全量验收 | 主流程 | high | 统一核对研究、模型和安全状态 |

不使用 `ultra`：本阶段完全本地、可逆、paper-only，不涉及账户、资金、生产部署或不可逆操作。

## 完成定义

### Milestone 0：bounded input foundation complete

1. NewsAPI Everything adapter 在 fake HTTP 下证明 `from/to/page/pageSize/totalResults`、终页、cap exhaustion、账户 capability/content-delay preflight 和 secret redaction；Yahoo 永远不能生成 COMPLETE，超过 900 秒的内容 cutoff 延迟永远不能生成实时 READY。
2. article observations append-only，历史 cutoff 在重复 refresh 后可回放；ArchiveDecisionSnapshot 物理排除窗口外/freeze 后 occurrence。
3. 每条 query receipt 绑定 exact occurrence IDs 和 ArchiveDecisionSnapshot；FAILED/STALE 状态矩阵可诚实序列化。
4. entity binding、event/known/effective time和 reviewed annotation packet 均可回读；wrong entity/ambiguous 失败关闭。
5. Task 0D 的 V1 bundle protocol/writer 用 synthetic fixtures证明 exact 10 identities、canonical raw files/universe/issuer/source rating、whole-directory no-clobber和 source deletion replay；正式 V1组装属于 Milestone A，V2 exact 19扩展不提前冒充 Milestone 0。
6. fake provider 通过只表示 engineering complete；未获得单独的 API key/network 授权时 real-provider READY 仍是 blocked。

### Milestone A：engineering connection complete

1. ranking bridge 的唯一新闻输入是可验证的 `NewsEligibilitySnapshot`。
2. 候选池恰好是 PASS symbols 与 rankable symbols 的有序交集；候选或可评分行少于 50 时失败关闭。
3. 横截面特征使用 cutoff 时冻结且含 benchmark 的真实 reference frame；signal session close 不晚于 cutoff，候选过滤不改变原特征值。
4. 只有候选行进入 `score_rows()`，池外 symbol 从未被评分或补入。
5. 输出恰好 50，满足 `Top50 ⊆ candidate_symbols ⊆ eligible_symbols ⊆ canonical_symbols`，且 `candidate_symbols ⊆ rankable_symbols`；允许 candidate 恰好为 50。
6. canonical manifest 与其 bundle-local stock-pool raw artifact、frozen IVV∩canonical universe、ranking input、full artifact feature rows、price/fundamental completeness、resolved weights/strict no-backfill sector cap、article/query requested+covered windows、annotation、model artifact、candidate、reference、release 和 H18 身份全部验证；纯模型排名与 sector-cap 后选择顺序分字段保存。
7. 所有 snapshot 使用不可变 tuple/mapping 和可重算 canonical hash；READY、pre-eligibility input failure 与 news/ranking failure 使用独立 schema 和精确 state/stage verifier。
8. CLI 使用现有 argparse `handler`，只读取 Task 0D immutable input bundle，derived 输出目录不可覆盖且不读取 mutable ranking inputs、无执行/刷新副作用。

### Milestone B：research tag-impact contract complete

1. deterministic generator 逐字节重现 152 rules、522 tag effects、63 actor effects、84 catalog sources、81 referenced IDs、15 个 structural `NONE` 和全部输入 hashes。
2. 11/118/14/43 taxonomy 覆盖、20 条 corporate override、20 种 research scope、modifier scope 和 selector cardinality 通过。
3. 新闻事件只在五时点合同和新闻闭区间内，通过同 release、accepted、typed且点时有效的 stock-tag/exposure/relationship facts传播。
4. per-symbol entity binding、actor-effect prior、required-all/any/optional 和 event time 生效；catalog horizon 已审计保存，但 V1 明确使用 `RECOMPUTE_EACH_WORKFLOW_V1`，不声称跨 workflow expiry 已实现；G007 与 G065–G070 语义确定。
5. R019/R020 使用 event+per-stock 两级条件；R047/R056/R074 和全部 corporate overrides 不发生行业扩散。
6. market-technical/corporate/tag propagation 护栏生效，研究规则不产生固定模型分值。
7. `NewsTagImpactSnapshotV2` 同时通过 intrinsic/contextual verifier；effect 无 compatible accepted exposure时进入 effect/symbol级 REVIEW；input integrity损坏在构造前归 INPUT_INVALID且不生成 impact snapshot。

### Milestone C：versioned artifact/failure contract complete

1. V1/V2 concrete types、builders、readers、writers 和 contextual verifiers 全部独立，错误 schema/optional-field migration 被拒绝。
2. `INPUT_INVALID/NEWS_NOT_READY/RANKING_POOL_INSUFFICIENT/RANKING_INVALID/TOP50_READY` 的 state、typed stage/context、nested failure和 exact files一致。
3. 独立 V2 schemas与ranking/impact snapshots绑定五时点、provider/query occurrences、issuer/entity/event、review/rating、tag/actor catalogs和typed exposures。
4. 六件套、五个 artifact keys、19 个 input keys和每个 failure state exact file matrix通过；完整测试、compileall、成功/失败 probe和安全检查通过。
5. Spec 的统一目录采用 immutable `inputs/` 与 exact `derived/`，eligibility 权威格式只有 JSON。

### 仍未完成

- 新闻 H18 增量收益仍未验证，paper qualification 未达成，live authorization 不存在。
- 人工 Top15、AI Top5、持仓、监控、订单和实盘不在本计划实施范围。
