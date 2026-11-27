"""真实验收脚本的 Token Usage 累加回归测试。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

from app.providers.schemas import TokenUsage


def _load_script() -> ModuleType:
    path = Path(__file__).resolve().parents[2] / "scripts" / "verify_qwen_tool_calling.py"
    name = "verify_qwen_tool_calling"
    cached = sys.modules.get(name)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses 依赖模块已注册到 sys.modules，否则解析注解会失败。
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _add_usage(total: TokenUsage | None, item: TokenUsage) -> Any:
    return _load_script()._add_usage(total, item)


def test_first_reported_usage_initialises_total() -> None:
    first = TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15)
    assert _add_usage(None, first) == first


def test_missing_first_usage_stays_unknown() -> None:
    assert _add_usage(None, TokenUsage.unreported()) is None


def test_all_missing_usages_stay_unknown() -> None:
    total = _add_usage(None, TokenUsage.unreported())
    total = _add_usage(total, TokenUsage.unreported())
    assert total is None


def test_legal_zero_usage_is_preserved() -> None:
    zero = TokenUsage(input_tokens=0, output_tokens=0, total_tokens=0)
    total = _add_usage(None, zero)
    assert total == zero
    assert total is not None
    assert total.total_or_none() == 0
    summed = _add_usage(total, zero)
    assert summed == zero


def test_reported_usage_after_missing_stays_unknown() -> None:
    total = _add_usage(
        TokenUsage.unreported(),
        TokenUsage(input_tokens=1, output_tokens=1, total_tokens=2),
    )
    assert total is not None
    assert total.usage_reported is False


def test_reported_usages_are_summed() -> None:
    total = _add_usage(
        TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15),
        TokenUsage(input_tokens=20, output_tokens=7, total_tokens=27),
    )
    assert total == TokenUsage(input_tokens=30, output_tokens=12, total_tokens=42)


def test_any_missing_usage_makes_total_unknown() -> None:
    total = _add_usage(
        TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15),
        TokenUsage.unreported(),
    )
    assert total is not None
    assert total.usage_reported is False


def test_extra_details_are_summed() -> None:
    total = _add_usage(
        TokenUsage(input_tokens=10, output_tokens=5, extra={"cached_tokens": 2}),
        TokenUsage(input_tokens=3, output_tokens=1, extra={"cached_tokens": 4}),
    )
    assert total is not None
    assert total.extra == {"cached_tokens": 6}


def test_disjoint_counters_degrade_to_unknown_not_fabricated_total() -> None:
    total = _add_usage(
        TokenUsage(total_tokens=15),
        TokenUsage(input_tokens=4),
    )
    assert total is not None
    assert total.usage_reported is False


def test_partial_counters_are_not_coerced_to_zero() -> None:
    total = _add_usage(
        TokenUsage(input_tokens=10),
        TokenUsage(input_tokens=4, output_tokens=1),
    )
    assert total is not None
    assert total.input_tokens == 14
    assert total.output_tokens is None
    assert total.total_tokens is None
