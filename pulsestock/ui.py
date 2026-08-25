"""Local Streamlit interface for the research-only PulseStock workflow."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import streamlit as st

from pulsestock.config import (
    Settings,
    ensure_project_directories,
    load_settings,
    model_config_for_horizon,
)
from pulsestock.data import download_yahoo_prices, import_price_file, load_prices
from pulsestock.model import train_model
from pulsestock.pipeline import build_latest_ranking, build_training_dataset, load_validated_prices
from pulsestock.reporting import write_json, write_ranking, write_review
from pulsestock.review import review_candidates
from pulsestock.safety import assert_execution_disabled
from pulsestock.universe import download_symbols, refresh_universe, research_symbols


ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config.yaml"

COLUMN_LABELS = {
    "Date": "日期",
    "Symbol": "股票代码",
    "Open": "开盘价",
    "High": "最高价",
    "Low": "最低价",
    "Close": "收盘价",
    "AdjClose": "复权收盘价",
    "Volume": "成交量",
    "model_rank": "模型排名",
    "model_score": "模型综合分",
    "base_score": "基础模型分",
    "outperform_probability": "进入未来强势组概率",
    "predicted_rank": "预测未来相对排名",
    "feature_close": "最新收盘价",
    "atr_pct_14": "14日波动幅度",
    "ret_1": "1日收益率",
    "ret_5": "5日收益率",
    "ret_20": "20日收益率",
    "relative_ret_5": "5日相对收益率",
    "volume_ratio_5_20": "短中期成交量比",
    "rsi_14": "14日强弱指标",
    "chronos_q10_return": "Chronos保守预测",
    "chronos_median_return": "Chronos中位预测",
    "chronos_q90_return": "Chronos乐观预测",
    "chronos_uncertainty": "Chronos不确定度",
    "review_rank": "复核排名",
    "review_score": "复核综合分",
    "max_selected_correlation": "与已选股票最高相关性",
    "symbol": "股票代码",
    "rank": "最终排名",
    "entry_reference": "参考入场价",
    "stop_loss": "参考止损价",
    "take_profit": "参考止盈价",
    "stop_distance_pct": "止损距离",
    "target_distance_pct": "止盈距离",
    "reward_risk": "盈亏比",
    "suggested_quantity": "参考数量",
    "planned_max_loss": "计划最大亏损",
    "flags": "风险提示",
}

FLAG_LABELS = {
    "LOW_PROBABILITY": "上涨概率偏低",
    "HIGH_VOLATILITY": "波动率偏高",
    "STOP_CAPPED": "止损距离已达上限",
    "FORECAST_BELOW_1R": "预测空间不足一倍风险",
    "POSITION_TOO_SMALL": "建议仓位过小",
    "CHRONOS_UNCERTAIN": "Chronos预测不确定",
}


def chinese_frame(frame: pd.DataFrame) -> pd.DataFrame:
    result = frame.copy()
    if "flags" in result.columns:
        result["flags"] = result["flags"].fillna("").map(
            lambda value: "；".join(
                FLAG_LABELS.get(flag, flag)
                for flag in str(value).split("|")
                if flag
            )
        )
    return result.rename(columns=COLUMN_LABELS)


def chinese_error(exc: Exception) -> str:
    message = str(exc)
    if "Chronos could not be imported" in message:
        return "Chronos-2 组件加载失败，请关闭并重新启动界面。"
    if "model artifact not found" in message:
        return "尚未找到训练好的模型，请先完成模型训练。"
    if "Could not infer frequency" in message:
        return "Chronos-2 无法识别行情日期频率，请更新程序后重试。"
    if "Yahoo returned no rows" in message or "data provider returned no rows" in message:
        return "行情服务暂时没有返回数据，请稍后重试。"
    return message


def get_settings() -> Settings:
    config = load_settings(CONFIG_PATH)
    ensure_project_directories(config)
    assert_execution_disabled(bool(config.section("project")["execution_enabled"]))
    return config


def csv_bytes(frame: pd.DataFrame) -> bytes:
    return frame.to_csv(index=False).encode("utf-8-sig")


def data_path(config: Settings) -> Path:
    return config.path(str(config.section("data")["raw_path"]))


def model_path(config: Settings, horizon_days: int | None = None) -> Path:
    model_config = model_config_for_horizon(config, horizon_days)
    return config.path(str(model_config["artifact_path"]))


def load_ranking(
    config: Settings,
    use_chronos: bool,
    horizon_days: int | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    prices, _ = load_validated_prices(config)
    return prices, build_latest_ranking(
        config,
        prices,
        with_chronos=use_chronos,
        horizon_days=horizon_days,
    )


def header(config: Settings) -> None:
    st.set_page_config(page_title="PulseStock", page_icon="📈", layout="wide")
    st.title("PulseStock")
    st.caption("美股候选筛选与人工复核工具 · 仅研究用途，不连接交易所、不发送订单。")
    st.warning("模型输出不是投资建议，也不能保证收益。止盈、止损和仓位仅为参考计划；下单必须由你手动完成。")
    with st.sidebar:
        st.subheader("运行状态")
        st.success("自动执行：已禁用")
        st.write(f"行情数据：{'已就绪' if data_path(config).exists() else '未导入'}")
        st.write(f"LightGBM 模型：{'已训练' if model_path(config).exists() else '未训练'}")
        st.write(f"候选股票池：{len(research_symbols(config))} 支")
        st.caption("本页没有 API 密钥字段、交易所连接或下单入口。")


def data_and_training(config: Settings) -> None:
    st.subheader("数据与模型")
    st.write("默认更新 iShares IVV 持仓，并从 Yahoo Finance 获取权重最高的 400 支成分股近五年日线；文件导入仅作为备用数据来源。")

    data_config = config.section("data")
    if st.button("自动获取/更新美股数据", type="primary"):
        try:
            with st.spinner("正在分批获取历史行情，首次运行可能需要几分钟…"):
                universe = refresh_universe(config)
                downloaded = download_yahoo_prices(
                    symbols=download_symbols(config),
                    start=str(data_config["start"]),
                    end=data_config.get("end"),
                    output_path=data_path(config),
                )
            latest_date = pd.to_datetime(downloaded["Date"]).max().date()
            st.success(
                f"获取完成：候选池 {len(universe)} 支，已保存 {downloaded['Symbol'].nunique()} 个代码，"
                f"共 {len(downloaded):,} 行，最新日期 {latest_date}。"
            )
        except Exception as exc:
            st.error(f"自动获取失败：{chinese_error(exc)}")
            st.info("Yahoo 有时会限制频繁访问。可以稍后重试，或在下方导入其他授权数据源的文件。")

    with st.expander("备用方式：导入行情文件"):
        st.caption("文件需包含日期、股票代码、开盘价、最高价、最低价、收盘价和成交量。")
        uploaded = st.file_uploader("导入 CSV 或 Parquet 行情文件", type=["csv", "parquet"])
        if uploaded is not None and st.button("导入并校验数据"):
            upload_dir = config.root / "data" / "uploads"
            upload_dir.mkdir(parents=True, exist_ok=True)
            destination = upload_dir / Path(uploaded.name).name
            destination.write_bytes(uploaded.getvalue())
            try:
                imported = import_price_file(destination, data_path(config))
                st.success(f"已导入 {len(imported):,} 行数据。")
            except Exception as exc:
                st.error(f"数据未导入：{chinese_error(exc)}")

    if not data_path(config).exists():
        st.info("请先点击“自动获取/更新美股数据”。若 Yahoo 暂时限流，再使用备用文件导入。")
        return

    try:
        saved_prices = load_prices(data_path(config))
        active_symbols = set(download_symbols(config))
        saved_prices = saved_prices.loc[
            saved_prices["Symbol"].isin(active_symbols)
            & saved_prices["Date"].ge(pd.Timestamp(str(data_config["start"])))
        ].copy()
        latest_session = pd.to_datetime(saved_prices["Date"]).max()
        metric_rows, metric_symbols, metric_date = st.columns(3)
        metric_rows.metric("本地行情行数", f"{len(saved_prices):,}")
        metric_symbols.metric("候选股票数量", f"{len(research_symbols(config))}")
        metric_date.metric("最新交易日", latest_session.date().isoformat())
        latest_quotes = (
            saved_prices.loc[saved_prices["Date"].eq(latest_session), ["Symbol", "Close", "Volume"]]
            .sort_values("Symbol")
            .reset_index(drop=True)
        )
        with st.expander("查看最新交易日行情", expanded=True):
            st.dataframe(chinese_frame(latest_quotes), use_container_width=True, hide_index=True)
    except Exception as exc:
        st.warning(f"行情文件存在，但暂时无法显示概览：{chinese_error(exc)}")

    training_horizon = st.selectbox(
        "训练模型周期（交易日）",
        options=[1, 18],
        index=0,
        key="training_horizon",
    )
    if st.button("训练 LightGBM 模型"):
        try:
            with st.spinner("正在构建特征并训练模型…"):
                prices, validation = load_validated_prices(config)
                training = build_training_dataset(
                    config,
                    prices,
                    horizon_days=training_horizon,
                )
                model_config = model_config_for_horizon(
                    config,
                    training_horizon,
                )
                report = train_model(
                    training,
                    artifact_path=model_path(config, training_horizon),
                    seed=int(model_config["random_seed"]),
                    minimum_train_dates=int(model_config["minimum_train_dates"]),
                    horizon_days=int(training_horizon),
                    embargo_days=int(
                        model_config.get("embargo_days", model_config["horizon_days"])
                    ),
                    regression_weight=float(model_config["regression_weight"]),
                    probability_weight=float(model_config["probability_weight"]),
                    transaction_cost_bps=float(
                        model_config.get("transaction_cost_bps", 20.0)
                    ),
                    walk_forward_folds=int(
                        model_config.get("walk_forward_folds", 3)
                    ),
                    primary_top_k=int(model_config["top_primary"]),
                )
                write_json(
                    {**report, "validation": validation},
                    config.root
                    / "outputs"
                    / f"training_report_h{training_horizon}.json",
                )
            st.success("训练完成。")
            report_columns = st.columns(3)
            test_ranking = report.get("test_ranking", {})
            report_columns[0].metric("测试期平均排名相关系数", f"{test_ranking.get('rank_ic_mean', 0):.4f}")
            report_columns[1].metric("前列股票平均超额收益", f"{test_ranking.get('top_k_mean_excess_return', 0):.2%}")
            report_columns[2].metric("前列股票跑赢比例", f"{test_ranking.get('top_k_outperform_rate', 0):.2%}")
        except Exception as exc:
            st.error(f"训练失败：{chinese_error(exc)}")


def ranking_page(config: Settings) -> None:
    st.subheader("模型前50名")
    horizon_days = st.selectbox(
        "预测周期（交易日）",
        options=[1, 18],
        index=0,
        key="ranking_horizon_selector",
    )
    use_chronos = st.checkbox("叠加 Chronos-2 预测（较慢，默认关闭）", value=False)
    if not model_path(config, horizon_days).exists():
        st.info("请先在“数据与模型”页训练 LightGBM 模型。")
        return
    if st.button("生成最新前50名", type="primary"):
        try:
            with st.spinner("正在计算特征与横截面排序…"):
                _, ranking = load_ranking(
                    config,
                    use_chronos,
                    horizon_days=horizon_days,
                )
                write_ranking(
                    ranking,
                    config.root
                    / "outputs"
                    / f"latest_top50_h{horizon_days}.csv",
                    int(config.section("model")["top_primary"]),
                )
            st.session_state["ranking"] = ranking
            st.session_state["ranking_horizon_days"] = horizon_days
            st.success("已生成排序，并保存到 outputs/latest_top50.csv。")
        except Exception as exc:
            st.error(f"无法生成排序：{chinese_error(exc)}")

    ranking = st.session_state.get("ranking")
    if isinstance(ranking, pd.DataFrame):
        visible = ranking.head(int(config.section("model")["top_primary"]))
        visible_chinese = chinese_frame(visible)
        st.dataframe(visible_chinese, use_container_width=True, hide_index=True)
        st.download_button("下载前50名表格", csv_bytes(visible_chinese), "PulseStock_前50名.csv", "text/csv")
        st.caption("请从此名单中依据你的经验选出 5–15 支，再进入“人工复核”。")


def review_page(config: Settings) -> None:
    st.subheader("人工复核 → 最终前5名")
    ranking = st.session_state.get("ranking")
    if not isinstance(ranking, pd.DataFrame):
        st.info("请先在“模型前50名”页生成排序。")
        return
    candidates = ranking.head(int(config.section("model")["top_primary"]))["Symbol"].tolist()
    selected = st.multiselect("根据你的判断选择 5–15 支股票", candidates, max_selections=15)
    defaults = config.section("risk")
    left, right = st.columns(2)
    with left:
        equity = st.number_input("账户参考权益（USDT）", min_value=100.0, value=float(defaults["account_equity"]), step=100.0)
    with right:
        risk_pct = st.number_input("单笔最大风险比例", min_value=0.001, max_value=0.03, value=float(defaults["risk_per_trade_pct"]), step=0.001, format="%.3f")
    if len(selected) < 5:
        st.caption(f"还需至少选择 {5 - len(selected)} 支股票。")
        return
    if st.button("生成最终前5名与止盈止损参考", type="primary"):
        try:
            with st.spinner("正在进行相关性调整与风险计划计算…"):
                prices, _ = load_validated_prices(config)
                risk_config = {**defaults, "account_equity": equity, "risk_per_trade_pct": risk_pct}
                reranked, plans = review_candidates(ranking, selected, prices, risk_config, int(config.section("model")["top_final"]))
                write_review(reranked, plans, config.root / "outputs")
            st.session_state["reranked"] = reranked
            st.session_state["plans"] = plans
        except Exception as exc:
            st.error(f"复核失败：{chinese_error(exc)}")
    plans = st.session_state.get("plans")
    reranked = st.session_state.get("reranked")
    if isinstance(plans, pd.DataFrame) and isinstance(reranked, pd.DataFrame):
        st.markdown("#### 最终参考计划")
        plans_chinese = chinese_frame(plans)
        st.dataframe(plans_chinese, use_container_width=True, hide_index=True)
        st.download_button("下载前5名计划表", csv_bytes(plans_chinese), "PulseStock_前5名计划.csv", "text/csv")
        with st.expander("查看人工候选的复核排序"):
            st.dataframe(chinese_frame(reranked), use_container_width=True, hide_index=True)
        st.error("手动下单前，请核对交易标的、报价精度、杠杆、资金费率和平台规则。该计划不会自动执行。")


def main() -> None:
    config = get_settings()
    header(config)
    page = st.radio("功能", ["数据与模型", "模型前50名", "人工复核"], horizontal=True, label_visibility="collapsed")
    if page == "数据与模型":
        data_and_training(config)
    elif page == "模型前50名":
        ranking_page(config)
    else:
        review_page(config)


if __name__ == "__main__":
    main()
