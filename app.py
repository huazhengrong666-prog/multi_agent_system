import sys
from datetime import datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv
load_dotenv()  # 必须在 import config 之前加载，确保环境变量就绪

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

# 项目根目录加入 path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from modules.agent_analyst import generate_insight
from modules.data_processor import process
from modules.db_manager import DatabaseManager
from modules.exceptions import (
    DataNotFoundError,
    DatabaseConnectionError,
    AgentWorkflowError,
    ReportGenerationError,
)
from modules.report_generator import generate_pdf_bytes
from config import (
    REPORT_CONFIG,
    UI_CONFIG,
    WARNING_THRESHOLDS,
    FIELD_MAPPING,
)

# ============================================================================
# 页面配置
# ============================================================================

st.set_page_config(
    page_title=UI_CONFIG["page_title"],
    page_icon=UI_CONFIG["page_icon"],
    layout=UI_CONFIG["layout"],
)

# ============================================================================
# 全局样式（暗黑高级感 UI）
# ============================================================================

st.markdown("""
<style>
    /* 主容器边距 */
    .block-container {
        padding-top: 1.5rem;
        padding-bottom: 0rem;
    }

    /* 指标卡片 */
    .metric-card {
        background: linear-gradient(135deg, #ffffff 0%, #f8f9fa 100%);
        border-radius: 12px;
        padding: 1.4rem 1.2rem;
        box-shadow: 0 2px 8px rgba(0,0,0,0.06);
        border: 1px solid #e9ecef;
        transition: transform 0.15s;
    }
    .metric-card:hover {
        transform: translateY(-2px);
        box-shadow: 0 4px 16px rgba(0,0,0,0.10);
    }
    .metric-label {
        font-size: 0.8rem;
        color: #6c757d;
        font-weight: 500;
        letter-spacing: 0.5px;
        text-transform: uppercase;
        margin-bottom: 0.4rem;
    }
    .metric-value {
        font-size: 1.8rem;
        font-weight: 700;
        color: #212529;
        line-height: 1.2;
    }
    .metric-sub {
        font-size: 0.75rem;
        color: #adb5bd;
        margin-top: 0.3rem;
    }

    /* 预警卡片 */
    .metric-card.warning {
        background: linear-gradient(135deg, #fff5f5 0%, #ffe0e0 100%);
        border: 1.5px solid #ff6b6b;
    }
    .metric-card.warning .metric-value {
        color: #e03131;
    }
    .warning-badge {
        display: inline-block;
        background: #e03131;
        color: white;
        font-size: 0.7rem;
        font-weight: 600;
        padding: 2px 8px;
        border-radius: 10px;
        margin-top: 0.4rem;
    }

    /* 标题区 */
    .dashboard-title {
        font-size: 2rem;
        font-weight: 800;
        color: #212529;
        margin-bottom: 0;
    }
    .dashboard-subtitle {
        font-size: 0.9rem;
        color: #868e96;
        font-weight: 400;
        margin-top: -0.3rem;
    }

    /* 分割线 */
    .divider {
        height: 1px;
        background: linear-gradient(to right, #dee2e6, transparent);
        margin: 1.5rem 0;
    }
</style>
""", unsafe_allow_html=True)


# ============================================================================
# 数据加载（带缓存）
# ============================================================================

@st.cache_data(ttl=60)
def load_dashboard_data(target_date: str) -> dict:
    """从 SQLite 加载指定日期的指标数据。"""
    return process(target_date=target_date)


@st.cache_data(ttl=300)
def load_trend_data(end_date: str, days: int = 30) -> pd.DataFrame:
    """
    从 SQLite 加载近 N 天的原始订单数据，供趋势图使用。

    Parameters
    ----------
    end_date : str
        截止日期 "YYYY-MM-DD"。
    days : int
        向前回溯天数。

    Returns
    -------
    pd.DataFrame
        近 N 天全部订单（英文字段名）。
    """
    end_dt = datetime.strptime(end_date, "%Y-%m-%d")
    start_dt = end_dt - timedelta(days=days - 1)
    start_str = start_dt.strftime("%Y-%m-%d")

    db = DatabaseManager()
    df = db.query_by_date(start_str, end_date)
    return df


def get_latest_date_with_data() -> str:
    """查询数据库中最近一天有数据的日期，作为 date_input 默认值。"""
    try:
        db = DatabaseManager()
        info = db.get_table_info()
        if info["date_to"] and info["total_rows"] > 0:
            # date_to 是 datetime 对象或字符串
            date_to = info["date_to"]
            if hasattr(date_to, "strftime"):
                return date_to.strftime("%Y-%m-%d")
            return str(date_to)[:10]
    except (DatabaseConnectionError, OSError, ValueError):
        pass
    # fallback: 昨天
    return (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")


def has_data_for_date(target_date: str) -> bool:
    """快速检查某日期是否有订单数据（绕过 process 全流程）。"""
    try:
        db = DatabaseManager()
        df = db.query_by_date(target_date, target_date)
        return not df.empty
    except (DatabaseConnectionError, OSError):
        return False


# ============================================================================
# 辅助函数
# ============================================================================

def _build_metric_card(label: str, value_str: str, sub_text: str = "",
                       is_warning: bool = False) -> str:
    """构建指标卡片 HTML。"""
    css_class = "metric-card warning" if is_warning else "metric-card"
    html = f"""
    <div class="{css_class}">
        <div class="metric-label">{label}</div>
        <div class="metric-value">{value_str}</div>
    """
    if sub_text:
        html += f'<div class="metric-sub">{sub_text}</div>'
    if is_warning:
        html += '<div class="warning-badge">WARNING</div>'
    html += "</div>"
    return html


def _check_refund_warning(refund_rate: float) -> bool:
    """检查退款率是否触发预警。"""
    for t in WARNING_THRESHOLDS:
        if t.metric_key == "refund_rate":
            if refund_rate / 100 > t.yellow_max:
                return True
    return False


def _build_daily_trend(df: pd.DataFrame) -> go.Figure:
    """构建每日销售额趋势折线图。"""
    order_time_col = FIELD_MAPPING.get("下单时间", "order_time")
    amount_col = FIELD_MAPPING.get("成交金额", "amount")
    refund_amt_col = FIELD_MAPPING.get("退款金额", "refund_amount")

    if df.empty:
        fig = go.Figure()
        fig.update_layout(title="暂无趋势数据")
        return fig

    df = df.copy()
    df["_date"] = pd.to_datetime(df[order_time_col], format="mixed", errors="coerce").dt.date

    # 按日聚合
    daily = (
        df.groupby("_date")
        .agg(
            gross_sales=(amount_col, "sum"),
            refunds=(refund_amt_col, "sum"),
            orders=(amount_col, "count"),
        )
        .reset_index()
    )
    daily["net_sales"] = daily["gross_sales"] - daily["refunds"]
    daily = daily.sort_values("_date")

    fig = go.Figure()

    # 净销售额面积
    fig.add_trace(go.Scatter(
        x=daily["_date"],
        y=daily["net_sales"],
        mode="lines",
        name="净销售额",
        line=dict(color="#4c6ef5", width=2.5),
        fill="tozeroy",
        fillcolor="rgba(76, 110, 245, 0.08)",
        hovertemplate="%{x}<br>净销售额: CNY %{y:,.0f}<extra></extra>",
    ))

    # 退款金额虚线
    fig.add_trace(go.Scatter(
        x=daily["_date"],
        y=daily["refunds"],
        mode="lines",
        name="退款金额",
        line=dict(color="#ff6b6b", width=1.5, dash="dot"),
        hovertemplate="%{x}<br>退款: CNY %{y:,.0f}<extra></extra>",
    ))

    fig.update_layout(
        title=dict(
            text="每日销售额趋势",
            font=dict(size=16, color="#212529"),
            x=0,
        ),
        xaxis=dict(
            title=None,
            gridcolor="#f1f3f5",
            tickformat="%m/%d",
        ),
        yaxis=dict(
            title="金额 (CNY)",
            gridcolor="#f1f3f5",
            tickprefix="",
        ),
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="right",
            x=1,
        ),
        margin=dict(t=40, r=20, b=40, l=20),
        plot_bgcolor="white",
        paper_bgcolor="white",
        hovermode="x unified",
    )

    return fig


def _build_channel_pie(metrics: dict) -> go.Figure:
    """构建 Top 10 渠道贡献饼图。"""
    channels = metrics.get("top10_channels", [])

    if not channels:
        fig = go.Figure()
        fig.update_layout(title="暂无渠道数据")
        return fig

    labels = [ch["name"] for ch in channels]
    values = [ch["amount"] for ch in channels]

    colors = px.colors.qualitative.Set3[:len(labels)]

    fig = go.Figure(data=[
        go.Pie(
            labels=labels,
            values=values,
            hole=0.45,
            marker=dict(colors=colors, line=dict(color="white", width=2)),
            textinfo="label+percent",
            textfont=dict(size=12),
            hovertemplate="%{label}<br>CNY %{value:,.0f}<br>占比: %{percent}<extra></extra>",
        )
    ])

    fig.update_layout(
        title=dict(
            text="Top 10 渠道贡献占比",
            font=dict(size=16, color="#212529"),
            x=0,
        ),
        margin=dict(t=40, r=20, b=40, l=20),
        paper_bgcolor="white",
        showlegend=False,
    )

    return fig


# ============================================================================
# 页面渲染
# ============================================================================

def render():
    """渲染整个看板页面。"""

    # ---- 标题区 ----
    st.markdown(
        f'<h1 class="dashboard-title">{REPORT_CONFIG["title"]}</h1>',
        unsafe_allow_html=True,
    )

    # ---- 日期选择器 ----
    default_date_str = get_latest_date_with_data()
    try:
        default_date = datetime.strptime(default_date_str, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        default_date = (datetime.now() - timedelta(days=1)).date()

    # 日期范围: 数据库中最早 ~ 最晚
    try:
        db = DatabaseManager()
        info = db.get_table_info()
        min_date = info.get("date_from")
        max_date = info.get("date_to")
        if hasattr(min_date, "date"):
            min_date = min_date.date()
        elif hasattr(min_date, "strftime"):
            min_date = datetime.strptime(min_date.strftime("%Y-%m-%d"), "%Y-%m-%d").date()
        else:
            min_date = default_date - timedelta(days=90)

        if hasattr(max_date, "date"):
            max_date = max_date.date()
        elif hasattr(max_date, "strftime"):
            max_date = datetime.strptime(max_date.strftime("%Y-%m-%d"), "%Y-%m-%d").date()
        else:
            max_date = default_date
    except (DatabaseConnectionError, ValueError, TypeError):
        min_date = default_date - timedelta(days=90)
        max_date = default_date

    selected_date = st.date_input(
        "选择报表日期",
        value=default_date,
        min_value=min_date,
        max_value=max_date,
        format="YYYY-MM-DD",
        help="选择要查看的日报日期。系统将从数据库实时拉取该日经营数据。",
    )

    target_date_str = selected_date.strftime("%Y-%m-%d")

    # ---- 数据加载 ----
    with st.spinner(f"正在加载 {target_date_str} 经营数据..."):
        try:
            result = load_dashboard_data(target_date_str)
        except DataNotFoundError:
            st.info("当前日期无交易数据，请选择其他日期。", icon="📅")
            st.stop()
        except DatabaseConnectionError as e:
            st.error(f"数据库连接失败，请联系管理员。")
            st.stop()
        except Exception as e:
            st.error(f"数据加载失败: {e}")
            st.stop()

    metrics = result["metrics"]
    df = result["data"]
    cleaning = result["cleaning_summary"]

    # ---- 空数据容错 ----
    if df.empty or metrics.get("total_orders", {}).get("value", 0) == 0:
        st.info(
            f"当前日期（{target_date_str}）无交易数据。"
            f"请选择其他日期查看报表。",
            icon="📅",
        )
        st.markdown(
            "<p style='text-align:center;color:#868e96;margin-top:3rem;'>"
            "💡 提示：请从上方日期选择器中切换到一个有订单记录的日期。"
            "</p>",
            unsafe_allow_html=True,
        )
        # 仍然显示侧边栏（空的也行）
        with st.sidebar:
            st.markdown("### 报告导出")
            st.caption("当前日期无数据，无法生成报告。")
        return  # ← 停止渲染，不显示下方图表和卡片

    # ---- 侧边栏：导出 ----
    with st.sidebar:
        st.markdown("### 报告导出")
        st.markdown(
            "<p style='font-size:0.8rem;color:#868e96;'>一键下载 PDF 日报，包含完整<br>"
            "指标数据与预警分析。</p>",
            unsafe_allow_html=True,
        )
        st.divider()

        pdf_bytes = generate_pdf_bytes(result)
        pdf_filename = f"ecommerce_report_{target_date_str}.pdf"

        st.download_button(
            label="下载 PDF 日报",
            data=pdf_bytes,
            file_name=pdf_filename,
            mime="application/pdf",
            type="primary",
            use_container_width=True,
        )
        st.caption(f"文件大小: {len(pdf_bytes):,} bytes")

    # ---- 副标题栏 ----
    st.markdown(
        f'<p class="dashboard-subtitle">'
        f'{REPORT_CONFIG["subtitle"]} &nbsp; | &nbsp; '
        f'报表日期: {target_date_str} &nbsp; | &nbsp; '
        f'数据更新: {result["processed_at"]} &nbsp; | &nbsp; '
        f'清洗后 {cleaning["clean_rows"]:,} 条记录'
        f'</p>',
        unsafe_allow_html=True,
    )
    st.markdown('<div class="divider"></div>', unsafe_allow_html=True)

    # ---- 4 大核心指标卡片 ----
    refund_rate = metrics["refund_rate"]["value"]
    is_refund_warn = _check_refund_warning(refund_rate)

    cols = st.columns(4)

    card_specs = [
        (0, "总销售额",   metrics["total_sales"]["formatted"].replace("CNY ", ""), "", False),
        (1, "总订单数",   metrics["total_orders"]["formatted"], "", False),
        (2, "客单价",     metrics["aov"]["formatted"].replace("CNY ", ""), "", False),
        (3, "退款率",     metrics["refund_rate"]["formatted"], "", is_refund_warn),
    ]

    for col_idx, label, value_str, sub, warn in card_specs:
        with cols[col_idx]:
            st.markdown(
                _build_metric_card(label, value_str, sub, is_warning=warn),
                unsafe_allow_html=True,
            )

    # ---- AI 诊断中枢 ----
    insight_output = generate_insight(metrics, target_date_str)

    # ---- 鲁棒性: 兼容旧版 string 和新版 dict 两种返回值 ----
    if isinstance(insight_output, dict):
        insight = insight_output.get("insight", "")
        executed_actions = insight_output.get("executed_actions", [])
    elif isinstance(insight_output, str):
        # 降级: 旧版或异常路径返回了纯字符串
        insight = insight_output
        executed_actions = []
    else:
        insight = str(insight_output)
        executed_actions = []

    # 判断来源标识
    is_mock = insight.startswith("[AI 预生成]")
    insight_badge = (
        '<span style="'
        'background:#6c757d;color:#fff;font-size:0.65rem;font-weight:600;'
        'padding:2px 8px;border-radius:10px;margin-left:8px;'
        '">MOCK</span>'
        if is_mock else
        '<span style="'
        'background:linear-gradient(135deg,#4c6ef5,#7c3aed);color:#fff;font-size:0.65rem;font-weight:600;'
        'padding:2px 8px;border-radius:10px;margin-left:8px;'
        '">AI</span>'
    )
    insight_clean = insight.replace("[AI 预生成] ", "") if is_mock else insight

    st.markdown(
        f"""
        <div style="
            background: linear-gradient(135deg, #1a1b1e 0%, #25262b 100%);
            border: 1px solid #373a40;
            border-left: 4px solid #4c6ef5;
            border-radius: 10px;
            padding: 1.2rem 1.4rem;
            margin-top: 0.8rem;
            box-shadow: 0 2px 12px rgba(76, 110, 245, 0.10);
        ">
            <div style="
                font-size: 0.75rem;
                font-weight: 600;
                color: #909296;
                letter-spacing: 1px;
                text-transform: uppercase;
                margin-bottom: 0.6rem;
            ">
                🧠 首席分析师诊断{insight_badge}
            </div>
            <div style="
                font-size: 0.88rem;
                line-height: 1.75;
                color: #c1c2c5;
                font-weight: 400;
            ">
                {insight_clean}
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # ---- ⚡ 系统自动化反制日志 (v4.0 Action Execution) ----
    if executed_actions:
        st.markdown("---")
        st.markdown(
            """
            <div style="
                font-size: 0.72rem;
                font-weight: 700;
                color: #51cf66;
                letter-spacing: 1.5px;
                text-transform: uppercase;
                margin-bottom: 0.5rem;
                font-family: 'Courier New', monospace;
            ">
                ⚡ 系统自动化反制日志 · ACTION EXECUTION LOG
            </div>
            """,
            unsafe_allow_html=True,
        )

        for action in executed_actions:
            success = action.get("success", False)
            action_type = action.get("action_type", "UNKNOWN")
            target = action.get("target", "unknown")
            message = action.get("message", "")
            latency = action.get("latency_ms", "-")
            timestamp = action.get("timestamp", "")

            border_color = "#2b8a3e" if success else "#e03131"
            bg_gradient_start = "#1a3a1e" if success else "#3a1a1a"
            bg_gradient_end = "#1e2e1e" if success else "#2e1a1a"
            icon = "✓" if success else "✗"

            st.markdown(
                f"""
                <div style="
                    background: linear-gradient(135deg, {bg_gradient_start} 0%, {bg_gradient_end} 100%);
                    border: 1px solid {border_color};
                    border-left: 4px solid {border_color};
                    border-radius: 8px;
                    padding: 1rem 1.2rem;
                    margin-bottom: 0.6rem;
                    font-family: 'Courier New', Consolas, monospace;
                    box-shadow: 0 1px 6px rgba(81, 207, 102, 0.08);
                ">
                    <div style="display: flex; align-items: center; margin-bottom: 0.4rem;">
                        <span style="
                            background: {'#2b8a3e' if success else '#c92a2a'};
                            color: #fff;
                            font-size: 0.65rem;
                            font-weight: 700;
                            padding: 2px 8px;
                            border-radius: 4px;
                            margin-right: 10px;
                        ">{icon} {'SUCCESS' if success else 'FAILED'}</span>
                        <span style="
                            color: #51cf66;
                            font-size: 0.78rem;
                            font-weight: 700;
                        ">[{action_type}] → {target}</span>
                    </div>
                    <div style="
                        color: #909296;
                        font-size: 0.7rem;
                        line-height: 1.6;
                    ">
                        {message}
                    </div>
                    <div style="
                        color: #5c5f66;
                        font-size: 0.65rem;
                        margin-top: 0.4rem;
                        display: flex;
                        gap: 20px;
                    ">
                        <span>🕐 {timestamp[:19]}</span>
                        <span>⏱ 延迟: {latency}ms</span>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )

    # ---- 预警条 ----
    if is_refund_warn:
        st.markdown(
            f"""
            <div style="
                background: #fff5f5;
                border-left: 4px solid #ff6b6b;
                padding: 0.6rem 1rem;
                border-radius: 6px;
                margin-top: 1rem;
                font-size: 0.85rem;
                color: #c92a2a;
            ">
                <strong>退款率预警</strong> &mdash;
                当前退款率 <strong>{refund_rate:.2f}%</strong>，已超过 {_get_warning_threshold("refund_rate"):.0%} 警戒线。建议排查商品质量、物流时效和客服响应。
            </div>
            """,
            unsafe_allow_html=True,
        )

    # ---- 图表区 ----
    st.markdown('<div class="divider"></div>', unsafe_allow_html=True)

    chart_col1, chart_col2 = st.columns([3, 2])

    with chart_col1:
        # 趋势图：从 DB 拉近 30 天数据（含选中日期）
        df_trend = load_trend_data(target_date_str, days=30)
        fig_trend = _build_daily_trend(df_trend)
        st.plotly_chart(fig_trend, use_container_width=True, config={"displayModeBar": False})

    with chart_col2:
        fig_pie = _build_channel_pie(metrics)
        st.plotly_chart(fig_pie, use_container_width=True, config={"displayModeBar": False})

    # ---- 底部信息 ----
    st.markdown('<div class="divider"></div>', unsafe_allow_html=True)
    st.caption(
        f"数据日期: {result['target_date']} | "
        f"来源: {result['source']} | "
        f"原始 {cleaning['raw_rows']} 行 → 清洗后 {cleaning['clean_rows']} 行 | "
        f"丢弃空值 {cleaning.get('dropped_null_critical', 0)} 行 | "
        f"去重 {cleaning.get('dropped_duplicates', 0)} 行"
    )


def _get_warning_threshold(metric_key: str) -> float:
    """获取某指标的预警阈值。"""
    for t in WARNING_THRESHOLDS:
        if t.metric_key == metric_key:
            return t.yellow_max
    return float("inf")


# ============================================================================
# 后台调度器
# ============================================================================

def _init_scheduler():
    """启动后台定时诊断引擎（仅在生产环境 / Streamlit 主线程中调用一次）。"""
    try:
        from modules.scheduler import start, is_running
        if not is_running():
            start(cron_hour=9, cron_minute=7)  # 每日 09:07 自动诊断
    except Exception:
        # 调度器启动失败不应阻止看板正常使用
        pass


# ============================================================================
# 入口
# ============================================================================

if __name__ == "__main__":
    _init_scheduler()
    render()
