"""
自动化调度与告警引擎
====================
职责:
  1. 每日定时执行诊断流水线 (process → generate_insight)
  2. 检查退款率 / 利润率等阈值
  3. 触发告警 (mock webhook → 企业微信/邮件)
  4. 记录每日快照到 daily_snapshots 表供趋势分析

集成方式:
  在 app.py 中调用 scheduler.start() 启动后台线程，
  不影响 Streamlit 主线程的交互性能。
"""

import json
import logging
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Optional

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

logger = logging.getLogger(__name__)

# ============================================================================
# 数据库路径
# ============================================================================

_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "ecommerce.db"


# ============================================================================
# 每日快照表 DDL
# ============================================================================

_SNAPSHOT_DDL = """
CREATE TABLE IF NOT EXISTS daily_snapshots (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    report_date     TEXT NOT NULL UNIQUE,       -- 报表日期 "YYYY-MM-DD"
    total_sales     REAL DEFAULT 0.0,
    total_orders    INTEGER DEFAULT 0,
    aov             REAL DEFAULT 0.0,
    total_profit    REAL DEFAULT 0.0,
    refund_rate     REAL DEFAULT 0.0,
    refund_amount   REAL DEFAULT 0.0,
    alert_triggered INTEGER DEFAULT 0,          -- 0/1 是否触发告警
    alert_message   TEXT DEFAULT '',
    insight         TEXT DEFAULT '',            -- AI 诊断摘要
    snapshot_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""

_ALERT_LOG_DDL = """
CREATE TABLE IF NOT EXISTS alert_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    report_date     TEXT NOT NULL,
    alert_type      TEXT NOT NULL,              -- refund_rate | negative_profit | channel_concentration
    severity        TEXT NOT NULL,              -- yellow | red
    message         TEXT NOT NULL,
    webhook_sent    INTEGER DEFAULT 0,
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""


def _ensure_tables():
    try:
        conn = sqlite3.connect(str(_DB_PATH))
        conn.execute(_SNAPSHOT_DDL)
        conn.execute(_ALERT_LOG_DDL)
        conn.commit()
        conn.close()
    except Exception as e:
        logger.warning(f"调度表初始化失败 (DB 可能未建): {e}")


# ============================================================================
# 核心诊断 Job
# ============================================================================

def _daily_diagnostic_job():
    """
    每日诊断任务 — 由 APScheduler 触发。
    执行 process() + 阈值检查 + 快照写入。
    """
    from modules.data_processor import process
    from modules.agent_analyst import generate_insight

    # 默认处理昨天的数据 (T+1 日报)
    target_date = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    logger.info(f"[Scheduler] 开始每日诊断: {target_date}")

    # ---- Step 1: 数据处理 ----
    try:
        result = process(target_date=target_date)
    except Exception as e:
        logger.error(f"[Scheduler] 数据加载失败 ({target_date}): {e}")
        return

    metrics = result["metrics"]

    # ---- Step 2: AI 诊断 ----
    try:
        insight_output = generate_insight(metrics, target_date)
        insight_text = insight_output.get("insight", "") if isinstance(insight_output, dict) else str(insight_output)
    except Exception as e:
        logger.warning(f"[Scheduler] AI 诊断失败: {e}")
        insight_text = ""

    # ---- Step 3: 阈值检查 ----
    alerts = _check_thresholds(metrics, target_date)

    # ---- Step 4: 写入快照 ----
    _write_snapshot(target_date, metrics, insight_text, alerts)

    # ---- Step 5: 触发告警 ----
    for alert in alerts:
        _fire_alert(alert)

    logger.info(
        f"[Scheduler] 完成: {target_date} | "
        f"GMV={metrics['total_sales']['formatted']} | "
        f"退款率={metrics['refund_rate']['formatted']} | "
        f"告警={len(alerts)}条"
    )


# ============================================================================
# 阈值检测
# ============================================================================

def _check_thresholds(metrics: Dict[str, Any], target_date: str) -> list:
    """
    检查核心指标是否触发告警阈值。

    Returns
    -------
    list[dict]
        触发的告警列表，每项: {report_date, alert_type, severity, message}
    """
    alerts = []

    refund_rate = metrics["refund_rate"]["value"]
    total_profit = metrics["total_profit"]["value"]
    total_sales = metrics["total_sales"]["value"]

    # ---- 退款率告警 ----
    if refund_rate > 10:
        alerts.append({
            "report_date": target_date,
            "alert_type": "refund_rate",
            "severity": "red",
            "message": (
                f"退款率 {refund_rate:.2f}% 触发红色预警 (>10%)。"
                f"当日 GMV CNY {total_sales:,.0f}，退款金额 CNY {metrics['refund_amount']['value']:,.0f}。"
                f"建议立即排查高退款商品和渠道。"
            ),
        })
    elif refund_rate > 5:
        alerts.append({
            "report_date": target_date,
            "alert_type": "refund_rate",
            "severity": "yellow",
            "message": (
                f"退款率 {refund_rate:.2f}% 触发黄色预警 (>5%)。"
                f"建议关注退款趋势，48 小时内完成归因分析。"
            ),
        })

    # ---- 亏损告警 ----
    if total_profit < 0:
        profit_margin = (total_profit / total_sales * 100) if total_sales > 0 else 0
        alerts.append({
            "report_date": target_date,
            "alert_type": "negative_profit",
            "severity": "red",
            "message": (
                f"当日净亏损 CNY {abs(total_profit):,.0f}，利润率 {profit_margin:.1f}%。"
                f"请立即核查成本与退款明细。"
            ),
        })

    # ---- 渠道集中度告警 ----
    channels = metrics.get("top10_channels", [])
    if channels and total_sales > 0:
        top_ch = channels[0]
        ch_concentration = top_ch["amount"] / total_sales * 100
        if ch_concentration > 50:
            alerts.append({
                "report_date": target_date,
                "alert_type": "channel_concentration",
                "severity": "yellow",
                "message": (
                    f"渠道「{top_ch['name']}」贡献了 {ch_concentration:.0f}% 的 GMV，"
                    f"过度依赖单一渠道存在平台政策风险。"
                ),
            })

    return alerts


# ============================================================================
# 告警触发
# ============================================================================

def _fire_alert(alert: dict):
    """
    触发告警 — 当前版本 mock webhook + 写入 alert_log。
    生产环境可替换为真实企业微信/钉钉/邮件推送。
    """
    import time

    logger.info(
        f"[Alert] [{alert['severity'].upper()}] {alert['alert_type']}: "
        f"{alert['message'][:100]}..."
    )

    # ---- Mock webhook 推送 ----
    try:
        # 模拟 100ms API 调用
        time.sleep(0.1)
        webhook_sent = 1
    except Exception:
        webhook_sent = 0

    # ---- 写入告警日志 ----
    try:
        conn = sqlite3.connect(str(_DB_PATH))
        conn.execute(
            """INSERT INTO alert_log (report_date, alert_type, severity, message, webhook_sent)
               VALUES (?, ?, ?, ?, ?)""",
            (alert["report_date"], alert["alert_type"], alert["severity"],
             alert["message"], webhook_sent),
        )
        conn.commit()
        conn.close()
    except Exception as e:
        logger.warning(f"告警日志写入失败: {e}")


# ============================================================================
# 快照持久化
# ============================================================================

def _write_snapshot(
    target_date: str,
    metrics: Dict[str, Any],
    insight: str,
    alerts: list,
):
    """将每日经营快照写入 daily_snapshots 表 (UPSERT)。"""
    try:
        conn = sqlite3.connect(str(_DB_PATH))
        conn.execute(
            """INSERT INTO daily_snapshots
               (report_date, total_sales, total_orders, aov, total_profit,
                refund_rate, refund_amount, alert_triggered, alert_message, insight)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(report_date) DO UPDATE SET
                total_sales=excluded.total_sales,
                total_orders=excluded.total_orders,
                aov=excluded.aov,
                total_profit=excluded.total_profit,
                refund_rate=excluded.refund_rate,
                refund_amount=excluded.refund_amount,
                alert_triggered=excluded.alert_triggered,
                alert_message=excluded.alert_message,
                insight=excluded.insight,
                snapshot_at=CURRENT_TIMESTAMP""",
            (
                target_date,
                metrics["total_sales"]["value"],
                metrics["total_orders"]["value"],
                metrics["aov"]["value"],
                metrics["total_profit"]["value"],
                metrics["refund_rate"]["value"],
                metrics["refund_amount"]["value"],
                1 if alerts else 0,
                json.dumps(alerts, ensure_ascii=False) if alerts else "",
                insight[:1000] if insight else "",  # 截断过长文本
            ),
        )
        conn.commit()
        conn.close()
        logger.info(f"[Snapshot] {target_date} 快照已写入")
    except Exception as e:
        logger.warning(f"快照写入失败 ({target_date}): {e}")


# ============================================================================
# 调度器生命周期
# ============================================================================

_scheduler: Optional[BackgroundScheduler] = None


def start(cron_hour: int = 9, cron_minute: int = 7):
    """
    启动后台调度器。

    Parameters
    ----------
    cron_hour : int
        每日执行时间 (小时, 24h 制), 默认 9:07 (避开整点高峰)。
    cron_minute : int
        每日执行时间 (分钟)。
    """
    global _scheduler

    if _scheduler is not None:
        logger.warning("调度器已在运行中，跳过重复启动")
        return

    # 确保表存在
    _ensure_tables()

    _scheduler = BackgroundScheduler(
        daemon=True,
        job_defaults={"misfire_grace_time": 300},  # 5 分钟容错窗口
    )

    _scheduler.add_job(
        _daily_diagnostic_job,
        trigger=CronTrigger(hour=cron_hour, minute=cron_minute),
        id="daily_diagnostic",
        name="每日经营诊断与告警",
        replace_existing=True,
    )

    _scheduler.start()
    logger.info(f"[Scheduler] 已启动 — 每日 {cron_hour:02d}:{cron_minute:02d} 执行诊断")


def stop():
    """停止调度器 (应用退出时调用)。"""
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
        logger.info("[Scheduler] 已停止")


def is_running() -> bool:
    return _scheduler is not None and _scheduler.running


def run_now():
    """立即执行一次诊断 (用于手动触发 / 调试)。"""
    logger.info("[Scheduler] 手动触发诊断...")
    _daily_diagnostic_job()
