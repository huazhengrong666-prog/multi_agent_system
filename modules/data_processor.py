"""
电商经营日报 —— 数据处理模块 (Phase C 重构版)
==============================================
职责：
  1. 从 SQLite 数据库按日期拉取订单数据
  2. 执行多步数据清洗（空值、重复、格式、异常值）
  3. 计算 8 大核心经营指标
  4. 返回干净的 Dict 结构，与前端 / PDF 完全解耦

Phase C 变化:
  - 移除 CSV 直接读取，改为 DatabaseManager SQL 查询
  - process() 新增 target_date 参数，支持单日精准计算
  - 输出 dict 结构不变，对 app.py / report_generator.py 完全透明
"""

import logging
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

# 项目根目录加入 path，确保可导入 config 和 db_manager
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import (
    DATA_PROCESSING_CONFIG,
    FIELD_MAPPING,
    KNOWN_CHANNELS,
    REQUIRED_COLUMNS,
    NUMERIC_COLUMNS,
    get_label,
)
from modules.db_manager import DatabaseManager

# ============================================================================
# 日志配置
# ============================================================================

logging.basicConfig(
    level=logging.INFO,
    format="[%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)


# ============================================================================
# 1. 从数据库加载数据
# ============================================================================

# 默认数据库路径
DEFAULT_DB_PATH = str(
    Path(__file__).resolve().parent.parent / "data" / "ecommerce.db"
)


def _load_from_db(target_date: str, db_path: str = DEFAULT_DB_PATH) -> pd.DataFrame:
    """
    从 SQLite 数据库按日期拉取订单数据。

    Parameters
    ----------
    target_date : str
        目标日期 "YYYY-MM-DD"。
    db_path : str
        数据库文件路径。

    Returns
    -------
    pd.DataFrame
        该日全部订单（英文字段名）。
    """
    db = DatabaseManager(db_path)
    df = db.query_by_date(target_date, target_date)

    if df.empty:
        logger.warning(f"数据库中无 {target_date} 的订单数据")

    logger.info(f"从 DB 加载 {target_date}: {len(df)} 行")
    return df


# ============================================================================
# 2. 数据清洗核心
# ============================================================================

def clean_data(df: pd.DataFrame) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    """
    对原始数据执行完整清洗流水线。

    清洗步骤（按顺序）：
      1. 验证必填列
      2. 列名映射（中文 → 英文）
      3. 丢弃关键列为空的无效行
      4. 补全空值
      5. 去重（按订单号）
      6. 日期解析
      7. 数值类型转换
      8. 布尔字段规范化
      9. 金额异常值处理（IQR）
      10. 渠道规范化

    Parameters
    ----------
    df : pd.DataFrame
        原始数据

    Returns
    -------
    tuple[pd.DataFrame, dict]
        (清洗后数据, 清洗摘要)
    """
    summary: Dict[str, Any] = {
        "raw_rows": len(df),
        "raw_columns": len(df.columns),
        "steps": [],
    }

    # ---- 第 1 步: 验证必填列 ----
    # 兼容中文列名（CSV）和英文列名（DB）
    existing_en = set(df.columns)
    required_en = {FIELD_MAPPING.get(c, c) for c in REQUIRED_COLUMNS}
    missing_en = required_en - existing_en

    # 如果缺少英文列名，检查是否因为列名还是中文
    if missing_en:
        # 再按中文列名检查
        existing_cn = set(df.columns)
        missing_cn = [c for c in REQUIRED_COLUMNS if c not in existing_cn]
        if not missing_cn:
            # 列名是中文的，后续步骤会做映射
            pass
        else:
            raise ValueError(
                f"缺少必填列: {missing_cn}. 当前列: {list(df.columns)}"
            )
    logger.info("→ 必填列验证通过")

    # ---- 第 2 步: 列名映射（中文 → 英文）----
    # 如果列名已经是英文，跳过映射
    is_already_en = required_en.issubset(existing_en)
    if is_already_en:
        logger.info("→ 列名已是英文，跳过映射")
    else:
        actual_mapping = {
            cn: en for cn, en in FIELD_MAPPING.items() if cn in df.columns
        }
        df = df.rename(columns=actual_mapping)
        logger.info(f"→ 列名映射完成: {len(actual_mapping)} 个字段")

    # ---- 第 3 步: 丢弃关键列为空的无效行 ----
    # 通过 FIELD_MAPPING 将中文列名映射为英文，兼容 step 2 之后的列名
    drop_subset = [
        FIELD_MAPPING.get(en, en) for en in DATA_PROCESSING_CONFIG["drop_na_subset"]
        if FIELD_MAPPING.get(en, en) in df.columns
    ]
    before = len(df)
    df = df.dropna(subset=drop_subset)
    dropped_null = before - len(df)
    if dropped_null > 0:
        logger.warning(f"→ 丢弃关键列空值行: {dropped_null} 行")
    summary["dropped_null_critical"] = dropped_null

    # ---- 第 4 步: 补全空值 ----
    null_report = {}

    # 4a. 数值列填 0
    fill_num = DATA_PROCESSING_CONFIG["fill_na_numeric"]
    for col in NUMERIC_COLUMNS:
        en_col = FIELD_MAPPING.get(col, col)
        if en_col in df.columns:
            null_count = df[en_col].isnull().sum()
            if null_count > 0:
                df[en_col] = df[en_col].fillna(fill_num)
                null_report[col] = int(null_count)

    # 4b. 布尔列填 0（整数型来自 DB）或 "否"（字符串型来自 CSV）
    is_refund_en = FIELD_MAPPING.get("是否退款", "is_refund")
    if is_refund_en in df.columns:
        null_count = df[is_refund_en].isnull().sum()
        if null_count > 0:
            # 检测列类型：如果已经是数值型（来自 DB），填 0；否则填 "否"
            if pd.api.types.is_numeric_dtype(df[is_refund_en]):
                df[is_refund_en] = df[is_refund_en].fillna(0)
            else:
                fill_bool = DATA_PROCESSING_CONFIG["fill_na_bool"]
                df[is_refund_en] = df[is_refund_en].fillna(fill_bool)
            null_report["是否退款"] = int(null_count)

    # 4c. 文本列填 "未知"
    for cn_name in ["商品名", "类目", "渠道", "店铺"]:
        en_name = FIELD_MAPPING.get(cn_name, cn_name)
        if en_name in df.columns:
            null_count = df[en_name].isnull().sum()
            if null_count > 0:
                df[en_name] = df[en_name].fillna("未知")
                null_report[cn_name] = int(null_count)

    # 4d. 退款金额空值填 0
    refund_amt_en = FIELD_MAPPING.get("退款金额", "refund_amount")
    if refund_amt_en in df.columns:
        null_count = df[refund_amt_en].isnull().sum()
        if null_count > 0:
            df[refund_amt_en] = df[refund_amt_en].fillna(0.0)
            null_report["退款金额"] = int(null_count)

    if null_report:
        logger.info(f"→ 空值补全: {null_report}")
    summary["nulls_filled"] = null_report

    # ---- 第 5 步: 去重 ----
    dedup_subset = DATA_PROCESSING_CONFIG["drop_duplicates_subset"]
    dedup_cols = [
        FIELD_MAPPING.get(c, c) for c in dedup_subset
        if FIELD_MAPPING.get(c, c) in df.columns
    ]
    before = len(df)
    df = df.drop_duplicates(subset=dedup_cols, keep="first")
    dropped_dup = before - len(df)
    if dropped_dup > 0:
        logger.warning(f"→ 重复订单去重: {dropped_dup} 行")
    summary["dropped_duplicates"] = dropped_dup

    # ---- 第 6 步: 日期解析 ----
    time_col_en = FIELD_MAPPING.get("下单时间", "order_time")
    if time_col_en in df.columns:
        parsed_dates = _parse_mixed_dates(df[time_col_en])
        na_count = parsed_dates.isna().sum()
        # 无法解析的日期 → 向前填充，再不行就丢弃该行
        if na_count > 0:
            parsed_dates = parsed_dates.ffill().bfill()
            logger.warning(f"→ 日期解析失败: {na_count} 个值，已用前后值填充")
        df[time_col_en] = parsed_dates
        summary["date_parse_failures"] = int(na_count)
    logger.info("→ 日期解析完成")

    # ---- 第 7 步: 数值类型转换 ----
    for cn_col in NUMERIC_COLUMNS:
        en_col = FIELD_MAPPING.get(cn_col, cn_col)
        if en_col in df.columns:
            df[en_col] = pd.to_numeric(df[en_col], errors="coerce").fillna(0.0)
    logger.info("→ 数值类型转换完成")

    # ---- 第 8 步: 布尔字段规范化 ----
    if is_refund_en in df.columns:
        df[is_refund_en] = df[is_refund_en].apply(_normalize_refund_flag)
        logger.info("→ 退款标记规范化完成")

    # ---- 第 9 步: 金额异常值处理 ----
    amount_en = FIELD_MAPPING.get("成交金额", "amount")
    if amount_en in df.columns:
        before_outlier = len(df[df[amount_en] < 0])
        outlier_info = _handle_outliers(df, amount_en)
        if outlier_info["capped"] > 0 or outlier_info["negative_fixed"] > 0:
            logger.warning(
                f"→ 金额异常处理: 截尾 {outlier_info['capped']} 行, "
                f"负数修正 {outlier_info['negative_fixed']} 行"
            )
        summary["amount_outliers"] = outlier_info

    # ---- 第 10 步: 渠道规范化 ----
    channel_en = FIELD_MAPPING.get("渠道", "channel")
    if channel_en in df.columns:
        # 去除前后空格
        df[channel_en] = df[channel_en].astype(str).str.strip()
        unknown_mask = ~df[channel_en].isin(KNOWN_CHANNELS)
        unknown_count = unknown_mask.sum()
        if unknown_count > 0:
            logger.warning(f"→ 未知渠道规范化: {unknown_count} → '其他'")
        df.loc[unknown_mask, channel_en] = "其他"
        summary["channels_normalized"] = int(unknown_count)

    # ---- 收尾 ----
    summary["clean_rows"] = len(df)
    logger.info(f"→ 清洗完成: {summary['raw_rows']} → {summary['clean_rows']} 行")

    return df, summary


# ============================================================================
# 清洗辅助函数
# ============================================================================

def _parse_mixed_dates(series: pd.Series) -> pd.Series:
    """
    解析混合格式的日期列。

    策略:
      1. 先用 pd.to_datetime 默认解析（处理标准格式）
      2. 对失败的，逐一尝试 config 中定义的格式列表
      3. 全部失败则置为 NaT
    """
    date_formats = DATA_PROCESSING_CONFIG["date_formats"]

    # 第一轮: 默认解析 (能处理大多数标准格式)
    result = pd.to_datetime(series, format="mixed", errors="coerce")

    # 第二轮: 对 NaT 的，尝试用指定格式逐行解析
    na_mask = result.isna()
    if na_mask.sum() == 0:
        return result

    for fmt in date_formats:
        still_na = result.isna()
        if still_na.sum() == 0:
            break
        try:
            parsed = pd.to_datetime(series[still_na], format=fmt, errors="coerce")
            result.loc[still_na] = parsed.combine_first(
                pd.Series(parsed.values, index=still_na[still_na].index)
            )
            # 填充成功解析的值
            result.loc[parsed.notna()] = parsed[parsed.notna()]
        except Exception:
            continue

    # 第三轮: 尝试用 Python 原生解析中文格式 "%Y年%m月%d日 %H:%M"
    still_na = result.isna()
    if still_na.sum() > 0:
        def _try_parse(val):
            if pd.isna(val) or not isinstance(val, str):
                return pd.NaT
            for fmt in [
                "%Y年%m月%d日 %H:%M",
                "%Y年%m月%d日 %H:%M:%S",
                "%Y年%m月%d日",
            ]:
                try:
                    return pd.Timestamp(datetime.strptime(val.strip(), fmt))
                except ValueError:
                    continue
            return pd.NaT

        result.loc[still_na] = series[still_na].apply(_try_parse)

    return result


def _normalize_refund_flag(val: Any) -> bool:
    """
    将各种退款标记统一为 bool。

    输入可能是: "是", "否", "yes", "no", "Y", "N", " ", "", True, False, 1, 0
    """
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val) and not pd.isna(val)
    if pd.isna(val):
        return False
    s = str(val).strip().lower()
    return s in ("是", "yes", "y", "true", "1")


def _handle_outliers(df: pd.DataFrame, col: str) -> Dict[str, int]:
    """
    处理金额列的异常值。

    策略:
      1. 负数金额 → 取绝对值（视为录入错误），同时检查是否已标记退款
      2. 极端高值 → 用 IQR 上限截尾
    """
    info = {"capped": 0, "negative_fixed": 0, "upper_bound": 0.0}

    # 处理负数金额
    neg_mask = df[col] < 0
    info["negative_fixed"] = int(neg_mask.sum())
    if neg_mask.sum() > 0:
        # 取绝对值；如果已标记退款则保留（视为录入失误：金额写了负但退款金额可能另有列）
        df.loc[neg_mask, col] = df.loc[neg_mask, col].abs()

    # IQR 截尾
    multiplier = DATA_PROCESSING_CONFIG["outlier_iqr_multiplier"]
    Q1 = df[col].quantile(0.25)
    Q3 = df[col].quantile(0.75)
    IQR = Q3 - Q1
    upper_bound = Q3 + multiplier * IQR
    info["upper_bound"] = round(float(upper_bound), 2)

    outlier_mask = df[col] > upper_bound
    info["capped"] = int(outlier_mask.sum())
    if outlier_mask.sum() > 0:
        # ── 成本联动缩放: 先保存原始金额，按比例缩放成本，再截尾 ──
        cost_en = FIELD_MAPPING.get("成本", "cost")
        if cost_en in df.columns:
            original_amounts = df.loc[outlier_mask, col].copy()
            # 成本按比例缩放: cost_new = cost * (upper_bound / original_amount)
            scale_ratio = upper_bound / original_amounts
            df.loc[outlier_mask, cost_en] = df.loc[outlier_mask, cost_en] * scale_ratio
            # 安全网: 成本绝不能超过截尾金额的 90%
            df.loc[outlier_mask, cost_en] = np.minimum(
                df.loc[outlier_mask, cost_en],
                upper_bound * 0.90,
            )

        # 金额截尾（必须在成本缩放之后执行）
        df.loc[outlier_mask, col] = upper_bound

    return info


# ============================================================================
# 3. 指标计算
# ============================================================================

def calculate_metrics(df: pd.DataFrame) -> Dict[str, Any]:
    """
    基于清洗后的数据，计算 8 大核心经营指标。

    Parameters
    ----------
    df : pd.DataFrame
        已清洗的数据（英文字段名）

    Returns
    -------
    dict
        {
            "total_sales":     {"value": float, "label": str, "formatted": str},
            "total_orders":    {"value": int,   "label": str, "formatted": str},
            "aov":             { ... },
            "total_profit":    { ... },
            "refund_rate":     { ... },
            "refund_amount":   { ... },
            "top10_products":  [ { "rank": 1, "name": str, "amount": float, "orders": int }, ... ],
            "top10_channels":  [ { "rank": 1, "name": str, "amount": float, "orders": int }, ... ],
        }
    """
    # 字段快捷引用
    order_id_en   = FIELD_MAPPING.get("订单号", "order_id")
    amount_en     = FIELD_MAPPING.get("成交金额", "amount")
    cost_en       = FIELD_MAPPING.get("成本", "cost")
    is_refund_en  = FIELD_MAPPING.get("是否退款", "is_refund")
    refund_amt_en = FIELD_MAPPING.get("退款金额", "refund_amount")
    product_en    = FIELD_MAPPING.get("商品名", "product_name")
    channel_en    = FIELD_MAPPING.get("渠道", "channel")
    category_en   = FIELD_MAPPING.get("类目", "category")

    # 确保关键列存在
    for name, col in [
        ("订单号", order_id_en), ("成交金额", amount_en), ("成本", cost_en),
        ("是否退款", is_refund_en), ("退款金额", refund_amt_en),
        ("商品名", product_en), ("渠道", channel_en),
    ]:
        if col not in df.columns:
            raise KeyError(f"缺少关键列 '{name}' (英文: {col})")

    # ---- 基础聚合 ----
    total_unique_orders = int(df[order_id_en].nunique())
    total_amount = float(df[amount_en].sum())
    total_cost = float(df[cost_en].sum())
    total_refund_amount = float(
        df.loc[df[is_refund_en] == True, refund_amt_en].sum()
    )
    refund_order_count = int(df[df[is_refund_en] == True][order_id_en].nunique())

    # ---- 8 大指标 ----

    # 1. 总销售额 (GMV = 所有订单成交金额合计)
    total_sales_val = round(total_amount, 2)

    # 2. 总订单数 (去重后)
    total_orders_val = total_unique_orders

    # 3. 客单价 (总销售额 / 总订单数)
    aov_val = round(total_sales_val / total_orders_val, 2) if total_orders_val > 0 else 0.0

    # 4. 总利润 (成交金额 - 成本 - 退款金额)
    total_profit_val = round(total_amount - total_cost - total_refund_amount, 2)

    # 5. 退款率 (退款订单数 / 总订单数)
    refund_rate_val = round(refund_order_count / total_orders_val * 100, 2) if total_orders_val > 0 else 0.0

    # 6. 退款金额
    refund_amount_val = round(total_refund_amount, 2)

    # 7. Top 10 商品 (按销售额降序)
    product_stats = (
        df.groupby(product_en)
        .agg(
            amount=(amount_en, "sum"),
            orders=(order_id_en, "nunique"),
            category=(category_en, "first"),
        )
        .sort_values("amount", ascending=False)
        .head(10)
        .reset_index()
    )
    top10_products = []
    for rank, (_, row) in enumerate(product_stats.iterrows(), start=1):
        top10_products.append({
            "rank": rank,
            "name": str(row[product_en]),
            "amount": round(float(row["amount"]), 2),
            "orders": int(row["orders"]),
            "category": str(row["category"]) if pd.notna(row["category"]) else "",
        })

    # 8. Top 10 渠道 (按销售额降序)
    channel_stats = (
        df.groupby(channel_en)
        .agg(
            amount=(amount_en, "sum"),
            orders=(order_id_en, "nunique"),
            products=(product_en, "nunique"),
        )
        .sort_values("amount", ascending=False)
        .head(10)
        .reset_index()
    )
    top10_channels = []
    for rank, (_, row) in enumerate(channel_stats.iterrows(), start=1):
        top10_channels.append({
            "rank": rank,
            "name": str(row[channel_en]),
            "amount": round(float(row["amount"]), 2),
            "orders": int(row["orders"]),
            "products": int(row["products"]),
        })

    # ---- 组装返回值 ----
    metrics = {
        "total_sales": {
            "value": total_sales_val,
            "label": "总销售额",
            "formatted": f"CNY {total_sales_val:,.2f}",
        },
        "total_orders": {
            "value": total_orders_val,
            "label": "总订单数",
            "formatted": f"{total_orders_val:,} 单",
        },
        "aov": {
            "value": aov_val,
            "label": "客单价",
            "formatted": f"CNY {aov_val:,.2f}",
        },
        "total_profit": {
            "value": total_profit_val,
            "label": "总利润",
            "formatted": f"CNY {total_profit_val:,.2f}",
        },
        "refund_rate": {
            "value": refund_rate_val,
            "label": "退款率",
            "formatted": f"{refund_rate_val:.2f}%",
        },
        "refund_amount": {
            "value": refund_amount_val,
            "label": "退款金额",
            "formatted": f"CNY {refund_amount_val:,.2f}",
        },
        "top10_products": top10_products,
        "top10_channels": top10_channels,
    }

    return metrics


# ============================================================================
# 4. 主流程入口
# ============================================================================

def process(
    target_date: Optional[str] = None,
    db_path: str = DEFAULT_DB_PATH,
) -> Dict[str, Any]:
    """
    一键式数据处理入口: 从数据库按日拉取 → 清洗 → 计算指标。

    这是外部模块（app.py / report_generator.py）唯一需要调用的函数。

    Parameters
    ----------
    target_date : str, optional
        目标日期 "YYYY-MM-DD"。
        不传则默认处理昨天的数据。
    db_path : str
        SQLite 数据库路径。

    Returns
    -------
    dict
        {
            "target_date": str,
            "processed_at": str,
            "cleaning_summary": { ... },
            "metrics": {
                "total_sales":    { "value": ..., "label": ..., "formatted": ... },
                "total_orders":   { ... },
                "aov":            { ... },
                "total_profit":   { ... },
                "refund_rate":    { ... },
                "refund_amount":  { ... },
                "top10_products": [ ... ],
                "top10_channels": [ ... ],
            },
            "data": pd.DataFrame,   # 清洗后的完整数据，供图表绘制使用
        }
    """
    # 默认处理昨天的数据
    if target_date is None:
        target_date = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")

    logger.info(f"{'='*50}")
    logger.info(f"开始处理: {target_date} (DB: {db_path})")
    logger.info(f"{'='*50}")

    # 1. 从数据库加载
    df_raw = _load_from_db(target_date, db_path)

    # 2. 清洗
    df_clean, cleaning_summary = clean_data(df_raw)

    # 3. 计算指标
    metrics = calculate_metrics(df_clean)

    # 4. 包装返回
    result = {
        "target_date": target_date,
        "processed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": f"SQLite ({db_path})",
        "cleaning_summary": cleaning_summary,
        "metrics": metrics,
        "data": df_clean,
    }

    logger.info(f"处理完成! 日期={target_date}, 指标数={len(metrics)}")
    return result


# ============================================================================
# 测试入口
# ============================================================================

if __name__ == "__main__":
    # 测试用例: 用已知有数据的日期
    TEST_DATES = ["2026-06-06", "2026-06-07", "2026-06-08"]

    print("\n" + "=" * 65)
    print("  data_processor.py  —  Phase C 数据库模式自检")
    print("=" * 65)

    for test_date in TEST_DATES:
        print(f"\n  {'='*61}")
        print(f"  >>> 目标日期: {test_date}")

        # 执行处理
        result = process(target_date=test_date)

        # ---- 清洗摘要 ----
        cs = result["cleaning_summary"]
        print(f"\n  [清洗] DB原始 {cs['raw_rows']} → 清洗后 {cs['clean_rows']} 行"
              f" | 去重 {cs.get('dropped_duplicates', 0)}"
              f" | 异常金额 {cs.get('amount_outliers', {}).get('capped', 0)}")

        # ---- 指标卡片 ----
        m = result["metrics"]
        print(f"\n  [指标] "
              f"销售额={m['total_sales']['formatted']} | "
              f"订单={m['total_orders']['formatted']} | "
              f"AOV={m['aov']['formatted']} | "
              f"利润={m['total_profit']['formatted']} | "
              f"退款率={m['refund_rate']['formatted']} | "
              f"退款额={m['refund_amount']['formatted']}")

        # ---- Top 5 商品（精简）----
        print(f"\n  Top 5 商品:")
        for p in m["top10_products"][:5]:
            print(f"    #{p['rank']} {p['name']:<10s} {p['amount']:>10,.2f} 元 ({p['orders']}单)")

        # ---- Top 5 渠道（精简）----
        print(f"\n  Top 5 渠道:")
        for ch in m["top10_channels"][:5]:
            print(f"    #{ch['rank']} {ch['name']:<10s} {ch['amount']:>10,.2f} 元 ({ch['orders']}单)")

        # 健康度
        pm = (m["total_profit"]["value"] / m["total_sales"]["value"] * 100
              if m["total_sales"]["value"] > 0 else 0)
        print(f"\n  [健康度] 利润率 {pm:.2f}% | 退款率 {m['refund_rate']['value']:.2f}%"
              + (" | [WARN] 退款率超标" if m['refund_rate']['value'] > 5 else ""))

    print("\n" + "=" * 65)
    print("  自检完成 — 单日精准查询功能已就绪")
    print("=" * 65 + "\n")
