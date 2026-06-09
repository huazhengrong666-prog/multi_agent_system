"""
多智能体诊断中枢 —— 首席商业分析师 Agent
============================================
职责:
  1. 接收当日 8 大经营指标，组装严谨的 System Prompt
  2. 调用大语言模型（DeepSeek 等）产出 ≤300 字深层归因与战术建议
  3. 若未配置 API 密钥，使用数据驱动的 Mock 引擎生成结构化诊断文本
  4. 重点关注退款率异常、利润波动、渠道健康度等关键信号

设计原则:
  - 拒绝空洞鸡汤话术，坚持数据驱动的逻辑归因
  - Mock 引擎同样基于实际指标数值，而非静态模板
  - API 调用块预留完整，仅需配置环境变量即可切换
"""

import logging
import os
from datetime import datetime
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

# ============================================================================
# System Prompt — 首席商业分析师
# ============================================================================

SYSTEM_PROMPT = """
角色：首席商业数据诊断专家。

任务：基于传入的当日电商经营指标与历史对比数据，输出不超过 300 字的深度归因诊断。

核心纪律：

1. 分析必须触及逻辑核心（touch the logical core），绝对禁止使用"赋能"、"抓手"、"联动发力"等空洞泛化的企业级黑话。

2. 拒绝任何形式的"商业心灵鸡汤"或无意义的安抚性总结。内容必须 not be empty or generic。

3. 采用如同哲学与科学研讨会般的深度追问（pursue a deeper level of questioning like a philosophy and science seminar）。不要仅仅描述"退款率上升"，必须结合渠道特征、单品客单价等交叉维度，推演导致退款率上升的底层因果律（如：是否由于特定高价单品在下沉渠道的错位投放导致预期违背）。

4. 最终结论需具备极其冷酷且直接的战术可执行性。

## 输出格式
只输出诊断正文，不要标题、不要编号、不要 markdown 格式。就一段连贯的财经短评。

## 指标含义速查
- total_sales: 总销售额 (GMV)
- total_orders: 总订单数 (去重)
- aov: 客单价 = 总销售额 / 总订单数
- total_profit: 总利润 (含退款扣减)
- refund_rate: 退款率 (退款订单占比)
- refund_amount: 退款金额
- top10_products: 按销售额降序的商品榜
- top10_channels: 按销售额降序的渠道榜
"""

# ============================================================================
# Mock 诊断引擎 — 数据驱动的规则归因
# ============================================================================

def _build_mock_insight(metrics: Dict[str, Any], target_date: str) -> str:
    """
    基于实际指标数值，用规则引擎生成数据驱动的 Mock 诊断文本。

    这不是静态模板 — 每个判断都由具体指标触发，产出有逻辑的诊断段落。
    """

    # ---- 提取核心指标 ----
    total_sales = metrics.get("total_sales", {}).get("value", 0)
    total_orders = metrics.get("total_orders", {}).get("value", 0)
    aov = metrics.get("aov", {}).get("value", 0)
    total_profit = metrics.get("total_profit", {}).get("value", 0)
    refund_rate = metrics.get("refund_rate", {}).get("value", 0)
    refund_amount = metrics.get("refund_amount", {}).get("value", 0)
    top_products = metrics.get("top10_products", [])
    top_channels = metrics.get("top10_channels", [])

    # ---- 计算派生指标 ----
    profit_margin = (total_profit / total_sales * 100) if total_sales > 0 else 0

    # ---- 逐段构建诊断 ----
    segments = []

    # 1. 整体基调: 利润判断
    if total_profit < 0:
        segments.append(
            f"当日净亏损 CNY {abs(total_profit):,.0f}，利润率 {profit_margin:.1f}%。"
            f"核心拖累来自退款金额高达 CNY {refund_amount:,.0f}，占 GMV 的 {refund_amount/total_sales*100:.1f}%，"
            f"严重侵蚀毛利空间。"
        )
    elif profit_margin < 5:
        segments.append(
            f"当日利润率仅 {profit_margin:.1f}%，处于盈亏平衡线边缘。"
            f"GMV CNY {total_sales:,.0f} 尚可，但退款金额 CNY {refund_amount:,.0f} 占比较高，需警惕。"
        )
    else:
        segments.append(
            f"当日 GMV CNY {total_sales:,.0f}，净利润率 {profit_margin:.1f}%，"
            f"整体运营处于健康区间。"
        )

    # 2. 退款率分析 (核心关注点)
    if refund_rate > 8:
        product_names = [p["name"] for p in top_products[:3]]
        segments.append(
            f"退款率 {refund_rate:.1f}% 已触发严重预警。"
            f"Top 商品中「{'」「'.join(product_names)}」贡献了主要 GMV，"
            f"建议立即核查其商品详情页描述准确度、用户评价中的质量投诉，"
            f"并联系物流端确认破损率。若为促销引流所致，需优化人群定向。"
        )
    elif refund_rate > 5:
        product_names = [p["name"] for p in top_products[:3]]
        segments.append(
            f"退款率 {refund_rate:.1f}%，超出 5% 警戒线。"
            f"建议优先排查头部商品「{product_names[0]}」的售后反馈，"
            f"识别是产品缺陷还是预期管理偏差，72 小时内给出改善方案。"
        )
    elif refund_rate > 3:
        segments.append(
            f"退款率 {refund_rate:.1f}% 尚在可控范围，"
            f"但需持续关注退款原因分布，防止趋势恶化。"
        )

    # 3. 渠道健康度
    if top_channels:
        top_ch = top_channels[0]
        ch_concentration = (
            top_ch["amount"] / total_sales * 100 if total_sales > 0 else 0
        )
        # 检查渠道集中度
        if ch_concentration > 50:
            segments.append(
                f"渠道集中度偏高：「{top_ch['name']}」贡献了 {ch_concentration:.0f}% 的 GMV，"
                f"过度依赖单一渠道存在平台政策风险，建议加快多渠道布局。"
            )
        else:
            # 尾部渠道分析
            if len(top_channels) >= 5:
                tail_share = sum(
                    ch["amount"] for ch in top_channels[3:]
                ) / total_sales * 100 if total_sales > 0 else 0
                if tail_share < 20:
                    segments.append(
                        f"头部 3 渠道集中度健康，但尾部渠道贡献仅 {tail_share:.0f}%，"
                        f"可考虑砍掉 ROI 垫底的渠道，集中资源到高效渠道。"
                    )
            else:
                segments.append(
                    f"主力渠道「{top_ch['name']}」表现稳健，"
                    f"建议在此基础上测试新渠道的小预算投放。"
                )

    # 4. 客单价与运营效率
    if aov < 100:
        segments.append(
            f"客单价 CNY {aov:,.0f} 偏低，考虑通过满减/凑单/捆绑销售策略提升连带率。"
        )
    elif aov > 500:
        segments.append(
            f"客单价 CNY {aov:,.0f} 偏高，若为高客单商品驱动则属合理；"
            f"否则需检查是否有异常大单拉高均值。"
        )

    # 5. 收尾: 战术建议
    if total_profit < 0:
        segments.append(
            f"首要任务：48 小时内定位退款根因（品控 / 物流 / 客服），"
            f"止损优先于增长。"
        )
    elif refund_rate > 5:
        segments.append(
            f"建议：本周内完成退款原因分类统计，下周一前输出改进方案。"
        )
    else:
        segments.append(
            f"建议：维持当前运营节奏，关注竞品动态与平台流量规则变化。"
        )

    # ---- 拼接并裁剪至 300 字 ----
    full = " ".join(segments)
    if len(full) > 300:
        # 保留最后一个完整句子边界
        cut = full.rfind("。", 0, 300)
        full = full[:cut + 1] if cut > 200 else full[:297] + "..."

    return full


# ============================================================================
# 大语言模型 API 调用 (DeepSeek / OpenAI 兼容)
# ============================================================================

def _call_llm(system_prompt: str, user_prompt: str) -> Optional[str]:
    """
    调用 DeepSeek API 进行诊断推理。

    环境变量:
        DEEPSEEK_API_KEY: API 密钥 (必需)
        DEEPSEEK_BASE_URL: API 地址 (默认 https://api.deepseek.com)
        DEEPSEEK_MODEL: 模型名 (默认 deepseek-chat)

    Returns:
        str 成功时返回模型输出，失败返回 None
    """
    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key:
        logger.info("未配置 DEEPSEEK_API_KEY，将使用 Mock 引擎")
        return None

    base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    model = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")

    try:
        # 使用标准 OpenAI SDK (兼容 DeepSeek)
        from openai import OpenAI

        client = OpenAI(api_key=api_key, base_url=base_url)

        response = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.3,      # 低温度：确保分析理性、一致
            max_tokens=400,       # 足够 300 汉字 + 少量 token 余量
            top_p=0.9,
        )

        result = response.choices[0].message.content.strip()
        logger.info(f"LLM 诊断完成: {len(result)} 字符")
        return result

    except ImportError:
        logger.warning("openai 包未安装，无法调用 LLM API。pip install openai")
        return None
    except Exception as e:
        logger.error(f"LLM API 调用失败: {e}")
        return None


# ============================================================================
# 公共接口
# ============================================================================

def generate_insight(
    metrics: Dict[str, Any],
    target_date: str,
    use_mock: bool = False,
) -> str:
    """
    首席商业分析师诊断入口。

    优先调用 DeepSeek API 进行深度推理；若未配置 API 密钥或调用失败，
    则自动降级到数据驱动的 Mock 诊断引擎。

    Parameters
    ----------
    metrics : dict
        data_processor.process() 返回的 metrics 子字典，包含 8 大指标。
    target_date : str
        目标日期 "YYYY-MM-DD"。
    use_mock : bool
        强制使用 Mock 引擎（用于调试 / 无网络环境）。

    Returns
    -------
    str
        ≤300 字的诊断报告文本。
    """
    # ---- 构建 User Prompt: 将指标字典转为结构化文本 ----
    user_prompt = _build_user_prompt(metrics, target_date)

    # ---- 尝试 LLM 推理 ----
    if not use_mock:
        llm_result = _call_llm(SYSTEM_PROMPT, user_prompt)
        if llm_result:
            return _format_output(llm_result, source="AI")

    # ---- 降级: Mock 引擎 ----
    mock_result = _build_mock_insight(metrics, target_date)
    return _format_output(mock_result, source="mock")


def _build_user_prompt(metrics: Dict[str, Any], target_date: str) -> str:
    """将指标字典打包为 LLM 可读的 User Prompt。"""
    total_sales = metrics.get("total_sales", {})
    total_orders = metrics.get("total_orders", {})
    aov = metrics.get("aov", {})
    total_profit = metrics.get("total_profit", {})
    refund_rate = metrics.get("refund_rate", {})
    refund_amount = metrics.get("refund_amount", {})
    top_products = metrics.get("top10_products", [])
    top_channels = metrics.get("top10_channels", [])

    lines = [
        f"## 报表日期: {target_date}",
        "",
        "## 核心指标",
        f"- 总销售额: {total_sales.get('formatted', 'N/A')}",
        f"- 总订单数: {total_orders.get('formatted', 'N/A')}",
        f"- 客单价:   {aov.get('formatted', 'N/A')}",
        f"- 总利润:   {total_profit.get('formatted', 'N/A')}",
        f"- 退款率:   {refund_rate.get('formatted', 'N/A')}",
        f"- 退款金额: {refund_amount.get('formatted', 'N/A')}",
        "",
        "## Top 5 商品 (按销售额)",
    ]
    for p in top_products[:5]:
        lines.append(
            f"- #{p['rank']} {p['name']} | "
            f"CNY {p['amount']:,.0f} | {p['orders']} 单"
        )

    lines.append("")
    lines.append("## Top 5 渠道 (按销售额)")
    for ch in top_channels[:5]:
        lines.append(
            f"- #{ch['rank']} {ch['name']} | "
            f"CNY {ch['amount']:,.0f} | {ch.get('orders', 0)} 单"
        )

    lines.append("")
    lines.append("请基于以上数据输出诊断报告（≤300 字）。")

    return "\n".join(lines)


def _format_output(text: str, source: str) -> str:
    """统一格式化输出，附加来源标识。"""
    text = text.strip()

    # 确保不超过 300 字
    if len(text) > 300:
        cut = text.rfind("。", 0, 300)
        text = text[:cut + 1] if cut > 200 else text[:297] + "..."

    # Mock 来源加标识
    if source == "mock":
        text = f"[AI 预生成] {text}"

    return text


# ============================================================================
# 测试入口
# ============================================================================

if __name__ == "__main__":
    """
    自检: 用真实数据库数据测试 Mock 引擎输出。
    """
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from modules.data_processor import process

    print("\n" + "=" * 65)
    print("  agent_analyst.py — 多智能体诊断中枢自检")
    print("=" * 65)

    for test_date in ["2026-06-09", "2026-06-08"]:
        print(f"\n{'='*65}")
        print(f"  日期: {test_date}")
        print(f"{'='*65}")

        result = process(target_date=test_date)
        metrics = result["metrics"]
        insight = generate_insight(metrics, test_date)

        print(f"\n  [诊断报告] ({len(insight)} 字):\n")
        # 按 60 字换行显示
        for i in range(0, len(insight), 60):
            print(f"  {insight[i:i+60]}")
        print()
