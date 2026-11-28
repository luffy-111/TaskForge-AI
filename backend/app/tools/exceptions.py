"""工具层内部异常。

这些异常不直接映射 HTTP 响应：工具执行服务会把可纠正的工具错误转换为结构化
ToolResponse 并写入审计；只有租约冲突、状态非法等基础设施错误继续向上抛出。
"""

from __future__ import annotations


class ToolError(Exception):
    """工具层异常基类。"""


class ToolNotFound(ToolError):
    """请求的工具未在服务端白名单中注册。"""

    def __init__(self, name: str) -> None:
        self.name = name
        super().__init__(f"工具未注册: {name}")


class ToolAlreadyRegistered(ToolError):
    """同一名称重复注册。"""

    def __init__(self, name: str) -> None:
        self.name = name
        super().__init__(f"工具已注册: {name}")


class ToolValidationError(ToolError):
    """模型给出的参数未通过严格 Pydantic 校验。"""


class ToolApprovalRequired(ToolError):
    """工具需要人工审批，但当前批次没有审批执行链路。"""


class ToolPolicyViolation(ToolError):
    """工具风险等级或执行策略不允许自动执行。"""


class ToolConcurrentExecution(ToolError):
    """同一逻辑调用正在执行且尚未超时，拒绝重复执行。"""


class ToolIdempotencyConflict(ToolError):
    """相同幂等键对应了不同参数指纹，必须拒绝而不是静默复用。"""


class ToolBudgetExceeded(ToolError):
    """持久化工具调用预算不足；scope 为 ``run`` 或 ``step``。"""

    def __init__(self, *, scope: str, limit: int, count: int) -> None:
        self.scope = scope
        self.limit = limit
        self.count = count
        super().__init__(f"工具调用预算耗尽（scope={scope}, count={count}, limit={limit}）")
