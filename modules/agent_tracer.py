"""
Agent 工作流可观测性 — 轻量级 Trace 引擎
========================================
职责:
  1. 记录 LangGraph 每个节点的执行耗时、输入/输出量
  2. 捕获异常并标记失败节点
  3. 工作流结束后自动持久化到 SQLite agent_traces 表

设计约束:
  - 零外部依赖 (仅 sqlite3 + time)
  - 跟踪失败不应影响主流程
  - 写入同一个 ecommerce.db，无需额外数据库文件
"""

import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

# ============================================================================
# 表 DDL
# ============================================================================

_TRACE_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS agent_traces (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      TEXT NOT NULL,           -- 本次工作流唯一 ID
    node_name   TEXT NOT NULL,           -- 节点名称 (analyst/sql_architect/auditor/action_executor)
    iteration   INTEGER DEFAULT 0,       -- 当前迭代轮次
    started_at  TIMESTAMP NOT NULL,      -- 节点开始时间
    elapsed_ms  INTEGER NOT NULL,        -- 节点耗时 (毫秒)
    input_size  INTEGER DEFAULT 0,       -- 输入字节数估算
    output_size INTEGER DEFAULT 0,       -- 输出字节数估算
    status      TEXT DEFAULT 'ok',      -- ok | error | skipped
    error_msg   TEXT DEFAULT '',         -- 异常信息 (如有)
    metadata    TEXT DEFAULT '{}',       -- JSON 扩展元数据
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""

_INDEX_DDL = """
CREATE INDEX IF NOT EXISTS idx_agent_traces_run_id ON agent_traces(run_id);
CREATE INDEX IF NOT EXISTS idx_agent_traces_created ON agent_traces(created_at);
"""


# ============================================================================
# Trace 记录
# ============================================================================

class NodeTrace:
    """单次节点执行的追踪记录。"""
    __slots__ = (
        "node_name", "iteration", "started_at", "elapsed_ms",
        "input_size", "output_size", "status", "error_msg", "metadata",
    )

    def __init__(
        self,
        node_name: str,
        iteration: int = 0,
        input_size: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
    ):
        self.node_name = node_name
        self.iteration = iteration
        self.started_at = datetime.now()
        self.elapsed_ms = 0
        self.input_size = input_size
        self.output_size = 0
        self.status = "ok"
        self.error_msg = ""
        self.metadata = metadata or {}

    def finalize(self, output_size: int = 0, error: Optional[str] = None):
        self.elapsed_ms = int((datetime.now() - self.started_at).total_seconds() * 1000)
        self.output_size = output_size
        if error:
            self.status = "error"
            self.error_msg = error[:500]  # 截断过长错误消息

    def to_row(self, run_id: str) -> tuple:
        return (
            run_id,
            self.node_name,
            self.iteration,
            self.started_at.isoformat(),
            self.elapsed_ms,
            self.input_size,
            self.output_size,
            self.status,
            self.error_msg,
            json.dumps(self.metadata, ensure_ascii=False, default=str),
        )


# ============================================================================
# Trace 上下文管理器
# ============================================================================

@contextmanager
def trace_node(
    tracer: "AgentTracer",
    node_name: str,
    iteration: int = 0,
    input_size: int = 0,
    metadata: Optional[Dict[str, Any]] = None,
):
    """
    用上下文管理器包裹单个节点的执行。

    用法:
        with trace_node(tracer, "analyst", iteration=0, input_size=500) as nt:
            result = do_work()
            nt.finalize(output_size=len(str(result)))
    """
    nt = NodeTrace(node_name, iteration, input_size, metadata)
    try:
        yield nt
    except Exception as e:
        nt.finalize(error=str(e))
        tracer.add(nt)
        raise
    else:
        tracer.add(nt)


# ============================================================================
# AgentTracer — 工作流级追踪器
# ============================================================================

_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "ecommerce.db"


class AgentTracer:
    """
    单个 LangGraph 工作流运行的追踪器。

    用法:
        tracer = AgentTracer()
        with trace_node(tracer, "analyst", 0) as nt:
            ...
        tracer.flush()  # 写入 SQLite
    """

    def __init__(self, db_path: str | None = None):
        self._traces: List[NodeTrace] = []
        self._run_id = f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{id(self) % 10000:04d}"
        self._db_path = str(db_path or _DB_PATH)
        self._started_at = time.perf_counter()

    @property
    def run_id(self) -> str:
        return self._run_id

    @property
    def total_elapsed_ms(self) -> int:
        return int((time.perf_counter() - self._started_at) * 1000)

    def add(self, trace: NodeTrace) -> None:
        self._traces.append(trace)

    def summary(self) -> Dict[str, Any]:
        """返回轻量级摘要，无需查询数据库。"""
        nodes = {}
        total_ok = 0
        total_err = 0
        for t in self._traces:
            if t.node_name not in nodes:
                nodes[t.node_name] = {"count": 0, "total_ms": 0, "errors": 0}
            nodes[t.node_name]["count"] += 1
            nodes[t.node_name]["total_ms"] += t.elapsed_ms
            if t.status == "error":
                nodes[t.node_name]["errors"] += 1
                total_err += 1
            else:
                total_ok += 1

        return {
            "run_id": self._run_id,
            "total_elapsed_ms": self.total_elapsed_ms,
            "node_count": len(self._traces),
            "ok": total_ok,
            "errors": total_err,
            "nodes": nodes,
        }

    def flush(self) -> int:
        """
        将所有 trace 写入 SQLite agent_traces 表。
        返回写入行数；写入失败时静默返回 -1（不影响主流程）。
        """
        if not self._traces:
            return 0
        try:
            # 确保表存在
            self._ensure_table()
            conn = sqlite3.connect(self._db_path)
            conn.execute("PRAGMA busy_timeout=3000")
            conn.executemany(
                """INSERT INTO agent_traces
                   (run_id, node_name, iteration, started_at, elapsed_ms,
                    input_size, output_size, status, error_msg, metadata)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [t.to_row(self._run_id) for t in self._traces],
            )
            conn.commit()
            conn.close()
            return len(self._traces)
        except Exception:
            return -1

    def _ensure_table(self) -> None:
        try:
            conn = sqlite3.connect(self._db_path)
            conn.execute(_TRACE_TABLE_DDL)
            conn.execute(_INDEX_DDL)
            conn.commit()
            conn.close()
        except Exception:
            pass
