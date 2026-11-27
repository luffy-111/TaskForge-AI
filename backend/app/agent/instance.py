"""进程级执行实例标识。

每个应用进程在首次调用时生成唯一 UUID，并在整个进程生命周期内保持不变。
执行所有权只使用该标识；主机名/进程号不作为执行所有者。
"""

from __future__ import annotations

import uuid

_INSTANCE_ID: str | None = None


def new_instance_id() -> str:
    """生成一个新的实例标识；用于测试模拟不同进程。"""
    return f"tf-{uuid.uuid4().hex}"


def get_instance_id() -> str:
    """返回当前进程稳定的实例标识。"""
    global _INSTANCE_ID
    if _INSTANCE_ID is None:
        _INSTANCE_ID = new_instance_id()
    return _INSTANCE_ID
