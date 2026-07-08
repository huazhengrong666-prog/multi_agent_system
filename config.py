"""
电商经营日报系统 —— 集中配置文件
=====================================
所有模块统一引用此文件，修改阈值/字段名只需改一处。
"""

from dataclasses import dataclass, field
from typing import Dict, List, Tuple

# ============================================================================
# 一、数据字段映射
# ============================================================================

# CSV/Excel 中期望的中文字段名 → 系统内部英文字段名
# 作用: (1) 前端可以用中文展示 (2) 代码不依赖中文变量名
FIELD_MAPPING: Dict[str, str] = {
    "订单号":    "order_id",
    "下单时间":  "order_time",
    "商品名":    "product_name",
    "类目":      "category",
    "数量":      "quantity",
    "成交金额":  "amount",
    "成本":      "cost",
    "渠道":      "channel",
    "是否退款":  "is_refund",
    "退款金额":  "refund_amount",
    "店铺":      "shop",           # Phase C 启用，但字段提前预留
}

# 反向映射: 英文 → 中文 (图表 / 表格展示用)
FIELD_LABELS: Dict[str, str] = {v: k for k, v in FIELD_MAPPING.items()}

# 必填字段（上传文件时必须包含的列名）
REQUIRED_COLUMNS: List[str] = [
    "订单号", "下单时间", "商品名", "成交金额", "渠道"
]

# 数值型字段（清洗时做类型转换和异常值检测）
NUMERIC_COLUMNS: List[str] = ["数量", "成交金额", "成本", "退款金额"]

# 日期型字段
DATE_COLUMNS: List[str] = ["下单时间"]

# 布尔型字段（"是"/"否" → True/False）
BOOL_COLUMNS: List[str] = ["是否退款"]

# ============================================================================
# 二、8 大核心指标定义
# ============================================================================

@dataclass
class MetricConfig:
    """单个核心指标的元信息"""
    key: str              # 系统内部 key
    label: str            # 中文展示名
    unit: str = ""        # 单位（元、%、单…）
    is_currency: bool = False   # 是否金额（前端决定是否加 ¥）
    decimal_places: int = 2     # 保留小数位

# 八大核心指标
CORE_METRICS: List[MetricConfig] = [
    MetricConfig(key="total_sales",     label="总销售额",   unit="元", is_currency=True, decimal_places=2),
    MetricConfig(key="total_orders",    label="总订单数",   unit="单", decimal_places=0),
    MetricConfig(key="aov",             label="客单价",     unit="元", is_currency=True, decimal_places=2),
    MetricConfig(key="total_profit",    label="总利润",     unit="元", is_currency=True, decimal_places=2),
    MetricConfig(key="refund_rate",     label="退款率",     unit="%",  decimal_places=2),
    MetricConfig(key="refund_amount",   label="退款金额",   unit="元", is_currency=True, decimal_places=2),
    MetricConfig(key="top10_products",  label="Top 10 商品",  unit="", decimal_places=0),
    MetricConfig(key="top10_channels",  label="Top 10 渠道",  unit="", decimal_places=0),
]

# 指标 key 列表（便捷引用）
METRIC_KEYS: List[str] = [m.key for m in CORE_METRICS]

# ============================================================================
# 三、异常预警阈值（Phase C 使用，Phase A/B 先定义）
# ============================================================================

@dataclass
class ThresholdConfig:
    """预警阈值配置 — 分黄色(注意)和红色(严重)两级"""
    metric_key: str
    yellow_min: float = float("-inf")   # 低于此值 → 黄色预警
    yellow_max: float = float("inf")    # 高于此值 → 黄色预警
    red_min: float = float("-inf")      # 低于此值 → 红色预警
    red_max: float = float("inf")       # 高于此值 → 红色预警
    description: str = ""

WARNING_THRESHOLDS: List[ThresholdConfig] = [
    ThresholdConfig(
        metric_key="refund_rate",
        yellow_max=0.05,          # 退款率 > 5% → 黄色
        red_max=0.10,             # 退款率 > 10% → 红色
        description="退款率异常偏高",
    ),
    ThresholdConfig(
        metric_key="total_profit",
        yellow_max=0,             # 利润 < 0 → 红色（亏损）
        red_max=0,
        description="当日利润为负，需重点关注",
    ),
    ThresholdConfig(
        metric_key="aov",
        yellow_max=-1,            # 负数表示偏离均值的百分比（由代码动态计算）
        red_max=-1,
        description="客单价异常波动（较日均值偏离 >30%）",
    ),
]

# ============================================================================
# 四、文件上传限制
# ============================================================================

FILE_UPLOAD_CONFIG = {
    "max_file_size_mb": 50,                    # 单文件最大 50MB
    "allowed_extensions": ["csv", "xlsx", "xls"],
    "encoding_attempts": ["utf-8", "gbk", "gb2312"],  # CSV 编码探测顺序
    "max_preview_rows": 5,                     # 上传后预览前 N 行
}

# ============================================================================
# 五、数据处理配置
# ============================================================================

DATA_PROCESSING_CONFIG = {
    # 空值处理
    "drop_na_subset": ["订单号", "成交金额"],     # 这些列为空时直接丢弃整行
    "fill_na_numeric": 0,                        # 数值型空值默认填 0
    "fill_na_bool": "否",                        # 退款等布尔字段空值默认填 "否"

    # 重复值处理
    "drop_duplicates_subset": ["订单号"],         # 按订单号去重，保留第一条

    # 金额异常值处理（超过此倍数视为异常，取 IQR 上限）
    "outlier_iqr_multiplier": 3.0,               # > Q3 + 3*IQR 视为异常

    # 日期解析格式尝试顺序
    "date_formats": [
        "%Y-%m-%d %H:%M:%S",
        "%Y/%m/%d %H:%M:%S",
        "%Y-%m-%d",
        "%Y/%m/%d",
        "%m/%d/%Y",
    ],
}

# ============================================================================
# 六、报告配置
# ============================================================================

REPORT_CONFIG = {
    "title": "电商经营日报",
    "subtitle": "Daily E-Commerce Performance Report",
    "company_name": "您的公司名称",               # 部署时替换
    "report_date_format": "%Y年%m月%d日",
    "output_dir": "output/reports",
    "pdf_page_size": "A4",
    "chart_dpi": 150,                            # 内嵌图表分辨率
    "top_n_items": 10,                           # 排行榜默认显示条数
}

# ============================================================================
# 七、Streamlit UI 配置
# ============================================================================

UI_CONFIG = {
    "page_title": "电商经营日报系统",
    "page_icon": "📊",
    "layout": "wide",
    "sidebar_title": "📁 数据面板",
    "date_range_presets": ["今日", "昨日", "近7天", "近30天", "自定义"],
    "default_date_range": "近7天",
}

# ============================================================================
# 八、渠道与类目默认值（用于数据校验和补全）
# ============================================================================

# 常见电商渠道（模糊匹配用）
KNOWN_CHANNELS: List[str] = [
    "淘宝", "天猫", "京东", "拼多多", "抖音", "快手",
    "小红书", "微信小程序", "线下门店", "其他",
]

# 模拟数据用类目
MOCK_CATEGORIES: Dict[str, List[str]] = {
    "美妆个护": ["洗面奶", "面膜", "口红", "防晒霜", "精华液"],
    "食品饮料": ["坚果礼盒", "茶叶", "咖啡豆", "蜂蜜", "代餐粉"],
    "服装鞋包": ["T恤", "牛仔裤", "运动鞋", "双肩包", "羽绒服"],
    "数码家电": ["蓝牙耳机", "充电宝", "智能手表", "加湿器", "台灯"],
    "母婴用品": ["纸尿裤", "奶粉", "婴儿推车", "奶瓶", "湿巾"],
}

# ============================================================================
# 九、辅助函数
# ============================================================================

def get_label(field_en: str) -> str:
    """根据英文字段名返回中文标签"""
    return FIELD_LABELS.get(field_en, field_en)


def get_threshold_for(metric_key: str) -> ThresholdConfig | None:
    """查询某个指标的预警阈值"""
    for t in WARNING_THRESHOLDS:
        if t.metric_key == metric_key:
            return t
    return None


def format_metric_value(metric_key: str, value: float) -> str:
    """按指标类型格式化数值"""
    for m in CORE_METRICS:
        if m.key == metric_key:
            prefix = "¥" if m.is_currency else ""
            suffix = m.unit if m.unit and not m.is_currency else ""
            fmt = f"{prefix}{{value:,.{m.decimal_places}f}}{suffix}"
            return fmt.format(value=value)
    return str(value)


# ============================================================================
# 十、竞品情报采集配置 (v5.0)
# ============================================================================

# 预设的行业/竞品 URL 模板 — 分析师可根据异常类型自动匹配对应 URL
COMPETITIVE_URLS: Dict[str, List[str]] = {
    # 平台政策公告
    "platform_policy": [
        "https://www.douyin.com/",
        "https://www.kuaishou.com/",
    ],
    # 行业报告
    "industry_report": [
        "https://www.100ec.cn/",  # 电子商务研究中心
    ],
    # 竞品公开数据
    "competitor_public": [
        # 在此添加竞品落地页/公开数据 URL
    ],
}

# 外部情报抓取配置
COMPETITIVE_INTEL_CONFIG = {
    "max_urls_per_query": 5,         # 单次最多抓取 URL 数
    "fetch_timeout_seconds": 30,     # 单 URL 抓取超时
    "content_truncate_chars": 10000, # 单 URL 内容截断长度（防 LLM 上下文溢出）
    "cache_ttl_seconds": 600,        # 缓存有效期（10 分钟）
}


# 防止被 import 时执行，但允许直接运行此文件做配置自检
if __name__ == "__main__":
    print("=" * 60)
    print("配置自检")
    print("=" * 60)
    print(f"字段映射: {len(FIELD_MAPPING)} 个字段")
    print(f"核心指标: {len(CORE_METRICS)} 个")
    print(f"预警阈值: {len(WARNING_THRESHOLDS)} 组")
    print(f"已知渠道: {len(KNOWN_CHANNELS)} 个")
    print(f"Mock 类目: {len(MOCK_CATEGORIES)} 个大类")
    print("-" * 60)
    for m in CORE_METRICS:
        print(f"  [{m.key}] {m.label} — 单位: {m.unit or '无'}, "
              f"金额: {'是' if m.is_currency else '否'}, "
              f"精度: {m.decimal_places} 位小数")
    print("-" * 60)
    print("阈值配置:")
    for t in WARNING_THRESHOLDS:
        print(f"  [{t.metric_key}] 黄色: ({t.yellow_min}, {t.yellow_max}) "
              f"红色: ({t.red_min}, {t.red_max}) — {t.description}")
    print("=" * 60)
    print("[OK] 配置正常，可被其他模块导入。")
