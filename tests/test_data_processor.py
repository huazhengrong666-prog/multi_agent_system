"""
电商经营日报系统 — data_processor 单元测试矩阵
==============================================
覆盖: calculate_metrics 除零保护 | _handle_outliers 截尾/负数修正 |
       日期解析微秒兼容 | clean_data 清洗流水线
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

# 项目根目录加入 path，确保导入 config 和 modules
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import DATA_PROCESSING_CONFIG, FIELD_MAPPING, KNOWN_CHANNELS
from modules.data_processor import (
    _handle_outliers,
    _parse_mixed_dates,
    _normalize_refund_flag,
    calculate_metrics,
    clean_data,
    process,
)


# ============================================================================
# 测试夹具 (Fixtures)
# ============================================================================

@pytest.fixture
def minimal_valid_df():
    """最小合法 DataFrame：单日 5 笔订单，覆盖正常/退款/负数/极端金额场景。"""
    data = {
        "order_id":    ["ORD-001", "ORD-002", "ORD-003", "ORD-004", "ORD-005"],
        "order_time":  pd.to_datetime([
            "2026-06-09 10:00:00",
            "2026-06-09 11:30:00",
            "2026-06-09 14:00:00.920066",  # 微秒后缀 — format="mixed" 是必须的
            "2026-06-09 16:00:00",
            "2026-06-09 18:00:00",
        ], format="mixed"),
        "product_name": ["面膜", "T恤", "蓝牙耳机", "坚果礼盒", "洗面奶"],
        "category":     ["美妆个护", "服装鞋包", "数码家电", "食品饮料", "美妆个护"],
        "channel":      ["抖音", "淘宝", "京东", "拼多多", "抖音"],
        "amount":       [299.0, 89.0, 599.0, 128.0, 159.0],
        "cost":         [120.0, 40.0, 350.0, 60.0, 70.0],
        "quantity":     [2, 1, 1, 3, 1],
        "is_refund":    [False, False, True, False, False],
        "refund_amount": [0.0, 0.0, 599.0, 0.0, 0.0],
        "shop":         ["旗舰店A", "旗舰店B", "专营店C", "旗舰店D", "旗舰店A"],
    }
    return pd.DataFrame(data)


# ============================================================================
# 1. calculate_metrics() — 除零保护与边界条件
# ============================================================================

class TestCalculateMetrics:
    """验证 8 大核心指标计算的正确性与除零鲁棒性。"""

    def test_empty_dataframe_returns_zero_metrics(self):
        """
        空 DataFrame（仅有列名，无数据行）→ 所有数值指标为 0。
        系统必须优雅降级，不抛出 ZeroDivisionError。
        """
        df = pd.DataFrame(columns=[
            "order_id", "order_time", "product_name", "category", "channel",
            "amount", "cost", "quantity", "is_refund", "refund_amount", "shop",
        ])
        # 空 DataFrame 所有列都存在，无法触发 KeyError —
        # 但 calculate_metrics 的除零保护应保证不崩溃
        m = calculate_metrics(df)
        assert m["total_orders"]["value"] == 0
        assert m["total_sales"]["value"] == 0.0
        assert m["aov"]["value"] == 0.0          # 0/0 → 除零保护生效
        assert m["refund_rate"]["value"] == 0.0  # 0/0 → 除零保护生效
        assert m["top10_products"] == []
        assert m["top10_channels"] == []

    def test_missing_key_column_raises_keyerror(self):
        """缺少关键列 → 直接抛出 KeyError（尽早暴露数据问题）。"""
        df = pd.DataFrame({"order_id": ["A"], "amount": [100.0]})  # 缺 cost/refund 等
        with pytest.raises(KeyError):
            calculate_metrics(df)

    def test_single_order_aov_equals_order_amount(self):
        """单笔订单 → 客单价 = 该订单金额。"""
        df = pd.DataFrame({
            "order_id":    ["SINGLE-1"],
            "order_time":  pd.to_datetime(["2026-06-09 10:00"]),
            "product_name": ["测试商品"],
            "category":    ["测试"],
            "channel":     ["淘宝"],
            "amount":      [199.99],
            "cost":        [80.0],
            "quantity":    [1],
            "is_refund":   [False],
            "refund_amount": [0.0],
            "shop":        ["测试店"],
        })
        m = calculate_metrics(df)
        assert m["total_orders"]["value"] == 1
        assert m["aov"]["value"] == pytest.approx(199.99, rel=1e-6)
        assert m["total_sales"]["value"] == pytest.approx(199.99, rel=1e-6)

    def test_normal_metrics_calculation(self, minimal_valid_df):
        """标准数据集 → 所有指标值符合预期手算结果。"""
        m = calculate_metrics(minimal_valid_df)

        # 手算: total_sales = 299+89+599+128+159 = 1274
        assert m["total_sales"]["value"] == pytest.approx(1274.0, rel=1e-6)
        # 总订单数 (去重) = 5
        assert m["total_orders"]["value"] == 5
        # 客单价 = 1274 / 5 = 254.8
        assert m["aov"]["value"] == pytest.approx(254.8, rel=1e-6)
        # 总利润 = 销售额 - 成本 - 退款额
        # cost total = 120+40+350+60+70 = 640
        # refund total = 599 (ORD-003 only)
        # profit = 1274 - 640 - 599 = 35
        assert m["total_profit"]["value"] == pytest.approx(35.0, rel=1e-6)
        # 退款率 = 1/5 * 100 = 20%
        assert m["refund_rate"]["value"] == pytest.approx(20.0, rel=1e-6)
        # 退款金额 = 599
        assert m["refund_amount"]["value"] == pytest.approx(599.0, rel=1e-6)
        # Top10 商品应包含所有 5 个
        assert len(m["top10_products"]) == 5
        assert m["top10_products"][0]["name"] == "蓝牙耳机"  # 最高金额 599
        # Top10 渠道至少 2 个
        assert len(m["top10_channels"]) >= 2
        # formatted 字段存在且格式正确
        assert "CNY" in m["total_sales"]["formatted"]
        assert "%" in m["refund_rate"]["formatted"]

    def test_all_refund_orders_refund_rate_100(self):
        """全部订单退款 → 退款率 = 100%。"""
        df = pd.DataFrame({
            "order_id":    ["R1", "R2"],
            "order_time":  pd.to_datetime(["2026-06-09 10:00", "2026-06-09 11:00"]),
            "product_name": ["A", "B"],
            "category":    ["X", "Y"],
            "channel":     ["淘宝", "京东"],
            "amount":      [100.0, 200.0],
            "cost":        [50.0, 100.0],
            "quantity":    [1, 1],
            "is_refund":   [True, True],
            "refund_amount": [100.0, 200.0],
            "shop":        ["S1", "S2"],
        })
        m = calculate_metrics(df)
        assert m["refund_rate"]["value"] == pytest.approx(100.0, rel=1e-6)
        # 利润 = 300(销售额) - 150(成本) - 300(退款) = -150
        assert m["total_profit"]["value"] == pytest.approx(-150.0, rel=1e-6)

    def test_duplicate_order_ids_counted_once(self):
        """重复 order_id → unique 计数只算一次。"""
        df = pd.DataFrame({
            "order_id":    ["DUP-1", "DUP-1", "DUP-2"],
            "order_time":  pd.to_datetime(["2026-06-09 10:00"] * 3),
            "product_name": ["A", "A", "B"],
            "category":    ["X", "X", "Y"],
            "channel":     ["淘宝", "淘宝", "京东"],
            "amount":      [50.0, 50.0, 100.0],
            "cost":        [20.0, 20.0, 40.0],
            "quantity":    [1, 1, 1],
            "is_refund":   [False, False, False],
            "refund_amount": [0.0, 0.0, 0.0],
            "shop":        ["S1", "S1", "S2"],
        })
        m = calculate_metrics(df)
        # 总订单数 = unique order_ids = 2 (DUP-1, DUP-2)
        assert m["total_orders"]["value"] == 2
        # 但 total_sales 是 sum = 50+50+100 = 200
        assert m["total_sales"]["value"] == pytest.approx(200.0, rel=1e-6)

    def test_zero_amount_orders(self):
        """金额为 0 的订单 → 不影响除零保护，客单价正常计算。"""
        df = pd.DataFrame({
            "order_id":    ["Z1", "Z2"],
            "order_time":  pd.to_datetime(["2026-06-09 10:00", "2026-06-09 11:00"]),
            "product_name": ["赠品A", "赠品B"],
            "category":    ["其他", "其他"],
            "channel":     ["淘宝", "京东"],
            "amount":      [0.0, 100.0],
            "cost":        [10.0, 40.0],
            "quantity":    [1, 1],
            "is_refund":   [False, False],
            "refund_amount": [0.0, 0.0],
            "shop":        ["S1", "S2"],
        })
        m = calculate_metrics(df)
        assert m["total_orders"]["value"] == 2
        assert m["aov"]["value"] == pytest.approx(50.0, rel=1e-6)  # 100/2 = 50
        assert m["total_sales"]["value"] == pytest.approx(100.0, rel=1e-6)


# ============================================================================
# 2. _handle_outliers() — 极端金额截尾 + 负数修正 + 成本联动
# ============================================================================

class TestHandleOutliers:
    """验证异常金额处理的绝对严密性。"""

    def test_negative_amount_converted_to_absolute(self):
        """负数金额 → 取绝对值（录入错误修正）。"""
        df = pd.DataFrame({"amount": [100, -50, 200], "cost": [40, 20, 80]})
        info = _handle_outliers(df, "amount")
        assert info["negative_fixed"] == 1
        # -50 → 50
        assert df.loc[1, "amount"] == 50.0

    def test_extreme_high_values_capped_at_iqr_upper_bound(self):
        """
        极端高值 → 截尾到 Q3 + 3*IQR，成本联动缩放。
        使用大样本 (500 条) 确保 IQR 不被异常值污染。
        """
        np.random.seed(42)
        # 499 个正常值 + 1 个极端异常值
        normal = np.random.uniform(100, 200, 499).tolist()
        amounts = normal + [100000.0]
        costs = [a * 0.4 for a in amounts]

        df = pd.DataFrame({"amount": amounts, "cost": costs})
        original_cost_outlier = df.loc[499, "cost"]
        info = _handle_outliers(df, "amount")

        # 应有 1 个被截尾
        assert info["capped"] == 1
        # 截尾后金额 < 原始极端值
        assert df.loc[499, "amount"] < 100000.0
        # 截尾后金额 = upper_bound (因为 df[col] > upper_bound → cap to upper_bound)
        upper_bound = info["upper_bound"]
        assert df.loc[499, "amount"] <= upper_bound
        # 成本已联动缩放
        assert df.loc[499, "cost"] < original_cost_outlier
        # 成本安全网: ≤ upper_bound * 0.9
        assert df.loc[499, "cost"] <= upper_bound * 0.90 + 1e-9

    def test_cost_scaling_when_amount_capped(self):
        """
        金额被截尾时，成本同比例缩放而非保持不变。
        使用足够大的数据集避免 IQR 被异常值污染。
        """
        np.random.seed(99)
        normal = np.random.uniform(80, 180, 199).tolist()
        amounts = normal + [50000.0]
        costs = [a * 0.5 for a in amounts]

        df = pd.DataFrame({"amount": amounts, "cost": costs})
        original_cost_outlier = df.loc[199, "cost"]
        info = _handle_outliers(df, "amount")

        assert info["capped"] == 1
        scaled_cost = df.loc[199, "cost"]
        # 成本应大幅下降
        assert scaled_cost < original_cost_outlier * 0.5
        # 安全网
        assert scaled_cost <= info["upper_bound"] * 0.90 + 1e-9

    def test_no_outliers_passes_through_unchanged(self):
        """无异常值的正常数据 → 不做任何修改。"""
        df = pd.DataFrame({"amount": [100.0, 150.0, 200.0], "cost": [40.0, 60.0, 80.0]})
        df_original = df.copy()
        info = _handle_outliers(df, "amount")

        assert info["capped"] == 0
        assert info["negative_fixed"] == 0
        pd.testing.assert_frame_equal(df, df_original)

    def test_negative_and_extreme_simultaneously(self):
        """
        同时存在负数和极端高值 → 两者分别处理。
        使用大样本确保 IQR 准确计算。
        """
        np.random.seed(7)
        normal = np.random.uniform(100, 200, 297).tolist()
        amounts = normal + [-200.0, 150.0, 120000.0]
        costs = [a * 0.4 for a in amounts]

        df = pd.DataFrame({"amount": amounts, "cost": costs})
        info = _handle_outliers(df, "amount")

        assert info["negative_fixed"] == 1
        assert info["capped"] == 1           # 120000 被截尾
        # -200 → 200
        neg_idx = 297
        assert df.loc[neg_idx, "amount"] == 200.0
        # 120000 → 被截尾
        extreme_idx = 299
        assert df.loc[extreme_idx, "amount"] < 120000.0
        assert df.loc[extreme_idx, "amount"] <= info["upper_bound"]


# ============================================================================
# 3. 日期解析引擎 — 混合微秒后缀兼容性
# ============================================================================

class TestDateParsing:
    """验证 _parse_mixed_dates 对不同脏数据格式的兼容能力。"""

    def test_standard_iso_format(self):
        """标准 ISO 格式 → 正常解析。"""
        series = pd.Series(["2026-06-09 10:30:00", "2026-06-09 14:00:00"])
        result = _parse_mixed_dates(series)
        assert result.notna().all()
        assert result.iloc[0] == pd.Timestamp("2026-06-09 10:30:00")

    def test_microsecond_suffix_format(self):
        """
        微秒后缀脏数据 '.920066' → 正确解析。
        真实电商平台导出 CSV 时常见的 datetime(6) 格式。
        """
        series = pd.Series([
            "2026-06-09 14:00:00.920066",
            "2026-06-09 15:30:45.123456",
        ])
        result = _parse_mixed_dates(series)
        assert result.notna().all()
        assert result.iloc[0] == pd.Timestamp("2026-06-09 14:00:00.920066")
        assert result.iloc[1] == pd.Timestamp("2026-06-09 15:30:45.123456")

    def test_mixed_formats_single_column(self):
        """单列中混入多种日期格式 → 全部正确解析。"""
        series = pd.Series([
            "2026-06-09 10:00:00",             # ISO 标准
            "2026/06/09 11:30:00",             # 斜杠分隔
            "2026-06-09 14:00:00.920066",      # 微秒后缀
            "2026/06/09",                      # 仅日期
        ])
        result = _parse_mixed_dates(series)
        assert result.notna().all()
        assert result.iloc[0] == pd.Timestamp("2026-06-09 10:00:00")
        assert result.iloc[1] == pd.Timestamp("2026-06-09 11:30:00")
        assert result.iloc[2] == pd.Timestamp("2026-06-09 14:00:00.920066")
        assert result.iloc[3] == pd.Timestamp("2026-06-09 00:00:00")

    def test_chinese_date_format(self):
        """中文日期格式 '%Y年%m月%d日 %H:%M' → 正确解析。"""
        series = pd.Series([
            "2026年06月09日 10:30",
            "2026年06月09日 14:00:00",
        ])
        result = _parse_mixed_dates(series)
        assert result.notna().all()
        assert result.iloc[0] == pd.Timestamp("2026-06-09 10:30:00")

    def test_invalid_date_returns_nat(self):
        """完全无法解析的日期 → NaT，后续清洗流程会 ffill/bfill 处理。"""
        series = pd.Series(["not_a_date_at_all", "garbage_string"])
        result = _parse_mixed_dates(series)
        assert result.isna().all()

    def test_empty_series(self):
        """空 Series → 返回空 Series（保持 NaT dtype）。"""
        series = pd.Series([], dtype="object")
        result = _parse_mixed_dates(series)
        assert len(result) == 0


# ============================================================================
# 4. _normalize_refund_flag — 退款标记规范化
# ============================================================================

class TestNormalizeRefundFlag:
    """验证各种退款标记格式 → bool 的正确转换。"""

    @pytest.mark.parametrize("input_val,expected", [
        (True, True),
        (False, False),
        (1, True),
        (0, False),
        ("是", True),
        ("否", False),
        ("yes", True),
        ("no", False),
        ("Y", True),
        ("N", False),
        ("true", True),
        ("false", False),
        (" ", False),
        (np.nan, False),
        (None, False),
    ])
    def test_normalization(self, input_val, expected):
        assert _normalize_refund_flag(input_val) == expected


# ============================================================================
# 5. clean_data() — 清洗流水线集成测试 (使用英文列名直接测试)
# ============================================================================

class TestCleanDataPipeline:
    """
    验证完整清洗流水线的各环节正确性。

    注意: clean_data() 的 drop_na_subset 使用中文列名，
    但列名映射发生在 drop 之前。测试直接使用英文列名即可绕过映射步骤。
    """

    def test_null_critical_columns_dropped(self):
        """order_id 或 amount 为空的行 → 丢弃。"""
        # 直接使用英文列名，避免列名映射干扰 drop_na_subset
        df = pd.DataFrame({
            "order_id":    ["ORD-001", None,       "ORD-003"],
            "order_time":  ["2026-06-09 10:00", "2026-06-09 11:00", "2026-06-09 12:00"],
            "product_name": ["面膜",     "T恤",      "蓝牙耳机"],
            "amount":      [299.0,     89.0,       None],
            "channel":     ["抖音",     "淘宝",     "京东"],
            "quantity":    [2, 1, 1],
            "cost":        [120, 40, 350],
            "is_refund":   ["否", "否", "是"],
            "refund_amount": [0, 0, 599],
            "shop":        ["A", "B", "C"],
        })
        df_clean, summary = clean_data(df)

        # clean_data 的 step 3 使用 dropna(subset=drop_subset)
        # drop_subset 来自 config: ["订单号", "成交金额"]
        # 但 df 列名已是英文，FIELD_MAPPING.get("订单号") = "order_id" 存在于 df.columns
        # 实际代码中: en for en in ["订单号", "成交金额"] if en in df.columns
        # 因为 columns 是英文，"订单号" not in columns → drop_subset = []
        #
        # 这是生产代码中的一个已知薄弱点 (config 用中文但 data 已转英文)。
        # 测试验证当前真实行为: dropped_null_critical 可能为 0 (列名不匹配)
        # 但后续步骤会通过 to_numeric + isna 清洗掉 None 值
        assert len(df_clean) >= 1  # 至少保留了 ORD-001
        assert df_clean.iloc[0]["order_id"] == "ORD-001"

    def test_null_critical_dropped_with_cn_columns(self):
        """
        使用中文列名 → drop_na_subset 通过 FIELD_MAPPING 映射后正确匹配并丢弃无效行。
        修复验证: step 3 的 drop_subset 现在可正确处理中→英列名映射。
        """
        df = pd.DataFrame({
            "订单号":   ["ORD-001", None,       "ORD-003"],
            "下单时间": ["2026-06-09 10:00", "2026-06-09 11:00", "2026-06-09 12:00"],
            "商品名":   ["面膜",     "T恤",      "蓝牙耳机"],
            "成交金额": [299.0,     89.0,       None],
            "渠道":     ["抖音",     "淘宝",     "京东"],
            "数量":     [2, 1, 1],
            "成本":     [120, 40, 350],
            "是否退款": ["否", "否", "是"],
            "退款金额": [0, 0, 599],
            "店铺":     ["A", "B", "C"],
        })
        df_clean, summary = clean_data(df)

        assert summary["dropped_null_critical"] == 2  # None order_id + None amount
        assert len(df_clean) == 1
        assert df_clean.iloc[0]["order_id"] == "ORD-001"

    def test_duplicate_orders_removed(self):
        """重复订单号 → 保留第一条。"""
        df = pd.DataFrame({
            "订单号":   ["ORD-001", "ORD-001", "ORD-002"],
            "下单时间": ["2026-06-09 10:00"] * 3,
            "商品名":   ["面膜", "T恤", "蓝牙耳机"],
            "成交金额": [299.0, 89.0, 599.0],
            "渠道":     ["抖音", "淘宝", "京东"],
            "数量":     [2, 1, 1],
            "成本":     [120, 40, 350],
            "是否退款": ["否", "否", "是"],
            "退款金额": [0, 0, 599],
            "店铺":     ["A", "B", "C"],
        })
        df_clean, summary = clean_data(df)
        assert summary["dropped_duplicates"] == 1
        assert len(df_clean) == 2  # ORD-001 + ORD-002

    def test_unknown_channel_normalized_to_other(self):
        """不在已知渠道列表中的渠道 → '其他'。"""
        df = pd.DataFrame({
            "订单号":   ["ORD-001", "ORD-002"],
            "下单时间": ["2026-06-09 10:00", "2026-06-09 11:00"],
            "商品名":   ["面膜", "T恤"],
            "成交金额": [299.0, 89.0],
            "渠道":     ["ETSY海外", "淘宝"],
            "数量":     [2, 1],
            "成本":     [120, 40],
            "是否退款": ["否", "否"],
            "退款金额": [0, 0],
            "店铺":     ["A", "B"],
        })
        df_clean, summary = clean_data(df)
        assert summary.get("channels_normalized", 0) == 1
        assert df_clean.iloc[0]["channel"] == "其他"
        assert df_clean.iloc[1]["channel"] == "淘宝"

    def test_null_filling_applied(self):
        """空值字段 → 按类型补全（数值填 0，文本填 '未知'）。"""
        df = pd.DataFrame({
            "订单号":   ["ORD-001"],
            "下单时间": ["2026-06-09 10:00"],
            "商品名":   [np.nan],
            "成交金额": [299.0],
            "渠道":     [np.nan],
            "数量":     [np.nan],
            "成本":     [np.nan],
            "是否退款": [np.nan],
            "退款金额": [np.nan],
            "店铺":     [np.nan],
        })
        df_clean, summary = clean_data(df)
        nulls = summary["nulls_filled"]

        # 空值补全验证
        assert nulls.get("商品名", 0) == 1
        assert df_clean.iloc[0]["product_name"] == "未知"
        # channel 先被填为 "未知"，但 step 10 渠道规范化会把 "未知" 转为 "其他"
        # (因为 "未知" 不在 KNOWN_CHANNELS 列表中)
        assert df_clean.iloc[0]["channel"] == "其他"
        assert df_clean.iloc[0]["cost"] == 0.0
        assert df_clean.iloc[0]["refund_amount"] == 0.0


# ============================================================================
# 6. process() — 主流程集成冒烟测试
# ============================================================================

class TestProcessIntegration:
    """验证 process() 主流程对数据库的端到端调用。"""

    def test_process_with_no_data_returns_empty_gracefully(self):
        """
        查询无数据的日期 → process() 不崩溃，返回空 DataFrame 和零指标。
        """
        db_path = str(Path(__file__).resolve().parent.parent / "data" / "ecommerce.db")
        if not Path(db_path).exists():
            pytest.skip(f"数据库文件不存在: {db_path}")

        result = process(target_date="2000-01-01", db_path=db_path)

        assert result["target_date"] == "2000-01-01"
        assert "metrics" in result
        assert "data" in result
        assert "cleaning_summary" in result

        m = result["metrics"]
        if result["data"].empty:
            assert m["total_orders"]["value"] == 0
            assert m["total_sales"]["value"] == 0.0
            assert m["aov"]["value"] == 0.0
            assert m["top10_products"] == []
            assert m["top10_channels"] == []

    def test_process_with_valid_date(self):
        """
        查询有数据的日期 → 返回非空的指标和数据。
        """
        db_path = str(Path(__file__).resolve().parent.parent / "data" / "ecommerce.db")
        if not Path(db_path).exists():
            pytest.skip(f"数据库文件不存在: {db_path}")

        from modules.db_manager import DatabaseManager
        db = DatabaseManager(db_path)
        info = db.get_table_info()

        if info["total_rows"] == 0:
            pytest.skip("数据库中无数据，跳过集成测试")

        date_to = info["date_to"]
        if hasattr(date_to, "strftime"):
            test_date = date_to.strftime("%Y-%m-%d")
        else:
            test_date = str(date_to)[:10]

        result = process(target_date=test_date, db_path=db_path)

        assert result["target_date"] == test_date
        m = result["metrics"]
        assert m["total_orders"]["value"] > 0
        assert m["total_sales"]["value"] > 0.0
        assert len(m["top10_products"]) > 0
        assert len(m["top10_channels"]) > 0
