"""
多智能体诊断中枢 —— LangGraph 协同工作流 v4.1 (Observability)
=================================================================
架构: StateGraph → 4 节点 + 条件路由 + 循环审核 + 物理执行 + 全链路 Trace

节点拓扑:
  [START]
     │
     ▼
  ┌──────────────────┐
  │ Node 1: 分析师    │ ── query_data ──→ ┌──────────────────┐
  │ DataAnalyst      │                    │ Node 2: SQL架构师 │
  └──────────────────┘ ←── evidence ───── │ SqlArchitect     │
     │ submit_draft                       └──────────────────┘
     ▼
  ┌──────────────────┐
  │ Node 3: 审核员    │ ── rejected ──→ 回到 Node 1 (携带驳回意见)
  │ Auditor          │
  └──────────────────┘
     │ approved
     ▼
  ┌──────────────────┐
  │ Node 4: 执行官    │ 解析 <ACTION> 标签 → mock_webhook_trigger
  │ ActionExecutor   │
  └──────────────────┘
     │
     ▼
   [END]

v4.1: 全链路可观测性 — 每个节点自动记录耗时/输入输出/异常，
     工作流结束后持久化到 agent_traces 表。

对外接口: generate_insight(metrics_dict, target_date) → {"insight": str, "executed_actions": list}
"""

import json
import logging
import operator
import os
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Dict, List, Optional, TypedDict

from modules.competitive_intel import fetch_external_intel

from dotenv import load_dotenv
load_dotenv()  # 确保 DEEPSEEK_API_KEY 从 .env 文件加载后对 _llm_chat() 可见

from modules.agent_tracer import AgentTracer, trace_node
from modules.exceptions import (
    AgentWorkflowError,
    LLMUnavailableError,
    LLMTimeoutError,
    LLMResponseError,
)

logger = logging.getLogger(__name__)

# ============================================================================
# 全局常量
# ============================================================================

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DB_PATH = _PROJECT_ROOT / "data" / "ecommerce.db"
MAX_ROWS = 10
MAX_ITERATIONS = 3

# ============================================================================
# 违禁词黑名单
# ============================================================================

BANNED_PHRASES = [
    "赋能", "抓手", "联动发力", "多维度协同", "深度挖掘",
    "闭环", "拉通", "对齐", "颗粒度", "引爆", "破圈",
    "底层逻辑", "顶层设计", "组合拳", "护城河",
    "降维打击", "弯道超车", "高举高打",
]


# ============================================================================
# Webhook 物理执行层 (模拟企业微信 / 广告投放中台)
# ============================================================================

def mock_webhook_trigger(action_type: str, payload: dict) -> Dict[str, Any]:
    """
    模拟向外部中台 (企业微信/广告投放系统) 发送 HTTP POST 指令。

    当前版本使用 time.sleep(1) 模拟网络握手延迟，
    生产环境可替换为真实的 requests.post() 调用。

    Parameters
    ----------
    action_type : str
        指令类型，如 "PAUSE_ADS", "SEND_ALERT", "FREEZE_CHANNEL"。
    payload : dict
        指令负载，必须包含 target (目标名称) 和 reason (执行原因)。

    Returns
    -------
    dict
        标准化的执行结果:
        {"success": bool, "action_type": str, "target": str,
         "timestamp": str, "message": str, "latency_ms": int}
    """
    target = payload.get("target", "unknown")
    reason = payload.get("reason", "")

    t_start = time.perf_counter()

    # ---- 模拟网络握手 ----
    time.sleep(1)

    latency_ms = int((time.perf_counter() - t_start) * 1000)

    result = {
        "success": True,
        "action_type": action_type,
        "target": target,
        "reason": reason,
        "timestamp": datetime.now().isoformat(),
        "message": f"Webhook 已成功送达: [{action_type}] -> {target}",
        "latency_ms": latency_ms,
    }

    logger.info(
        f"[Webhook] {action_type} → {target} "
        f"(延迟 {latency_ms}ms, 原因: {reason[:60]}...)"
    )

    return result


# ============================================================================
# 数据库物理执行层
# ============================================================================

def execute_sql(query: str) -> str:
    """执行纯 SQL 查询并返回 JSON 序列化结果 (只读, MAX_ROWS 限流)。"""
    query_stripped = query.strip().rstrip(";")

    first_word = query_stripped.split()[0].upper() if query_stripped else ""
    if first_word not in ("SELECT", "PRAGMA", "WITH", "EXPLAIN"):
        return json.dumps(
            {"error": f"禁止执行 {first_word} 操作，仅允许 SELECT 查询。"},
            ensure_ascii=False,
        )

    try:
        conn = sqlite3.connect(str(_DB_PATH))
        conn.row_factory = sqlite3.Row
        cursor = conn.execute(query_stripped)

        rows = cursor.fetchmany(MAX_ROWS + 1)
        truncated = len(rows) > MAX_ROWS
        if truncated:
            rows = rows[:MAX_ROWS]

        columns = [desc[0] for desc in cursor.description] if cursor.description else []
        row_list = [[_serialize_cell(cell) for cell in row] for row in rows]
        conn.close()

        return json.dumps(
            {"columns": columns, "rows": row_list, "row_count": len(row_list), "truncated": truncated},
            ensure_ascii=False, default=str,
        )
    except Exception as e:
        logger.error(f"SQL 执行失败: {e}")
        return json.dumps({"error": f"SQL 执行错误: {str(e)}"}, ensure_ascii=False)


def _serialize_cell(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (int, float, bool, str)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


# ============================================================================
# AgentState — 多智能体全局状态拓扑 (v4.0 升维)
# ============================================================================

class AgentState(TypedDict):
    """全局有向图状态。"""
    # 输入
    macro_metrics: Dict[str, Any]
    target_date: str

    # 追踪链 (append-only)
    sql_queries: Annotated[List[str], operator.add]
    evidence_data: Annotated[List[Dict[str, Any]], operator.add]
    executed_actions: Annotated[List[Dict[str, Any]], operator.add]  # v4.0 新增

    # v5.0: 外部竞品情报 (append-only)
    external_data: Annotated[List[Dict[str, Any]], operator.add]
    competitive_queries: Annotated[List[str], operator.add]

    # 中间产物
    data_request: str
    draft_report: str
    review_feedback: str

    # 路由控制
    next_action: str
    iteration_count: Annotated[int, operator.add]  # v4.2: Auditor 驳回时 +1


# ============================================================================
# LLM 底层调用
# ============================================================================

def _get_llm_client() -> bool:
    """检查 DeepSeek API Key 是否已配置 (轻量级门禁检查)。"""
    api_key = os.getenv("DEEPSEEK_API_KEY")
    return bool(api_key)


def _llm_chat(
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.3,
    max_tokens: int = 800,
) -> Optional[str]:
    """调用 DeepSeek LLM — 强制路由至 api.deepseek.com。

    双层降级策略:
      1. 主路径: LangChain ChatOpenAI (推荐，与 langgraph 生态一致)
      2. 降级路径: openai SDK 原生调用 (同样强制 DeepSeek endpoint)

    返回:
        LLM 响应文本，失败时返回 None (触发各节点的内部兜底逻辑)。
    """
    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key:
        return None

    # ── 主路径: LangChain ChatOpenAI ──
    try:
        from langchain_openai import ChatOpenAI
        from langchain_core.messages import SystemMessage, HumanMessage

        llm = ChatOpenAI(
            api_key=api_key,
            base_url="https://api.deepseek.com",
            model="deepseek-chat",
            temperature=temperature,
            max_tokens=max_tokens,
        )
        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt),
        ]
        response = llm.invoke(messages)
        return response.content

    except ImportError as e:
        logger.warning(f"langchain_openai 未安装，降级到 openai SDK: {e}")
    except Exception as e:
        logger.warning(f"ChatOpenAI 调用异常，降级到 openai SDK: {e}")

    # ── 降级路径: openai SDK 原生调用 (同样强制 DeepSeek) ──
    try:
        from openai import OpenAI

        client = OpenAI(api_key=api_key, base_url="https://api.deepseek.com")
        response = client.chat.completions.create(
            model="deepseek-chat",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=temperature,
            max_tokens=max_tokens,
            top_p=0.9,
        )
        return response.choices[0].message.content

    except ImportError:
        logger.error("openai SDK 也未安装，LLM 完全不可用")
        return None
    except Exception as e:
        logger.error(f"LLM 调用失败 (openai SDK 降级也失败): {e}")
        return None


# ============================================================================
# AgentState 不变式校验 (v4.2)
# ============================================================================

def _validate_state_invariants(state: AgentState, location: str = "") -> None:
    """
    在关键节点校验 AgentState 的逻辑一致性。

    这些 invariant 如果被违反，意味着状态机出现了 bug，
    继续执行可能产生基于错误状态的诊断结果。
    """
    iteration = state.get("iteration_count", 0)
    evidence_count = len(state.get("evidence_data", []))
    sql_count = len(state.get("sql_queries", []))

    # I-1: 迭代次数不应超过最大限制
    if iteration > MAX_ITERATIONS:
        logger.error(
            f"[Invariant] {location}: iteration_count={iteration} > MAX_ITERATIONS={MAX_ITERATIONS}"
        )
        raise AgentWorkflowError(
            f"AgentState invariant violation: iteration_count ({iteration}) exceeds MAX_ITERATIONS ({MAX_ITERATIONS})"
        )

    # I-2: SQL 查询条数与证据条数应一致 (每条 SQL 产生一条 evidence)
    if sql_count != evidence_count:
        logger.warning(
            f"[Invariant] {location}: sql_count={sql_count} != evidence_count={evidence_count}"
        )

    # I-3: 如果 draft_report 非空且 evidence 非空，draft 不应是纯占位符
    draft = state.get("draft_report", "")
    if draft and evidence_count > 0 and len(draft) < 10:
        logger.warning(
            f"[Invariant] {location}: draft_report 存在但过短 ({len(draft)} 字)"
        )

    # I-4: executed_actions 中的每条都应包含必要字段
    for action in state.get("executed_actions", []):
        if not isinstance(action, dict):
            logger.warning(f"[Invariant] {location}: executed_action 不是 dict: {type(action)}")
            continue
        if "action_type" not in action:
            logger.warning(f"[Invariant] {location}: executed_action 缺少 action_type")


# ============================================================================
# Node 1: 数据洞察与策略分析师 (v4.2 — 注入决策者属性 + 状态校验)
# ============================================================================

ANALYST_SYSTEM_PROMPT = """## 角色
你是电商数据洞察与策略分析师。你为一个严苛的 CEO 工作,他只接受数据驱动的冷酷真相。

## 核心工作法
你收到的输入包含:
1. **宏观指标** (macro_metrics): 当日 8 大经营指标
2. **已有证据** (evidence_data): SQL 查询返回的微观明细 (可能为空)
3. **外部情报** (external_data): 竞品/行业网页抓取结果 (可能为空, v5.0)
4. **审核反馈** (review_feedback): 上一轮审核员的驳回意见 (可能为空)

## 决策规则

### 如果 evidence_data 为空 且 指标出现以下异常信号:
- 退款率 > 5%
- 净利润 < 0
- 渠道集中度 > 50%
- 客单价 < 100 或 > 500

→ 你必须请求 SQL 下钻。输出:
```json
{"action": "query_data", "data_request": "<用自然语言描述你需要查询的数据维度和目的>"}
```

### 如果外部情报不足 且 你需要行业/竞品背景来解读异常:
→ 请求外部情报抓取。输出:
```json
{"action": "query_external", "data_request": "<需要抓取的竞品/行业 URL, 每行一个>"}
```
**注意**: query_external 仅用于抓取行业报告、竞品公开数据、平台政策等外部网页。
          同一轮中只能选择 query_data 或 query_external 之一，优先 query_data。

### 如果 evidence_data 已有数据 或 external_data 已有情报 或 指标无明显异常:
→ 你基于所有证据撰写诊断草案。输出:
```json
{"action": "submit_draft", "draft_report": "<诊断报告全文>"}
```

## 诊断报告写作纪律
1. **绝对禁止**: "赋能"、"抓手"、"联动发力"、"多维度协同"、"深度挖掘"、"闭环"、"拉通"、"对齐"、"颗粒度"、"引爆"、"破圈"、"底层逻辑"、"顶层设计"、"组合拳"、"护城河"、"降维打击"、"弯道超车"、"高举高打"
2. 必须引用 evidence_data 中的精确数字（商品名、金额、退款笔数）
3. 如有 external_data, 必须将内部数据与外部行情进行交叉对比
4. 必须指认到具体商品 / 渠道 / 类目名称
5. 战术建议必须是 CEO 可以直接下达的命令
6. 不超过 400 字
7. 如果存在 review_feedback，必须针对性修改

## ⚡ 战术决策者属性 (v4.0 新增)

当以下**确诊条件**同时满足时，你拥有下达物理干预指令的权力:
1. SQL 证据明确指向某一具体渠道/商品存在严重问题
2. 该渠道/商品的退款率 > 10% 或 净利润率 < -20%

你必须在诊断草案的**最后一行**，严格按此正则格式输出机器指令:

```
<ACTION>{"command": "PAUSE_ADS", "target": "渠道名称或商品名称", "reason": "基于SQL证据的浓缩归因"}</ACTION>
```

支持的 command 类型:
- `PAUSE_ADS`: 暂停某渠道的广告投放
- `FREEZE_CHANNEL`: 冻结某渠道的全部营销预算
- `SEND_ALERT`: 向运营团队发送高优先级告警

示例:
```
<ACTION>{"command": "PAUSE_ADS", "target": "抖音直播", "reason": "退款率18.2%, 净亏损CNY 5,200, SQL确认退款集中于抖音渠道"}</ACTION>
```

注意: <ACTION> 标签必须独占最后一行，不要和其他文本混在同一行。"""


def _analyst_node(state: AgentState) -> Dict[str, Any]:
    """Node 1: 数据洞察与策略分析师 (v5.0 — 支持外部竞品情报)。"""
    _validate_state_invariants(state, location="analyst_entry")
    logger.info(
        f"[Analyst] 进入 (iter={state.get('iteration_count', 0)}, "
        f"evidence={len(state.get('evidence_data', []))}, "
        f"external={len(state.get('external_data', []))}, "
        f"feedback={'有' if state.get('review_feedback') else '无'})"
    )

    parts = [
        f"## 报表日期: {state['target_date']}",
        "",
        "## 宏观指标",
        json.dumps(
            {k: v.get("formatted", v) if isinstance(v, dict) else v
             for k, v in state.get("macro_metrics", {}).items()},
            ensure_ascii=False, indent=2,
        ),
    ]

    evidence = state.get("evidence_data", [])
    if evidence:
        parts.append("")
        parts.append("## 已有 SQL 证据")
        parts.append(json.dumps(evidence, ensure_ascii=False, indent=2))

    sql_history = state.get("sql_queries", [])
    if sql_history:
        parts.append("")
        parts.append(f"## 已执行的 SQL ({len(sql_history)} 条)")
        for i, q in enumerate(sql_history, 1):
            parts.append(f"{i}. {q}")

    # v5.0: 外部竞品情报
    external = state.get("external_data", [])
    if external:
        parts.append("")
        parts.append(f"## 外部行业/竞品情报 ({len(external)} 条)")
        for i, ext in enumerate(external, 1):
            url = ext.get("url", "?")
            error = ext.get("error")
            if error:
                parts.append(f"### 情报 {i}: {url} (抓取失败: {error})")
            else:
                md = ext.get("markdown", "")[:3000]  # 每条截断 3000 字符
                parts.append(f"### 情报 {i}: {url}")
                parts.append(md)
                parts.append("---")

    comp_queries = state.get("competitive_queries", [])
    if comp_queries:
        parts.append("")
        parts.append(f"## 已抓取的 URL ({len(comp_queries)} 个)")
        for i, u in enumerate(comp_queries, 1):
            parts.append(f"{i}. {u}")

    feedback = state.get("review_feedback", "")
    if feedback:
        parts.append("")
        parts.append(f"## ⚠️ 审核驳回意见 (必须针对性修改)")
        parts.append(feedback)

    iteration = state.get("iteration_count", 0)
    if iteration >= MAX_ITERATIONS - 1:
        parts.append("")
        parts.append("## ⚠️ 已达最大迭代次数，本轮必须提交 draft_report，不得再请求数据")

    parts.append("")
    parts.append("请按 JSON 格式输出你的决策。如诊断确认某渠道/商品严重异常，在 draft_report 最后一行附加 <ACTION> 指令。")

    user_prompt = "\n".join(parts)

    response = _llm_chat(ANALYST_SYSTEM_PROMPT, user_prompt, temperature=0.3, max_tokens=1000)
    if response is None:
        return {"next_action": "submit_draft", "draft_report": ""}

    parsed = _extract_json(response)
    if parsed is None:
        logger.warning("[Analyst] JSON 解析失败，回退到 submit_draft")
        return {"next_action": "submit_draft", "draft_report": response.strip()}

    action = parsed.get("action", "submit_draft")
    result: Dict[str, Any] = {"next_action": action}

    if action == "query_data":
        result["data_request"] = parsed.get("data_request", "")
        logger.info(f"[Analyst] → query_data: {result['data_request'][:80]}...")
    elif action == "query_external":
        result["data_request"] = parsed.get("data_request", "")
        logger.info(f"[Analyst] → query_external: {result['data_request'][:120]}...")
    elif action == "submit_draft":
        result["draft_report"] = parsed.get("draft_report", "")
        logger.info(f"[Analyst] → submit_draft: {len(result['draft_report'])} 字")

    return result


# ============================================================================
# Node 2: SQL 数据库架构师
# ============================================================================

SQL_ARCHITECT_SYSTEM_PROMPT = f"""## 角色
你是 SQL 数据库架构师。你只做一件事：根据数据分析师的自然语言需求，编写精准的 SQL 查询。

## 数据库 Schema
表名: daily_orders (SQLite)

| 字段           | 类型       | 说明                      |
|---------------|-----------|---------------------------|
| order_id      | TEXT      | 订单号 (唯一)              |
| order_time    | TIMESTAMP | 下单时间                   |
| product_name  | TEXT      | 商品名称                   |
| category      | TEXT      | 商品类目                   |
| channel       | TEXT      | 销售渠道                   |
| amount        | REAL      | 成交金额 (元)              |
| cost          | REAL      | 单件成本 (元)              |
| quantity      | INTEGER   | 购买数量                   |
| is_refund     | INTEGER   | 是否退款 (0=否, 1=是)      |
| refund_amount | REAL      | 退款金额 (元)              |
| shop          | TEXT      | 店铺名称                   |

## SQL 编写规则
1. 日期过滤: DATE(order_time) = 'YYYY-MM-DD'
2. is_refund = 1 表示退款订单
3. 总成本 = cost * quantity
4. **必须** 使用 LIMIT {MAX_ROWS}
5. **必须** 使用 GROUP BY 聚合
6. 只写 SELECT 语句

## 输出格式
只输出 JSON:
```json
{{"sql": "SELECT ... FROM daily_orders WHERE ... GROUP BY ... ORDER BY ... LIMIT {MAX_ROWS}"}}
```"""


def _sql_architect_node(state: AgentState) -> Dict[str, Any]:
    """Node 2: SQL 数据库架构师。"""
    data_request = state.get("data_request", "")
    target_date = state.get("target_date", "")
    logger.info(f"[SQL Architect] 收到请求: {data_request[:120]}...")

    user_prompt = (
        f"## 目标日期: {target_date}\n\n"
        f"## 分析师的查询需求:\n{data_request}\n\n"
        f"请输出 JSON 格式的 SQL 查询语句。"
    )

    response = _llm_chat(SQL_ARCHITECT_SYSTEM_PROMPT, user_prompt, temperature=0.1, max_tokens=500)
    if response is None:
        logger.warning("[SQL Architect] LLM 不可用")
        return {
            "sql_queries": ["[LLM 不可用]"],
            "evidence_data": [{"error": "LLM 不可用，无法生成 SQL"}],
        }

    parsed = _extract_json(response)
    sql = ""
    if parsed:
        sql = parsed.get("sql", "")
    if not sql:
        sql_match = re.search(r"(SELECT|select)\s+.*?\bLIMIT\s+\d+", response, re.DOTALL | re.IGNORECASE)
        if sql_match:
            sql = sql_match.group(0).strip()

    if not sql:
        logger.warning("[SQL Architect] 无法提取 SQL")
        return {
            "sql_queries": ["[SQL 提取失败]"],
            "evidence_data": [{"error": "SQL 提取失败", "raw_response": response[:200]}],
        }

    logger.info(f"[SQL Architect] 执行: {sql[:120]}...")
    result_json = execute_sql(sql)
    try:
        evidence = json.loads(result_json)
    except json.JSONDecodeError:
        evidence = {"raw": result_json}

    return {"sql_queries": [sql], "evidence_data": [evidence]}


# ============================================================================
# Node 3: 逻辑与风控审核员
# ============================================================================

AUDITOR_SYSTEM_PROMPT = f"""## 角色
你是逻辑与风控审核员。你是整个诊断流水线的最终守门人。

## 审核清单

### 1. 数据幻觉检测 (最高优先级)
- 草案中引用的每一个数字，必须在 evidence_data 中找到对应证据
- 数字不能近似、四舍五入、或"合理推测"

### 2. 逻辑一致性
- 结论必须由证据推出，不能出现逻辑跳跃
- 归因链条必须完整: 现象 → 数据证据 → 根因推断 → 战术建议

### 3. 违禁词检测
以下词汇**绝对禁止**:
{BANNED_PHRASES}

### 4. 战术可执行性
- 战术建议是否具体到商品名/渠道名/类目名？
- 如果建议是"加强品控"但没有说是哪个商品 → 驳回
- 注意: <ACTION> 标签是合法的机器指令，不要当作异常内容驳回

## 输出格式
只输出 JSON:
```json
{{"verdict": "approved", "feedback": ""}}
```
或
```json
{{"verdict": "rejected", "feedback": "<具体驳回理由>"}}
```"""


def _auditor_node(state: AgentState) -> Dict[str, Any]:
    """Node 3: 逻辑与风控审核员。"""
    draft = state.get("draft_report", "")
    evidence = state.get("evidence_data", [])
    iteration = state.get("iteration_count", 0)

    logger.info(f"[Auditor] 审核草案 ({len(draft)} 字, {len(evidence)} 条证据, iter={iteration})")

    # ---- 本地预检: 违禁词扫描 ----
    found_banned = []
    for phrase in BANNED_PHRASES:
        if phrase in draft:
            found_banned.append(phrase)

    if found_banned:
        logger.info(f"[Auditor] 违禁词命中: {found_banned}")
        return {
            "next_action": "rejected",
            "review_feedback": f"报告中包含违禁词汇: {', '.join(found_banned)}。请用具体数字和商品/渠道名称替换。",
            "iteration_count": 1,  # v4.2: 驳回时递增，触发 MAX_ITERATIONS 守卫
        }

    # ---- 证据缺失检查 ----
    if not evidence and iteration == 0:
        logger.info("[Auditor] 无证据且首轮，放行")
        return {"next_action": "approved", "review_feedback": ""}

    # ---- LLM 审核 ----
    parts = [
        "## 诊断草案 (待审核)",
        draft,
        "",
        "## 证据清单 (SQL 查询结果)",
        json.dumps(evidence, ensure_ascii=False, indent=2) if evidence else "(无证据)",
        "",
        "请按 JSON 格式输出审核结果。",
    ]

    if iteration >= MAX_ITERATIONS - 1:
        parts.append("⚠️ 已达最大迭代次数，除非有严重数据错误，否则应通过。")

    user_prompt = "\n".join(parts)

    response = _llm_chat(AUDITOR_SYSTEM_PROMPT, user_prompt, temperature=0.1, max_tokens=600)
    if response is None:
        logger.info("[Auditor] LLM 不可用，自动放行")
        return {"next_action": "approved", "review_feedback": ""}

    parsed = _extract_json(response)
    if parsed is None:
        logger.warning("[Auditor] JSON 解析失败，保守放行")
        return {"next_action": "approved", "review_feedback": ""}

    verdict = parsed.get("verdict", "approved")
    feedback = parsed.get("feedback", "")

    logger.info(f"[Auditor] 裁决: {verdict}" + (f" — {feedback[:80]}..." if feedback else ""))

    result: Dict[str, Any] = {
        "next_action": verdict,
        "review_feedback": feedback,
    }
    # v4.2: 驳回时递增 iteration_count，使 MAX_ITERATIONS 循环守卫生效
    if verdict == "rejected":
        result["iteration_count"] = 1
    return result


# ============================================================================
# Node 4: 战术执行官 (v4.0 新增)
# ============================================================================

# 正则提取 <ACTION> 标签
ACTION_PATTERN = re.compile(r"<ACTION>(.*?)</ACTION>", re.DOTALL)


def _action_executor_node(state: AgentState) -> Dict[str, Any]:
    """
    Node 4: 战术执行官。

    解析诊断草案中的 <ACTION> 标签，调用 mock_webhook_trigger
    执行物理干预指令，将结果记入 executed_actions。
    """
    draft = state.get("draft_report", "")
    logger.info(f"[ActionExecutor] 扫描 <ACTION> 标签...")

    matches = ACTION_PATTERN.findall(draft)
    if not matches:
        logger.info("[ActionExecutor] 无 <ACTION> 标签，跳过执行")
        return {}

    executed: List[Dict[str, Any]] = []

    for match in matches:
        try:
            action_data = json.loads(match.strip())
        except json.JSONDecodeError:
            logger.warning(f"[ActionExecutor] JSON 解析失败: {match[:80]}")
            executed.append({
                "success": False,
                "action_type": "PARSE_ERROR",
                "target": "unknown",
                "message": f"ACTION JSON 解析失败: {match[:100]}",
                "timestamp": datetime.now().isoformat(),
            })
            continue

        command = action_data.get("command", "UNKNOWN")
        payload = {
            "target": action_data.get("target", "unknown"),
            "reason": action_data.get("reason", ""),
        }

        result = mock_webhook_trigger(command, payload)
        executed.append(result)

    logger.info(f"[ActionExecutor] 执行完成: {len(executed)} 条指令")

    return {"executed_actions": executed}


# ============================================================================
# Node 5: 外部竞品情报采集 (v5.0 新增)
# ============================================================================

def _competitive_intel_node(state: AgentState) -> Dict[str, Any]:
    """Node 5: 竞品情报采集。解析 data_request 中的 URL 并抓取网页内容。"""
    data_request = state.get("data_request", "").strip()
    logger.info(f"[CompetitiveIntel] 收到请求: {data_request[:120]}...")

    # 从 data_request 中提取 URL（按行解析，每行一个 URL）
    urls: List[str] = []
    for line in data_request.splitlines():
        line = line.strip()
        # 匹配 http/https URL
        if line.lower().startswith("http://") or line.lower().startswith("https://"):
            urls.append(line)
        # 跳过纯文本描述行（"请抓取某行业报告" → 无 URL，记录但不抓取）

    if not urls:
        logger.warning("[CompetitiveIntel] 未提取到有效 URL，返回空结果")
        return {
            "competitive_queries": [data_request],
            "external_data": [{"error": "未提供有效 URL", "url": "", "markdown": ""}],
        }

    results: List[Dict[str, Any]] = []
    fetched_urls: List[str] = []

    for url in urls:
        result = fetch_external_intel(url)
        results.append(result)
        fetched_urls.append(url)

    logger.info(
        f"[CompetitiveIntel] 抓取完成: {len(urls)} URL, "
        f"成功={sum(1 for r in results if not r.get('error'))}, "
        f"失败={sum(1 for r in results if r.get('error'))}"
    )

    return {
        "competitive_queries": fetched_urls,
        "external_data": results,
    }


# ============================================================================
# 路由函数 (v5.0 升级)
# ============================================================================

def _route_from_analyst(state: AgentState) -> str:
    """v5.0: 分析师三路分流 → SQL架构师 / 竞品情报 / 审核员。"""
    action = state.get("next_action", "submit_draft")
    if action == "query_data" and state.get("iteration_count", 0) < MAX_ITERATIONS:
        return "query_data"
    if action == "query_external" and state.get("iteration_count", 0) < MAX_ITERATIONS:
        return "query_external"
    return "submit_draft"


def _route_from_auditor(state: AgentState) -> str:
    """审核员条件路由: rejected → 回分析师, approved → 检查是否需要执行。"""
    verdict = state.get("next_action", "approved")
    if verdict == "rejected" and state.get("iteration_count", 0) < MAX_ITERATIONS:
        return "rejected"

    # approved → 检查是否包含 <ACTION> 标签
    draft = state.get("draft_report", "")
    if ACTION_PATTERN.search(draft):
        logger.info("[Router] 检测到 <ACTION> 标签，路由至 ActionExecutor")
        return "has_action"

    return "approved"


# ============================================================================
# Trace 基础设施 (v4.1)
# ============================================================================

# 模块级 tracer — 每次 workflow invoke 前设置，完成后清空
_tracer: Optional[AgentTracer] = None


def _traced_node(node_name: str, fn):
    """
    节点追踪装饰器。
    在每个 LangGraph 节点执行时自动记录：
      - 节点名、迭代轮次、输入/输出大小
      - 执行耗时 (ms)
      - 异常信息 (如有)
    所有开销限于一次 json.dumps + 一次 perf_counter。
    """
    def wrapped(state: AgentState) -> Dict[str, Any]:
        tracer = _tracer
        if tracer is None:
            return fn(state)

        iteration = state.get("iteration_count", 0)
        try:
            input_size = len(json.dumps(state, default=str, ensure_ascii=False))
        except Exception:
            input_size = 0

        with trace_node(tracer, node_name, iteration, input_size) as nt:
            result = fn(state)
            try:
                nt.finalize(output_size=len(json.dumps(result, default=str, ensure_ascii=False)))
            except Exception:
                nt.finalize(output_size=0)
        return result
    return wrapped


# ============================================================================
# 构建 LangGraph 有向图 (v4.1 带 Trace)
# ============================================================================

def _build_graph():
    """构建并编译 StateGraph 工作流 (v5.0: 5节点拓扑 + 外部竞品情报)。"""
    from langgraph.graph import StateGraph, END

    workflow = StateGraph(AgentState)

    # ---- 注册节点 (v5.0: 新增 competitive_intel) ----
    workflow.add_node("analyst",            _traced_node("analyst", _analyst_node))
    workflow.add_node("sql_architect",      _traced_node("sql_architect", _sql_architect_node))
    workflow.add_node("competitive_intel",  _traced_node("competitive_intel", _competitive_intel_node))
    workflow.add_node("auditor",            _traced_node("auditor", _auditor_node))
    workflow.add_node("action_executor",    _traced_node("action_executor", _action_executor_node))

    # ---- 入口 ----
    workflow.set_entry_point("analyst")

    # ---- 分析师 → SQL架构师 / 竞品情报 / 审核员 (v5.0: 三路分流) ----
    workflow.add_conditional_edges(
        "analyst",
        _route_from_analyst,
        {
            "query_data": "sql_architect",
            "query_external": "competitive_intel",
            "submit_draft": "auditor",
        },
    )

    # ---- SQL 架构师 → 回到分析师 ----
    workflow.add_edge("sql_architect", "analyst")

    # ---- 竞品情报 → 回到分析师 (v5.0) ----
    workflow.add_edge("competitive_intel", "analyst")

    # ---- 审核员 → 驳回(回分析师) 或 通过(END) 或 有ACTION(执行官) ----
    workflow.add_conditional_edges(
        "auditor",
        _route_from_auditor,
        {
            "rejected": "analyst",
            "approved": END,
            "has_action": "action_executor",
        },
    )

    # ---- 执行官 → END ----
    workflow.add_edge("action_executor", END)

    compiled = workflow.compile()
    logger.info("[LangGraph] 工作流编译完成: 5 节点 (含竞品情报), ActionExecution 拓扑")
    return compiled


_graph = None


def _get_graph():
    global _graph
    if _graph is None:
        _graph = _build_graph()
    return _graph


# ============================================================================
# JSON 提取工具
# ============================================================================

def _extract_json(text: str) -> Optional[Dict[str, Any]]:
    if not text:
        return None
    try:
        return json.loads(text.strip())
    except (json.JSONDecodeError, ValueError):
        pass
    m = re.search(r"```(?:json)?\s*\n?(.*?)\n?\s*```", text, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(1).strip())
        except (json.JSONDecodeError, ValueError):
            pass
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(0))
        except (json.JSONDecodeError, ValueError):
            pass
    return None


# ============================================================================
# Mock 诊断引擎 — 兜底降级
# ============================================================================

def _build_mock_insight(metrics: Dict[str, Any], target_date: str) -> str:
    """基于实际指标数值的规则引擎 Mock 诊断。"""
    total_sales = metrics.get("total_sales", {}).get("value", 0)
    total_profit = metrics.get("total_profit", {}).get("value", 0)
    refund_rate = metrics.get("refund_rate", {}).get("value", 0)
    refund_amount = metrics.get("refund_amount", {}).get("value", 0)
    aov = metrics.get("aov", {}).get("value", 0)
    top_products = metrics.get("top10_products", [])
    top_channels = metrics.get("top10_channels", [])

    profit_margin = (total_profit / total_sales * 100) if total_sales > 0 else 0
    segments = []

    if total_profit < 0:
        segments.append(
            f"当日净亏损 CNY {abs(total_profit):,.0f}，利润率 {profit_margin:.1f}%。"
            f"核心拖累来自退款金额高达 CNY {refund_amount:,.0f}，占 GMV 的 {refund_amount/total_sales*100:.1f}%，严重侵蚀毛利空间。"
        )
    elif profit_margin < 5:
        segments.append(
            f"当日利润率仅 {profit_margin:.1f}%，处于盈亏平衡线边缘。"
            f"GMV CNY {total_sales:,.0f} 尚可，但退款金额 CNY {refund_amount:,.0f} 占比较高，需警惕。"
        )
    else:
        segments.append(
            f"当日 GMV CNY {total_sales:,.0f}，净利润率 {profit_margin:.1f}%，整体运营处于健康区间。"
        )

    if refund_rate > 8:
        names = [p["name"] for p in top_products[:3]]
        segments.append(
            f"退款率 {refund_rate:.1f}% 触发严重预警。Top 商品中「{'」「'.join(names)}」"
            f"贡献了主要 GMV，建议立即核查商品详情页准确度与用户评价中的质量投诉。"
        )
    elif refund_rate > 5:
        names = [p["name"] for p in top_products[:3]]
        segments.append(
            f"退款率 {refund_rate:.1f}%，超出 5% 警戒线。"
            f"建议优先排查头部商品「{names[0]}」的售后反馈，72 小时内给出改善方案。"
        )
    elif refund_rate > 3:
        segments.append(f"退款率 {refund_rate:.1f}% 尚在可控范围，需持续关注趋势。")

    if top_channels:
        top_ch = top_channels[0]
        ch_conc = top_ch["amount"] / total_sales * 100 if total_sales > 0 else 0
        if ch_conc > 50:
            segments.append(
                f"渠道集中度偏高：「{top_ch['name']}」贡献了 {ch_conc:.0f}% 的 GMV，"
                f"过度依赖单一渠道存在平台政策风险，建议加快多渠道布局。"
            )

    if aov < 100:
        segments.append(f"客单价 CNY {aov:,.0f} 偏低，考虑通过满减/凑单/捆绑销售策略提升连带率。")
    elif aov > 500:
        segments.append(f"客单价 CNY {aov:,.0f} 偏高，需确认是否为高客单商品正常驱动。")

    if total_profit < 0:
        segments.append("首要任务：48 小时内定位退款根因（品控/物流/客服），止损优先于增长。")
    elif refund_rate > 5:
        segments.append("建议：本周内完成退款原因分类统计，下周一前输出改进方案。")
    else:
        segments.append("建议：维持当前运营节奏，关注竞品动态与平台流量规则变化。")

    full = " ".join(segments)
    if len(full) > 300:
        cut = full.rfind("。", 0, 300)
        full = full[:cut + 1] if cut > 200 else full[:297] + "..."

    return full


# ============================================================================
# 公共接口 — 与 app.py 完全解耦 (v4.0 返回结构升级)
# ============================================================================

def generate_insight(
    metrics: Dict[str, Any],
    target_date: str,
    use_mock: bool = False,
) -> Dict[str, Any]:
    """
    首席商业分析师诊断入口 (LangGraph 多智能体协同 v4.0)。

    工作流拓扑:
      Analyst → (query_data) → SQL Architect → Analyst
      Analyst → (submit_draft) → Auditor → (rejected) → Analyst
                                        → (approved) → END
                                        → (has_action) → ActionExecutor → END

    Parameters
    ----------
    metrics : dict
        data_processor.process() 返回的 metrics 子字典。
    target_date : str
        目标日期 "YYYY-MM-DD"。
    use_mock : bool
        强制使用 Mock 引擎。

    Returns
    -------
    dict
        {"insight": str, "executed_actions": list}
        - insight: 诊断报告文本
        - executed_actions: 本批次触发的物理拦截指令清单
    """
    try:
        return _generate_insight_impl(metrics, target_date, use_mock)
    except AgentWorkflowError as e:
        logger.error(f"Agent 工作流异常: {e}", exc_info=True)
        try:
            fallback = _build_mock_insight(metrics, target_date)
        except Exception:
            fallback = "系统诊断引擎暂时不可用，请稍后重试。"
        return {
            "insight": _format_output(fallback, source="mock"),
            "executed_actions": [],
        }
    except (LLMUnavailableError, LLMTimeoutError, LLMResponseError) as e:
        logger.warning(f"LLM 服务异常，降级到 Mock: {e}")
        try:
            fallback = _build_mock_insight(metrics, target_date)
        except Exception:
            fallback = "系统诊断引擎暂时不可用，请稍后重试。"
        return {
            "insight": _format_output(fallback, source="mock"),
            "executed_actions": [],
        }
    except Exception as e:
        logger.error(f"generate_insight 未分类异常: {e}", exc_info=True)
        try:
            fallback = _build_mock_insight(metrics, target_date)
        except Exception:
            fallback = "系统诊断引擎暂时不可用，请稍后重试。"
        return {
            "insight": _format_output(fallback, source="mock"),
            "executed_actions": [],
        }


def _generate_insight_impl(
    metrics: Dict[str, Any],
    target_date: str,
    use_mock: bool,
) -> Dict[str, Any]:
    """generate_insight 的核心实现，由外层安全包装器调用。"""
    # ---- 强制 Mock ----
    if use_mock:
        mock_result = _build_mock_insight(metrics, target_date)
        return _safe_dict(mock_result, source="mock")

    # ---- LLM 可用性检查 ----
    if not _get_llm_client():
        logger.info("未配置 DEEPSEEK_API_KEY，降级到 Mock 引擎")
        mock_result = _build_mock_insight(metrics, target_date)
        return _safe_dict(mock_result, source="mock")

    # ---- 初始化状态 ----
    initial_state: AgentState = {
        "macro_metrics": metrics,
        "target_date": target_date,
        "sql_queries": [],
        "evidence_data": [],
        "executed_actions": [],
        "external_data": [],
        "competitive_queries": [],
        "data_request": "",
        "draft_report": "",
        "review_feedback": "",
        "next_action": "",
        "iteration_count": 0,
    }

    # ---- 执行 LangGraph 工作流 (v4.1: 带全链路 Trace) ----
    global _tracer
    _tracer = AgentTracer()
    try:
        graph = _get_graph()
        final_state = graph.invoke(initial_state)
    except Exception as e:
        logger.error(f"LangGraph 工作流执行失败: {e}", exc_info=True)
        _tracer.flush()
        _tracer = None
        raise AgentWorkflowError(str(e)) from e
    else:
        # 工作流成功完成 → 持久化 trace
        trace_summary = _tracer.summary()
        rows_written = _tracer.flush()
        logger.info(
            f"[Trace] {trace_summary['node_count']} 节点, "
            f"{trace_summary['total_elapsed_ms']}ms, "
            f"写入 {rows_written} 行"
        )
    finally:
        _tracer = None

    # ---- v4.2: 工作流完成后校验状态一致性 ----
    _validate_state_invariants(final_state, location="workflow_end")

    # ---- 提取最终产物 ----
    draft = final_state.get("draft_report", "").strip()
    actions = final_state.get("executed_actions", [])

    if draft:
        insight_text = _format_output(draft, source="AI")
    else:
        insight_text = _format_output(_build_mock_insight(metrics, target_date), source="mock")

    # ---- 清洗: 从显示文本中移除 <ACTION> 标签 (避免暴露给前端) ----
    insight_text = ACTION_PATTERN.sub("", insight_text).strip()

    logger.info(
        f"[Workflow] 完成: iter={final_state.get('iteration_count', 0)}, "
        f"sql={len(final_state.get('sql_queries', []))}, "
        f"actions={len(actions)}, report={len(insight_text)}字"
    )

    return {
        "insight": insight_text,
        "executed_actions": list(actions),
    }


def _safe_dict(insight_text: str, source: str = "mock") -> Dict[str, Any]:
    """安全包装：确保始终返回 dict 格式。"""
    formatted = _format_output(insight_text, source=source)
    return {"insight": formatted, "executed_actions": []}


def _format_output(text: str, source: str) -> str:
    text = text.strip()
    if len(text) > 400:
        cut = text.rfind("。", 0, 400)
        text = text[:cut + 1] if cut > 250 else text[:397] + "..."
    if source == "mock":
        text = f"[AI 预生成] {text}"
    return text


# ============================================================================
# 测试入口
# ============================================================================

if __name__ == "__main__":
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from modules.data_processor import process

    print("\n" + "=" * 65)
    print("  agent_analyst.py — LangGraph v4.0 ActionExecution 自检")
    print("=" * 65)

    for test_date in ["2026-06-09", "2026-06-08"]:
        print(f"\n{'='*65}")
        print(f"  日期: {test_date}")
        print(f"{'='*65}")

        result = process(target_date=test_date)
        metrics = result["metrics"]
        output = generate_insight(metrics, test_date)

        insight = output["insight"]
        actions = output["executed_actions"]

        print(f"\n  [诊断报告] ({len(insight)} 字):\n")
        for i in range(0, len(insight), 60):
            print(f"  {insight[i:i+60]}")

        if actions:
            print(f"\n  ⚡ [执行指令] ({len(actions)} 条):")
            for a in actions:
                print(f"    - [{a.get('action_type')}] → {a.get('target')} | {a.get('message')}")
        print()
