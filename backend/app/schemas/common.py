"""公共响应封装与分页模型。"""

from __future__ import annotations

from typing import Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class SuccessEnvelope(BaseModel, Generic[T]):
    """API.md 统一成功信封。"""

    code: int = 0
    message: str = "success"
    data: T


class ErrorEnvelope(BaseModel):
    """统一错误信封；不包含 traceback 或内部异常详情。"""

    code: int
    message: str
    details: dict[str, object] | None = None


class PageData(BaseModel, Generic[T]):
    """稳定分页响应；page_size 的服务端上限由路由约束。"""

    items: list[T] = Field(default_factory=list)
    total: int = Field(ge=0)
    page: int = Field(ge=1)
    page_size: int = Field(ge=1)
    total_pages: int = Field(ge=0)


__all__ = ["ErrorEnvelope", "PageData", "SuccessEnvelope"]
