# PulseTrade 项目交接

**交接日期：** 2026-08-17  
**适用对象：** 下一个 Codex 聊天框  
**本记录依据：** 活动 manifest 的观测时间 `2026-08-16T09:51:42+00:00` 及其指向的不可变 release。

## 1. 项目是做什么的

PulseTrade（仓库中的部分目录仍使用 PulseStock 命名）维护一个面向模型的美股资料目录。当前资料场景是 **Binance Stocks 可用的美国上市经营性公司证券**：先以 Binance 的可用性和交易约束为边界，再结合 Nasdaq 的证券/公司身份信息、不可变 SEC CIK 快照和项目分类法，生成股票池、双语名称、一级/二级行业标签，以及股票到行业/主题/价值链节点的关联网络。

本次交接只覆盖这一轮已经发布的数据目录工作；它不是交易建议，也不表示已经接入账户或可以自动下单。

## 2. 本轮硬范围

本轮**只授权并完成**以下四类工作：

1. 获取并整理当前可用的 Binance 美股信息；
2. 为股票提供中英文公司名及其来源、状态、置信度；
3. 提供中英文一级（sector）和二级（industry）行业标签；
4. 生成并审计股票与行业、主题、价值链本体节点之间的关联网络。

新闻、预测、交易、定时任务、UI、数据管道等均不属于本轮范围。

## 3. 当前已完成的数据

以下数字来自活动 manifest，不要用顶层兼容导出重新推算：

| 数据项 | 数量/状态 |
| --- | ---: |
| 股票池（唯一股票） | **3,394** |
| 中英文名称记录 | **3,394** |
| 名称状态 `binance_official` | **1** |
| 名称状态 `public_verified` | **657** |
| 名称状态 `candidate_translation` | **2,736** |
| 标签 `accepted` | **1,775** |
| 标签 `candidate` | **1,595** |
| 标签 `pending` | **24** |
| 复核队列 | **1,621** |
| 股票—标签/本体关联边 | **11,005** |

### 状态语义（必须保留）

- `candidate_translation` 是可追溯的机器翻译候选，不是已经验证的发行人正式中文名；不得把它展示成官方名称。
- `accepted` 表示存在直接且不冲突的映射，或有合资格的 SEC 发行人覆盖依据。
- `candidate` 表示可作为假设使用，但来源泛化、父级冲突或分类法缺少准确子类型，必须复核。
- `pending` 表示当前没有可辩护的二级映射，必须复核；不得静默猜一个行业。
- 标签行上的 `NeedsReview=true` 仍可保留在模型上下文，但不能当作已确认的发行人事实。

## 4. 权威入口、release 和关键文件

### 唯一活动入口

活动 manifest：

`D:\PulseTrade\data\stocks\binance_us_stock_manifest.json`

模型必须读取 manifest 的 `canonical_artifacts`，再按项目根目录解析其中的相对路径。**不要把 `data\stocks\` 顶层固定名称的 Parquet/CSV 当作权威入口**；它们只是 legacy/compatibility convenience exports。

活动 release ID：

`22eb44fcf0567a37b125cb1a04946d813cf3d78fbace197a40cd904ad79fe5c9`

活动 release 目录：

`D:\PulseTrade\data\stocks\releases\22eb44fcf0567a37b125cb1a04946d813cf3d78fbace197a40cd904ad79fe5c9`

### manifest 指向的 canonical artifacts

| 用途 | 绝对路径 |
| --- | --- |
| 股票池 | `D:\PulseTrade\data\stocks\releases\22eb44fcf0567a37b125cb1a04946d813cf3d78fbace197a40cd904ad79fe5c9\binance_us_stock_pool.parquet` |
| 股票标签 | `D:\PulseTrade\data\stocks\releases\22eb44fcf0567a37b125cb1a04946d813cf3d78fbace197a40cd904ad79fe5c9\binance_us_stock_tags.parquet` |
| 股票节点 | `D:\PulseTrade\data\stocks\releases\22eb44fcf0567a37b125cb1a04946d813cf3d78fbace197a40cd904ad79fe5c9\binance_us_stock_nodes.parquet` |
| 股票—标签关联边 | `D:\PulseTrade\data\stocks\releases\22eb44fcf0567a37b125cb1a04946d813cf3d78fbace197a40cd904ad79fe5c9\binance_us_stock_tag_edges.parquet` |
| 本体节点 | `D:\PulseTrade\data\stocks\releases\22eb44fcf0567a37b125cb1a04946d813cf3d78fbace197a40cd904ad79fe5c9\tag_ontology_nodes.parquet` |
| 本体关联边 | `D:\PulseTrade\data\stocks\releases\22eb44fcf0567a37b125cb1a04946d813cf3d78fbace197a40cd904ad79fe5c9\tag_ontology_edges.parquet` |
| 排除清单 | `D:\PulseTrade\data\stocks\releases\22eb44fcf0567a37b125cb1a04946d813cf3d78fbace197a40cd904ad79fe5c9\binance_us_stock_exclusions.parquet` |
| 复核队列 | `D:\PulseTrade\data\stocks\releases\22eb44fcf0567a37b125cb1a04946d813cf3d78fbace197a40cd904ad79fe5c9\binance_us_stock_review_queue.parquet` |

### 名称与来源快照

- canonical 名称快照：`D:\PulseTrade\data\research\public\company_names_zh\snapshots\0ef902e8751c1ceef7a6ea4bb4e7e287739db6e063752ab01e3b21472054bd30.parquet`
- manifest 中的名称快照 SHA-256：`0ef902e8751c1ceef7a6ea4bb4e7e287739db6e063752ab01e3b21472054bd30`
- 不可变 SEC 快照：`D:\PulseTrade\data\research\public\sec\ticker_map\history\2026-07-27.json.gz`
- SEC canonical JSON SHA-256：`07c03c02571ce3ba264abe5a8a22f8077e81a6496156999f3e2530acc1c96e20`
- SEC 压缩原始文件 SHA-256：`865dec0c8fabcc010b86ecb8572127d0f2d7bf09a14334fb2f2de23bd73ef56c`

SEC 的日期路径、官方 URI、观测时间、canonical JSON hash 和压缩文件 hash 都属于 release provenance；不要改用 `latest.json.gz` 取代上述不可变快照。

### 设计、说明和验收资料

- 项目总说明：`D:\PulseTrade\README.md`
- 股票目录说明（字段、来源和状态契约）：`D:\PulseTrade\data\stocks\README.md`
- 设计文档：`D:\PulseTrade\docs\superpowers\specs\2026-08-16-bilingual-stock-labels-design.md`
- 实施计划：`D:\PulseTrade\docs\superpowers\plans\2026-08-16-bilingual-stock-labels.md`
- 执行进度：`D:\PulseTrade\.superpowers\sdd\2026-08-16-bilingual-stock-labels\progress.md`
- 最终复核报告：`D:\PulseTrade\.superpowers\sdd\2026-08-16-bilingual-stock-labels\final-rereview-round-3.md`

## 5. 已遇到并解决的问题

| 问题 | 已解决的规则/结果 |
| --- | --- |
| 严格 CIK 匹配 | 非空来源 CIK 必须与股票池 CIK 一致；冲突来源不得提升为已验证名称。 |
| 重复 CIK 的当前实体选择 | 对同一 CIK 的重复 Wikidata 实体去重；仅在按大小写、标点和尾部法律后缀归一化后恰好有一个与 SEC `IssuerName` 兼容的当前实体时标为 `public_verified`。原始候选优先于旧 canonical 行。 |
| 状态枚举不一致 | 名称固定为 `binance_official`、`public_verified`、`candidate_translation`；标签固定为 `accepted`、`candidate`、`pending`。 |
| 空关联边的双语 schema 丢失 | 即使关联边为空，也保留 `TargetLabelEN` 与 `TargetLabelCN` 字段。实际关联目标按 canonical ontology node 代码连接。 |
| 发布中途留下半成品 | 采用 manifest-last 原子发布：先准备并校验 release，最后才切换活动 manifest；失败时保留上一份完整活动版本。 |
| SEC 来源不可复现 | 固定使用日期化、不可变 SEC 快照，并把官方 URI、观测时间、canonical/raw 双 hash 纳入 provenance 和 release identity。 |
| 原始 HTTP 无法审计或恢复 | 外部响应先落原始 HTTP envelope、请求/状态/hash 索引和缓存，再进入物料化；失败时不把部分结果发布成完整目录。 |
| ADS-only 来源语义不清 | 保留 ADS-only 的来源边界，只能按其证据等级进入候选/审计流程，不能越级成为已验证身份或替代 SEC/公开身份依据。 |
| 离线恢复误读旧文件 | 离线 resume 先读取 manifest 选中的 hash-named canonical name snapshot，校验 hash 和 schema；顶层旧 Parquet 只能作较低优先级兼容输入。 |
| 发布后残留不可预测 | 发布后清理采用确定性规则，避免旧 release/临时文件改变下一次恢复或校验结果。 |
| 中文名称和标签双语不一致 | 中文名只用于展示/模型上下文，不参与行业推断；行业、主题、价值链标签按 canonical code 连接，并在 stock/tag/edge schema 中提供 EN/CN 对。pending 使用明确的未分类展示值，不伪造 ontology code。 |

## 6. 最后验收

- 独立只读复核结论：**Approved**。
- 全项目测试：**164/164 通过**。
- 主进程数据不变量：**48/48 通过**，覆盖发布、hash、provenance、双语名称、标签、关联边、pending 分类等检查。
- 最后一次短暂失败只发生在验收脚本，而不是成品：脚本使用了旧版 manifest 字段假设；PowerShell 把中文常量编码成了问号；关联边检查错误地把目标连接到 `stock_nodes`，而应连接到 `ontology_nodes`。修正验收脚本/运行方式后全部通过，**成品无需修改**。

## 7. 发生过的流程问题与已写入的规则

曾经出现过用户范围被过度扩张、简单数据任务没有显式路由到 Luna 的流程问题。现已在：

`D:\PulseTrade\AGENTS.md`

磁盘上的 `AGENTS.md` 已保存并固定以下要求：

- Hard Scope Boundary：用户明确的范围是硬授权边界；
- Luna Delegation Rule：只有用户授权创建子进程后，边界明确的执行任务才默认显式使用 `luna-worker`；
- code-review-graph first：探索代码前先使用 code-review-graph；

此外，当前会话/项目注入指令还要求 Task Scaling 和 Long-Running Task Stop-Loss：长任务先做端到端探针、建立上限、有进度和可恢复证据，超时或无实质进展就停止。下一聊天框应以当时加载的完整 AGENTS 指令为准，不要假定本段交接文档替代它。

## 8. 下一个聊天框的启动指令

请按以下顺序启动，不要先扩展功能：

1. 先读 `D:\PulseTrade\AGENTS.md` 和本交接文档；
2. 再读 `D:\PulseTrade\data\stocks\binance_us_stock_manifest.json`，由 `canonical_artifacts` 解析活动 release；
3. 严格遵守本轮窄范围，只处理用户明确授权的交付物；
4. 需要探索代码时，先使用 code-review-graph，再考虑 Grep/Glob/Read；
5. 只有用户明确授权创建子进程后才创建；获准后，边界明确的常规执行任务在 brief 中显式指定 `agent_type: luna-worker`，并写明所属文件、允许输出、禁止扩展和验证要求。

## 9. 未完成、未授权事项

以下事项**本轮没有实施，也没有获得授权**，不要从本交接文档推断为下一步自动任务：

- 新闻每日自动化；
- 预测模型或预测数据管道；
- 财报/基本面自动采集管道；
- 币安实盘交易、自动下单、撤单或持仓管理；
- 新增 API、账号、凭证或密钥接入；
- 定时调度、生产部署、UI 或其他外围系统；
- 任何超出“可用美股信息 + 双语名称 + 双语一级/二级标签 + 关联网络”的功能。
