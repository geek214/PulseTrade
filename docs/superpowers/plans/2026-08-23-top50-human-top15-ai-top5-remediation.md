# PulseTrade「模型 Top50 → 人工 Top15 → AI Top5」整改实施计划

> 2026-08-24 状态：本计划已被 `docs/superpowers/plans/2026-08-24-complete-research-workflow.md` 整合取代。实施应使用新计划；特别是新闻文章 identity/全局去重必须扩展现有 `source_rating_archive_catalog.py`，而不是在 `news_evidence.py` 中重复实现。

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` or `superpowers:executing-plans` to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. 本计划不自动授权子代理；只有用户明确要求开始实施并允许委派后，模型路由矩阵才生效。

**Goal:** 在不重建股票池、不重训模型、不接入实盘的前提下，把现有模型 Top50、人工 Top15 和 AI Top5 变成可冻结、可回放、可配对评估、可分别归因的研究流程。

**Architecture:** 保留现有 18 日 LightGBM 排名、新闻归档/来源评级基础和历史组合引擎，新建严格的人机决策合同、只读新闻证据适配层与不可变决策账本。模型先冻结原始 Top50，新闻只为人工/AI提供点时证据；AI 不通过项目内 API 自动调用，而是读取冻结审查包、由用户要求的 AI 助手完成选择，再将结构化决定导回本地验证。

**Tech Stack:** Python 3.10-3.12、pandas、NumPy、JSON/CSV/YAML、hashlib、pytest、Streamlit、现有 LightGBM 模型工件、现有组合回测与研究清单模块。

**Spec:** `docs/superpowers/specs/2026-08-23-top50-human-top15-ai-top5-remediation-design.md`

## Global Constraints

- 固定流程为 `模型 Top50 → 冻结新闻证据包 → 人工恰好 Top15 → AI 只能从 Top15 中选择恰好 Top5`。
- 继续使用 `data/stocks/binance_us_stock_manifest.json -> canonical_artifacts`，不重建或扩展股票池。
- 继续使用当前 IVV Top400 与权威目录交集的 397 只研究范围。
- 继续使用冻结的 18 个交易日 LightGBM 模型；不训练、调参、挖新特征或引入新模型家族。
- 信号只使用截止 T 日收盘可知的信息，最早在下一有效交易日开盘成交。
- 主成本为 40 bps 往返，保留 20/70 bps 压力情景。
- `EXIT_H18` 与 `EXIT_ATR` 是两个独立实验口径，交易、NAV、成本和门槛不得混合。
- 主实验仓位固定为 `EQUAL_WEIGHT`；风险预算或优化权重只能作为新实验版本，不能覆盖主结果。
- 事件规则固定为 `TAG_AND_LIMIT`：不自动删除财报期股票，但同一 Top5 中最多 2 只处于冻结的事件窗口。
- 正式 Top50 使用 `with_overlays=False` 的原始模型排名；现有标题 `news_score/news_veto` 只保留为诊断，不作为正式排序或硬否决。
- 复用现有 ResearchArchiveCollector 和 SourceRatingService；不新建采集器、不读取 preliminary 来源评级、不自动发布 final。
- 新闻文章必须同时满足 `published_at_utc <= cutoff` 和 `ingested_at_utc <= cutoff`；Top50 50 只必须区分无新闻、采集失败和数据过期。
- 当前相关性重排继续作为确定性对照，不能直接重命名为 AI。
- 历史回填的人工或 AI 决定不得计入前瞻资格样本。
- 保持 `project.execution_enabled=false`、`execution.live_enabled=false`；所有工件包含 `research_only=true` 和 `live_execution_authorized=false`。
- 不接券商、账户、凭证、订单、资金、调度、部署、发布或实盘。
- 项目根目录不是 Git 工作树。不得初始化 Git；使用 `.superpowers/sdd/2026-08-23-top50-human-top15-ai-top5-remediation/` 保存阶段检查点，不执行提交。
- 所有代码任务在实施时先完成范围内测试清单和失败证明，再一次性完成该任务修复，最后做聚焦验收；不得用同一已结算样本反复优化提示词或参数。

## 允许交付物与排除项

### 允许交付物

1. 人工 Top15 与 AI Top5 的结构化决策合同和严格校验器。
2. Top50、人类决策、AI 决策、约束及结果的不可变本地账本。
3. 本地 CLI/Streamlit 审查流程；AI 决策采用文件导入，不新增外部 API 或凭证。
4. A—H 实验臂、H18/ATR 分离回测、配对归因和随机对照分布。
5. 混合策略独立研究门槛、前瞻影子统计和审计报告。
6. 点时新闻证据包、来源 final/unpublished 状态、实体相关、事件、新颖度、去重和新闻消融验证。
7. 聚焦测试、端到端探针、README 和独立最终验收。

### 排除项

- 不改变模型训练、特征、股票池、目录、实时行情源或当前历史基线包。
- 不把 AI 选择直接连接到自动执行引擎；本阶段输出只到研究交易计划。
- 不再造新闻采集器、不抓取付费正文、不补造新闻证据；输入资料必须由冻结审查包明确列出。
- 不自动发布已有 125 个 preliminary 来源评级，不安装 FinBERT，不训练新闻收益模型，不把新闻加入 LightGBM 特征。
- 不追求提示词最优、最优权重或最优退出参数。
- 不将这项整改包装成策略已经盈利、已经战胜 SPY、已经模拟盘合格或可以实盘。

## 需要整改的地方与对应任务

| 当前缺口 | 风险 | 整改任务 |
|---|---|---|
| 人工选择只保存入选代码，没有完整排除理由与时点 | 无法排除事后偏差，不能计算人工增量 | Task 1 |
| 当前相关性重排被误当作最终 AI | AI 职责不清，无法证明增量 | Task 2 |
| Top50/Top15/Top5 没有同一不可变身份 | 结果无法回放，版本可能串联 | Task 3 |
| CLI/UI 会从 5—15 只直接生成重排结果 | 未强制真实 50→15→5 流程 | Task 4 |
| 历史评估只有模型 Top50 和直接 Top5 | 不知道人工和 AI 分别增加还是损害价值 | Task 5 |
| H18 回测与 ATR 交易计划口径不一致 | 目标、退出和业绩解释错位 | Task 6 |
| 现有纸面门槛没有混合决策完整性检查 | 不完整或漂移的 AI 样本可能被计入资格 | Task 7 |
| 新闻归档、标题叠加和来源评级三段未闭环 | 新闻存在但无法形成可靠、可回放的人工/AI证据 | News Task N1—N3 |
| 当前标题短语可直接加分和 veto | 误归属、否定句、重复旧闻或低质量来源可能改变选择 | News Task N2—N3 |
| 新闻最新数据已过 72 小时，来源评级未发布 final | “无新闻”和“未采集/不可评级”被混淆 | News Task N1、N4 |
| 没有端到端失败关闭探针与独立审计 | 可能工程通过但研究结论无效 | Task 8 |

## 模型路由矩阵

仅在用户明确授权实施及委派后使用以下路由；主流程始终负责范围、接口、金融判断、来源权威和最终验收。

| Task | 工作类型 | 计划路由 | 理由 |
|---|---|---|---|
| 1. 人工 Top15 合同 | 标准数据合同与验证 | `gpt-5.6-terra`，reasoning `high` | 边界清楚，但涉及时间和集合完整性 |
| 2. AI Top5 合同 | 高歧义人机决策治理 | `gpt-5.6-sol`，reasoning `high` | 必须限制 AI 权限、证据和可复现性 |
| 3. 不可变决策账本 | 标准多文件/真实数据工作 | `gpt-5.6-terra`，reasoning `high` | 哈希、幂等写入和身份绑定需严谨 |
| 4. CLI 与 UI 接入 | 标准跨文件集成 | `gpt-5.6-terra`，reasoning `max` | 需协调解析、文件、状态和旧入口兼容 |
| 5. A—H 配对评估 | 复杂量化有效性 | `gpt-5.6-sol`，reasoning `xhigh` | 组合、随机对照、成本和归因相互影响 |
| 6. ATR 退出评估 | 复杂路径与保守成交语义 | `gpt-5.6-sol`，reasoning `xhigh` | 日线同时触发、跳空和价格路径有歧义 |
| 7. 门槛与前瞻统计 | 高风险研究判断 | `gpt-5.6-sol`，reasoning `high` | 错误资格判断会污染后续策略结论 |
| N1. 新闻点时目录与去重 | 标准真实数据/时间边界 | `gpt-5.6-terra`，reasoning `high` | 复用现成归档，边界明确但需防泄漏 |
| N2. 实体、事件与来源绑定 | 高歧义金融语义治理 | `gpt-5.6-sol`，reasoning `high` | 需区分主体、事件、独立来源和 publication 状态 |
| N3. 新闻证据接入人机流程 | 标准跨文件集成 | `gpt-5.6-terra`，reasoning `max` | 协调排名、账本、CLI/UI和AI包，不改模型 |
| N4. 新闻消融与晋级门槛 | 复杂量化有效性 | `gpt-5.6-sol`，reasoning `xhigh` | 需避免把相关性误判为新闻因果增量 |
| 8A. 文档与确定性探针 | 有界机械执行 | `luna-worker`，固定 `max` | 命令、哈希、计数和日志均已明确 |
| 8B. 最终独立审计 | 复杂独立判断 | `gpt-5.6-sol`，reasoning `xhigh` | 需区分工程完成、研究有效和资格状态 |

没有任务需要 `ultra`。简单检索、文件定位和计划维护由主流程直接完成；不因“有模型可用”而委派低价值工作。

## 文件结构

### 新建文件

- `pulsestock/hybrid_selection.py`：人工 Top15、AI Top5、原因码、集合与时点合同。
- `pulsestock/decision_ledger.py`：规范 JSON、SHA-256、实验身份和不可变阶段写入。
- `pulsestock/hybrid_evaluation.py`：A—H 实验臂、随机对照、H18 配对归因。
- `pulsestock/exit_policy_backtest.py`：独立 ATR 日线退出模拟器和保守冲突规则。
- `pulsestock/hybrid_promotion.py`：混合策略研究门槛和前瞻资格门槛。
- `pulsestock/news/news_evidence.py`：点时新闻读取、全局去重、实体相关、事件、新颖度和 final 来源评级绑定。
- `pulsestock/news/news_validation.py`：新闻数据质量、消融、事件分层和晋级诊断。
- `tests/test_hybrid_selection.py`：人工/AI 合同和越权失败测试。
- `tests/test_decision_ledger.py`：不可变、哈希、幂等、未来泄漏失败测试。
- `tests/test_hybrid_evaluation.py`：A—H 构造、随机种子、配对归因测试。
- `tests/test_exit_policy_backtest.py`：ATR、跳空、同时触发和 H18 兜底测试。
- `tests/test_hybrid_promotion.py`：完整性、增量和 6 月/90 快照门槛测试。
- `tests/test_news_evidence.py`：published/ingested 截止、去重、相关性、来源状态和硬否决降级测试。
- `tests/test_news_validation.py`：查询覆盖、新鲜度、新闻消融、事件分层和前瞻门槛测试。
- `.superpowers/sdd/2026-08-23-top50-human-top15-ai-top5-remediation/progress.md`：阶段、路由、测试、探针和停止条件。
- `.superpowers/sdd/2026-08-23-top50-human-top15-ai-top5-remediation/final-audit.md`：独立最终结论。

### 修改文件

- `pulsestock/cli.py`：新增 `hybrid-review` 子命令组，不改变既有 `portfolio-evaluate-history` 语义。
- `pulsestock/ui.py`：把当前一次性相关性复核页拆成 Top50、人工 Top15、AI Top5 三阶段状态。
- `pulsestock/reporting.py`：写入审查包、决策摘要和 H18/ATR 分离报告。
- `pulsestock/forward_validation.py`：按 `experiment_id + cohort_id + arm_id + exit_policy` 聚合前瞻结果。
- `pulsestock/market_overlays.py`：只增加 legacy/diagnostic 标签和回归保护；不得改变旧命令的历史兼容结果。
- `config.yaml`：新增固定的 `hybrid_selection` 研究配置，不改已有模型和风险值。
- `tests/test_cli.py`：命令解析、失败关闭、无网络/无交易和输出身份测试。
- `tests/test_forward_validation.py`：混合实验臂去重、结算和资格计数测试。
- `tests/test_safety.py`：证明混合审查命令不触发订单或实盘开关。
- `README.md`：记录人工和 AI 文件工作流及研究限制。

**实际执行顺序：** `Task 1 → Task 2 → Task 3 → News Task N1 → N2 → N3 → Task 4 → Task 5 → Task 6 → Task 7 → News Task N4 → Task 8`。N1—N3 是 Task 4 的前置依赖，N4 在基础归因和门槛完成后执行。

---

### Task 1：建立人工 Top15 决策合同

**Routing:** `gpt-5.6-terra`，reasoning `high`。

**Ownership:**

- Create: `pulsestock/hybrid_selection.py`
- Create: `tests/test_hybrid_selection.py`
- 不修改 CLI、UI、回测、模型、配置和现有 `review.py`。

**Interfaces:**

```python
HUMAN_REASON_CODES: frozenset[str]

def build_human_review_packet(
    ranking: pd.DataFrame,
    *,
    signal_date: str,
    information_cutoff_utc: str,
    earliest_entry_utc: str,
    model_sha256: str,
    catalog_release_id: str,
) -> dict[str, Any]:
    """Return a canonical packet containing exactly the frozen Top50."""

def validate_human_top15(
    packet: Mapping[str, Any],
    decision: Mapping[str, Any],
) -> dict[str, Any]:
    """Return a normalized decision or raise ValueError fail-closed."""
```

- [ ] **Step 1：写出人工合同失败测试**

在 `tests/test_hybrid_selection.py` 创建四类测试：合法 50→15；14/16 只失败；Top50 外股票失败；决定晚于最早成交时间或证据发布时间晚于信息截止时间失败。核心测试形状：

```python
def test_human_top15_requires_exact_count_and_subset():
    packet = make_human_packet(50, cutoff="2026-08-21T20:00:00Z")
    decision = make_human_decision(packet, selected_count=15)
    normalized = validate_human_top15(packet, decision)
    assert len(normalized["selected_symbols"]) == 15
    assert set(normalized["selected_symbols"]) < set(packet["top50_symbols"])

    with pytest.raises(ValueError, match="exactly 15"):
        validate_human_top15(packet, make_human_decision(packet, selected_count=14))

    outside = make_human_decision(packet, selected_count=15)
    outside["rows"][0]["symbol"] = "OUTSIDE"
    with pytest.raises(ValueError, match="frozen Top50"):
        validate_human_top15(packet, outside)
```

- [ ] **Step 2：运行聚焦测试并确认 RED**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_hybrid_selection.py -q`

Expected: collection fails because `pulsestock.hybrid_selection` does not exist.

- [ ] **Step 3：实现 Top50 审查包规范化**

`build_human_review_packet` 必须按 `model_rank, Symbol` 稳定排序，只接受指定 `signal_date` 的 50 个有限模型分，规范大写代码，并复制人工所需但不重算的字段。实现必须包含以下硬检查：

```python
if len(current) != 50:
    raise ValueError("human review packet requires exactly 50 ranked symbols")
if current["Symbol"].duplicated().any():
    raise ValueError("Top50 symbols must be unique")
if set(current["model_rank"].astype(int)) != set(range(1, 51)):
    raise ValueError("Top50 model_rank must equal 1..50")
```

包中固定写入 `schema_version="pulsestock-human-review-v1"`、信息截止时间、最早允许成交时间、模型哈希、目录版本、50 只完整行和 `research_only=true`。

- [ ] **Step 4：实现人工决定校验**

对全部 50 只要求恰好一条 `include/exclude`，恰好 15 条 `include`，原因码属于固定集合，置信度为 1—5，执行者非空。关键逻辑：

```python
rows_by_symbol = {normalize_symbol(row["symbol"]): row for row in decision["rows"]}
if set(rows_by_symbol) != set(packet["top50_symbols"]):
    raise ValueError("human decision must cover the complete frozen Top50")
selected = sorted(symbol for symbol, row in rows_by_symbol.items() if row["decision"] == "include")
if len(selected) != 15:
    raise ValueError("human decision must include exactly 15 symbols")
if parse_utc(decision["decision_timestamp_utc"]) >= parse_utc(packet["earliest_entry_utc"]):
    raise ValueError("human decision timestamp is not before earliest entry")
```

对证据条目同时校验 `published_at_utc <= information_cutoff_utc`；无来源允许空数组，但 `MODEL_DISAGREEMENT`、`CATALYST_CONFIRMED`、`GUIDANCE_CHANGE`、`EVENT_RISK`、`ACCOUNTING_RISK` 和 `GOVERNANCE_RISK` 至少需要一个证据 URL。

- [ ] **Step 5：运行 Task 1 验收**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_hybrid_selection.py -q`

Expected: all Task 1 tests pass; existing `tests/test_risk.py` is not modified.

---

### Task 2：建立 AI Top5 合同与确定性对照

**Routing:** `gpt-5.6-sol`，reasoning `high`。

**Ownership:**

- Modify: `pulsestock/hybrid_selection.py`
- Modify: `tests/test_hybrid_selection.py`
- 只调用现有 `pulsestock.risk.greedy_correlation_rerank`；不修改其 0.12/60 日既有语义。
- 不新增 OpenAI、浏览器或其他外部 AI API 依赖。

**Interfaces:**

```python
def build_correlation_top5(
    top15: pd.DataFrame,
    prices: pd.DataFrame,
    *,
    lookback_days: int,
    penalty_weight: float,
) -> tuple[str, ...]:

def build_ai_review_packet(
    human_packet: Mapping[str, Any],
    human_decision: Mapping[str, Any],
    correlation_top5: Sequence[str],
    risk_snapshot: Mapping[str, Any],
) -> dict[str, Any]:

def validate_ai_top5(
    packet: Mapping[str, Any],
    decision: Mapping[str, Any],
) -> dict[str, Any]:
```

- [ ] **Step 1：增加 AI 越权与完整性测试**

```python
def test_ai_top5_is_exact_subset_with_two_alternates_and_full_disposition():
    packet = make_ai_packet()
    decision = make_ai_decision(packet, selected=5, alternates=2)
    normalized = validate_ai_top5(packet, decision)
    assert len(normalized["selected_top5"]) == 5
    assert len(normalized["alternates"]) == 2
    assert set(normalized["selected_top5"]) <= set(packet["human_top15"])
    assert {row["symbol"] for row in normalized["rows"]} == set(packet["human_top15"])

    decision["selected_top5"][0] = "OUTSIDE"
    with pytest.raises(ValueError, match="human Top15"):
        validate_ai_top5(packet, decision)
```

另加：AI 模型 ID 为空、提示词哈希不是 64 位小写十六进制、重复股票、5 只不足/超出、替补与正式选择重叠、资料超时、15 只没有全覆盖时均失败。
另加一个组合事件测试：当 3 只正式选择同时标记 `event_window=true` 时，以 `event concentration exceeds 2 of 5` 失败；标记本身不得自动删除股票。

- [ ] **Step 2：运行测试确认 RED**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_hybrid_selection.py -q`

Expected: new AI tests fail because interfaces are absent.

- [ ] **Step 3：实现相关性 Top5 对照**

调用现有函数并将结果固定为恰好 5 只：

```python
reranked = greedy_correlation_rerank(
    candidates=top15,
    prices=prices,
    top_n=5,
    lookback_days=lookback_days,
    penalty_weight=penalty_weight,
)
symbols = tuple(reranked.sort_values("review_rank")["Symbol"].tolist())
if len(symbols) != 5 or len(set(symbols)) != 5:
    raise ValueError("correlation comparator must produce exactly five unique symbols")
return symbols
```

- [ ] **Step 4：实现 AI 审查包与决定验证**

审查包只包含冻结 Top15、人工理由、Top50 原始模型字段、相关性对照、风险快照和允许的证据清单。决定必须记录：

```python
required_identity = {
    "ai_model_id",
    "reasoning_effort",
    "prompt_sha256",
    "tool_manifest",
    "decision_timestamp_utc",
    "selected_top5",
    "alternates",
    "rows",
    "uncertainties",
}
missing = sorted(required_identity.difference(decision))
if missing:
    raise ValueError("AI decision missing fields: " + ", ".join(missing))
```

所有 15 只必须有 `selected/rejected`、标准化理由、主要风险和失效条件；正式选择与替补只能来自 Top15。AI 的决定时间允许晚于市场信息截止，但其引用资料的 `published_at_utc` 必须不晚于截止时间；决定时间必须早于账本记录的最早允许成交时间。

- [ ] **Step 5：运行 Task 2 验收**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_hybrid_selection.py tests/test_risk.py -q`

Expected: all tests pass and current correlation rerank regression remains green.

---

### Task 3：建立不可变决策账本与实验身份

**Routing:** `gpt-5.6-terra`，reasoning `high`。

**Ownership:**

- Create: `pulsestock/decision_ledger.py`
- Create: `tests/test_decision_ledger.py`
- Modify: `config.yaml` only to add the `hybrid_selection` section.
- 不修改现有 `ResearchManifest` 身份算法，混合决策身份使用独立 schema。

**Interfaces:**

```python
@dataclass(frozen=True)
class DecisionLedgerPaths:
    root: Path
    decision_manifest: Path
    top50_snapshot_json: Path
    top50_snapshot_csv: Path
    human_top15_decision: Path
    ai_top5_decision: Path
    portfolio_constraints: Path
    trade_plan_h18: Path
    trade_plan_atr: Path
    realized_outcomes: Path

def canonical_json_bytes(payload: Mapping[str, Any]) -> bytes:
def canonical_payload_sha256(payload: Mapping[str, Any]) -> str:
def build_hybrid_experiment_id(identity: Mapping[str, Any]) -> str:
def resolve_ledger_paths(root: str | Path, experiment_id: str, signal_date: str) -> DecisionLedgerPaths:
def write_immutable_json(path: str | Path, payload: Mapping[str, Any]) -> Path:
def append_realized_outcomes(path: str | Path, rows: Sequence[Mapping[str, Any]]) -> Path:
```

- [ ] **Step 1：编写幂等与不可变测试**

```python
def test_immutable_json_allows_identical_retry_and_rejects_overwrite(tmp_path):
    path = tmp_path / "decision.json"
    payload = {"schema_version": "v1", "symbols": ["AAA", "BBB"]}
    write_immutable_json(path, payload)
    write_immutable_json(path, payload)
    with pytest.raises(FileExistsError, match="different bytes"):
        write_immutable_json(path, {**payload, "symbols": ["AAA"]})
```

另加：键顺序不同得到相同哈希；NaN/Infinity/日期非规范值失败；实验身份绑定模型、目录、Top50、人工规则、AI 提示词、组合约束与退出策略；结果文件只能追加新唯一 `(arm_id, exit_policy, symbol, entry_date)`。

- [ ] **Step 2：运行测试确认 RED**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_decision_ledger.py -q`

Expected: module import fails.

- [ ] **Step 3：实现规范 JSON 与原子不可变写入**

规范编码必须使用：

```python
encoded = json.dumps(
    normalized,
    sort_keys=True,
    separators=(",", ":"),
    ensure_ascii=False,
    allow_nan=False,
).encode("utf-8")
```

写入先在同目录创建临时文件，再用排他创建发布；目标已存在时比较完整字节，相同则幂等返回，不同则抛 `FileExistsError`。不得删除或覆盖旧文件。

- [ ] **Step 4：实现混合实验身份和账本路径**

身份字段必须包含：

```python
HYBRID_IDENTITY_KEYS = (
    "schema_version",
    "model_sha256",
    "catalog_release_id",
    "top50_sha256",
    "human_contract_version",
    "ai_model_id",
    "reasoning_effort",
    "prompt_sha256",
    "portfolio_constraints_sha256",
    "weighting_policy",
    "event_policy",
    "news_evidence_sha256",
    "news_taxonomy_version",
    "source_rating_generation",
    "entry_convention",
    "exit_policy",
    "round_trip_cost_bps",
)
```

缺任一字段即失败。路径固定为 `data/decision_ledger/<experiment_id>/<signal_date>/`，并拒绝 `..`、绝对路径片段和非 ISO 日期。

- [ ] **Step 5：增加固定配置**

在 `config.yaml` 新增：

```yaml
hybrid_selection:
  schema_version: pulsestock-hybrid-selection-v1
  ledger_root: data/decision_ledger
  top50_count: 50
  human_top15_count: 15
  ai_top5_count: 5
  ai_alternate_count: 2
  weighting_policy: EQUAL_WEIGHT
  event_policy: TAG_AND_LIMIT
  maximum_event_window_positions: 2
  primary_exit_policy: EXIT_H18
  comparison_exit_policy: EXIT_ATR
  random_seed: 20260823
  random_draws: 1000
  minimum_random_percentile: 95
  minimum_variants_for_pbo: 8

news_evidence:
  schema_version: pulsestock-news-evidence-v1
  source_rating_policy: FINAL_ONLY
  legacy_phrase_overlay: DIAGNOSTIC_ONLY
  short_lookback_hours: 72
  event_lookback_hours: 168
  collection_max_age_hours: 6
  title_similarity_threshold: 0.80
  confirmed_source_tiers: [A, B]
  minimum_source_confidence: 0.80
  automatic_hard_veto: false
```

运行时还要断言当前 schema 的三个数量只能是 50/15/5，防止配置静默改变策略定义。

- [ ] **Step 6：运行 Task 3 验收**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_decision_ledger.py tests/test_horizon_config.py -q`

Expected: all tests pass;已有模型和风险配置值不变。

---

### Task 4：接入本地 CLI 与 Streamlit 三阶段工作流

**Routing:** `gpt-5.6-terra`，reasoning `max`。

**Ownership:**

- Modify: `pulsestock/cli.py`
- Modify: `pulsestock/ui.py`
- Modify: `pulsestock/reporting.py`
- Modify: `tests/test_cli.py`
- Modify: `tests/test_safety.py`
- 不修改 `auto-cycle`、自动执行引擎或任何实盘开关。

**Interfaces:**

新增 `hybrid-review` 子命令组：

```text
hybrid-review prepare-human --model PATH --output DIRECTORY --horizon 18
hybrid-review submit-human --packet PATH --decision PATH --output DIRECTORY
hybrid-review prepare-ai --ledger DIRECTORY --prices PATH --output DIRECTORY
hybrid-review submit-ai --packet PATH --decision PATH --output DIRECTORY
hybrid-review status --ledger DIRECTORY
```

- [ ] **Step 1：写解析和失败关闭测试**

```python
def test_hybrid_review_parser_requires_explicit_stage_inputs():
    args = build_parser().parse_args([
        "hybrid-review", "submit-ai",
        "--packet", "ai-packet.json",
        "--decision", "ai-decision.json",
        "--output", "ledger",
    ])
    assert args.hybrid_review_command == "submit-ai"
    assert args.handler is command_hybrid_review_submit_ai
```

另加：缺文件退出非零且不发布后续阶段；AI 决定越出 Top15 时账本不变；命令不实例化 `AutomatedExecutionEngine`；环境中存在 `BINANCE_API_KEY` 也不调用行情或下单接口。

- [ ] **Step 2：运行 CLI 测试确认 RED**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_cli.py -k hybrid_review -q`

Expected: parser does not recognize `hybrid-review`.

- [ ] **Step 3：实现五个本地命令**

- `prepare-human` 调用现有本地排名流并强制 `with_overlays=False`，先冻结原始模型 Top50，再绑定 News Task N3 生成的同截止时点新闻证据包和空白人工模板；只有这一步可以创建账本目录。
- `submit-human` 读取并验证完整 50 行决定，写入 `human_top15_decision.json`；验证失败不写部分文件。
- `prepare-ai` 只在人工阶段已冻结后生成 AI 审查包与相关性 Top5 对照。
- `submit-ai` 验证结构化 AI 文件并冻结 `ai_top5_decision.json`；不调用任何在线模型 API。
- `status` 只读报告 `TOP50_READY / HUMAN_PENDING / AI_PENDING / READY_FOR_RESEARCH / INVALID`。

所有命令成功时打印路径、SHA-256、成员数和 `research-only`；任何阶段缺前置文件时退出非零。

- [ ] **Step 4：整改 Streamlit 复核页**

将 `review_page` 拆成三个连续区块：

1. 显示冻结 Top50 的模型分、排名、数据时点和新闻查询/新鲜度状态；
2. 强制用户恰好选 15 只，并为全部 50 只提交决定、原因码和证据；
3. 导出 AI 审查包，上传经 AI 生成的结构化 Top5 决定，验证后显示 Top5、2 个替补、相关性对照和差异。

UI 不提供“直接确认交易”按钮。AI 决定尚未验证时，交易计划区域必须显示 `RESEARCH_BLOCKED: AI_TOP5_NOT_VALIDATED`。

- [ ] **Step 5：运行 Task 4 验收**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_cli.py tests/test_safety.py tests/test_risk.py -q`

Expected: all tests pass；既有 `review` 命令保持兼容，但 README 标明它是旧的相关性诊断入口，不是正式混合策略。

---

### Task 5：实现 A—H 配对 H18 评估与增量归因

**Routing:** `gpt-5.6-sol`，reasoning `xhigh`。

**Ownership:**

- Create: `pulsestock/hybrid_evaluation.py`
- Create: `tests/test_hybrid_evaluation.py`
- 复用 `run_portfolio_backtest`、`portfolio_report` 和 `cost_stress_report`。
- 不修改模型评分、历史 Top50/Top5 包或 SPY 基准计算。

**Interfaces:**

```python
ARM_COUNTS: Mapping[str, int]

def build_hybrid_arm_scores(
    top50_scores: pd.DataFrame,
    human_decisions: Mapping[str, Mapping[str, Any]],
    ai_decisions: Mapping[str, Mapping[str, Any]],
    prices: pd.DataFrame,
    *,
    correlation_lookback_days: int,
    correlation_penalty_weight: float,
    random_seed: int,
    random_draws: int,
) -> dict[str, pd.DataFrame]:

def run_h18_hybrid_arms(
    arm_scores: Mapping[str, pd.DataFrame],
    prices: pd.DataFrame,
    universe: pd.DataFrame,
    base_config: PortfolioConfig,
) -> dict[str, PortfolioBacktestResult]:

def build_hybrid_attribution_report(
    results: Mapping[str, PortfolioBacktestResult],
    benchmark: pd.DataFrame,
) -> dict[str, Any]:

def multiple_testing_diagnostics(
    variant_returns: Mapping[str, pd.Series],
    *,
    minimum_variants_for_pbo: int,
) -> dict[str, Any]:
```

- [ ] **Step 1：写实验臂和随机性测试**

```python
def test_hybrid_arms_have_exact_membership_and_deterministic_random_draws():
    arms1 = build_hybrid_arm_scores(**fixture_inputs(), random_seed=7, random_draws=20)
    arms2 = build_hybrid_arm_scores(**fixture_inputs(), random_seed=7, random_draws=20)
    assert len(arms1["A_TOP50_MODEL"]) == 50
    assert len(arms1["B_TOP5_MODEL"]) == 5
    assert len(arms1["C_TOP15_MODEL"]) == 15
    assert len(arms1["D_TOP15_HUMAN"]) == 15
    assert len(arms1["E_TOP5_CORR"]) == 5
    assert len(arms1["F_TOP5_AI"]) == 5
    pd.testing.assert_frame_equal(arms1["G_TOP15_RANDOM"], arms2["G_TOP15_RANDOM"])
    pd.testing.assert_frame_equal(arms1["H_TOP5_RANDOM"], arms2["H_TOP5_RANDOM"])
```

另加：缺任一同日人工/AI 决定失败；成员越界失败；所有非随机臂共享信号日期；不同种子随机分布不同；Top50 输入变异不影响已冻结历史账本。
另加：只有一个预先冻结版本时 PBO 返回 `not_applicable_no_selection`；存在 2—7 个被尝试版本时返回 `insufficient_variant_history`；至少 8 个版本时输出有限的 CSCV/PBO 值。

- [ ] **Step 2：运行测试确认 RED**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_hybrid_evaluation.py -q`

Expected: module import fails.

- [ ] **Step 3：实现 A—H 成员构造**

每个信号日使用同一个 Top50：

```python
ARM_COUNTS = {
    "A_TOP50_MODEL": 50,
    "B_TOP5_MODEL": 5,
    "C_TOP15_MODEL": 15,
    "D_TOP15_HUMAN": 15,
    "E_TOP5_CORR": 5,
    "F_TOP5_AI": 5,
}
```

随机臂按信号日派生种子 `sha256(f"{random_seed}:{signal_date}:{draw_index}")`，G 从 Top50 中抽 15，H 从同日人工 Top15 中抽 5。随机结果保留 `draw_index`，不能挑选表现最好的单次抽样。

- [ ] **Step 4：复用 H18 组合引擎**

每个正式臂创建新的 `PortfolioConfig`：`horizon_days=18`、该臂 `top_k`、`round_trip_cost_bps=40`、`score_column="arm_score"`，其余风险和容量值从现有配置原样复制。不得修改输入 `base_config`。

随机臂每次抽样单独回测，最终保存完整分布和分位数。20/40/70 bps 都要运行，40 bps 是主结论。

- [ ] **Step 5：实现配对归因**

报告至少输出：

```python
comparisons = {
    "human_increment": ("D_TOP15_HUMAN", "C_TOP15_MODEL"),
    "ai_increment": ("F_TOP5_AI", "E_TOP5_CORR"),
    "full_vs_top50": ("F_TOP5_AI", "A_TOP50_MODEL"),
    "full_vs_model_top5": ("F_TOP5_AI", "B_TOP5_MODEL"),
}
```

对齐相同 NAV 日期后计算日收益差、均值、中位数、标准差、年化差、bootstrap 95% 区间和正差比例；同时报告 Sharpe、最大回撤、换手、成本、行业集中和最大两两相关性差。随机臂报告正式臂在抽样分布中的百分位，不只报告随机均值。

同一账本必须登记全部尝试过的人工规则、AI 提示词和组合约束版本。报告对完整版本集合计算 Deflated Sharpe Ratio；当只有一个预先冻结版本时将 PBO 标为 `not_applicable_no_selection`，当存在选择行为但版本少于 8 个时标为 `insufficient_variant_history`，达到 8 个版本后使用 CSCV 计算 PBO。不得只向诊断函数传入表现最好的版本。

- [ ] **Step 6：运行 Task 5 验收**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_hybrid_evaluation.py tests/test_portfolio_backtest.py tests/test_portfolio_metrics.py -q`

Expected: all tests pass；同一输入与种子生成字节一致报告；已有 Top50/Top5 历史包不被改写。

---

### Task 6：建立独立 ATR 退出评估

**Routing:** `gpt-5.6-sol`，reasoning `xhigh`。

**Ownership:**

- Create: `pulsestock/exit_policy_backtest.py`
- Create: `tests/test_exit_policy_backtest.py`
- Modify: `pulsestock/reporting.py` only to write a separate ATR report path.
- 不修改 `run_portfolio_backtest` 的 H18 语义。

**Interfaces:**

```python
@dataclass(frozen=True)
class ExitPolicyResult:
    trades: pd.DataFrame
    positions: pd.DataFrame
    nav: pd.DataFrame
    diagnostics: dict[str, Any]

def run_atr_exit_backtest(
    scores: pd.DataFrame,
    prices: pd.DataFrame,
    universe: pd.DataFrame,
    *,
    portfolio_config: PortfolioConfig,
    risk_config: Mapping[str, float],
) -> ExitPolicyResult:
```

- [ ] **Step 1：写价格路径语义测试**

必须覆盖：普通止损、普通止盈、开盘跳空越过止损、开盘跳空越过目标、同一日 High/Low 同时触发、18 日均未触发、价格缺失失败。保守冲突测试：

```python
def test_atr_exit_uses_stop_first_when_daily_bar_hits_both_levels():
    result = run_atr_exit_backtest(**both_levels_hit_fixture())
    exit_row = result.trades.loc[result.trades["event"].eq("exit")].iloc[0]
    assert exit_row["exit_reason"] == "stop_and_target_same_bar_stop_first"
    assert exit_row["price"] == pytest.approx(exit_row["stop_loss"])
```

- [ ] **Step 2：运行测试确认 RED**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_exit_policy_backtest.py -q`

Expected: module import fails.

- [ ] **Step 3：实现冻结的 ATR 规则**

使用信号日已有 `atr_pct_14` 和结构低点，在下一开盘建立由 `build_trade_plan` 产生的固定止损/目标；不使用未来 ATR、不移动止损。每日顺序固定为：

```text
1. Open <= stop：按 Open 退出，reason=gap_below_stop
2. Open >= target：按 Open 退出，reason=gap_above_target
3. Low <= stop 且 High >= target：按 stop 退出，reason=stop_and_target_same_bar_stop_first
4. Low <= stop：按 stop 退出
5. High >= target：按 target 退出
6. 第 18 个持有交易日仍未触发：按 Close 退出，reason=h18_time_exit
```

入场、退出都计成本；行业/容量/现金/NAV 对账沿用 H18 约束。缺失 OHLC 或无法唯一确定市场交易日时失败关闭。

- [ ] **Step 4：分离报告身份**

ATR 工件写入独立目录和 `exit_policy="EXIT_ATR"`；H18 写入 `exit_policy="EXIT_H18"`。文件名和实验身份包含退出策略，验证器拒绝两个策略共用同一 NAV 或报告哈希。

- [ ] **Step 5：运行 Task 6 验收**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_exit_policy_backtest.py tests/test_risk.py tests/test_portfolio_backtest.py -q`

Expected: all tests pass；H18 原有测试数值完全不变。

---

### Task 7：建立混合策略门槛与前瞻影子统计

**Routing:** `gpt-5.6-sol`，reasoning `high`。

**Ownership:**

- Create: `pulsestock/hybrid_promotion.py`
- Create: `tests/test_hybrid_promotion.py`
- Modify: `pulsestock/forward_validation.py`
- Modify: `tests/test_forward_validation.py`
- 不修改现有模型研究门槛的意义；混合策略使用独立决定类型。

**Interfaces:**

```python
def aggregate_hybrid_forward_status(summary: pd.DataFrame) -> dict[str, Any]:

def evaluate_hybrid_research_gate(
    report: Mapping[str, Any],
    config: Mapping[str, Any],
) -> PromotionDecision:

def evaluate_hybrid_paper_gate(
    report: Mapping[str, Any],
    config: Mapping[str, Any],
) -> PromotionDecision:
```

- [ ] **Step 1：写门槛失败测试**

```python
def test_hybrid_gate_fails_when_ai_does_not_beat_correlation_comparator():
    report = passing_hybrid_report()
    report["comparisons"]["ai_increment"]["after_cost_annualized_difference"] = -0.001
    decision = evaluate_hybrid_research_gate(report, gate_config())
    assert decision.passed is False
    assert "ai_increment_not_positive" in decision.failed_checks
```

另加：人工增量不正、随机百分位不足、证据完整率低于 100%、未来泄漏、越出集合、SPY 超额不正、Sharpe 低于 0.80、回撤差于 -20%、行业权重大于 40% 均失败；纸面门槛不足 6 月或不足 90 个已结算 H18 快照失败。
另加：存在多版本选择但 PBO 证据不足、可用 PBO 高于 0.20、或 Deflated Sharpe 置信概率低于 0.95 时失败；只有一个事前冻结版本时 PBO 不适用不会单独造成失败。

- [ ] **Step 2：运行测试确认 RED**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_hybrid_promotion.py tests/test_forward_validation.py -q`

Expected: hybrid interfaces are absent.

- [ ] **Step 3：扩展前瞻身份和去重**

前瞻记录键改为：

```python
(experiment_id, cohort_id, arm_id, exit_policy, entry_date, due_date)
```

只将 `F_TOP5_AI + EXIT_H18 + next_session_open`、完整 50/15/5、账本哈希有效、已到 due date 且结果结算的记录计入主策略 90 个资格快照。历史回填、旧 `review` 命令、AI 身份漂移、ATR 对照或重复 cohort 均不得增加资格计数。

- [ ] **Step 4：实现研究门槛**

混合研究门槛同时要求：

```python
required_checks = {
    "human_increment_positive": report["comparisons"]["human_increment"]["after_cost_annualized_difference"] > 0,
    "ai_increment_positive": report["comparisons"]["ai_increment"]["after_cost_annualized_difference"] > 0,
    "portfolio_excess_positive": report["benchmark_annualized_excess_return"] > 0,
    "sharpe_sufficient": report["sharpe_ratio"] >= 0.80,
    "drawdown_sufficient": report["maximum_drawdown"] >= -0.20,
    "sector_cap_satisfied": report["maximum_sector_weight"] <= 0.40,
    "decision_integrity_complete": report["decision_integrity_rate"] == 1.0,
    "deflated_sharpe_sufficient": report["deflated_sharpe_probability"] >= 0.95,
}
```

随机对照要求正式臂表现不低于冻结配置中的第 95 百分位；该阈值只能通过新实验版本改变，不能在看到结果后修改。
若 `variant_count >= minimum_variants_for_pbo`，还要求 `pbo <= 0.20`；若 `1 < variant_count < minimum_variants_for_pbo`，以 `multiple_testing_evidence_insufficient` 失败关闭。

- [ ] **Step 5：实现纸面资格门槛**

在研究门槛之外继续要求 6 个自然月、90 个已结算前瞻 H18 快照、实现成本后超额为正、Sharpe ≥ 0.50、回撤 ≥ -20%，以及目录、价格、对账、漂移和滑点警报全部为 false。通过只产生 `paper_qualified`，始终不产生实盘授权。

- [ ] **Step 6：运行 Task 7 验收**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_hybrid_promotion.py tests/test_forward_validation.py tests/test_model_promotion.py -q`

Expected: all tests pass；现有模型门槛回归不变；历史样本计入前瞻资格的测试必须失败关闭。

---

### News Task N1：建立点时新闻目录、查询状态和全局去重

**Routing:** `gpt-5.6-terra`，reasoning `high`。

**Ownership:**

- Create: `pulsestock/news/news_evidence.py`
- Create: `tests/test_news_evidence.py`
- Read only: `data/research/companies/*/news/articles.jsonl`、`data/research/public/manifests/latest.json`
- 不修改 `ResearchArchiveCollector`、现有归档、来源评级状态或任何排名。

**Interfaces:**

```python
@dataclass(frozen=True)
class NewsEvidenceInputs:
    articles: pd.DataFrame
    query_status: pd.DataFrame
    information_cutoff_utc: pd.Timestamp
    collection_manifest_sha256: str | None

def load_point_in_time_news(
    settings: Settings,
    symbols: Sequence[str],
    *,
    information_cutoff_utc: str | pd.Timestamp,
    earliest_entry_utc: str | pd.Timestamp,
    collection_max_age_hours: float,
) -> NewsEvidenceInputs:

def deduplicate_news_articles(
    articles: pd.DataFrame,
    *,
    title_similarity_threshold: float,
) -> pd.DataFrame:
```

- [ ] **Step 1：写点时、查询状态和全局去重失败测试**

```python
def test_news_loader_requires_both_publish_and_ingest_before_cutoff(tmp_path):
    write_article(tmp_path, "AAA", id="known", published="2026-08-21T19:00:00Z", ingested="2026-08-21T19:01:00Z")
    write_article(tmp_path, "AAA", id="late-ingest", published="2026-08-21T18:00:00Z", ingested="2026-08-21T21:00:00Z")
    result = load_point_in_time_news(
        settings_for_news(tmp_path), ["AAA"],
        information_cutoff_utc="2026-08-21T20:00:00Z",
        earliest_entry_utc="2026-08-22T13:30:00Z",
        collection_max_age_hours=6,
    )
    assert result.articles["article_id"].tolist() == ["known"]
```

另加：同 ID 跨两个股票目录只保留一篇；ID 空时按 link；两者都空时按 publisher/title/published 哈希；近似标题形成同一 `event_cluster_id` 但保留转载成员；Top50 缺 collection manifest 行为 `QUERY_FAILED`；查询成功无文章为 `QUERY_SUCCESS_NO_NEWS`；采集结束超过 6 小时为 `STALE`。

- [ ] **Step 2：运行聚焦测试确认 RED**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_news_evidence.py -q`

Expected: module import fails.

- [ ] **Step 3：实现双时间轴过滤**

规范 UTC 后使用：

```python
eligible = frame.loc[
    frame["published_at_utc"].le(cutoff)
    & frame["ingested_at_utc"].le(cutoff)
    & frame["published_at_utc"].ge(cutoff - pd.Timedelta(hours=168))
].copy()
```

published 或 ingested 缺失/非法的文章进入诊断计数，不进入证据。函数不允许用文件 mtime 替代摄取时间，也不修改输入文件。

- [ ] **Step 4：实现文章身份和事件簇**

文章身份优先级固定为 `id → normalized link → sha256(publisher, normalized title, published_at_utc)`。标题标准化使用 NFKC、casefold、空白/标点折叠；同一 symbol 在过去 7 日中 token Jaccard 相似度至少 0.80 的标题进入同一事件簇。输出分别保留：

- `article_id`：原始文章身份；
- `event_cluster_id`：相似事件身份；
- `syndication_count`：簇内文章数；
- `independent_publisher_count`：簇内规范 publisher 数；
- `novelty_days`：距上个相似事件的自然日数。

- [ ] **Step 5：实现 Top50 查询状态**

读取最新 collection manifest 的 `started_at_utc/finished_at_utc/companies[].status/errors`。每个 Top50 只能得到：

```text
QUERY_SUCCESS_WITH_NEWS
QUERY_SUCCESS_NO_NEWS
QUERY_FAILED
STALE
```

采集在 `earliest_entry_utc` 之后完成时整期失败；Top50 不足 50 个明确状态时不得发布新闻包。

- [ ] **Step 6：运行 N1 验收**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_news_evidence.py tests/test_research_archive.py -q`

Expected: all tests pass；现有 6,173 行归档未改变；相同截止与输入产生相同身份和顺序。

---

### News Task N2：建立公司相关性、事件 taxonomy 和 final 来源绑定

**Routing:** `gpt-5.6-sol`，reasoning `high`。

**Ownership:**

- Modify: `pulsestock/news/news_evidence.py`
- Modify: `tests/test_news_evidence.py`
- Reuse: `ArchivePublisherCatalog.identity_for`、`SourceRatingService`
- 不修改 preliminary/final 工件、`latest.json`、来源评分算法或发布流程。

**Interfaces:**

```python
def classify_entity_relevance(
    article: Mapping[str, Any],
    *,
    target_symbol: str,
    issuer_name: str,
    issuer_aliases: Sequence[str],
) -> tuple[str, str]:

def classify_news_event(title: str) -> dict[str, Any]:

def attach_final_source_ratings(
    articles: pd.DataFrame,
    *,
    source_id_resolver: Callable[[str], str],
    rating_service: SourceRatingService | None,
) -> tuple[pd.DataFrame, str]:

def build_news_evidence_packet(
    inputs: NewsEvidenceInputs,
    universe: pd.DataFrame,
    *,
    rating_service: SourceRatingService | None,
    config: Mapping[str, Any],
) -> dict[str, Any]:
```

- [ ] **Step 1：写实体误归属、事件和来源 publication 测试**

```python
def test_related_symbol_without_primary_entity_is_not_direct():
    article = {
        "symbol": "A",
        "title": "Stryker results likely to improve",
        "related_symbols": ["SYK", "A"],
    }
    relevance, reason = classify_entity_relevance(
        article,
        target_symbol="A",
        issuer_name="Agilent Technologies",
        issuer_aliases=["Agilent"],
    )
    assert relevance == "RELATED"
    assert reason == "target_only_in_related_symbols"
```

另加：issuer 名称/明确 ticker 出现在标题为 `DIRECT`；只来自查询目录且不在 related_symbols 为 `AMBIGUOUS`；完全无关系为 `UNRELATED`；没有 final manifest 时 125 个 preliminary 不得填入任何 rating 数值；传入 final service 时可靠性/影响力保持两个字段；新闻稿发行渠道不能产生两个独立确认来源。

- [ ] **Step 2：运行测试确认 RED**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_news_evidence.py -q`

Expected: new entity/event/rating tests fail.

- [ ] **Step 3：实现保守公司相关性**

`DIRECT` 需要目标 ticker 的完整 token、规范 issuer 名称/别名出现在标题，或目标是唯一 `related_symbols`；目标只在多个 related symbols 中为 `RELATED`；只有目录归属为 `AMBIGUOUS`。`AMBIGUOUS/UNRELATED` 不产生方向分或确认事件，但保留供审计。

- [ ] **Step 4：实现版本化事件 taxonomy**

初始 taxonomy 只复用/整理已有短语规则：

```python
EVENT_TYPES = (
    "GUIDANCE", "EARNINGS", "CAPITAL_RAISE", "MNA", "REGULATORY",
    "LITIGATION", "PRODUCT_RECALL", "CYBER", "MANAGEMENT",
    "BUYBACK_DIVIDEND", "OTHER",
)
```

输出 `event_type`、`event_direction`、`matched_rules`、`taxonomy_version="pulsestock-news-events-v1"`。旧 `_phrase_score` 复制为 `headline_rule_score` 诊断；旧 hard-veto 命中只设置 `review_required=true`，不得设置正式 `trade_allowed=false`。

- [ ] **Step 5：实现 final-only 来源绑定**

publisher 先通过现有 archive catalog 的确定性身份规则映射为 `source_id`。若 service 不存在或抛 `RatingNotAvailableError`：

```python
rating_status = "UNPUBLISHED"
reliability_score = None
influence_score = None
rating_tier = None
rating_confidence = None
```

不得读取 `preliminary/`。final 存在时记录 generation/hash，并分别复制可靠性和影响力。`CONFIRMED` 仅允许原始监管/公司发布，或两个独立 final A/B 来源且各自 confidence ≥0.80；发行渠道只标记 `ISSUER_STATEMENT`。

- [ ] **Step 6：运行 N2 验收**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_news_evidence.py tests/test_source_rating_service.py tests/test_market_overlays.py -q`

Expected: all tests pass；没有 `latest.json` 的 fixture 输出 `UNPUBLISHED`；既有 legacy overlay 回归数值不变。

---

### News Task N3：把同一新闻证据包接入人工 Top15 和 AI Top5

**Routing:** `gpt-5.6-terra`，reasoning `max`。

**Ownership:**

- Modify: `pulsestock/hybrid_selection.py`
- Modify: `pulsestock/decision_ledger.py`
- Modify: `pulsestock/cli.py`
- Modify: `pulsestock/ui.py`
- Modify: `pulsestock/reporting.py`
- Modify: `tests/test_hybrid_selection.py`、`tests/test_decision_ledger.py`、`tests/test_cli.py`、`tests/test_safety.py`
- 不运行网络采集，不调用 AI API，不发布来源评级。

**Interfaces:**

```python
def bind_news_evidence_to_human_packet(
    human_packet: Mapping[str, Any],
    news_packet: Mapping[str, Any],
) -> dict[str, Any]:

def bind_news_evidence_to_ai_packet(
    ai_packet: Mapping[str, Any],
    news_packet: Mapping[str, Any],
) -> dict[str, Any]:
```

- [ ] **Step 1：写同包绑定、漂移和 stale 测试**

```python
def test_human_and_ai_packets_bind_same_news_hash():
    human = bind_news_evidence_to_human_packet(make_human_packet(), make_news_packet())
    ai = bind_news_evidence_to_ai_packet(make_ai_packet(human), make_news_packet())
    assert human["news_evidence_sha256"] == ai["news_evidence_sha256"]
    assert ai["news_information_cutoff_utc"] == human["information_cutoff_utc"]
```

另加：AI 阶段刷新后 hash 不同失败；任一 Top50 查询状态缺失失败；`STALE/QUERY_FAILED` 时不得进入 `READY_FOR_RESEARCH`；source-rating generation 改变产生不同 experiment ID；旧标题 veto 不改变正式 Top50/Top15/Top5 集合。

- [ ] **Step 2：运行测试确认 RED**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_hybrid_selection.py tests/test_decision_ledger.py tests/test_cli.py -k "news or hybrid_review" -q`

Expected: news binding interfaces/fields absent.

- [ ] **Step 3：扩展 prepare-human**

正式命令必须：

1. 调用 `build_latest_ranking(..., with_overlays=False)`；
2. 冻结原始 model Top50；
3. 读取已存在的本地新闻归档和 collection manifest；
4. 生成 `news_evidence_packet.json`；
5. 将新闻包 hash、taxonomy、collection manifest hash、source-rating generation 或 `UNPUBLISHED` 写入 decision manifest；
6. 新闻数据 stale/failed 时输出 `NEWS_PENDING` 并停止，不自动发起网络刷新。

- [ ] **Step 4：扩展人工和 AI 审查包**

人工界面按股票显示最近事件、相关性、novelty、独立来源、rating status 和 URL；`NEWS_REVIEW_REQUIRED` 只能提示复核。AI 包只保留人工阶段同一新闻 hash，对 Top15 提供完整事件摘要，并要求 AI 在输出中引用实际 `article_id/event_cluster_id`。

来源评级缺失时界面显示 `UNPUBLISHED—未用于证据加权`，不能展示 provisional 类别分数。新闻规则命中与人工/AI排除原因分开保存，防止系统提示被误记为人类判断。

- [ ] **Step 5：扩展账本和输出**

每个信号日新增不可变 `news_evidence_packet.json`。manifest 身份加入：

```python
(
    "news_evidence_sha256",
    "news_schema_version",
    "news_taxonomy_version",
    "collection_manifest_sha256",
    "source_rating_status",
    "source_rating_generation",
)
```

空 final 时 generation 固定为 `UNPUBLISHED`；后续 final 出现必须形成新 experiment ID，不能拼接旧样本。

- [ ] **Step 6：运行 N3 验收**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_news_evidence.py tests/test_hybrid_selection.py tests/test_decision_ledger.py tests/test_cli.py tests/test_safety.py -q`

Expected: all tests pass；命令不联网、不读取 preliminary、不实例化执行引擎；Top50 仍由原始模型分确定。

---

### News Task N4：增加新闻消融、事件分层和晋级门槛

**Routing:** `gpt-5.6-sol`，reasoning `xhigh`。

**Ownership:**

- Create: `pulsestock/news/news_validation.py`
- Create: `tests/test_news_validation.py`
- Modify: `pulsestock/hybrid_evaluation.py`
- Modify: `pulsestock/hybrid_promotion.py`
- Modify: `pulsestock/forward_validation.py`
- Modify: `tests/test_hybrid_evaluation.py`、`tests/test_hybrid_promotion.py`、`tests/test_forward_validation.py`
- 不用当前 2026-06-27..07-28 新闻归档生成资格样本。

**Interfaces:**

```python
def build_news_quality_report(
    news_packets: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:

def build_news_ablation_report(
    with_news: PortfolioBacktestResult,
    without_news: PortfolioBacktestResult,
    *,
    event_membership: pd.DataFrame,
) -> dict[str, Any]:

def evaluate_news_evidence_gate(
    quality_report: Mapping[str, Any],
    ablation_report: Mapping[str, Any],
    config: Mapping[str, Any],
) -> PromotionDecision:
```

- [ ] **Step 1：写质量、消融和因果边界测试**

```python
def test_news_gate_requires_positive_ai_ablation_and_complete_query_status():
    quality = passing_news_quality_report()
    ablation = passing_news_ablation_report()
    ablation["after_cost_annualized_difference"] = -0.001
    decision = evaluate_news_evidence_gate(quality, ablation, news_gate_config())
    assert decision.passed is False
    assert "ai_news_increment_not_positive" in decision.failed_checks
```

另加：Top50 查询覆盖低于 100%、未来文章、stale、重复计分、新闻包 hash 不一致、一个事件/股票/来源贡献过高、少于 6 月/90 个结算快照均失败。人工未执行事前盲化/随机展示时，报告必须写 `human_news_causal_claim=false`。

- [ ] **Step 2：运行测试确认 RED**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_news_validation.py tests/test_hybrid_evaluation.py tests/test_hybrid_promotion.py -q`

Expected: news validation module and ablation arm absent.

- [ ] **Step 3：实现 AI 新闻消融臂**

同一人工 Top15、同一 `ai_model_id/reasoning_effort/prompt_sha256`、同一价格和组合约束下，额外生成 `F_TOP5_AI_NO_NEWS`；提示词只移除新闻字段，其他输入顺序和内容字节一致。该臂必须在 AI 看到含新闻包之前封存，避免跨臂污染。

比较 `F_TOP5_AI - F_TOP5_AI_NO_NEWS` 的扣成本收益、Sharpe、回撤、换手、行业/事件集中和成对日收益差。由于人工 Top15 已可能使用新闻，该比较只代表 AI 阶段新闻增量。

- [ ] **Step 4：实现新闻质量和事件分层报告**

报告至少包含：

- Top50 query-status 覆盖、采集失败率和数据年龄；
- 原始文章、全局去重文章、事件簇、转载和独立来源数；
- `DIRECT/RELATED/AMBIGUOUS/UNRELATED` 分布；
- 24h/72h/7d 窗口、novelty 分层和事件 taxonomy 分层；
- `FINAL/UNPUBLISHED/UNRATED/UNAVAILABLE` 来源状态；
- 单一事件、股票、publisher 的收益贡献上限和留一法敏感性；
- 人工使用新闻原因码的描述性统计，明确不等于因果。

- [ ] **Step 5：实现新闻晋级门槛**

影子运行允许 `source_rating_status=UNPUBLISHED`，但所有评级字段必须为空，confirmation 只能依赖原始发布。新闻层研究门槛要求：

```python
required = {
    "top50_query_coverage_complete": quality["query_coverage"] == 1.0,
    "future_article_count_zero": quality["future_article_count"] == 0,
    "stale_snapshot_count_zero": quality["stale_snapshot_count"] == 0,
    "duplicate_counting_zero": quality["duplicate_counting_count"] == 0,
    "ai_news_increment_positive": ablation["after_cost_annualized_difference"] > 0,
    "news_risk_not_worse": ablation["maximum_drawdown_difference"] >= 0,
}
```

另需至少 6 个自然月和 90 个已结算前瞻 H18 新闻快照；收益不能由单一事件、股票或来源驱动。来源从 `UNPUBLISHED` 变为 final generation、taxonomy 或阈值改变时重新开始独立 experiment identity。

- [ ] **Step 6：运行 N4 验收**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_news_validation.py tests/test_news_evidence.py tests/test_hybrid_evaluation.py tests/test_hybrid_promotion.py tests/test_forward_validation.py -q`

Expected: all tests pass；当前旧新闻归档不计入 90 个前瞻快照；没有盲化人工对照时不生成“人工新闻 alpha”结论。

---

### Task 8：文档、端到端探针与独立最终验收

**Routing:** Task 8A 使用 `luna-worker` 固定 `max`；Task 8B 使用 `gpt-5.6-sol`、reasoning `xhigh`。只有用户明确授权委派后才可启动。

**Ownership:**

- Modify: `README.md`
- Create/update: `.superpowers/sdd/2026-08-23-top50-human-top15-ai-top5-remediation/progress.md`
- Create: `.superpowers/sdd/2026-08-23-top50-human-top15-ai-top5-remediation/final-audit.md`
- 可写研究探针输出；禁止修改模型、价格、股票目录、配置默认值、历史基线包和所有实盘开关。

- [ ] **Step 1：更新 README**

文档必须给出五个 `hybrid-review` 命令的 PowerShell 示例，明确：

- 人工必须完成全部 50 行并选恰好 15 只；
- AI 文件由用户要求的 AI 助手依据冻结审查包生成，项目不自动调用外部 AI API；
- AI 只能在 Top15 内选 5 只和 2 个替补；
- 旧 `review` 只是相关性诊断；
- 新闻使用冻结的 `news_evidence_packet.json`，不会直接改写模型 Top50；
- 只有已发布 final 来源评级可进入证据包，preliminary/未发布评级一律显示 `UNPUBLISHED`；
- H18 与 ATR 报告分离；
- 所有输出研究专用，不产生订单。

- [ ] **Step 2：运行小型合成端到端探针**

用测试夹具完成一条完整链：Top50 包 → 冻结新闻证据包 → 合法人工 Top15 → AI 审查包 → 合法 AI Top5 → 冻结账本 → A—H/H18（含 `F_TOP5_AI_NO_NEWS`）→ ATR 对照 → 门槛失败关闭。探针必须在 2 分钟内完成，并记录每阶段耗时、文件、哈希和数量。

Expected: 50/15/5 精确；人工包、AI 包和账本绑定同一新闻 SHA；所有集合关系通过；门槛因样本量不足而 `paper_validating`，不是 `paper_qualified`。

- [ ] **Step 3：运行真实本地“准备人工包”探针**

只生成当前 Top50 和新闻证据包，验证模型/目录/Top50/新闻哈希。若新闻归档超过允许时效或查询不完整，必须先停止在 `NEWS_PENDING`；新闻合格但没有用户真实人工决定时才停止在 `HUMAN_PENDING`。不得自动联网补数据，也不得为通过流程而自动生成或事后补写 Top15/Top5。

停止条件：任一阶段 10 分钟无有意义工件，或超过探针基线两倍，立即终止并保留已生成证据。

- [ ] **Step 4：在全部实现结束后运行一次合并验收**

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_news_evidence.py tests/test_news_validation.py tests/test_research_archive.py tests/test_source_rating_service.py tests/test_market_overlays.py tests/test_hybrid_selection.py tests/test_decision_ledger.py tests/test_hybrid_evaluation.py tests/test_exit_policy_backtest.py tests/test_hybrid_promotion.py tests/test_cli.py tests/test_safety.py tests/test_risk.py tests/test_portfolio_backtest.py tests/test_portfolio_metrics.py tests/test_forward_validation.py tests/test_model_promotion.py -q
```

Expected: exit 0；不得在失败后反复重跑整套测试。若失败，先形成完整失败清单，批量修复后再执行一次合并验收。

- [ ] **Step 5：执行独立最终审计**

最终审计必须分别给出：

1. 工程实现是否通过；
2. Top50/Top15/Top5 决策链是否可回放；
3. 人工增量是否有证据；
4. AI 是否超过相关性确定性对照；
5. H18/ATR 是否完全分离；
6. 前瞻样本是否真实达到 6 月/90 个；
7. 研究、paper、live 三种状态各自结论；
8. 新闻点时性、实体相关性、全局去重、来源评级发布边界是否可回放；
9. `F_TOP5_AI_NO_NEWS` 是否只改变 AI 阶段新闻输入，是否错误声称人工新闻因果增量；
10. 每个 Task 的实际模型/推理强度是否符合路由矩阵。

当前预期结论应是：工程可完成、真实人工/AI/新闻增量尚未形成前瞻证据、新闻归档当前可能因陈旧而 `NEWS_PENDING`、`paper_qualified=false`、`live_execution_authorized=false`。审计不得把“管线已建成”替代为“策略已验证”。

## 实施后的最小输出集合

每个信号日目录至少包含：

```text
decision_manifest.json
top50_snapshot.csv
top50_snapshot.json
news_evidence_packet.json
human_top15_decision.json
ai_top5_decision.json
portfolio_constraints.json
trade_plan_h18.json
trade_plan_atr.json
realized_outcomes.json
```

每个完整评估包至少包含：

```text
arm_membership.json
h18_portfolio_report.json
h18_cost_stress.json
atr_portfolio_report.json
atr_cost_stress.json
hybrid_attribution_report.json
news_quality_report.json
news_ablation_report.json
hybrid_promotion_decision.json
hybrid_research_manifest.json
```

## 实施完成定义

- Task 1—8 与 News Task N1—N4 的指定测试和最终合并验收通过。
- 任一信号日相同冻结输入可以重放出完全相同 Top50、新闻证据包、人工 Top15 和 AI Top5。
- 人工和 AI 的增量分别相对直接对照报告，随机分布完整保留。
- 新闻证据严格执行 published/ingested 双重截止、实体相关、全局去重和 final-only 来源评级；未发布评级不被消费。
- `F_TOP5_AI_NO_NEWS` 只用于衡量 AI 阶段新闻增量；没有盲化人工对照时不声称人工新闻因果增量。
- AI 不能越出 Top15，不能自动触发订单，不能依赖未记录资料。
- H18 与 ATR 的成员、交易、NAV、成本、报告和身份完全分开。
- 真实前瞻证据不足时门槛失败关闭，所有实盘标志持续为 false。
- 最终审计包含任务级模型与推理强度对照，不以高级模型替代简单机械任务，也不把复杂量化判断交给机械执行模型。

## 执行方式

计划已按可独立验收的任务拆分。用户后续明确说“开始实施”时，可选择：

1. **Inline Execution**：主流程使用 `superpowers:executing-plans` 按 Task 与 News Task 顺序执行，适合严格控制共享文件和范围。
2. **Subagent-Driven**：用户明确授权委派后，按上面的模型路由矩阵分配；主流程逐项检查范围和验收，Luna 只承担 Task 8A 的有界机械工作。

无论选择哪种方式，均不自动获得模型重训、外部账户、资金、部署、发布或实盘权限。
