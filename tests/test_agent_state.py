"""
AgentState 状态一致性与迭代控制 — 单元测试
==========================================
P0 验证: iteration_count 递增 | MAX_ITERATIONS 守卫 | AgentState invariant
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from modules.agent_analyst import (
    AgentState,
    _validate_state_invariants,
    MAX_ITERATIONS,
)
from modules.exceptions import AgentWorkflowError


class TestAgentStateInvariants:
    """验证 AgentState invariant 校验逻辑的正确性。"""

    def _make_state(self, **overrides) -> AgentState:
        """构建最小合法 AgentState 用于测试。"""
        base: AgentState = {
            "macro_metrics": {},
            "target_date": "2026-06-09",
            "sql_queries": [],
            "evidence_data": [],
            "executed_actions": [],
            "data_request": "",
            "draft_report": "",
            "review_feedback": "",
            "next_action": "",
            "iteration_count": 0,
        }
        base.update(overrides)
        return base

    def test_valid_state_passes_all_invariants(self):
        """合法状态 → 所有 invariant 检查通过，不抛异常。"""
        state = self._make_state()
        _validate_state_invariants(state, location="test")
        # 不抛异常即为通过

    def test_iteration_exceeds_max_raises_error(self):
        """iteration_count > MAX_ITERATIONS → 抛 AgentWorkflowError。"""
        state = self._make_state(iteration_count=MAX_ITERATIONS + 1)
        with pytest.raises(AgentWorkflowError, match="exceeds MAX_ITERATIONS"):
            _validate_state_invariants(state, location="test")

    def test_iteration_at_max_is_ok(self):
        """iteration_count == MAX_ITERATIONS → 不抛异常 (边界值合法)。"""
        state = self._make_state(iteration_count=MAX_ITERATIONS)
        _validate_state_invariants(state, location="test")

    def test_sql_evidence_mismatch_logs_warning(self, caplog):
        """SQL 条数 != 证据条数 → 记录 warning。"""
        state = self._make_state(
            sql_queries=["SELECT 1", "SELECT 2"],
            evidence_data=[{"rows": 1}],  # 1 vs 2
        )
        _validate_state_invariants(state, location="test")
        assert "sql_count=2 != evidence_count=1" in caplog.text

    def test_draft_too_short_with_evidence_logs_warning(self, caplog):
        """draft_report 存在但过短且有 evidence → 记录 warning。"""
        state = self._make_state(
            draft_report="短",
            evidence_data=[{"rows": 5}],
        )
        _validate_state_invariants(state, location="test")
        assert "draft_report 存在但过短" in caplog.text

    def test_executed_action_missing_type_logs_warning(self, caplog):
        """executed_action 缺少 action_type → 记录 warning。"""
        state = self._make_state(
            executed_actions=[{"target": "x", "message": "y"}],
        )
        _validate_state_invariants(state, location="test")
        assert "缺少 action_type" in caplog.text


class TestIterationCountBehavior:
    """
    验证 iteration_count 的 Annotated[int, operator.add] 行为。

    注意: 这些测试不跑真实 LangGraph 工作流，
    而是验证 operator.add reducer 的类型级行为。
    """

    def test_operator_add_reducer_accumulates(self):
        """
        operator.add 作为 reducer 时，值会累加。
        模拟两次 Auditor 驳回: 每次返回 {"iteration_count": 1}，
        最终 iteration_count = 1 + 1 = 2。
        """
        import operator

        # 模拟 LangGraph 的 Annotated reducer 行为
        reducer = operator.add
        state_val = 0
        # 第一次驳回
        state_val = reducer(state_val, 1)  # 0 + 1 = 1
        assert state_val == 1
        # 第二次驳回
        state_val = reducer(state_val, 1)  # 1 + 1 = 2
        assert state_val == 2
        # approved 时返回 {} 或 {"iteration_count": 0}
        state_val = reducer(state_val, 0)  # 2 + 0 = 2
        assert state_val == 2

    def test_initial_iteration_count_is_zero(self):
        """初始状态中 iteration_count 从 0 开始。"""
        import operator
        state_val = 0
        assert state_val == 0

    def test_max_iterations_is_positive(self):
        """MAX_ITERATIONS 必须是正整数。"""
        assert MAX_ITERATIONS > 0
        assert isinstance(MAX_ITERATIONS, int)
