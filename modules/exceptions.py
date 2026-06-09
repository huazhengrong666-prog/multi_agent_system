"""
电商经营日报系统 — 业务异常类体系
================================
定义分层异常类型，支持:
  - 精确的错误分类 (数据 / 数据库 / LLM / 报告)
  - 自动日志级别映射
  - 用户友好的默认错误消息
  - 可重试标记 (transient errors)
"""


# ============================================================================
# 基类
# ============================================================================

class EcommerceSystemError(Exception):
    """系统根异常 — 所有业务异常由此派生。"""
    log_level: str = "error"       # 默认日志级别
    user_msg: str = "系统遇到一个意外错误，请稍后重试。"  # 用户可见消息
    is_transient: bool = False     # 是否为瞬时错误 (可重试)

    def __init__(self, message: str = "", details: str = ""):
        full_msg = message or self.user_msg
        if details:
            full_msg = f"{full_msg} (详情: {details})"
        super().__init__(full_msg)
        self.details = details


# ============================================================================
# 数据异常
# ============================================================================

class DataNotFoundError(EcommerceSystemError):
    """查询的日期无交易数据。"""
    log_level = "warning"
    user_msg = "当前日期无交易数据，请选择其他日期查看报表。"
    is_transient = False


class DataValidationError(EcommerceSystemError):
    """数据结构不符合预期 (缺列 / 类型错误 / 编码问题)。"""
    log_level = "error"
    user_msg = "数据格式不符合系统要求，请检查数据源。"
    is_transient = False


class DataCleaningError(EcommerceSystemError):
    """数据清洗过程中遇到无法恢复的问题。"""
    log_level = "error"
    user_msg = "数据清洗失败，原始数据可能存在严重质量问题。"
    is_transient = False


# ============================================================================
# 数据库异常
# ============================================================================

class DatabaseConnectionError(EcommerceSystemError):
    """SQLite 数据库连接失败。"""
    log_level = "critical"
    user_msg = "数据库连接失败，请联系管理员检查数据库文件。"
    is_transient = True   # 文件锁等可重试


class DatabaseMigrationError(EcommerceSystemError):
    """数据库 Schema 不兼容 (缺少字段 / 表)。"""
    log_level = "critical"
    user_msg = "数据库结构已变更，请重新初始化数据库。"
    is_transient = False


# ============================================================================
# LLM / AI 异常
# ============================================================================

class LLMUnavailableError(EcommerceSystemError):
    """LLM 服务不可用 (API Key 缺失 / 网络不通 / 服务宕机)。"""
    log_level = "warning"
    user_msg = "AI 诊断引擎暂时不可用，系统将使用规则引擎降级输出。"
    is_transient = True


class LLMTimeoutError(EcommerceSystemError):
    """LLM 调用超时。"""
    log_level = "warning"
    user_msg = "AI 诊断引擎响应超时，已自动降级到规则引擎。"
    is_transient = True


class LLMResponseError(EcommerceSystemError):
    """LLM 返回了无法解析的响应 (JSON 格式错误 / 违禁内容)。"""
    log_level = "error"
    user_msg = "AI 诊断引擎返回异常，已降级处理。"
    is_transient = False


class AgentWorkflowError(EcommerceSystemError):
    """LangGraph 工作流执行失败 (图构建 / 节点异常 / 路由错误)。"""
    log_level = "error"
    user_msg = "AI 分析流水线执行失败，已降级到规则引擎。"
    is_transient = True


# ============================================================================
# 报告异常
# ============================================================================

class ReportGenerationError(EcommerceSystemError):
    """PDF 报告生成失败 (字体缺失 / 内存不足 / 布局溢出)。"""
    log_level = "error"
    user_msg = "PDF 报告生成失败，请稍后重试。"
    is_transient = False


# ============================================================================
# 配置异常
# ============================================================================

class ConfigurationError(EcommerceSystemError):
    """系统配置错误 (阈值非法 / 必填字段缺失)。"""
    log_level = "critical"
    user_msg = "系统配置有误，请联系管理员。"
    is_transient = False
