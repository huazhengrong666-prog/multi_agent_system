"""
电商经营日报 —— PDF 报告生成模块
==================================
使用 fpdf2 生成排版整洁的 PDF 日报。
支持中文，含预警标识。
"""

import io
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from fpdf import FPDF

# 项目根目录
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import (
    REPORT_CONFIG,
    WARNING_THRESHOLDS,
    get_label,
)

# ============================================================================
# 字体路径解析
# ============================================================================

def _resolve_chinese_fonts() -> Dict[str, str]:
    """查找系统中可用的中文字体文件。"""
    windows_font_dir = Path("C:/Windows/Fonts")

    candidates = {
        "hei": [
            windows_font_dir / "simhei.ttf",     # 黑体
            windows_font_dir / "STXIHEI.TTF",    # 华文细黑
        ],
        "song": [
            windows_font_dir / "simfang.ttf",     # 仿宋 (接近宋体)
            windows_font_dir / "STSONG.TTF",      # 华文宋体
            windows_font_dir / "simkai.ttf",      # 楷体 (fallback)
        ],
        "sans": [
            windows_font_dir / "NotoSansSC-VF.ttf",  # Noto Sans CJK
            windows_font_dir / "simhei.ttf",
        ],
    }

    resolved = {}
    for key, paths in candidates.items():
        for p in paths:
            if p.exists():
                resolved[key] = str(p)
                break
        if key not in resolved:
            # 最后的 fallback — 用任意找到的字体
            resolved[key] = str(next(windows_font_dir.glob("*.ttf"), ""))

    return resolved


FONTS = _resolve_chinese_fonts()


# ============================================================================
# PDF 生成器
# ============================================================================

class DailyReportPDF(FPDF):
    """电商经营日报 PDF 生成器。"""

    # 色板
    COLOR_PRIMARY   = (33, 37, 41)        # 标题黑
    COLOR_SECONDARY = (108, 117, 125)     # 副文本灰
    COLOR_ACCENT    = (76, 110, 245)      # 蓝色强调
    COLOR_DANGER    = (224, 49, 49)       # 红色预警
    COLOR_SUCCESS   = (18, 184, 134)      # 绿色健康
    COLOR_LIGHT_BG  = (248, 249, 250)     # 浅灰背景
    COLOR_BORDER    = (222, 226, 230)     # 边框
    COLOR_WHITE     = (255, 255, 255)

    def __init__(self, font_name: str = "sans", heading_font: str = "hei"):
        super().__init__(orientation="P", unit="mm", format="A4")
        self.set_auto_page_break(auto=True, margin=18)

        # 注册字体
        self.add_font("cn_body", "", FONTS.get(font_name, ""))
        self.add_font("cn_body", "B", FONTS.get(font_name, ""))
        self.add_font("cn_heading", "", FONTS.get(heading_font, ""))
        self.add_font("cn_heading", "B", FONTS.get(heading_font, ""))

        self.font_body = "cn_body"
        self.font_heading = "cn_heading"

    # ---- 布局工具 ----

    def _hr(self, y: Optional[float] = None) -> None:
        """画一条水平分割线。"""
        if y is not None:
            self.set_y(y)
        x = self.l_margin
        w = self.w - self.l_margin - self.r_margin
        self.set_draw_color(*self.COLOR_BORDER)
        self.set_line_width(0.3)
        self.line(x, self.get_y(), x + w, self.get_y())
        self.ln(4)

    def _section_title(self, text: str) -> None:
        """区块标题。"""
        self.ln(2)
        self.set_font(self.font_heading, "B", 13)
        self.set_text_color(*self.COLOR_PRIMARY)
        self.cell(0, 8, text, new_x="LMARGIN", new_y="NEXT")
        self.ln(1)

    # ---- 区块渲染 ----

    def render_header(self, metrics: Dict[str, Any]) -> None:
        """渲染报告头部：标题 + 日期。"""
        # 标题
        self.ln(6)
        self.set_font(self.font_heading, "B", 26)
        self.set_text_color(*self.COLOR_PRIMARY)
        self.cell(
            0, 12, REPORT_CONFIG["title"],
            align="C", new_x="LMARGIN", new_y="NEXT",
        )

        # 副标题
        self.set_font(self.font_body, "", 10)
        self.set_text_color(*self.COLOR_SECONDARY)
        now_str = datetime.now().strftime(REPORT_CONFIG["report_date_format"])
        self.cell(
            0, 7,
            f"{REPORT_CONFIG['subtitle']}  |  生成时间: {now_str}",
            align="C", new_x="LMARGIN", new_y="NEXT",
        )
        self.ln(3)

        # 分割线
        y = self.get_y()
        x = self.l_margin
        w = self.w - self.l_margin - self.r_margin
        self.set_draw_color(*self.COLOR_ACCENT)
        self.set_line_width(0.8)
        self.line(x, y, x + w, y)
        self.ln(6)

    def render_metric_cards(self, metrics: Dict[str, Any]) -> None:
        """渲染 6 个核心指标卡片（2 列 × 3 行）。"""
        self._section_title("核心经营指标")

        card_metrics = [
            ("total_sales",    "总销售额"),
            ("total_orders",   "总订单数"),
            ("aov",            "客单价"),
            ("total_profit",   "总利润"),
            ("refund_rate",    "退款率"),
            ("refund_amount",  "退款金额"),
        ]

        # 卡片几何
        col_w = (self.w - self.l_margin - self.r_margin - 5) / 2
        row_h = 16
        cols_per_row = 2
        x_start = self.l_margin

        for i, (key, label) in enumerate(card_metrics):
            col = i % cols_per_row
            row = i // cols_per_row

            x = x_start + col * (col_w + 5)
            y = self.get_y() + row * (row_h + 3)

            # 退款率特殊处理：红色预警
            is_danger = (key == "refund_rate" and
                         metrics[key]["value"] > _get_warning("refund_rate") * 100)

            bg_color = (255, 245, 245) if is_danger else self.COLOR_LIGHT_BG
            border_color = self.COLOR_DANGER if is_danger else self.COLOR_BORDER
            text_color = self.COLOR_DANGER if is_danger else self.COLOR_PRIMARY

            # 卡片背景
            self.set_fill_color(*bg_color)
            self.set_draw_color(*border_color)
            self.set_line_width(0.5)
            self.rect(x, y, col_w, row_h, style="DF")

            # 标签
            self.set_font(self.font_body, "", 8)
            self.set_text_color(*self.COLOR_SECONDARY)
            self.set_xy(x + 3, y + 2)
            self.cell(col_w - 6, 4, label)

            # 数值
            self.set_font(self.font_body, "B", 14)
            self.set_text_color(*text_color)
            self.set_xy(x + 3, y + 6)
            formatted = metrics[key]["formatted"].replace("CNY ", "")
            self.cell(col_w - 6, 7, formatted)

            # 预警标志
            if is_danger:
                self.set_font(self.font_body, "B", 7)
                self.set_text_color(*self.COLOR_DANGER)
                self.set_xy(x + col_w - 22, y + 2)
                self.cell(18, 4, "WARNING", align="R")

        # 推进 Y 位置到卡片区下方
        rows_count = (len(card_metrics) + 1) // cols_per_row
        self.set_y(self.get_y() + rows_count * (row_h + 3) + 4)

    def render_warning(self, metrics: Dict[str, Any]) -> None:
        """如果退款率超标，渲染醒目的警告区域。"""
        refund_rate = metrics["refund_rate"]["value"]
        threshold_pct = _get_warning("refund_rate") * 100

        if refund_rate <= threshold_pct:
            return

        self.ln(2)

        # 红色警告背景框
        x = self.l_margin
        w = self.w - self.l_margin - self.r_margin
        y_start = self.get_y()
        box_h = 22

        self.set_fill_color(255, 245, 245)
        self.set_draw_color(*self.COLOR_DANGER)
        self.set_line_width(1.2)
        self.rect(x, y_start, w, box_h, style="DF")

        # 警告标题
        self.set_xy(x + 4, y_start + 3)
        self.set_font(self.font_body, "B", 11)
        self.set_text_color(*self.COLOR_DANGER)
        self.cell(w - 8, 6, "退款率异常预警")

        # 警告详情
        self.set_xy(x + 4, y_start + 10)
        self.set_font(self.font_body, "", 9)
        self.set_text_color(201, 42, 42)
        self.cell(
            w - 8, 5,
            f"当前退款率 {refund_rate:.2f}%，已超过 {threshold_pct:.0f}% 警戒线。"
            f"建议排查商品质量、物流时效与客服响应，防止利润持续流失。"
        )

        self.set_y(y_start + box_h + 4)

    def render_top_table(self, title: str, rows: list,
                         cols_def: list, col_widths: list) -> None:
        """渲染排行榜表格。"""
        self._section_title(title)

        x_start = self.l_margin
        table_w = sum(col_widths)
        row_h = 7

        # 表头
        self.set_fill_color(*self.COLOR_PRIMARY)
        self.set_text_color(*self.COLOR_WHITE)
        self.set_font(self.font_body, "B", 8)

        x = x_start
        for header, cw in zip(cols_def, col_widths):
            self.set_xy(x, self.get_y())
            self.cell(cw, row_h, header, fill=True, align="C")
            x += cw
        self.ln(row_h)

        # 数据行
        for i, row_data in enumerate(rows):
            self.set_font(self.font_body, "", 8)

            # 斑马条纹
            if i % 2 == 0:
                self.set_fill_color(*self.COLOR_LIGHT_BG)
                fill = True
            else:
                self.set_fill_color(*self.COLOR_WHITE)
                fill = True

            self.set_text_color(*self.COLOR_PRIMARY)

            x = x_start
            for val, cw, align in zip(row_data, col_widths, ["L", "R", "R", "R"]):
                self.set_xy(x, self.get_y())
                self.cell(cw, row_h, str(val), fill=fill, align=align)
                x += cw
            self.ln(row_h)

        self.ln(3)

    def render_footer(self, cleaning_summary: Dict[str, Any]) -> None:
        """页脚信息。"""
        self.ln(1)
        self._hr()
        self.set_font(self.font_body, "", 7)
        self.set_text_color(*self.COLOR_SECONDARY)
        self.cell(
            0, 4,
            f"数据源: mock_data.csv  |  "
            f"清洗前 {cleaning_summary.get('raw_rows', '-')} 行 → "
            f"清洗后 {cleaning_summary.get('clean_rows', '-')} 行  |  "
            f"此报告由系统自动生成",
            align="C", new_x="LMARGIN", new_y="NEXT",
        )


# ============================================================================
# 主入口：生成 PDF 并返回 bytes
# ============================================================================

def generate_pdf_bytes(result: Dict[str, Any]) -> bytes:
    """
    根据 process() 返回的完整结果字典，生成 PDF 字节流。

    Parameters
    ----------
    result : dict
        data_processor.process() 的返回值，包含:
        - metrics: 8 大核心指标
        - cleaning_summary: 清洗摘要
        - processed_at: 处理时间

    Returns
    -------
    bytes
        PDF 文件的字节内容，可直接提供给 st.download_button。
    """
    metrics = result["metrics"]
    cleaning = result.get("cleaning_summary", {})

    pdf = DailyReportPDF()

    # ====== 第 1 页 ======
    pdf.add_page()

    # 1. 报告头
    pdf.render_header(metrics)

    # 2. 核心指标卡片
    pdf.render_metric_cards(metrics)

    # 3. 退款预警
    pdf.render_warning(metrics)

    # 4. Top 10 商品
    product_rows = [
        [p["rank"], p["name"], f"CNY {p['amount']:,.2f}", str(p["orders"])]
        for p in metrics.get("top10_products", [])
    ]
    if product_rows:
        pdf.render_top_table(
            "商品销售额 Top 10",
            product_rows,
            cols_def=["排名", "商品名称", "销售额", "订单数"],
            col_widths=[12, 64, 44, 28],
        )

    # 5. Top 10 渠道
    channel_rows = [
        [ch["rank"], ch["name"], f"CNY {ch['amount']:,.2f}", str(ch["orders"])]
        for ch in metrics.get("top10_channels", [])
    ]
    if channel_rows:
        # 如果剩余空间不足，换页
        if pdf.get_y() > 220:
            pdf.add_page()
        pdf.render_top_table(
            "渠道销售额 Top 10",
            channel_rows,
            cols_def=["排名", "渠道名称", "销售额", "订单数"],
            col_widths=[12, 64, 44, 28],
        )

    # 6. 页脚
    pdf.render_footer(cleaning)

    # 输出为 bytes
    return bytes(pdf.output())


# ============================================================================
# 辅助
# ============================================================================

def _get_warning(metric_key: str) -> float:
    """获取退款率预警阈值（小数形式，如 0.05）。"""
    for t in WARNING_THRESHOLDS:
        if t.metric_key == metric_key:
            return t.yellow_max
    return float("inf")


# ============================================================================
# 测试入口
# ============================================================================

if __name__ == "__main__":
    from modules.data_processor import process
    from modules.db_manager import DatabaseManager

    print("正在生成测试 PDF...")

    # Phase C: 从数据库查询最新有数据的日期
    db = DatabaseManager()
    info = db.get_table_info()
    if info["total_rows"] == 0:
        print("[ERROR] 数据库中无数据，请先运行 db_manager.py 建库。")
        sys.exit(1)

    date_to = info["date_to"]
    if hasattr(date_to, "strftime"):
        test_date = date_to.strftime("%Y-%m-%d")
    else:
        test_date = str(date_to)[:10]

    print(f"  使用日期: {test_date}")
    data = process(target_date=test_date)
    pdf_bytes = generate_pdf_bytes(data)

    output_path = Path(__file__).resolve().parent.parent / "output" / "reports" / "test_report.pdf"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(pdf_bytes)

    print(f"[OK] PDF 已生成: {output_path}")
    print(f"     文件大小: {len(pdf_bytes):,} bytes")
