"""Batch 03 Runtime 控制面异常。"""

from __future__ import annotations


class RuntimeErrorBase(RuntimeError):
    """Runtime 控制面异常基类。"""


class RuntimeNotConfiguredError(RuntimeErrorBase):
    """Runtime 已启用但没有可用的 ExecutionHandler。"""


class LeaseLostError(RuntimeErrorBase):
    """心跳或业务写入发现租约已被接管/过期。"""


class RuntimeResourceBusyError(RuntimeErrorBase):
    """Transient checkpoint/database resource failure, not a lost lease.

    The current execution attempt must stop without writing a terminal state or
    retrying the graph blindly. The lease remains authoritative and expires;
    Recovery can take over from the persisted checkpoint.
    """


class CoordinatorStoppedError(RuntimeErrorBase):
    """Coordinator 正在关闭，拒绝新的执行。"""


class GraphShutdownError(RuntimeErrorBase):
    """Graph 收到停机信号；必须按取消处理，不得写成业务失败。"""


class GraphBudgetExceededError(RuntimeErrorBase):
    """03-B 的硬性有界保护被触发；不等同于 03-C 的完整预算体系。"""


class PlannerError(RuntimeErrorBase):
    """结构化规划失败；不进行无界模型重试替代 Replanner。"""

    def __init__(self, message: str, *, usage: object | None = None) -> None:
        super().__init__(message)
        # 可能已经发生真实模型请求；调用方据此更新 Usage，不得丢弃请求记录。
        self.usage = usage


class PlanPersistenceConflictError(RuntimeErrorBase):
    """同一 plan_version 已持久化了不同步骤，拒绝覆盖。"""
