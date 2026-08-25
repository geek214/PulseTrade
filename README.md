# PulseStock

## Binance 美股股票池与标签

模型使用的 Binance 美股股票池、行业标签、关联边、排除清单和人工复核清单位于 `data/stocks/`；字段、标签状态和完整产物清单见 [`data/stocks/README.md`](data/stocks/README.md)。

- 机器和模型读取应以 manifest 的 `canonical_artifacts` 为准；manifest 是唯一活动指针，这些条目指向 `data/stocks/releases/<release-id>/` 下同一不可变版本，且由 `canonical_artifact_sha256` 校验每个 Parquet。固定顶层 Parquet/CSV 仅是 legacy/compatibility convenience exports，不是活动 canonical 路径。
- CSV 仅用于人工查看。使用 Pandas 读取任何股票目录 CSV 时必须传入 `keep_default_na=False`，否则有效代码 `NA` 会被默认转换为空值。
- 当前产物只包含股票信息、行业/主题/价值链标签和关联，不代表交易建议，也不触发下单。
- 双语股票名称、行业/主题/价值链标签已随 manifest 指向的版本化 Parquet 产物发布；`NameCN` 仅用于展示和模型上下文，来源状态区分官方、公开核验和待复核翻译，且不参与分类。

## Binance Stocks 适配（2026-07）

项目现在支持以下研究和安全执行基础设施：

- 从官方 `/sapi/v1/equity/market/exchangeInfo` 缓存 Binance Stocks 可交易池；
- 分离训练和输出 1 日、18 日模型；
- 在基础模型之后叠加 72 小时新闻事件和中国、香港、日本、韩国、新加坡、
  台湾及美股期货市场状态；
- 使用 Binance 最佳买卖报价、价差和公开费率生成净费用风控计划；
- 提供只写本地账本的 `paper` 自动周期；实盘需要多重安全门，默认关闭。

API 密钥只通过环境变量读取，不要写入 `config.yaml`：

```powershell
$env:BINANCE_API_KEY = "<read/market-data key>"
$env:BINANCE_API_SECRET = "<secret required for signed account/trade calls>"
.\.venv\Scripts\python.exe -m pulsestock binance-pool
```

训练与排名：

```powershell
.\.venv\Scripts\python.exe -m pulsestock train --horizon both
.\.venv\Scripts\python.exe -m pulsestock rank --horizon both --top 50
```

输出分别保存在 `outputs/latest_top50_h1.csv` 和
`outputs/latest_top50_h18.csv`。模型只有在样本外 Rank IC 与扣费后净超额收益达到
配置阈值时，`model_validated_for_trade` 和 `trade_allowed` 才会为真。

运行一次便于 Windows 任务计划程序调用的模拟自动周期：

```powershell
.\.venv\Scripts\python.exe -m pulsestock auto-cycle --horizon 1
```

`auto-cycle` 当前强制使用 paper 模式。它不会提交外部订单，而是将通过全部模型、
新闻、全球市场、币安可交易性、报价新鲜度、价差和仓位检查的意图写入
`outputs/execution_ledger.jsonl`。

## 冻结的组合前瞻验证（research-only）

对已有 18 日模型执行一次可复核的组合前瞻验证包：

```powershell
.\.venv\Scripts\python.exe -m pulsestock --config config.yaml portfolio-validate `
  --model artifacts/lightgbm_ranker.joblib `
  --output outputs/portfolio_validation
```

命令只读取冻结的模型、价格、IVV 成分和 canonical catalog，并在
`--output/<experiment_id>/` 原子发布恰好七个研究产物：

- `trades.csv`、`positions.csv`、`nav.csv`
- `portfolio_report.json`、`cost_stress.json`
- `promotion_decision.json`、`research_manifest.json`

目录先在同级临时位置写入、校验 CSV schema 与 SHA-256，再一次性重命名；已有相同
实验目录只会验证后幂等返回，绝不覆盖。研究 gate 未通过仍会生成经校验的事实包；
输入、schema、hash 或对账失败则不会发布最终目录。

此命令不下载数据、不训练或调参、不调用经纪商/币安、不调度任务、不创建订单，也不会
修改 `project.execution_enabled` 或 `execution.live_enabled`。当前固定 IVV/canonical
历史范围仍有幸存者偏差，且没有六个月、90 个已结算的 prospective 18-session cohort
证据时只能是 `paper_validating`，从不代表实盘授权。

## 冻结模型的历史样本外组合验证（research-only）

历史命令只允许使用严格晚于冻结模型 `production_train_end` 的显式交易日区间；信号在
收盘后生成，下一观察交易日开盘进入，最后一个信号必须在价格文件中完成 18 个交易日
的结算。模型、配置、价格、IVV 和 manifest 均保持不变，不下载数据、不训练或调参。

Top 5 诊断包示例：

```powershell
.\.venv\Scripts\python.exe -m pulsestock --config config.yaml portfolio-evaluate-history `
  --model artifacts/lightgbm_ranker.joblib `
  --output outputs/portfolio_validation/historical_frozen/top5 `
  --evaluation-start 2026-06-30 `
  --evaluation-end 2026-07-28 `
  --top 5 `
  --horizon 18
```

Top 50 主研究包示例：

```powershell
.\.venv\Scripts\python.exe -m pulsestock --config config.yaml portfolio-evaluate-history `
  --model artifacts/lightgbm_ranker.joblib `
  --output outputs/portfolio_validation/historical_frozen/top50 `
  --evaluation-start 2026-06-30 `
  --evaluation-end 2026-07-28 `
  --top 50 `
  --horizon 18
```

旧的 `2025-06-27..2026-06-29` 区间与模型训练数据重叠，命令会在评分前拒绝它，不能作为
该冻结模型的样本外证据。报告使用固定当前 IVV/canonical 交集，因此保留
`point_in_time_membership=false` 与幸存者偏差披露；历史重建 cohort 也不计入 prospective
paper 的六个月/90 次门槛。

历史研究 gate 即使通过，也不会启用实盘：`project.execution_enabled`、
`execution.live_enabled` 及所有包内 live-authorization 字段始终为 `false`，且不会调用
经纪商、账户或交易接口。

## Local web interface

Install the optional UI package and start the local page:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-ui.txt
.\run.ps1 ui
```

Then open `http://127.0.0.1:8501`. The interface imports OHLCV data, trains the local model, displays the Top 50, accepts your selection of 5–15 candidates, and produces a Top 5 reference plan. It contains no exchange connection, API-key field, or order submission.

If Windows blocks `run.ps1` with an execution-policy error, double-click `启动界面.cmd` instead. Keep the command window open while using the page.

PulseStock 是一套本地运行的美股研究、候选排序和风险计划工具。第一版负责：

1. 从研究数据中训练 LightGBM 横截面排名模型。
2. 每个交易日输出模型 Top 50。
3. 接收人工筛选的 5–15 支股票，再按模型分数与相关性筛选 Top 5。
4. 根据 ATR、20 日低点和账户风险预算生成参考止盈、止损与仓位。
5. 可选调用本地 Chronos-2，为候选增加预测分位数与不确定性。

当前版本**没有任何下单代码**，不会连接账户，也不会自动开仓、平仓、撤单或修改订单。

## 运行环境

本机应使用已经安装在 `D:\pyton\python.exe` 的 Python 3.10。系统默认的
MSYS2 Python 3.14 没有 pip，不要用它创建环境。

```powershell
cd D:\PulseTrade
D:\pyton\python.exe -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements-core.txt
.\.venv\Scripts\python.exe -m pulsestock preflight
```

Chronos-2 是可选组件，模型首次运行时会下载到 `artifacts/huggingface`：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-chronos.txt
.\.venv\Scripts\python.exe -m pulsestock rank --with-chronos
```

这台电脑没有 NVIDIA CUDA 显卡，Chronos-2 会使用 CPU，首次推理可能明显慢于
LightGBM。

## 第一次运行

下载研究数据：

```powershell
.\.venv\Scripts\python.exe -m pulsestock download
```

训练模型：

```powershell
.\.venv\Scripts\python.exe -m pulsestock train
```

生成 Top 50：

```powershell
.\.venv\Scripts\python.exe -m pulsestock rank --top 50
```

结果保存在 `outputs/latest_top50.csv`。数据下载使用 Yahoo Finance，仅适合研究和
原型验证；下单前必须使用 Binance 或实际交易场所的实时价格和合约规格复核。

如果 Yahoo 限流，或你有质量更高的授权行情，可以导入 CSV/Parquet。字段需要包含
`Date, Symbol, Open, High, Low, Close, Volume`，`AdjClose` 可选：

```powershell
.\.venv\Scripts\python.exe -m pulsestock import-data `
  --input D:\your-data\us_daily_prices.parquet
```

## 人工选择 15 支后生成 Top 5

复制示例文件：

```powershell
Copy-Item .\input\selected_15.example.csv .\input\selected_15.csv
```

将 `selected_15.csv` 改成你实际选出的股票，然后执行：

```powershell
.\.venv\Scripts\python.exe -m pulsestock review `
  --selection .\input\selected_15.csv `
  --top 5 `
  --account-equity 10000
```

输出：

- `outputs/reviewed_top5.csv`：模型与相关性调整后的 Top 5。
- `outputs/trade_plans.csv`：参考入场价、止盈、止损、风险距离和建议数量。

参考入场价来自最后完成的日线，不是实时价格。程序会为高波动、低概率、止损过宽、
预测空间不足等情况添加风险标签。

## 每日工作流

已有模型时：

```powershell
.\.venv\Scripts\python.exe -m pulsestock daily --top 50
```

需要重新训练时：

```powershell
.\.venv\Scripts\python.exe -m pulsestock daily --retrain --top 50
```

建议按滚动窗口定期训练，而不是每天无条件重新训练。模型上线前应重点观察：

- 每日 Rank IC；
- Top 5/Top 50 相对收益和胜率；
- 概率校准误差；
- 换手率、滑点、资金费后的净收益；
- 不同行情阶段的最大回撤；
- 是否存在幸存者偏差、未来数据泄漏和复权错误。

## 安全边界

- `config.yaml` 中的 `project.execution_enabled` 必须保持为 `false`。
- 当前版本不存储 API Key。
- 当前版本不支持任何实盘操作。
- `trade_plans.csv` 是研究计划，不是保证成交的订单。
- 后续实现退出保护时，只允许接管用户确认的既有仓位，并使用减仓语义；该功能必须
  经过模拟环境、重启对账、断网恢复和订单幂等测试后才能启用。
