# 系统架构白皮书

## 一、系统定位

**电商经营日报系统**是一套面向中小电商团队的智能运营中枢。它每天自动从数据库拉取订单数据，完成清洗、聚合、可视化，并驱动一个 4 节点的多智能体诊断流水线生成 CEO 级战术建议——包括可直接下达的物理干预指令（暂停广告投放 / 冻结渠道预算）。

```
┌─────────────────────────────────────────────────────────────────┐
│                      电商经营日报系统 v4.1                        │
│                E-Commerce Operations Intelligence                │
└─────────────────────────────────────────────────────────────────┘

   用户浏览器                    后台进程 (APScheduler)
   ┌──────────┐                 ┌──────────────────┐
   │Streamlit │                 │ 每日 09:07 自动触发 │
   │ 看板 UI  │                 │  process()        │
   └────┬─────┘                 │  → 阈值检查        │
        │                       │  → AI 诊断         │
        ▼                       │  → 告警推送        │
   ┌──────────┐                 │  → 快照持久化      │
   │  Flask   │                 └────────┬─────────┘
   │  (内置)   │                         │
   └────┬─────┘                         │
        │                               │
        ▼                               ▼
   ┌──────────────────────────────────────────┐
   │              业务逻辑层                    │
   │  ┌───────────┐  ┌──────────────────────┐ │
   │  │data_      │  │ agent_analyst        │ │
   │  │processor  │  │ (LangGraph 4-Node)   │ │
   │  │           │  │  Analyst → SQL Arch  │ │
   │  │ 清洗+指标  │  │    → Auditor → Exec  │ │
   │  └─────┬─────┘  └──────────┬───────────┘ │
   │        │                   │              │
   │  ┌─────┴─────┐  ┌──────────┴───────────┐ │
   │  │db_manager │  │ agent_tracer         │ │
   │  │(SQLite)   │  │ (全链路可观测性)       │ │
   │  └───────────┘  └──────────────────────┘ │
   └──────────────────────────────────────────┘
                         │
                         ▼
   ┌──────────────────────────────────────────┐
   │            持久化层 (SQLite)              │
   │  daily_orders │ v_daily_summary           │
   │  daily_snapshots │ alert_log              │
   │  agent_traces                            │
   └──────────────────────────────────────────┘
```

---

## 二、数据流全景

### 2.1 从原始数据到经营洞察 (T+1 日报流水线)

```
CSV/Excel 上传
     │
     ▼
┌──────────────┐     ┌──────────────┐     ┌──────────────┐
│ db_manager   │ ──► │data_processor│ ──► │  app.py      │
│ init_db_     │     │ process()    │     │ render()     │
│ from_csv()   │     │              │     │              │
│              │     │ 1. 列名映射   │     │ 指标卡片      │
│ • 建表       │     │ 2. 空值清洗   │     │ 趋势图       │
│ • 索引       │     │ 3. 去重      │     │ 渠道饼图      │
│ • 视图       │     │ 4. 日期解析   │     │ AI 诊断面板  │
│ (一次性)     │     │ 5. 类型转换   │     │ PDF 导出     │
│              │     │ 6. 异常值处理  │     │              │
│              │     │ 7. 渠道规范   │     │              │
│              │     │ 8. 8大指标计算 │     │              │
└──────────────┘     └──────────────┘     └──────────────┘
```

### 2.2 多智能体诊断流水线 (LangGraph v4.1)

```
                    ┌──────────────────┐
                    │    START         │
                    └────────┬─────────┘
                             │
                             ▼
                    ┌──────────────────┐
                    │ Node 1: 分析师    │◄──────────────────────┐
                    │ DataAnalyst      │                       │
                    │                  │── query_data ──┐      │
                    │ 输入: macro_     │                │      │
                    │ metrics +        │                ▼      │
                    │ evidence +       │  ┌──────────────────┐ │
                    │ feedback         │  │ Node 2: SQL架构师 │ │
                    └────────┬─────────┘  │ SqlArchitect     │ │
                             │            │                  │ │
                             │            │ LLM → SQL语句    │ │
                             │            │ → execute_sql()  │ │
                             │            │ → evidence       │─┘
                             │            └──────────────────┘
                             │ submit_draft
                             ▼
                    ┌──────────────────┐
                    │ Node 3: 审核员    │
                    │ Auditor          │
                    │                  │
                    │ 1. 数据幻觉检测   │
                    │ 2. 逻辑一致性     │── rejected ──┐
                    │ 3. 违禁词扫描     │              │
                    │ 4. 战术可执行性   │              │
                    └────────┬─────────┘              │
                             │                        │
                    ┌────────┴────────┐               │
                    │ approved        │ has_action    │
                    ▼                 ▼               │
              ┌──────────┐   ┌──────────────┐        │
              │   END    │   │ Node 4: 执行官│        │
              └──────────┘   │ ActionExecutor│        │
                             │               │        │
                             │ 解析<ACTION>  │        │
                             │ → webhook     │        │
                             └───────────────┘        │
                                                       │
                              (rejected → 回到分析师) ─┘
```

**节点职责:**

| 节点 | LLM 调用 | 输入 | 输出 | 关键约束 |
|------|---------|------|------|---------|
| **分析师** (DataAnalyst) | DeepSeek Chat | 8 大指标 + SQL 证据 + 审核反馈 | `query_data` 或 `draft_report` + `<ACTION>` | 违禁词黑名单、400 字上限、必须指名具体商品/渠道 |
| **SQL 架构师** (SqlArchitect) | DeepSeek Chat | 自然语言查询需求 | SQL SELECT 语句 | 只读查询、LIMIT 10、GROUP BY 聚合 |
| **审核员** (Auditor) | DeepSeek Chat + 本地预检 | 诊断草案 + 证据清单 | `approved` / `rejected` | 本地违禁词扫描 + LLM 幻觉检测双保险 |
| **执行官** (ActionExecutor) | 无 (规则引擎) | 诊断草案全文 | `executed_actions[]` | 正则提取 `<ACTION>` 标签 → mock webhook |

**循环控制:** 最大 3 次迭代 (`MAX_ITERATIONS=3`)，审核员驳回后携带具体修改意见回到分析师。最后一次迭代跳过审核直接放行。

---

## 三、数据模型

### 3.1 核心业务表: `daily_orders`

| 字段 | 类型 | 说明 |
|------|------|------|
| `order_id` | TEXT NOT NULL | 订单号 (唯一) |
| `order_time` | TIMESTAMP NOT NULL | 下单时间 |
| `product_name` | TEXT | 商品名称 |
| `category` | TEXT | 商品类目 |
| `channel` | TEXT | 销售渠道 |
| `amount` | REAL | 成交金额 (元) |
| `cost` | REAL | 单件成本 (元) |
| `quantity` | INTEGER | 购买数量 |
| `is_refund` | INTEGER | 是否退款 (0/1) |
| `refund_amount` | REAL | 退款金额 (元) |
| `shop` | TEXT | 店铺名称 |

**索引策略:**
- `idx_order_time` — 加速按日范围查询 (最频繁)
- `idx_order_id` — 加速去重
- `idx_channel`, `idx_shop` — 加速渠道/店铺维度分析
- `idx_date_order_time` — 表达式索引 `DATE(order_time)` 加速单日查询

### 3.2 运维表

| 表 | 用途 | 写入时机 |
|----|------|---------|
| `v_daily_summary` | 每日汇总视图 (订单数/销售额/退款率) | 实时计算 |
| `daily_snapshots` | 每日经营快照 + AI 诊断摘要 | APScheduler 每日触发 |
| `alert_log` | 告警历史记录 | 阈值超标时 |
| `agent_traces` | Agent 工作流全链路 Trace | 每次 LangGraph invoke |

---

## 四、设计决策记录 (ADR)

### ADR-001: 为什么用 SQLite 而不是 PostgreSQL?

**决策:** SQLite (通过 `sqlite3` 标准库)

**理由:**
1. **零运维成本** — 单文件数据库，无需独立服务进程
2. **部署简单** — Docker 容器内一键启动，不用管理连接池
3. **性能充足** — WAL 模式 + 表达式索引，10 万行订单数据下单日查询 < 5ms
4. **迁移成本低** — 数据量达到瓶颈 (百万行+) 时，迁移到 PostgreSQL 只需改 `db_manager.py` 一个文件（模块边界清晰）

**代价:** 并发写入受限。但本系统写入只发生在建库（一次性）和调度器写快照（单线程），不影响。

### ADR-002: 为什么用 LangGraph 而不是 CrewAI / AutoGen?

**决策:** LangGraph (StateGraph + 条件路由)

**理由:**
1. **精确的控制流** — 条件路由 `_route_from_analyst` / `_route_from_auditor` 给了我们对 Agent 行为的完全控制，而不是靠 prompt engineering 猜测
2. **状态可追溯** — `AgentState` TypedDict 定义了所有中间产物，每一步都可审计
3. **循环审核** — LangGraph 原生支持 `rejected → analyst` 回环，CrewAI 需要 hack
4. **与 LangChain 生态兼容** — 可以无缝使用 `ChatOpenAI` 调用 DeepSeek

### ADR-003: 为什么用 DeepSeek 而不是 GPT-4?

**决策:** DeepSeek Chat (通过 OpenAI 兼容接口)

**理由:**
1. **成本** — DeepSeek 的价格约为 GPT-4 的 1/20，每日诊断 4-8 次 LLM 调用的成本可忽略
2. **中文能力** — 电商场景涉及大量中文商品名和渠道名，DeepSeek 的中文理解优于 GPT-4
3. **降级策略** — `_llm_chat()` 实现了 LangChain → OpenAI SDK 双层降级，单点故障不会阻塞诊断
4. **Mock 兜底** — API 完全不可用时，规则引擎 `_build_mock_insight()` 仍可生成基于实际指标数值的诊断

### ADR-004: 为什么用 Streamlit 而不是 React + FastAPI?

**决策:** Streamlit

**理由:**
1. **开发速度** — 从 0 到可交互看板只需 1 天，React 需要 3-5 天
2. **数据科学家友好** — Pandas DataFrame 直接渲染，Plotly 无缝嵌入
3. **部署简单** — `streamlit run app.py` 一行启动
4. **适用场景匹配** — 这是一个内部运营工具，不是面向 C 端百万用户的产品。当用户量增长到需要前后端分离时，API 层 (`data_processor` + `agent_analyst`) 已完全解耦，可以直接加 FastAPI 包装

---

## 五、安全模型

| 层级 | 措施 | 文件 |
|------|------|------|
| 密钥管理 | `.env` + `python-dotenv`，`.gitignore` 排除 `.env` | `.env.example`, `app.py:8` |
| LLM 安全 | SQL 只读强制 (`execute_sql` 拒绝非 SELECT 语句) | `agent_analyst.py:129-133` |
| 违禁词 | 15 词黑名单 + Auditor 本地扫描 + LLM 二次审核 | `agent_analyst.py:59-63` |
| 数据安全 | SQLite WAL 模式 + busy_timeout 防锁 | `db_manager.py:114-116` |
| 错误隔离 | 11 个业务异常类 + 降级策略 | `modules/exceptions.py` |

---

## 六、可观测性

### 6.1 Agent Trace 示例

```
run_20260609_093015_0001
├── [3827ms] analyst (iter=0) → query_data: "需要按商品维度拆分退款明细"
├── [1583ms] sql_architect (iter=0) → SELECT ... GROUP BY product_name ...
├── [3862ms] analyst (iter=0) → submit_draft: 444字
├── [1252ms] auditor (iter=0) → rejected: 数据幻觉 (引用未在 evidence 中出现的数字)
├── [3325ms] analyst (iter=0) → submit_draft: 398字 (修正)
├── [1658ms] auditor (iter=0) → approved
└── [1000ms] action_executor (iter=0) → PAUSE_ADS → 抖音直播
```

### 6.2 监控指标

| 指标 | 来源 | 用途 |
|------|------|------|
| 节点耗时 | `agent_traces.elapsed_ms` | 发现 LLM 调用变慢 / 超时 |
| 审核驳回率 | `agent_traces` (auditor rejected / total) | 模型幻觉频率 |
| 迭代次数 | `agent_traces` 按 run_id 分组 | 工作流健康度 |
| 告警频率 | `alert_log` 按日期聚合 | 业务异常趋势 |

---

## 七、技术栈

| 类别 | 技术 | 版本 |
|------|------|------|
| 前端 | Streamlit | ≥1.28 |
| 数据处理 | Pandas, NumPy | ≥2.0 / ≥1.24 |
| 可视化 | Plotly | ≥5.17 |
| AI 编排 | LangGraph, LangChain | ≥1.0 |
| LLM | DeepSeek Chat (OpenAI 兼容) | - |
| 数据库 | SQLite (sqlite3) | stdlib |
| 调度 | APScheduler | ≥3.10 |
| PDF | fpdf2 | ≥2.7 |
| 部署 | Docker + docker-compose | - |

---

## 八、路线图

| 阶段 | 内容 | 状态 |
|------|------|------|
| Phase A | CSV 上传 + 数据清洗 + 基础指标 | ✅ 完成 |
| Phase B | Streamlit 看板 + Plotly 图表 + PDF 导出 | ✅ 完成 |
| Phase C | SQLite 迁移 + APScheduler 自动化调度 | ✅ 完成 |
| Phase D | LangGraph 多智能体诊断 (4-Node) | ✅ 完成 |
| Phase E | 全链路 Trace + 异常体系 + Docker 化 | ✅ 完成 |
| Phase F | 用户认证 (streamlit-authenticator) | 📋 计划中 |
| Phase G | 多日期对比分析 + 下钻视图 | 📋 计划中 |
| Phase H | 企业微信/钉钉真实推送 | 📋 计划中 |
| Phase I | FastAPI 微服务拆分 | 🔮 远期 |
