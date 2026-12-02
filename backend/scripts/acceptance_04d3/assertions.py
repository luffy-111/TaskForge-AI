"""Deterministic semantic acceptance assertions for 04-D-3 scenarios.

These checks run against the evidence already persisted by the real Runtime.
They never call a provider and never infer success from ``Task.completed``
alone. A scenario passes only when its persisted steps, dependencies, tool
calls, tool results, final answer and token usage satisfy the pinned scenario
contract.
"""

from __future__ import annotations

import ast
import json
import math
import operator
import re
from collections import defaultdict
from datetime import datetime
from typing import Any

_NUMBER_RE = re.compile(r"(?<![\d.])-?\d+(?:\.\d+)?(?![\d.])")
_ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?)?")
_UUID_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE
)


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _numbers(value: Any) -> list[float]:
    found: list[float] = []
    if isinstance(value, dict):
        for item in value.values():
            found.extend(_numbers(item))
    elif isinstance(value, list | tuple):
        for item in value:
            found.extend(_numbers(item))
    elif isinstance(value, int | float) and not isinstance(value, bool):
        found.append(float(value))
    return found


def _strings(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for item in value.values():
            found.extend(_strings(item))
    elif isinstance(value, list | tuple):
        for item in value:
            found.extend(_strings(item))
    elif isinstance(value, str):
        found.append(value)
    return found


def _contains_number(value: Any, expected: float) -> bool:
    for number in _numbers(value):
        if math.isclose(number, float(expected), rel_tol=0.0, abs_tol=1e-9):
            return True
    for text in _strings(value):
        cleaned = _UUID_RE.sub(" ", _ISO_RE.sub(" ", text))
        for token in _NUMBER_RE.findall(cleaned):
            number = _as_float(token)
            if number is not None and math.isclose(
                number, float(expected), rel_tol=0.0, abs_tol=1e-9
            ):
                return True
    return False


def _task(result: dict[str, Any]) -> dict[str, Any]:
    database = result.get("database")
    if isinstance(database, dict) and isinstance(database.get("task"), dict):
        return database["task"]
    task = result.get("task")
    return task if isinstance(task, dict) else {}


def _run(result: dict[str, Any]) -> dict[str, Any]:
    database = result.get("database")
    if isinstance(database, dict) and isinstance(database.get("run"), dict):
        return database["run"]
    run = result.get("run")
    return run if isinstance(run, dict) else {}


def _steps(result: dict[str, Any]) -> list[dict[str, Any]]:
    database = result.get("database")
    steps = database.get("steps") if isinstance(database, dict) else None
    if not isinstance(steps, list) or not steps:
        steps = result.get("steps")
    return [item for item in steps if isinstance(item, dict)] if isinstance(steps, list) else []


def _tool_calls(result: dict[str, Any]) -> list[dict[str, Any]]:
    database = result.get("database")
    calls = database.get("tool_calls") if isinstance(database, dict) else None
    if not isinstance(calls, list) or not calls:
        calls = result.get("tool_calls")
    return [item for item in calls if isinstance(item, dict)] if isinstance(calls, list) else []


def _tool_results(result: dict[str, Any]) -> list[dict[str, Any]]:
    database = result.get("database")
    results = database.get("tool_results") if isinstance(database, dict) else None
    if not isinstance(results, list) or not results:
        results = result.get("tool_results")
    return [item for item in results if isinstance(item, dict)] if isinstance(results, list) else []


def _final_answer(result: dict[str, Any]) -> Any:
    raw = _task(result).get("final_answer")
    if raw is None:
        raw = result.get("final_answer")
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw
    return raw


def _latest_steps(result: dict[str, Any]) -> list[dict[str, Any]]:
    steps = _steps(result)
    if not steps:
        return []
    versions: list[int] = []
    for step in steps:
        try:
            versions.append(int(step.get("plan_version") or 1))
        except (TypeError, ValueError):
            versions.append(1)
    latest = max(versions)
    return [step for step, version in zip(steps, versions, strict=True) if version == latest]


def _logical_id(step: dict[str, Any]) -> str | None:
    value = step.get("logical_id") or step.get("id")
    return str(value) if value is not None else None


def _dependencies(step: dict[str, Any]) -> list[str]:
    raw = step.get("depends_on_logical")
    if raw is None:
        raw = step.get("depends_on")
    if isinstance(raw, str):
        return [raw] if raw else []
    if isinstance(raw, list):
        return [str(item) for item in raw if item]
    return []


_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def _normalize_expression(expression: str) -> str:
    return (
        expression.replace("×", "*")
        .replace("÷", "/")
        .replace("−", "-")
        .replace("（", "(")
        .replace("）", ")")
        .replace(" ", "")
        .strip()
    )


def _safe_eval_expression(expression: str) -> float | None:
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError:
        return None

    def _eval(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, int | float)
            and not isinstance(node.value, bool)
        ):
            return float(node.value)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
            return float(_UNARY_OPS[type(node.op)](_eval(node.operand)))
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
            return float(_BIN_OPS[type(node.op)](_eval(node.left), _eval(node.right)))
        raise ValueError("unsupported expression")

    try:
        return _eval(tree)
    except (ValueError, ZeroDivisionError, OverflowError, TypeError):
        return None


def _expression_numbers(expression: str) -> set[float]:
    numbers: set[float] = set()
    for token in _NUMBER_RE.findall(_normalize_expression(expression)):
        value = _as_float(token)
        if value is not None:
            numbers.add(round(value, 9))
    return numbers


def _expression_matches(
    execution: dict[str, Any],
    required_sets: list[set[float]],
    expected_value: float,
) -> bool:
    expression = execution.get("expression")
    if not isinstance(expression, str):
        return False
    normalized = _normalize_expression(expression)
    value = _safe_eval_expression(normalized)
    if value is None or not math.isclose(value, float(expected_value), rel_tol=0.0, abs_tol=1e-9):
        return False
    numbers = _expression_numbers(normalized)
    return any(required <= numbers for required in required_sets)


def _executions(result: dict[str, Any]) -> list[dict[str, Any]]:
    steps = _latest_steps(result)
    steps_by_id = {str(step.get("id")): step for step in steps if step.get("id")}
    results_by_call: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in _tool_results(result):
        results_by_call[str(item.get("tool_call_id"))].append(item)

    executions: list[dict[str, Any]] = []
    for call in _tool_calls(result):
        step = steps_by_id.get(str(call.get("step_id")))
        call_input = call.get("input_params")
        if not isinstance(call_input, dict):
            call_input = call.get("input")
        call_input = call_input if isinstance(call_input, dict) else {}
        tool_name = call.get("tool_name") or (step or {}).get("tool_name")
        for item in results_by_call.get(str(call.get("id")), []):
            output = item.get("output_data")
            if output is None:
                output = item.get("output")
            output = output if isinstance(output, dict) else {}
            expression = call_input.get("expression")
            if not isinstance(expression, str):
                expression = output.get("expression")
            executions.append(
                {
                    "step": step,
                    "call": call,
                    "result": item,
                    "tool_name": tool_name,
                    "outcome": item.get("outcome"),
                    "output": output,
                    "expression": expression if isinstance(expression, str) else None,
                    "value": _as_float(output.get("value")),
                    "step_id": str(step.get("id")) if step and step.get("id") else None,
                    "logical_id": _logical_id(step) if step else None,
                }
            )
    return executions


def _tool_call_link_checks(checks: list[dict[str, Any]], result: dict[str, Any]) -> None:
    calls = _tool_calls(result)
    results = _tool_results(result)
    call_ids = {str(call.get("id")) for call in calls if call.get("id")}
    result_call_ids = {str(item.get("tool_call_id")) for item in results}
    missing_results = sorted(call_ids - result_call_ids)
    _check(
        checks,
        "all_tool_calls_have_results",
        not missing_results,
        "missing tool results: " + ", ".join(missing_results)
        if missing_results
        else "all tool calls have persisted results",
        critical=False,
    )

    mismatched: list[str] = []
    for execution in _executions(result):
        call = execution["call"]
        step = execution["step"]
        if step is None:
            mismatched.append(f"{call.get('id')}:missing_step")
            continue
        if call.get("tool_name") and call.get("tool_name") != step.get("tool_name"):
            mismatched.append(f"{call.get('id')}:{call.get('tool_name')}!={step.get('tool_name')}")
        step_args = step.get("tool_args")
        call_input = call.get("input_params")
        if not isinstance(call_input, dict):
            call_input = call.get("input")
        if isinstance(step_args, dict) and isinstance(call_input, dict):
            step_expression = step_args.get("expression")
            call_expression = call_input.get("expression")
            if (
                isinstance(step_expression, str)
                and isinstance(call_expression, str)
                and _normalize_expression(step_expression) != _normalize_expression(call_expression)
            ):
                mismatched.append(
                    f"{call.get('id')}:expression {call_expression!r} "
                    f"!= step {step_expression!r}"
                )
    _check(
        checks,
        "tool_calls_linked_to_steps",
        not mismatched,
        "mismatched tool/step links: " + ", ".join(mismatched)
        if mismatched
        else "every tool call is linked to its persisted step",
        critical=True,
    )


def _final_answer_links(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    answer = _final_answer(result)
    links: dict[str, dict[str, Any]] = {}

    def _walk(value: Any) -> None:
        if isinstance(value, dict):
            call_id = value.get("tool_call_id")
            if call_id is not None:
                links[str(call_id)] = value
            for item in value.values():
                _walk(item)
        elif isinstance(value, list | tuple):
            for item in value:
                _walk(item)

    _walk(answer)
    return links


def _answer_text(result: dict[str, Any]) -> str:
    answer = _final_answer(result)
    if isinstance(answer, str):
        return answer
    return json.dumps(answer, ensure_ascii=False)


def _ancestors(graph: dict[str, list[str]], node: str) -> set[str]:
    seen: set[str] = set()
    stack = list(graph.get(node, []))
    while stack:
        dependency = stack.pop()
        if dependency in seen:
            continue
        seen.add(dependency)
        stack.extend(graph.get(dependency, []))
    return seen


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _dependency_graph(
    steps: list[dict[str, Any]],
) -> tuple[dict[str, list[str]], set[str], list[str]]:
    ids = {_logical_id(step) for step in steps if _logical_id(step)}
    graph: dict[str, list[str]] = {}
    missing: list[str] = []
    for step in steps:
        node = _logical_id(step)
        if node is None:
            continue
        dependencies = _dependencies(step)
        graph[node] = dependencies
        for dependency in dependencies:
            if dependency not in ids:
                missing.append(f"{node}->{dependency}")
    return graph, ids, missing


def _has_cycle(graph: dict[str, list[str]]) -> bool:
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> bool:
        if node in visiting:
            return True
        if node in visited:
            return False
        visiting.add(node)
        for dependency in graph.get(node, []):
            if dependency in graph and visit(dependency):
                return True
        visiting.remove(node)
        visited.add(node)
        return False

    return any(visit(node) for node in graph)


def _order_violations(steps: list[dict[str, Any]]) -> list[str]:
    by_id = {_logical_id(step): step for step in steps if _logical_id(step)}
    violations: list[str] = []
    for step in steps:
        node = _logical_id(step)
        started = _parse_time(step.get("started_at"))
        for dependency in _dependencies(step):
            parent = by_id.get(dependency)
            completed = _parse_time(parent.get("completed_at")) if parent else None
            if started is None or completed is None:
                violations.append(f"{node}<-{dependency}: timestamp missing")
            elif started < completed:
                violations.append(f"{node} started before {dependency} completed")
    return violations


def _check(
    checks: list[dict[str, Any]],
    code: str,
    passed: bool,
    message: str,
    *,
    critical: bool,
) -> None:
    checks.append(
        {
            "code": code,
            "passed": bool(passed),
            "critical": critical,
            "message": message,
        }
    )


def _token_usage_checks(checks: list[dict[str, Any]], result: dict[str, Any]) -> None:
    usage = _run(result).get("token_usage")
    usage = usage if isinstance(usage, dict) else {}
    total = _as_float(usage.get("total_tokens"))
    prompt = _as_float(usage.get("prompt_tokens", usage.get("input_tokens")))
    completion = _as_float(usage.get("completion_tokens", usage.get("output_tokens")))
    _check(
        checks,
        "token_usage_reported",
        total is not None and total > 0,
        f"Run token_usage.total_tokens={usage.get('total_tokens')!r}",
        critical=True,
    )
    if prompt is not None and completion is not None and total is not None:
        _check(
            checks,
            "token_usage_parts_match_total",
            math.isclose(prompt + completion, total, rel_tol=0.0, abs_tol=1e-9),
            f"{prompt:g}+{completion:g} vs total {total:g}",
            critical=True,
        )


def _common_checks(
    checks: list[dict[str, Any]], result: dict[str, Any], *, require_final_answer: bool = True
) -> None:
    task = _task(result)
    run = _run(result)
    task_status = task.get("status") or result.get("status")
    run_status = run.get("status")
    _check(
        checks,
        "task_completed",
        task_status == "completed",
        f"task.status={task_status!r}",
        critical=True,
    )
    _check(
        checks,
        "run_completed",
        run_status == "completed",
        f"run.status={run_status!r}",
        critical=True,
    )
    if require_final_answer:
        answer = _task(result).get("final_answer")
        if answer is None:
            answer = result.get("final_answer")
        _check(
            checks,
            "final_answer_present",
            bool(answer),
            "final_answer is present" if answer else "final_answer is missing",
            critical=True,
        )
    _token_usage_checks(checks, result)


def _step_structure_checks(
    checks: list[dict[str, Any]],
    result: dict[str, Any],
    *,
    require_dependency: bool = False,
) -> None:
    steps = _latest_steps(result)
    _check(
        checks,
        "steps_present",
        bool(steps),
        f"latest plan has {len(steps)} step(s)",
        critical=False,
    )
    _check(
        checks,
        "all_steps_completed",
        bool(steps) and all(step.get("status") == "completed" for step in steps),
        "step statuses: " + ", ".join(str(step.get("status")) for step in steps),
        critical=False,
    )
    graph, _ids, missing = _dependency_graph(steps)
    has_dependency = any(dependencies for dependencies in graph.values())
    if require_dependency:
        _check(
            checks,
            "dependency_edges_present",
            has_dependency,
            "at least one step declares depends_on_logical"
            if has_dependency
            else "no dependency edges",
            critical=False,
        )
    _check(
        checks,
        "dependencies_reference_known_steps",
        not missing,
        "missing dependencies: " + ", ".join(missing)
        if missing
        else "all dependency targets exist",
        critical=False,
    )
    cycle = _has_cycle(graph)
    _check(
        checks,
        "dependency_graph_acyclic",
        not cycle,
        "dependency cycle detected" if cycle else "dependency graph is acyclic",
        critical=False,
    )
    violations = _order_violations(steps)
    _check(
        checks,
        "execution_order_respects_dependencies",
        not violations,
        "; ".join(violations) if violations else "dependent steps start after prerequisites",
        critical=False,
    )


def _q1(checks: list[dict[str, Any]], result: dict[str, Any]) -> None:
    _tool_call_link_checks(checks, result)
    executions = [
        item
        for item in _executions(result)
        if item["tool_name"] == "calculator" and item["outcome"] == "succeeded"
    ]
    _check(
        checks,
        "calculator_succeeded",
        bool(executions),
        f"calculator calls: {[item['outcome'] for item in executions]}",
        critical=True,
    )
    _check(
        checks,
        "calculator_value_5187",
        any(_contains_number(item["output"], 5187) for item in executions),
        "calculator output contains 5187",
        critical=True,
    )
    answer = _final_answer(result)
    links = _final_answer_links(result)
    linked = any(
        str(item["call"].get("id")) in links
        and _contains_number(links[str(item["call"].get("id"))], 5187)
        for item in executions
    )
    text_proof = _contains_number(answer, 5187)
    _check(
        checks,
        "final_answer_proves_calculator_result",
        linked or text_proof,
        "final_answer links the calculator result or contains the verified value",
        critical=False,
    )
    _step_structure_checks(checks, result)


def _q2(checks: list[dict[str, Any]], result: dict[str, Any]) -> None:
    _tool_call_link_checks(checks, result)
    executions = [
        item
        for item in _executions(result)
        if item["tool_name"] == "calculator" and item["outcome"] == "succeeded"
    ]
    first = [
        item
        for item in executions
        if _expression_matches(item, [{24.0, 18.0, 7.0}, {42.0, 7.0}], 294)
        and _contains_number(item["output"], 294)
    ]
    second = [
        item
        for item in executions
        if _expression_matches(item, [{144.0, 12.0}], 12) and _contains_number(item["output"], 12)
    ]
    _check(
        checks,
        "calculator_value_294",
        any(_contains_number(item["output"], 294) for item in executions),
        "calculator output contains 294",
        critical=True,
    )
    _check(
        checks,
        "calculator_value_12",
        any(_contains_number(item["output"], 12) for item in executions),
        "calculator output contains 12",
        critical=True,
    )
    _check(
        checks,
        "calculator_expression_294",
        bool(first),
        "a calculator expression contains the (24+18)*7 operands and evaluates to 294",
        critical=True,
    )
    _check(
        checks,
        "calculator_expression_12",
        bool(second),
        "a calculator expression contains the 144/12 operands and evaluates to 12",
        critical=True,
    )
    _check(
        checks,
        "two_calculator_calls",
        len(executions) >= 2,
        f"succeeded calculator calls: {len(executions)}",
        critical=True,
    )
    first_ids = {item["logical_id"] or item["step_id"] for item in first}
    second_ids = {item["logical_id"] or item["step_id"] for item in second}
    distinct = any(
        left is not None and right is not None and left != right
        for left in first_ids
        for right in second_ids
    )
    _check(
        checks,
        "calculator_calls_on_distinct_steps",
        distinct,
        f"294 step(s)={sorted(str(item) for item in first_ids)}, "
        f"12 step(s)={sorted(str(item) for item in second_ids)}",
        critical=True,
    )

    answer = _final_answer(result)
    links = _final_answer_links(result)
    linked_294 = any(
        str(item["call"].get("id")) in links
        and _contains_number(links[str(item["call"].get("id"))], 294)
        for item in first
    )
    linked_12 = any(
        str(item["call"].get("id")) in links
        and _contains_number(links[str(item["call"].get("id"))], 12)
        for item in second
    )
    answer_text = _normalize_expression(_answer_text(result))
    expression_294 = any(
        item["expression"] and _normalize_expression(item["expression"]) in answer_text
        for item in first
    )
    expression_12 = any(
        item["expression"] and _normalize_expression(item["expression"]) in answer_text
        for item in second
    )
    numbers_present = _contains_number(answer, 294) and _contains_number(answer, 12)
    proof = (linked_294 and linked_12) or (expression_294 and expression_12 and numbers_present)
    _check(
        checks,
        "final_answer_contains_294",
        _contains_number(answer, 294),
        "final_answer contains 294",
        critical=False,
    )
    _check(
        checks,
        "final_answer_contains_12",
        _contains_number(answer, 12),
        "final_answer contains 12",
        critical=False,
    )
    _check(
        checks,
        "final_answer_proves_calculations",
        proof,
        "final_answer links both calculator results or cites both expressions with values",
        critical=False,
    )

    steps = _latest_steps(result)
    _check(
        checks,
        "steps_at_least_two",
        len(steps) >= 2,
        f"latest plan has {len(steps)} step(s)",
        critical=False,
    )
    _step_structure_checks(checks, result, require_dependency=True)

    graph, _ids, _missing = _dependency_graph(steps)
    calculation_ids = {
        item["logical_id"] for item in first + second if item["logical_id"] is not None
    }
    summary_candidates = [
        step
        for step in steps
        if _logical_id(step) is not None
        and _logical_id(step) not in calculation_ids
        and calculation_ids
        and calculation_ids <= _ancestors(graph, _logical_id(step) or "")
    ]
    _check(
        checks,
        "summary_depends_on_both_calculations",
        bool(summary_candidates),
        "a summary step reaches both calculation steps through depends_on",
        critical=False,
    )
    calculation_step_ids = {
        str(item["step_id"]) for item in first + second if item["step_id"] is not None
    }
    calculation_ends = [
        _parse_time(step.get("completed_at"))
        for step in steps
        if str(step.get("id")) in calculation_step_ids
    ]
    summary_started = any(
        (started := _parse_time(step.get("started_at"))) is not None
        and calculation_ends
        and all(end is not None and started >= end for end in calculation_ends)
        for step in summary_candidates
    )
    _check(
        checks,
        "summary_started_after_calculations",
        summary_started,
        "summary step starts after both calculation steps complete",
        critical=False,
    )


def _q3(checks: list[dict[str, Any]], result: dict[str, Any]) -> None:
    _tool_call_link_checks(checks, result)
    executions = _executions(result)
    calculator = [
        item
        for item in executions
        if item["tool_name"] == "calculator" and item["outcome"] == "succeeded"
    ]
    time_outcomes = [
        item
        for item in executions
        if item["tool_name"] == "get_current_time" and item["outcome"] == "succeeded"
    ]
    _check(
        checks,
        "calculator_succeeded",
        bool(calculator),
        f"calculator calls: {[item['outcome'] for item in calculator]}",
        critical=True,
    )
    _check(
        checks,
        "calculator_value_8760",
        any(_contains_number(item["output"], 8760) for item in calculator),
        "calculator output contains 8760",
        critical=True,
    )
    _check(
        checks,
        "calculator_expression_8760",
        any(
            _expression_matches(item, [{365.0, 24.0}], 8760)
            and _contains_number(item["output"], 8760)
            for item in calculator
        ),
        "a calculator expression contains the 365*24 operands and evaluates to 8760",
        critical=True,
    )
    _check(
        checks,
        "time_tool_succeeded",
        bool(time_outcomes),
        f"get_current_time calls: {[item['outcome'] for item in time_outcomes]}",
        critical=True,
    )
    time_output = time_outcomes[0]["output"] if time_outcomes else {}
    time_output = time_output if isinstance(time_output, dict) else {}
    _check(
        checks,
        "time_timezone_asia_shanghai",
        time_output.get("timezone") == "Asia/Shanghai",
        f"timezone={time_output.get('timezone')!r}",
        critical=True,
    )
    _check(
        checks,
        "time_offset_plus_8",
        time_output.get("utc_offset_seconds") == 28800,
        f"utc_offset_seconds={time_output.get('utc_offset_seconds')!r}",
        critical=True,
    )
    iso = _parse_time(time_output.get("iso8601"))
    iso_offset = (
        iso.utcoffset().total_seconds() if iso is not None and iso.utcoffset() is not None else None
    )
    _check(
        checks,
        "time_iso8601_valid",
        iso is not None,
        f"iso8601={time_output.get('iso8601')!r}",
        critical=True,
    )
    _check(
        checks,
        "time_iso_offset_matches_timezone",
        iso_offset == 28800,
        f"iso8601 utc offset={iso_offset!r}",
        critical=True,
    )
    utc = _parse_time(time_output.get("utc_iso8601"))
    utc_offset = (
        utc.utcoffset().total_seconds() if utc is not None and utc.utcoffset() is not None else None
    )
    _check(
        checks,
        "time_utc_iso8601_valid",
        utc is not None and utc_offset == 0,
        f"utc_iso8601={time_output.get('utc_iso8601')!r}, offset={utc_offset!r}",
        critical=True,
    )
    difference = abs((iso - utc).total_seconds()) if iso is not None and utc is not None else None
    _check(
        checks,
        "time_iso_utc_same_instant",
        difference is not None and difference < 1,
        f"local_iso and utc_iso represent the same instant; delta={difference!r} seconds",
        critical=True,
    )

    answer = _final_answer(result)
    links = _final_answer_links(result)
    time_candidates = [
        str(time_output.get("timezone") or ""),
        str(time_output.get("iso8601") or ""),
        str(time_output.get("utc_iso8601") or ""),
        "+08:00",
    ]
    if iso is not None:
        time_candidates.append(iso.date().isoformat())
    answer_text = _answer_text(result)
    linked_calculator = any(
        str(item["call"].get("id")) in links
        and _contains_number(links[str(item["call"].get("id"))], 8760)
        for item in calculator
    )
    linked_time = any(
        str(item["call"].get("id")) in links
        and any(
            candidate and candidate in json.dumps(links[str(item["call"].get("id"))])
            for candidate in time_candidates
        )
        for item in time_outcomes
    )
    text_calculator = _contains_number(answer, 8760)
    text_time = any(candidate and candidate in answer_text for candidate in time_candidates)
    _check(
        checks,
        "final_answer_contains_8760",
        text_calculator,
        "final_answer contains 8760",
        critical=False,
    )
    _check(
        checks,
        "final_answer_mentions_time",
        text_time,
        "final_answer references Asia/Shanghai or the returned time",
        critical=False,
    )
    _check(
        checks,
        "final_answer_proves_both_tools",
        (linked_calculator and linked_time) or (text_calculator and text_time),
        "final_answer links both tool results or cites the calculation and time",
        critical=False,
    )
    _step_structure_checks(checks, result)


def _q6(checks: list[dict[str, Any]], result: dict[str, Any]) -> None:
    _check(
        checks,
        "assistant_matches_final_answer",
        bool(result.get("assistant_matches_final_answer")),
        f"assistant_matches_final_answer={result.get('assistant_matches_final_answer')!r}",
        critical=True,
    )


def evaluate_scenario(result: dict[str, Any]) -> dict[str, Any]:
    """Return the deterministic acceptance verdict for one scenario result."""
    scenario_id = str(result.get("scenario_id") or "").upper()
    checks: list[dict[str, Any]] = []
    if scenario_id == "Q6":
        _q6(checks, result)
    else:
        _common_checks(checks, result, require_final_answer=scenario_id in {"Q1", "Q2", "Q3"})
        if scenario_id == "Q1":
            _q1(checks, result)
        elif scenario_id == "Q2":
            _q2(checks, result)
        elif scenario_id == "Q3":
            _q3(checks, result)
        else:
            _step_structure_checks(checks, result)

    failed = [check for check in checks if not check["passed"]]
    critical_failed = [check for check in failed if check["critical"]]
    if critical_failed:
        verdict = "FAIL"
    elif failed:
        verdict = "PARTIAL"
    else:
        verdict = "PASS"
    return {
        "scenario_id": scenario_id,
        "verdict": verdict,
        "checks": checks,
        "failed_checks": [check["code"] for check in failed],
    }


__all__ = ["evaluate_scenario"]
