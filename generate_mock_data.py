#!/usr/bin/env python3
"""
电商 Mock 数据生成器
====================
生成一份包含典型电商「脏数据」特征的 CSV 文件，用于测试：
  - data_processor.py 的清洗能力
  - app.py 的上传 & 展示
  - report_generator.py 的 PDF 输出

脏数据特征（均可通过参数控制）:
  1. 空值 — 部分行的字段缺失
  2. 重复 — 相同订单号出现多次
  3. 日期格式不一致 — 混入多种日期格式
  4. 异常金额 — 极端高/低金额、负数
  5. 布尔字段不一致 — "是"/"否" 夹杂空值或 "yes"/"no"
  6. 未知渠道 — 不在 config.KNOWN_CHANNELS 中的渠道名

用法:
  python generate_mock_data.py                          # 默认 1000 行
  python generate_mock_data.py --rows 5000              # 5000 行
  python generate_mock_data.py --dirty-level high       # 高脏度
  python generate_mock_data.py --output data/mock/my_data.csv
"""

import argparse
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

# ---------- 引入 config ----------
# 把项目根目录加入 path，确保可以 import config
sys.path.insert(0, str(Path(__file__).parent))
from config import (
    FIELD_MAPPING,
    KNOWN_CHANNELS,
    MOCK_CATEGORIES,
)

# ============================================================================
# 常量 & 默认参数
# ============================================================================

# 日期范围：最近 N 天的订单
DEFAULT_DAYS_BACK = 30
DEFAULT_NUM_ROWS = 1000
DEFAULT_DIRTY_LEVEL = "medium"         # low | medium | high
DEFAULT_OUTPUT_FILE = "data/mock/ecommerce_mock_data.csv"
RANDOM_SEED = 42

# 列名（中文，与 FIELD_MAPPING 的 key 对齐）
COL_ORDER_ID     = "订单号"
COL_ORDER_TIME   = "下单时间"
COL_PRODUCT      = "商品名"
COL_CATEGORY     = "类目"
COL_QUANTITY     = "数量"
COL_AMOUNT       = "成交金额"
COL_COST         = "成本"
COL_CHANNEL      = "渠道"
COL_IS_REFUND    = "是否退款"
COL_REFUND_AMT   = "退款金额"
COL_SHOP         = "店铺"

ALL_COLUMNS = [
    COL_ORDER_ID, COL_ORDER_TIME, COL_PRODUCT, COL_CATEGORY,
    COL_QUANTITY, COL_AMOUNT, COL_COST, COL_CHANNEL,
    COL_IS_REFUND, COL_REFUND_AMT, COL_SHOP,
]

# 店铺模拟
SHOPS = [
    "旗舰店", "专营店", "北京分店", "上海分店",
    "深圳分店", "杭州分店", "抖音直播间", "拼多多旗舰店",
]

# 展平类目→商品列表
CATEGORY_PRODUCTS = {
    cat: products for cat, products in MOCK_CATEGORIES.items()
}


# ============================================================================
# 脏数据参数表 — 三种脏度级别
# ============================================================================

# 格式: { "feature": (low, medium, high) }
DIRTY_PARAMS = {
    "null_rate":           (0.01, 0.05, 0.12),   # 空值比例（除订单号/时间外）
    "dup_rate":            (0.00, 0.03, 0.08),   # 重复订单比例
    "bad_date_rate":       (0.00, 0.05, 0.15),   # 非标准日期格式比例
    "outlier_amount_rate": (0.00, 0.02, 0.05),   # 极端金额比例
    "negative_amount_rate":(0.00, 0.01, 0.03),   # 负数金额比例
    "bad_bool_rate":       (0.00, 0.03, 0.08),   # 退款字段异常比例
    "unknown_channel_rate":(0.00, 0.05, 0.10),   # 未知渠道比例
}


def get_dirty_param(feature: str, level: str) -> float:
    """获取指定脏度级别的参数值"""
    levels = ["low", "medium", "high"]
    idx = levels.index(level)
    return DIRTY_PARAMS[feature][idx]


# ============================================================================
# 数据生成核心
# ============================================================================

def _generate_order_ids(n: int, dup_rate: float, rng: np.random.Generator) -> list:
    """生成订单号列表（含重复），格式: ORD202506080001"""
    base_date = datetime.now().strftime("%Y%m%d")
    # 先生成足够数量的唯一 ID
    needed_unique = int(n * (1 - dup_rate))
    unique_ids = [f"ORD{base_date}{i:05d}" for i in range(1, needed_unique + 1)]
    # 随机选择一些 ID 重复
    if dup_rate > 0:
        n_dup = n - needed_unique
        dup_source = rng.choice(unique_ids, size=min(n_dup, len(unique_ids)), replace=True)
        all_ids = unique_ids + list(dup_source)
    else:
        all_ids = unique_ids[:]
    rng.shuffle(all_ids)
    return all_ids[:n]


def _generate_order_times(n: int, days_back: int, bad_rate: float, rng: np.random.Generator) -> list:
    """
    生成下单时间列表。
    - 大部分为 %Y-%m-%d %H:%M:%S
    - bad_rate 比例的用其他格式
    - 模拟真实分布：晚上 19～22 点高峰，周末偏多
    """
    end_date = datetime.now().replace(hour=23, minute=59, second=59)
    start_date = end_date - timedelta(days=days_back)
    total_seconds = int((end_date - start_date).total_seconds())

    timestamps = []
    for _ in range(n):
        # Beta 分布模拟偏晚的购物时间
        second_offset = int(total_seconds * rng.beta(1.5, 1.0))
        dt = start_date + timedelta(seconds=min(second_offset, total_seconds - 1))
        # 80% 概率在 10:00～23:00 之间
        if rng.random() < 0.8:
            hour = rng.integers(10, 24)
            minute = rng.integers(0, 60)
            second = rng.integers(0, 60)
            dt = dt.replace(hour=hour, minute=minute, second=second)
        timestamps.append(dt)

    # 混淆部分格式
    formatted = []
    for dt in timestamps:
        if rng.random() < bad_rate:
            bad_formats = [
                dt.strftime("%Y/%m/%d %H:%M:%S"),
                dt.strftime("%m/%d/%Y %H:%M:%S"),
                dt.strftime("%Y-%m-%d"),                     # 缺时间
                dt.strftime("%Y年%m月%d日 %H:%M"),            # 中文格式
            ]
            formatted.append(rng.choice(bad_formats))
        else:
            formatted.append(dt.strftime("%Y-%m-%d %H:%M:%S"))
    return formatted


def _generate_products(n: int, rng: np.random.Generator) -> tuple:
    """生成商品名和类目"""
    categories = list(CATEGORY_PRODUCTS.keys())
    cat_choices = rng.choice(categories, size=n, p=[0.25, 0.20, 0.25, 0.20, 0.10])
    products = []
    for cat in cat_choices:
        products.append(rng.choice(CATEGORY_PRODUCTS[cat]))
    return list(products), list(cat_choices)


def _generate_amounts_and_quantities(
    n: int, rng: np.random.Generator,
    outlier_rate: float, negative_rate: float
) -> tuple:
    """
    生成数量、成交金额、成本。
    规则: 成本 = 成交金额 * (40%~70%)
          数量以 1 为主，偶尔 2～5
    """
    # 数量: 70% 为 1, 20% 为 2, 10% 为 3~10
    q_probs = [0.70, 0.20, 0.05, 0.03, 0.02]
    q_vals = [1, 2, 3, 4, 5]
    # 补齐到 1.0
    q_probs = [p / sum(q_probs) for p in q_probs]
    quantities = rng.choice(q_vals, size=n, p=q_probs).tolist()

    # 成交金额: 偏态分布，大部分在 20~500 之间
    amounts = np.round(rng.lognormal(mean=4.5, sigma=1.2, size=n), 2)

    # 注入极端高金额
    if outlier_rate > 0:
        n_outlier = int(n * outlier_rate)
        outlier_indices = rng.choice(n, size=n_outlier, replace=False)
        for idx in outlier_indices:
            amounts[idx] = round(float(rng.uniform(5000, 50000)), 2)

    # 注入负数金额
    if negative_rate > 0:
        n_neg = int(n * negative_rate)
        neg_indices = rng.choice(n, size=n_neg, replace=False)
        for idx in neg_indices:
            amounts[idx] = -amounts[idx]

    # 成本: 成交金额的 40%~70%
    cost_ratios = rng.uniform(0.40, 0.70, size=n)
    costs = np.round(amounts * cost_ratios, 2)

    return quantities, list(amounts), list(costs)


def _generate_channels(n: int, unknown_rate: float, rng: np.random.Generator) -> list:
    """生成渠道，含未知渠道"""
    channels = []
    known = KNOWN_CHANNELS.copy()
    # 渠道权重：淘宝 > 抖音 > 京东 > 拼多多 > 其他
    weights = [0.25, 0.10, 0.20, 0.15, 0.12, 0.08, 0.05, 0.03, 0.01, 0.01]
    weights = [w / sum(weights) for w in weights]

    for _ in range(n):
        if rng.random() < unknown_rate:
            channels.append(rng.choice(["微商", "地推", "亚马逊", "Shopee", "WhatsApp", "其他杂项"]))
        else:
            channels.append(rng.choice(known, p=weights))
    return channels


def _generate_refund_data(
    n: int, amounts: list, bad_bool_rate: float, rng: np.random.Generator
) -> tuple:
    """生成退款标记 & 退款金额"""
    is_refund = []
    refund_amounts = []

    # 基准退款率 ~6%
    base_refund_rate = 0.06

    for i, amt in enumerate(amounts):
        # 如果金额已经是负数，大概率是退款单
        if amt < 0:
            is_refund.append("是")
            refund_amounts.append(round(abs(amt), 2))
        elif rng.random() < base_refund_rate:
            is_refund.append("是")
            # 退款金额 = 成交金额的 50%~100%
            refund_amounts.append(round(float(amt) * rng.uniform(0.5, 1.0), 2))
        else:
            is_refund.append("否")
            refund_amounts.append(0.0)

    # 注入脏布尔值
    if bad_bool_rate > 0:
        n_bad = int(n * bad_bool_rate)
        bad_indices = rng.choice(n, size=n_bad, replace=False)
        for idx in bad_indices:
            # 改成异常值
            bad_options = ["", " ", "yes", "no", "Y", "N", None]
            is_refund[idx] = rng.choice(bad_options)

    return is_refund, refund_amounts


def _generate_shops(n: int, rng: np.random.Generator) -> list:
    """分配店铺"""
    weights = [0.30, 0.20, 0.12, 0.12, 0.10, 0.08, 0.05, 0.03]
    return rng.choice(SHOPS, size=n, p=weights).tolist()


# ============================================================================
# 脏数据注入（后处理）
# ============================================================================

def _inject_nulls(df: pd.DataFrame, null_rate: float, rng: np.random.Generator) -> pd.DataFrame:
    """
    在非关键列中随机插入空值。
    订单号和时间不插入空值（否则整行会被丢弃）。
    """
    if null_rate <= 0:
        return df

    # 可设空的列（排除掉最关键的主键和时间列）
    nullable_cols = [COL_PRODUCT, COL_CATEGORY, COL_QUANTITY, COL_COST,
                     COL_CHANNEL, COL_REFUND_AMT, COL_SHOP]

    for col in nullable_cols:
        mask = rng.random(len(df)) < null_rate
        df.loc[mask, col] = np.nan

    return df


# ============================================================================
# 主入口
# ============================================================================

def generate_mock_data(
    num_rows: int = DEFAULT_NUM_ROWS,
    days_back: int = DEFAULT_DAYS_BACK,
    dirty_level: str = DEFAULT_DIRTY_LEVEL,
    seed: int = RANDOM_SEED,
) -> pd.DataFrame:
    """
    生成模拟电商数据 DataFrame。

    Parameters
    ----------
    num_rows : int
        生成的行数（含重复）
    days_back : int
        订单日期跨度的天数
    dirty_level : str
        脏度级别: "low" | "medium" | "high"
    seed : int
        随机种子

    Returns
    -------
    pd.DataFrame
        原始脏数据（未清洗）
    """
    rng = np.random.default_rng(seed)

    # 读取脏度参数
    null_rate        = get_dirty_param("null_rate", dirty_level)
    dup_rate         = get_dirty_param("dup_rate", dirty_level)
    bad_date_rate    = get_dirty_param("bad_date_rate", dirty_level)
    outlier_rate     = get_dirty_param("outlier_amount_rate", dirty_level)
    negative_rate    = get_dirty_param("negative_amount_rate", dirty_level)
    bad_bool_rate    = get_dirty_param("bad_bool_rate", dirty_level)
    unknown_chan_rate= get_dirty_param("unknown_channel_rate", dirty_level)

    print(f"正在生成 {num_rows} 行模拟数据 (脏度: {dirty_level})...")

    # Step 1: 订单号
    order_ids = _generate_order_ids(num_rows, dup_rate, rng)

    # Step 2: 下单时间
    order_times = _generate_order_times(num_rows, days_back, bad_date_rate, rng)

    # Step 3: 商品 & 类目
    products, categories = _generate_products(num_rows, rng)

    # Step 4: 数量、金额、成本
    quantities, amounts, costs = _generate_amounts_and_quantities(
        num_rows, rng, outlier_rate, negative_rate
    )

    # Step 5: 渠道
    channels = _generate_channels(num_rows, unknown_chan_rate, rng)

    # Step 6: 退款数据
    is_refund, refund_amounts = _generate_refund_data(num_rows, amounts, bad_bool_rate, rng)

    # Step 7: 店铺
    shops = _generate_shops(num_rows, rng)

    # 组装 DataFrame
    df = pd.DataFrame({
        COL_ORDER_ID:   order_ids,
        COL_ORDER_TIME: order_times,
        COL_PRODUCT:    products,
        COL_CATEGORY:   categories,
        COL_QUANTITY:   quantities,
        COL_AMOUNT:     amounts,
        COL_COST:       costs,
        COL_CHANNEL:    channels,
        COL_IS_REFUND:  is_refund,
        COL_REFUND_AMT: refund_amounts,
        COL_SHOP:       shops,
    })

    # Step 8: 注入空值
    df = _inject_nulls(df, null_rate, rng)

    # Step 9: 打乱行顺序（模拟真实导出数据）
    df = df.sample(frac=1, random_state=seed).reset_index(drop=True)

    return df


def print_summary(df: pd.DataFrame, dirty_level: str):
    """打印数据摘要，帮助用户了解生成了什么"""
    print(f"\n{'='*60}")
    print(f"  数据摘要")
    print(f"{'='*60}")
    print(f"  总行数 : {len(df)}")
    print(f"  总列数 : {len(df.columns)}")
    print(f"  脏度   : {dirty_level}")
    print(f"  日期跨度: {df[COL_ORDER_TIME].min()} ~ {df[COL_ORDER_TIME].max()}")

    # 空值统计
    null_counts = df.isnull().sum()
    null_summary = null_counts[null_counts > 0]
    if not null_summary.empty:
        print(f"\n  空值分布:")
        for col, cnt in null_summary.items():
            print(f"    {col}: {cnt} ({100*cnt/len(df):.1f}%)")

    # 重复统计
    dup_count = df.duplicated(subset=[COL_ORDER_ID]).sum()
    if dup_count > 0:
        print(f"\n  重复订单号: {dup_count} ({100*dup_count/len(df):.1f}%)")

    # 退款统计
    refund_mask = df[COL_IS_REFUND].isin(["是", "yes", "Y", "y"])
    refund_count = refund_mask.sum()
    print(f"\n  退款订单: {refund_count} ({100*refund_count/len(df):.1f}%)")

    # 异常金额
    neg_count = (df[COL_AMOUNT] < 0).sum()
    if neg_count > 0:
        print(f"  负数金额: {neg_count} 行")
    extreme = df[df[COL_AMOUNT] > 5000][COL_AMOUNT]
    if len(extreme) > 0:
        print(f"  超高金额 (>5000): {len(extreme)} 行, 最大 {extreme.max():.2f}")

    # 未知渠道
    unknown = df[~df[COL_CHANNEL].isin(KNOWN_CHANNELS) & df[COL_CHANNEL].notna()]
    if len(unknown) > 0:
        print(f"  未知渠道: {len(unknown)} 行, 包括 {unknown[COL_CHANNEL].unique().tolist()}")

    # 店铺分布
    print(f"\n  店铺分布:")
    shop_counts = df[COL_SHOP].value_counts()
    for shop, cnt in shop_counts.items():
        print(f"    {shop}: {cnt} ({100*cnt/len(df):.1f}%)")

    print(f"{'='*60}\n")


def main():
    parser = argparse.ArgumentParser(
        description="电商 Mock 数据生成器 — 生成含脏数据的测试 CSV",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python generate_mock_data.py
  python generate_mock_data.py --rows 5000 --dirty-level high
  python generate_mock_data.py --rows 200 --dirty-level low --output test_clean.csv
        """
    )
    parser.add_argument(
        "--rows", type=int, default=DEFAULT_NUM_ROWS,
        help=f"生成行数 (默认: {DEFAULT_NUM_ROWS})"
    )
    parser.add_argument(
        "--days", type=int, default=DEFAULT_DAYS_BACK,
        help=f"日期跨度天数 (默认: {DEFAULT_DAYS_BACK})"
    )
    parser.add_argument(
        "--dirty-level", choices=["low", "medium", "high"],
        default=DEFAULT_DIRTY_LEVEL,
        help=f"脏数据级别 (默认: {DEFAULT_DIRTY_LEVEL})"
    )
    parser.add_argument(
        "--output", type=str, default=DEFAULT_OUTPUT_FILE,
        help=f"输出 CSV 路径 (默认: {DEFAULT_OUTPUT_FILE})"
    )
    parser.add_argument(
        "--seed", type=int, default=RANDOM_SEED,
        help=f"随机种子 (默认: {RANDOM_SEED})"
    )

    args = parser.parse_args()

    # ---- 生成数据 ----
    df = generate_mock_data(
        num_rows=args.rows,
        days_back=args.days,
        dirty_level=args.dirty_level,
        seed=args.seed,
    )

    # ---- 输出 ----
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(output_path, index=False, encoding="utf-8-sig")
    print(f"\n[OK] 数据已保存至: {output_path.absolute()}")

    # ---- 摘要 ----
    print_summary(df, args.dirty_level)

    # ---- 给开发者的提示 ----
    print(">>> 下一步建议:")
    print("    1. 用 Excel 打开 CSV 文件，肉眼感受数据质量")
    print("    2. 运行 data_processor.py 测试清洗流程")
    print("    3. 运行 app.py 上传此文件查看看板效果")
    print()


if __name__ == "__main__":
    main()
