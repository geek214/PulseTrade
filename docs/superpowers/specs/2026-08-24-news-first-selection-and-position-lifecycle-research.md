# PulseTrade 新闻优先选股与持仓生命周期深入调研

## 文档状态

- 日期：2026-08-24
- 类型：外部研究、项目现状对照与边界决策
- 目标：回答“实时新闻 → 模型 Top50 → 人工 Top15 → AI Top5 → 空仓/持仓处理 → 实时监测”应如何设计，且适配 PulseTrade 当前能力
- 本次产物：研究结论、目标边界、整改设计和后续实施计划
- 本次未执行：代码、配置、数据刷新、训练、来源评级发布、账户连接、下单、部署和实盘

## 一、调研方法与证据范围

本轮使用 Exa，围绕 5 个工作流运行 15 次定向检索，每次审阅 8 个结果，累计审阅 120 个搜索结果；随后深读 16 个高信号的一手或机构来源。五个工作流是：

1. 大型量化机构公开披露的研究到交易流程；
2. 机器可读新闻的实体、事件、相关性、新颖度和时间结构；
3. 新闻条件化候选池与模型排名；
4. 持仓替换、换手、交易成本和 no-trade region；
5. 自动化交易的监控、对账、预交易控制和故障治理。

筛选优先级为监管机构、机构官方方法、学术论文，再到行业数据商。供应商业绩宣传只用于识别流程字段，不用于证明 PulseTrade 能取得相同收益。

## 二、最重要的结论

### 2.1 大型量化机构没有公开证明“先用新闻挑出可买股票”是统一标准

AQR 公开描述的系统化股票方法是在广泛可投资股票范围内，综合盈利、动量、质量、风险、投资者情绪和自有信号，并通过组合构建控制非目标暴露。Two Sigma 公开的链路是数据获取与整理、信号建模、组合构建和执行。Man AHL 强调持续监控、alpha 衰减和执行成本。

因此，不能把 PulseTrade 的流程写成“大型机构都这么做”。更准确的判断是：

- 机构共识是数据先治理、信号再组合、执行单独优化、上线后持续监控；
- 新闻通常是一类结构化信号、风险事件或组合监控输入，不是所有机构唯一的第一层；
- `新闻 → 模型 → 人工 → AI` 是 PulseTrade 的自定义人机混合流程，需要作为独立实验验证。

### 2.2 “新闻优先”应定义为新闻资格门，而不是“有正面标题才允许进入”

机构级新闻数据不会只输出正负情绪。LSEG 和 RavenPack 都把实体、事件类型、相关性、新颖度、发布时间、来源和传播属性拆开。NBER 研究显示，多数高相关的新信息会快速引起价格跳跃，但大量价格跳跃没有可识别的公开新闻。这意味着：

- 只保留“有新闻”的股票会遗漏没有可识别新闻但仍有有效量化信号的股票；
- 用正负标题作硬过滤会混淆主体、引用、否定句、转载和已经被定价的旧闻；
- 每天要求新闻事件股票恰好不少于 50 只，没有统计保证。

本方案把“新闻优先”固定为：对现有 canonical 股票范围先完成同一截止时点的新闻扫描，再将每只股票归入新闻资格状态；模型只能对资格通过的股票排名。

| 状态 | 含义 | 能否进入模型候选池 |
| --- | --- | --- |
| `PASS_CATALYST` | 有直接相关、新颖、可回查的非负面重大事件 | 可以 |
| `PASS_CLEAR` | 查询完整，未发现确认的重大负面事件；不等于有正面 alpha | 可以 |
| `REVIEW_REQUIRED` | 事件相关性、方向或来源不足，必须人工确认 | 默认不进入，完成确认后再决定 |
| `EXCLUDE_EVENT_RISK` | 已确认的破产、重大监管/诉讼、欺诈、严重指引恶化等风险 | 不可以 |
| `DATA_INVALID` | 查询失败、覆盖不足、数据陈旧或时点不合法 | 不可以，整批失败关闭 |

这仍然是新闻先于模型：每只股票先经过新闻扫描和资格判断；但它不会虚构“没有新闻就是坏股票”或“正面标题就是买入理由”。

### 2.3 Top50 必须是条件化模型排名，不允许不足 50 时静默补数

```text
canonical universe
  → 新闻查询完整性与点时检查
  → PASS_CATALYST + PASS_CLEAR
  → 冻结候选池
  → 现有模型在候选池内排名
  → 恰好 Top50
```

如果通过集合少于 50，只能输出 `NEWS_POOL_INSUFFICIENT`。禁止从 `REVIEW_REQUIRED`、`DATA_INVALID` 或确认风险股票中补足 50。

### 2.4 Top50、Top15、Top5 是三种不同责任

- 模型 Top50：在冻结的新闻合格候选池内，按冻结模型分排序；保留原始分和条件化名次。
- 人工 Top15：审阅全部 50 只，负责业务判断、证据核验、组合可解释性和拒绝原因。
- AI Top5：只能从冻结 Top15 中选 5，只能使用冻结审查包；负责比较、组合角色、风险和失效条件。

AI 不能重新抓取资料、扩展候选、改模型分、替代账户真相或发出真实订单。

### 2.5 Top5 推荐名单不等于同时持有 5 个仓位

项目当前 `config.yaml` 是：

- `project.execution_enabled=false`；
- `execution.mode=paper`；
- `execution.max_positions=3`。

因此本方案固定当前边界：AI 输出排名 Top5，但当前组合计划最多使用前 3 个作为目标仓位，#4–#5 是替补/挑战者。把最大同时持仓从 3 改为 5 是组合风险和配置变更，必须由用户另行明确授权，并在 paper 验证后执行，不能由文档自动改变。

### 2.6 持仓替换不能按“新榜单排名更高”机械执行

交易成本研究和多期组合优化都支持 no-trade region：小幅信号变化不足以覆盖交易成本时，最优行为可能是不交易。MSCI 的指数方法也使用缓冲区管理成分迁移；AQR 强调再平衡频率、容忍带、趋势和成本需要共同考虑。

PulseTrade 的替换决策应先区分：

1. 强制退出：止损/风险预算触发、确认的投资逻辑失效、证券不可交易；
2. 风险降级：重大事件或组合集中度恶化，需要减少而不一定立即换入；
3. 主动替换：挑战者相对现有持仓的预期优势，扣除双边交易成本、滑点和不确定性缓冲后仍显著为正；
4. 保持：差异落在 no-trade band 内。

Top5 榜单变化只会触发复核，不会直接触发订单。

### 2.7 “实时监测”必须拆成不同时间尺度

| 层级 | 触发/频率 | 目的 |
| --- | --- | --- |
| 数据与状态 | 每轮任务开始、成交回报后、连接异常时 | 新鲜度、完整性、账户/ledger 对账；不一致立即停止建议执行 |
| 新闻事件 | 新文章/新事件到达时 | 实体、事件、新颖度和风险复核；只触发 review |
| 价格与风险 | 市场开放期间按行情能力轮询 | 止损、波动、集中度、流动性和异常价格 |
| 模型排名 | 固定日频截止时点 | 保持点时一致，避免盘中噪音使模型名次不断跳变 |
| 人工/AI组合决策 | 日频或重大事件触发 | 生成保持、减仓、替换或候补建议 |

## 三、PulseTrade 当前能力核验

### 3.1 已经具备，必须复用

| 能力 | 当前事实 | 方案中的角色 |
| --- | --- | --- |
| canonical 股票范围 | manifest/canonical artifacts 已存在 | 新闻扫描和模型排名的唯一初始范围 |
| 新闻原始归档 | `research_archive.py` 保存 published/ingested 时间和 related symbols | 原始新闻输入 |
| 新闻治理核心 | `source_rating_archive_catalog.py` 已有 publisher 归一化、稳定 ID、全局文章身份与去重 | 唯一文章/来源身份核心 |
| 来源证据 | `source_rating_archive_provider.py` 基于已去重统计提供覆盖/传播代理和陈旧度 | 来源研究证据 |
| 来源评级服务 | `SourceRatingService` 只读 final snapshot | 决策层唯一评级入口 |
| 模型/排名 | 现有 H18/排名管线 | 新闻合格池内的 Top50 |
| 风险计划 | ATR、止损/目标、相关性重排 | 空仓计划和持仓复核上下文 |
| paper 执行底座 | `ExecutionIntent`、`ExecutionLedger`、`AutomatedExecutionEngine` | 未来 paper 意图与幂等日志 |
| 前瞻验证 | research manifest、forward validation、promotion gate | 证明工程与策略是否有效 |

### 3.2 当前不具备或不能视为已完成

1. 本地新闻归档不是当前实时快照；此前核验的最新文章时间为 2026-07-28，相对本次日期已陈旧。
2. 当前没有“对整个 canonical 范围先做新闻资格、再条件化模型 Top50”的正式管线。
3. 标题短语 overlay 不等于机构级事件理解，不能继续担当正式硬否决。
4. 来源评级目前没有已发布 final；preliminary 不能进入正式决策。
5. 当前没有严格的人工 50 行全覆盖→恰好 Top15 合同。
6. 当前没有独立的 AI Top5 决策合同。
7. `AutomatedExecutionEngine.submit()` 接受调用方传入的 `current_positions` 数字；未发现账户持仓读取和 broker/ledger 对账闭环。
8. 当前最大仓位数是 3，不是 5。
9. 当前执行被项目总开关禁用，模式为 paper；不存在本次授权下的实盘路径。

## 四、适合当前项目的完整目标流程

```text
离线治理
  canonical 股票范围 / 模型版本 / 来源评级 final（可缺失但显式）

每日决策
  输入预检
    → 全范围实时新闻获取与查询状态
    → 复用 catalog 做文章身份、全局去重和 publisher 映射
    → 实体/事件/相关性/新颖度/来源状态
    → 新闻资格池冻结
    → 现有模型在资格池内生成 Top50
    → 人工审完 50，选择 Top15
    → AI 只从 Top15 选 Top5（前三主选，后两替补）
    → 读取组合状态
         ├─ EMPTY：生成最多 3 仓的 paper 买入计划
         └─ HOLDING：现有持仓 vs Top5 挑战者，输出 KEEP/REDUCE/REPLACE/EXIT
    → 用户确认/paper 执行边界
    → 事件、价格、风险、状态监测
    → 前瞻结算与复盘
```

## 五、持仓决策合同

### 5.1 空仓

只有同时满足以下条件，才能生成买入计划：

- 新闻扫描完整且不过期；
- 新闻资格池不少于 50；
- Top50、人工 Top15、AI Top5 均已冻结；
- 价格、风险和交易日数据有效；
- paper ledger 与传入持仓状态一致；
- 最多选择 AI Top5 的前 3 只，符合现有 `max_positions=3`；
- 单票风险、组合相关性、资金和订单参数通过预交易检查。

输出只是 `PROPOSE_BUY`/paper intent，不是实盘订单。

### 5.2 有持仓

每个现有持仓都必须重新进入同一信息快照，但不要求仍在新 Top5 才能保留。决策优先级：

1. `HALT_REVIEW`：账户/ledger/订单状态不一致、数据陈旧、行情异常；
2. `EXIT_RISK`：止损或已确认逻辑失效；
3. `REDUCE_RISK`：组合风险、事件风险或流动性恶化；
4. `REPLACE`：挑战者的成本后优势超过预先冻结缓冲，并改善或不恶化组合风险；
5. `KEEP`：优势不足、成本过高或仍在 no-trade band；
6. `WATCH`：证据矛盾，需要下一次数据/人工确认。

主动替换至少记录：现有持仓、挑战者、两者模型分、新闻状态、风险、双边成本估计、优势缓冲、冷却期、决定理由和失效条件。

```text
replace_edge = challenger_expected_edge
             - incumbent_expected_edge
             - exit_cost
             - entry_cost
             - uncertainty_buffer

REPLACE only if:
  replace_edge > frozen_replace_threshold
  and portfolio_risk_not_worse
  and no_data_or_account_mismatch
  and cooldown_satisfied
```

本调研不替项目填写具体阈值。阈值必须通过历史成本压力和前瞻 paper 样本确定。

## 六、硬边界

### 6.1 本轮已授权并完成

- 使用 Exa 做深入调研；
- 只读核验项目现有模块与配置；
- 定义新闻优先、Top50→Top15→Top5、空仓/持仓和监测边界；
- 写研究、设计和实施计划文档。

### 6.2 本轮明确排除

- 不刷新或抓取实时新闻；
- 不修改当前股票池；
- 不训练或替换模型；
- 不发布 preliminary 来源评级；
- 不把标题 overlay 提升为正式事件模型；
- 不连接账户、读取凭证或新增 broker 集成；
- 不改变 `max_positions=3`；
- 不生成真实订单，不启用 execution/live，不部署；
- 不声称该策略已通过收益验证。

### 6.3 后续必须单独授权

1. 实施新闻资格管线和决策合同；
2. 刷新真实新闻数据或购买外部数据；
3. 读取账户和实现持仓/订单对账；
4. 将最大同时持仓从 3 改为 5；
5. 自动或实盘执行；
6. 训练新闻模型或把新闻加入现有模型特征。

## 七、验证要求

### 7.1 工程正确性

- 同一 cutoff、输入 hash、规则版本产生相同资格池和 Top50；
- 每只 canonical 股票都有明确查询状态，未查询不能伪装为无新闻；
- published/ingested 双时点均不晚于决策 cutoff；
- 全局文章身份只复用现有 catalog；
- 资格池不足 50 时失败关闭；
- 人工恰好选 15，AI恰好选 5，且集合关系可验证；
- 账户/ledger 不一致时禁止产生可执行意图；
- Top5 名单与 max positions 分开校验。

### 7.2 策略有效性

必须分别比较：原 canonical 模型 Top50、新闻资格后模型 Top50、人工 Top15、AI Top5、实际最多3仓的组合、无替换缓冲与 no-trade band、含新闻与隐藏新闻的配对实验。

结论必须使用时间顺序样本外与前瞻 paper 结果，并扣除交易成本。工程完成不能写成策略有效，paper 合格也不能写成实盘授权。

## 八、主要来源

### 大型量化机构公开流程

- [AQR Systematic Equity](https://www.aqr.com/Learning-Center/Systematic-Equities)：广泛股票范围、多类可测特征、组合构建和持续研究。
- [Two Sigma About Us](https://www.twosigma.com/about-us/)：数据获取与准备、建模、组合构建、执行的完整链路。
- [Two Sigma Treating Data as Code](https://www.twosigma.com/articles/treating-data-as-code-at-two-sigma/)：版本控制、质量检查、数据 lineage、可重放和异常监控。
- [Man Group systematic conviction](https://www.man.com/insights/conviction-the-systematic-hunt)：持续监控、alpha 衰减、gross-to-net 与智能执行。

### 新闻结构与信号限制

- [LSEG Machine Readable News](https://www.lseg.com/en/data-analytics/financial-news-service/machine-readable-news)：实时/历史新闻、实体、相关性、新颖度、情绪和事件用途。
- [RavenPack News Analytics](https://www.ravenpack.com/products/edge/data/news-analytics)：实体、事件、相关性、新颖度、时间和传播属性。
- [NBER: So Many Jumps, So Few News](https://www.nber.org/system/files/working_papers/w32746/w32746.pdf)：相关新信息通常很快进入价格，但大量价格跳跃没有可识别公开新闻。

### 候选池、组合构建和替换

- [MSCI Building Single-Factor Portfolios](https://www.msci.com/research-and-insights/paper/building-single-factor-portfolios)：候选范围、选择宽度、集中度和可投资性相互影响。
- [MSCI Global Investable Market Indexes Methodology](https://www.msci.com/eqb/methodology/meth_docs/MSCI_GIMIMethodology_May2026.pdf)：先定义范围和可投资性筛选，并用 buffer zones 管理迁移。
- [AQR Portfolio Rebalancing](https://www.aqr.com/-/media/AQR/Documents/Insights/White-Papers/Portfolio-Rebalancing-Part-1-Strategic-Asset-Allocation.pdf)：再平衡的风险、收益、成本、频率与容忍带。
- [DeMiguel, Mei, Nogales: Multiperiod Portfolio Optimization](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=2295345)：交易成本下的 no-trade region 和状态相关再平衡边界。

### 自动化交易治理

- [FINRA Regulatory Notice 15-09](https://www.finra.org/rules-guidance/notices/15-09)：算法开发、测试、上线后监控、告警、对账和故障响应。
- [SEC Rule 15c3-5 FAQ](https://www.sec.gov/rules-regulations/staff-guidance/trading-markets-frequently-asked-questions/divisionsmarketregfaq-0)：预设资金/信用、价格/数量、重复订单和即时成交报告控制。
- [SEC Knight Capital Order](https://www.sec.gov/files/litigation/admin/2013/34-70694.pdf)：自动化错误在缺少控制时可快速放大，说明 fail-closed 和 kill switch 的必要性。

## 最终判断

最适合 PulseTrade 当前情况的版本，不是“看到好新闻就买”，也不是“每天榜单一变就换仓”，而是：先对整个既有股票范围完成可审计的新闻资格判断，再让现有模型在合格池内产生 Top50；人工从 50 选 15，AI 从 15 选 5；Top5 中当前最多 3 只进入 paper 目标仓位，其余作为挑战者；有持仓时使用成本后优势和 no-trade band 决定保持或替换；任何实时事件只触发复核，账户、数据或状态不一致立即失败关闭。
