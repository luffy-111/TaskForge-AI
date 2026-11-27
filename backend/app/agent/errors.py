"""Batch 03 Runtime 控制面异常。"""

from __future__ import annotations


class RuntimeErrorBase(RuntimeError):
    """Runtime 控制面异常基类。"""


class RuntimeNotConfiguredError(RuntimeErrorBase):
    """Runtime 已启用但没有可用的 ExecutionHandler。"""


class LeaseLostError(RuntimeErrorBase):
    """心跳或业务写入发现租约已被接管/过期。"""


class CoordinatorStoppedError(RuntimeErrorBase):
    """Coordinator 正在关闭，拒绝新的执行。"""
