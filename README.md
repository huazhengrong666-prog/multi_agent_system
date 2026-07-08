# 🧠 电商经营日报系统 — AI-Native E-Commerce Operations Intelligence

> **v5.0** — 5 节点多智能体协同诊断引擎 + 外部竞品情报采集。
> 每日自动拉取订单数据，完成清洗、聚合、可视化，并由 LangGraph 编排的 AI Agent 团队生成 CEO 级战术建议——包括可直接下达的物理干预指令。

[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python)](https://www.python.org/)
[![Streamlit](https://img.shields.io/badge/Streamlit-1.58-FF4B4B?logo=streamlit)](https://streamlit.io/)
[![LangGraph](https://img.shields.io/badge/LangGraph-1.0-1C3C3C?logo=langchain)](https://langchain.com/)
[![DeepSeek](https://img.shields.io/badge/LLM-DeepSeek%20Chat-536DFE)](https://platform.deepseek.com/)
[![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker)](Dockerfile)

---

## 🎯 解决什么

电商运营团队每天面对的核心痛点：

1. **数据分散** — 订单数据存在 CSV/Excel/数据库中，没有统一视图
2. **分析滞后** — 靠 Excel 手工做透视表，等到发现问题时已经晚了 3 天
3. **决策空泛** — "加强品控" 这类建议没有具体到商品/渠道，无法执行
4. **AI 不可信** — 通用 LLM 的幻觉风险让团队不敢把诊断结果用于实际决策
5. **内外割裂** (v5.0) — 只看内部数据，不知道竞品降价/平台政策变化/行业趋势

本系统的回答：**一个由内部数据 + 外部情报 + AI 诊断 + 人工审核四重保障的自动化日报流水线。**

---

## 🏗️ 架构

```
                    ┌─────────────────────────────┐
                    │     CSV/Excel → SQLite       │
                    │     10步清洗 → 8大指标        │
                    └─────────────┬───────────────┘
                                  │
          ┌───────────────────────┼───────────────────────┐
          ▼                       ▼                       ▼
   Streamlit 看板         LangGraph 5-Node        APScheduler
   • 指标卡片              Agent 团队               每日 09:07 自动
   • 趋势图/饼图          ┌──────────────┐          • 阈值告警
   • AI 诊断面板          │ 分析师        │          • 快照持久化
   • Action 日志          │   ↙     ↓    ↘│          • 决策回测
   • PDF 导出             │ SQL   竞品    │
                          │ 架构师 情报   │
                          │   ↘     ↓    ↙│
                          │   审核员       │
                          │     ↓         │
                          │   执行官       │
                          └──────────────┘
                             ↓
                      <ACTION> 物理干预指令
                      PAUSE_ADS / FREEZE_CHANNEL
```

完整架构文档 → [ARCHITECTURE.md](ARCHITECTURE.md)

---

## ⚡ 快速开始

### 前置条件
- Python 3.12+
- DeepSeek API Key ([免费注册](https://platform.deepseek.com/))

### 本地运行 (3 步)

```bash
# 1. 克隆 & 安装依赖
git clone <repo-url> && cd multi_agent_system
pip install -r requirements.txt

# 2. 配置密钥
cp .env.example .env
# 编辑 .env，填入 DEEPSEEK_API_KEY=sk-your_key_here

# 3. 初始化数据库 & 启动
python generate_mock_data.py          # 生成 2000 条模拟数据
python -m modules.db_manager          # 一键 CSV → SQLite 建库
streamlit run app.py                  # 启动看板 → http://localhost:8501
```

### Docker 一键启动

```bash
docker compose up -d
# 看板 → http://localhost:8501
```

---

## 🧬 核心能力

### 八大经营指标 (实时计算)

| 指标 | 说明 |
|------|------|
| 总销售额 (GMV) | 所有订单成交金额合计 |
| 总订单数 | 去重订单计数 |
| 客单价 (AOV) | GMV / 订单数 |
| 总利润 | 销售额 - 成本 - 退款 |
| 退款率 | 退款订单占比 |
| 退款金额 | 退款总额 |
| Top 10 商品 | 按销售额排行 |
| Top 10 渠道 | 按销售额排行 |

### AI 诊断中枢 (LangGraph 5-Node, v5.0)

```
分析师 (DataAnalyst)
  │ 分析 8 大指标 + SQL 证据 + 外部情报
  ├─ query_data ──→ SQL 架构师 (SqlArchitect)
  │                   SELECT ... GROUP BY ... → evidence
  ├─ query_external → 竞品情报 (CompetitiveIntel)  ← v5.0 新增
  │                    URL 抓取 → Markdown → external_data
  └─ submit_draft ──→ 审核员 (Auditor)
                        ├─ ✓ 批准 → 检查 <ACTION> 标签
                        └─ ✗ 驳回 → 回到分析师 (max 3 次循环)
                                      ↓
                              执行官 (ActionExecutor)
                              ⚡ PAUSE_ADS / SEND_ALERT / FREEZE_CHANNEL
```

### v5.0 新增: 外部竞品情报采集

分析师不仅可以通过 SQL 下钻内部数据，还可以请求抓取外部网页：

- 竞品价格/促销信息（竞品落地页 → Markdown）
- 平台政策公告（抖音/快手/淘宝规则页面）
- 行业报告（电商研究中心等公开数据）

**技术特性**:
- 异步 httpx 抓取 + 同步包装（兼容 LangGraph 节点）
- HTML → 干净 Markdown（剔除 27 种垃圾标签: script/style/nav/footer/iframe 等）
- 内存缓存（10 分钟 TTL，避免重复抓取）
- Brotli 自适应解压（自动检测 brotli 可用性）
- 错误隔离（网络故障不阻断主工作流）
- 内容截断（单 URL 10,000 字符，防 LLM 上下文溢出）

### 自动化调度 (APScheduler)

- **每日 09:07** — 自动执行 T+1 诊断流水线
- **每周一 10:13** — 回测 7 天前的 AI 决策是否有效
- **阈值检测** — 退款率 >5% 黄色告警 / >10% 红色告警 / 亏损告警 / 渠道集中度告警
- **快照持久化** — 每日指标 + AI 诊断摘要写入 `daily_snapshots` 表
- **全链路 Trace** — 每次 Agent 运行自动记录每节点耗时到 `agent_traces` 表

### 数据清洗流水线 (10 步)

```
必填列验证 → 列名映射 → 空值丢弃 → 空值补全 → 去重
→ 日期解析 (含微秒) → 类型转换 → 布尔规范 → IQR异常值截尾 → 渠道规范
```

### 异常检测与降级 (4 层防护)

| 场景 | 策略 |
|------|------|
| DeepSeek API 不可用 | 规则引擎 `_build_mock_insight()` 基于实际数值生成诊断 |
| LLM 返回格式异常 | JSON 解析失败 → 回退到原始文本 |
| 数据库查询无数据 | 优雅降级，显示 "无交易数据" 而非崩溃 |
| Agent 工作流异常 | `AgentWorkflowError` → 自动降级到 Mock 引擎 |

---

## 📂 项目结构

```
multi_agent_system/
├── app.py                        # Streamlit 看板入口
├── config.py                     # 集中配置 (阈值/字段映射/UI/竞品URL)
├── main_automation.py            # 自动化调度入口
├── generate_mock_data.py         # 模拟数据生成器
├── requirements.txt              # 依赖清单
├── .env.example                  # 环境变量模板
├── Dockerfile                    # Docker 镜像
├── docker-compose.yml            # 一键部署编排
├── ARCHITECTURE.md               # 系统架构白皮书
├── DEEP_QUESTIONS.md             # 未解决问题与深层分析
│
├── modules/
│   ├── db_manager.py             # SQLite 管理 (建库/索引/查询)
│   ├── data_processor.py         # 数据清洗 + 8大指标计算
│   ├── agent_analyst.py          # LangGraph 5-Node Agent 工作流 (v5.0)
│   ├── competitive_intel.py      # 外部竞品情报采集 (v5.0 新增)
│   ├── agent_tracer.py           # Agent 全链路可观测性
│   ├── auditor_evaluator.py      # 审核员效能评估
│   ├── report_generator.py       # PDF 日报生成 (fpdf2)
│   ├── scheduler.py              # APScheduler 自动诊断告警
│   └── exceptions.py             # 业务异常类体系 (11 类)
│
├── tests/
│   ├── __init__.py
│   ├── test_data_processor.py    # 数据处理单元测试
│   └── test_agent_state.py       # Agent 状态测试
│
└── data/
    ├── ecommerce.db              # SQLite 数据库
    ├── mock/
    │   └── ecommerce_mock_data.csv  # 2000 条模拟数据
    └── uploads/                  # 文件上传暂存
```

---

## 🧪 测试

```bash
pytest -v tests/
# 覆盖: 除零保护 / IQR截尾 / 负数修正 / 微秒日期解析 /
#       14种退款标记 / 清洗流水线 / 数据库集成 / Agent 状态校验
```

---

## 🔒 安全

- **密钥隔离**: `.env` 文件通过 `.gitignore` 排除，`.env.example` 提供模板
- **SQL 只读**: Agent 生成的 SQL 强制白名单检查，拒绝非 SELECT 语句
- **违禁词过滤**: 15 词黑名单 + Auditor 本地扫描 + LLM 二次审核三重保障
- **异常隔离**: 11 个分层业务异常类，保证单点故障不扩散

---

## 📊 技术栈 (v5.0)

| 层 | 技术 |
|----|------|
| 前端 | Streamlit, Plotly, Custom CSS |
| 数据处理 | Pandas, NumPy, openpyxl |
| AI 编排 | LangGraph (StateGraph), LangChain |
| LLM | DeepSeek Chat (OpenAI 兼容接口) |
| 外部采集 | httpx, BeautifulSoup4, brotli |
| 存储 | SQLite (WAL 模式, 表达式索引) |
| 调度 | APScheduler (BackgroundScheduler) |
| 报告 | fpdf2 (中文 PDF) |
| 部署 | Docker, docker-compose |
| 测试 | pytest |

---

## 🗺️ 路线图

- [x] Phase A-D: 数据处理 + 看板 + Agent 诊断 + 自动化调度
- [x] Phase E: 全链路 Trace + 异常体系 + Docker 化
- [x] **Phase E.5 (v5.0): 外部竞品情报采集 + 5 节点 LangGraph 工作流**
- [ ] Phase F: 用户认证 (streamlit-authenticator)
- [ ] Phase G: 搜索引擎关键词检索 (Tavily/Bing API)
- [ ] Phase H: 企业微信/钉钉/邮件真实推送
- [ ] Phase I: FastAPI 微服务拆分 + PostgreSQL 迁移
- [ ] Phase J: 前端升级 React + Agent 可视化编排面板

---

## 📄 License

MIT
