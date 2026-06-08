"""
电商经营日报 —— 全自动化调度中枢
==================================
职责:
  1. 每天凌晨 01:00 自动触发日报流水线
  2. 流水线: 数据库取昨日数据 → 计算指标 → 生成 PDF → 存盘
  3. 提供 trigger_now() 供手动测试 / 补跑
"""

import logging
import sys
from datetime import datetime, timedelta
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

# 项目根目录
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from modules.data_processor import process
from modules.report_generator import generate_pdf_bytes

# ============================================================================
# 日志
# ============================================================================

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("automation")

# ============================================================================
# 配置
# ============================================================================

REPORT_OUTPUT_DIR = ROOT / "data" / "reports"
REPORT_FILENAME_TEMPLATE = "ecommerce_report_{date}.pdf"

# 定时触发: 每天凌晨 01:00
CRON_HOUR = 1
CRON_MINUTE = 0


# ============================================================================
# 核心流水线
# ============================================================================

def run_daily_pipeline(target_date: str | None = None) -> dict:
    """
    执行完整的日报生成流水线。

    流程: 取数据 → 算指标 → 生 PDF → 存盘

    Parameters
    ----------
    target_date : str | None
        目标日期 "YYYY-MM-DD"。默认取昨天。

    Returns
    -------
    dict
        {
            "success": bool,
            "target_date": str,
            "pdf_path": str,
            "pdf_size_kb": float,
            "metrics_snapshot": dict,  # 6 个核心指标的快速摘要
        }
    """
    if target_date is None:
        target_date = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")

    logger.info(f"{'='*55}")
    logger.info(f"日报流水线启动 — 目标日期: {target_date}")
    logger.info(f"{'='*55}")

    try:
        # ---- Step 1: 取数 & 计算指标 ----
        logger.info(f"[1/3] 从数据库拉取 {target_date} 数据并计算指标...")
        result = process(target_date=target_date)

        n_orders = result["metrics"]["total_orders"]["value"]
        n_rows = result["cleaning_summary"]["clean_rows"]
        logger.info(f"      订单数 {n_orders}, 数据行 {n_rows}")

        # ---- Step 2: 生成 PDF ----
        logger.info("[2/3] 生成 PDF 报告...")
        pdf_bytes = generate_pdf_bytes(result)
        logger.info(f"      PDF 大小: {len(pdf_bytes):,} bytes")

        # ---- Step 3: 存盘 ----
        REPORT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        filename = REPORT_FILENAME_TEMPLATE.format(date=target_date)
        pdf_path = REPORT_OUTPUT_DIR / filename

        pdf_path.write_bytes(pdf_bytes)
        logger.info(f"[3/3] 报告已保存: {pdf_path}")

        # ---- 汇总 ----
        m = result["metrics"]
        snapshot = {
            "success": True,
            "target_date": target_date,
            "pdf_path": str(pdf_path),
            "pdf_size_kb": round(len(pdf_bytes) / 1024, 1),
            "metrics_snapshot": {
                key: m[key]["formatted"]
                for key in [
                    "total_sales", "total_orders", "aov",
                    "total_profit", "refund_rate", "refund_amount",
                ]
            },
        }

        logger.info(f"流水线完成! {snapshot['metrics_snapshot']}")
        return snapshot

    except Exception as e:
        logger.error(f"流水线执行失败: {e}", exc_info=True)
        return {
            "success": False,
            "target_date": target_date,
            "error": str(e),
        }


# ============================================================================
# 定时任务包装
# ============================================================================

def scheduled_job():
    """供 APScheduler 调用的包装函数（无参 → 自动取昨天）。"""
    logger.info(">>> 定时任务触发 <<<")
    run_daily_pipeline()


# ============================================================================
# 手动测试
# ============================================================================

def trigger_now(target_date: str | None = None):
    """
    立刻执行一遍完整流水线（供测试 / 补跑）。

    Parameters
    ----------
    target_date : str | None
        不传则取昨天。
    """
    if target_date is None:
        target_date = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")

    print("\n" + "=" * 55)
    print("  trigger_now() — 手动触发日报流水线")
    print("=" * 55)
    print(f"  目标日期: {target_date}")
    print(f"  输出目录: {REPORT_OUTPUT_DIR}")

    snapshot = run_daily_pipeline(target_date=target_date)

    print("\n" + "-" * 55)
    print("  【执行结果】")
    print("-" * 55)

    if snapshot["success"]:
        print(f"  状态       : SUCCESS")
        print(f"  PDF 路径   : {snapshot['pdf_path']}")
        print(f"  PDF 大小   : {snapshot['pdf_size_kb']} KB")
        print(f"\n  核心指标:")
        for label, val in snapshot["metrics_snapshot"].items():
            print(f"    {label:<10s}: {val}")
    else:
        print(f"  状态       : FAILED")
        print(f"  错误信息   : {snapshot['error']}")

    print("=" * 55 + "\n")
    return snapshot


# ============================================================================
# 调度器生命周期
# ============================================================================

_scheduler: BackgroundScheduler | None = None


def start_scheduler():
    """
    启动后台调度器，注册每日凌晨 01:00 的定时任务。

    调用后进入阻塞循环，按 Ctrl+C 优雅退出。
    """
    global _scheduler

    _scheduler = BackgroundScheduler(
        timezone="Asia/Shanghai",
        job_defaults={
            "misfire_grace_time": 600,   # 错过 10 分钟内仍补执行
            "coalesce": True,            # 合并多次积压为一次
        },
    )

    _scheduler.add_job(
        scheduled_job,
        trigger=CronTrigger(hour=CRON_HOUR, minute=CRON_MINUTE),
        id="daily_ecommerce_report",
        name="电商经营日报定时生成",
        replace_existing=True,
    )

    _scheduler.start()

    logger.info(f"调度器已启动 — 每日 {CRON_HOUR:02d}:{CRON_MINUTE:02d} 执行")
    logger.info("按 Ctrl+C 停止")

    try:
        # 保持主线程存活
        while True:
            import time
            time.sleep(60)
    except (KeyboardInterrupt, SystemExit):
        stop_scheduler()


def stop_scheduler():
    """优雅关闭调度器。"""
    global _scheduler
    if _scheduler and _scheduler.running:
        _scheduler.shutdown(wait=True)
        logger.info("调度器已关闭")


# ============================================================================
# 入口
# ============================================================================

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="电商经营日报自动化调度中枢",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
运行模式:
  python main_automation.py                   生产模式 — 启动定时调度器
  python main_automation.py --now             测试模式 — 立刻执行一遍流水线
  python main_automation.py --date 2026-06-06 补跑指定日期
        """,
    )
    parser.add_argument(
        "--now", action="store_true",
        help="立刻执行一遍日报流水线（不启动调度器）",
    )
    parser.add_argument(
        "--date", type=str, default=None,
        help="指定目标日期 YYYY-MM-DD（与 --now 联用；不传默认昨天）",
    )

    args = parser.parse_args()

    if args.now:
        # ---- 测试模式 ----
        trigger_now(target_date=args.date)
    else:
        # ---- 生产模式 ----
        print("\n" + "=" * 55)
        print("  电商经营日报 — 全自动化调度中枢")
        print("=" * 55)
        print(f"  调度规则 : 每日 {CRON_HOUR:02d}:{CRON_MINUTE:02d} (Asia/Shanghai)")
        print(f"  输出目录 : {REPORT_OUTPUT_DIR}")
        print(f"  当前时间 : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        print("=" * 55 + "\n")
        start_scheduler()
