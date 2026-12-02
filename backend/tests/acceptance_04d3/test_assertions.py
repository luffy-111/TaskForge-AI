"""Deterministic tests for 04-D-3 semantic acceptance assertions (no network)."""

from __future__ import annotations

import json
from typing import Any

from scripts.acceptance_04d3.assertions import evaluate_scenario
from scripts.acceptance_04d3.run_real import _all_completed


def _result(
    scenario_id: str,
    *,
    steps: list[dict[str, Any]],
    calls: list[dict[str, Any]],
    results: list[dict[str, Any]],
    final_answer: Any,
    task_status: str = "completed",
    run_status: str = "completed",
    total_tokens: int = 150,
) -> dict[str, Any]:
    task = {
        "id": "task-1",
        "status": task_status,
        "final_answer": final_answer,
    }
    run = {
        "id": "run-1",
        "status": run_status,
        "replan_count": 0,
        "token_usage": {
            "prompt_tokens": 100,
            "completion_tokens": 50,
            "total_tokens": total_tokens,
        },
    }
    return {
        "scenario_id": scenario_id,
        "task_id": "task-1",
        "status": task_status,
        "final_answer": final_answer,
        "task": task,
        "run": run,
        "steps": steps,
        "tool_calls": calls,
        "tool_results": results,
        "database": {
            "task": task,
            "run": run,
            "steps": steps,
            "tool_calls": calls,
            "tool_results": results,
        },
    }


def _step(
    logical_id: str,
    index: int,
    *,
    status: str = "completed",
    depends_on: list[str] | None = None,
    tool_name: str | None = None,
    tool_args: dict[str, Any] | None = None,
    start: str = "2026-12-01T00:00:00+00:00",
    end: str = "2026-12-01T00:00:01+00:00",
) -> dict[str, Any]:
    return {
        "id": f"step-{logical_id}",
        "logical_id": logical_id,
        "plan_version": 1,
        "step_index": index,
        "status": status,
        "tool_name": tool_name,
        "tool_args": tool_args if tool_args is not None else {},
        "depends_on_logical": depends_on or [],
        "started_at": start,
        "completed_at": end,
    }


def _call(
    call_id: str,
    tool_name: str,
    step_id: str,
    *,
    expression: str | None = None,
) -> dict[str, Any]:
    call: dict[str, Any] = {
        "id": call_id,
        "tool_name": tool_name,
        "status": "completed",
        "step_id": step_id,
    }
    if expression is not None:
        call["input_params"] = {"expression": expression}
    return call


def _tool_result(call_id: str, output: dict[str, Any]) -> dict[str, Any]:
    return {"tool_call_id": call_id, "outcome": "succeeded", "output_data": output}


def _q2_result(*, summary_depends: bool = True) -> dict[str, Any]:
    steps = [
        _step(
            "calc1",
            0,
            tool_name="calculator",
            tool_args={"expression": "(24+18)*7"},
            end="2026-12-01T00:00:01+00:00",
        ),
        _step(
            "calc2",
            1,
            tool_name="calculator",
            tool_args={"expression": "144/12"},
            end="2026-12-01T00:00:02+00:00",
        ),
        _step(
            "summary",
            2,
            depends_on=["calc1", "calc2"] if summary_depends else [],
            start="2026-12-01T00:00:02+00:00",
            end="2026-12-01T00:00:03+00:00",
        ),
    ]
    calls = [
        _call("c1", "calculator", "step-calc1", expression="(24+18)*7"),
        _call("c2", "calculator", "step-calc2", expression="144/12"),
    ]
    results = [
        _tool_result("c1", {"value": 294, "display": "294", "expression": "(24+18)*7"}),
        _tool_result("c2", {"value": 12, "display": "12", "expression": "144/12"}),
    ]
    answer = json.dumps(
        {
            "completed_steps": [
                {"output": {"tool_call_id": "c1", "data": {"value": 294}}},
                {"output": {"tool_call_id": "c2", "data": {"value": 12}}},
            ],
            "summary": "294 and 12",
        }
    )
    return _result("Q2", steps=steps, calls=calls, results=results, final_answer=answer)


def _q3_result(*, include_time: bool = True) -> dict[str, Any]:
    calls = [_call("c1", "calculator", "step-calc", expression="365*24")]
    results = [_tool_result("c1", {"value": 8760, "display": "8760", "expression": "365*24"})]
    time_output = {
        "timezone": "Asia/Shanghai",
        "iso8601": "2026-12-01T10:30:00+08:00",
        "utc_iso8601": "2026-12-01T02:30:00+00:00",
        "utc_offset_seconds": 28800,
    }
    if include_time:
        calls.append(_call("c2", "get_current_time", "step-time"))
        results.append(_tool_result("c2", time_output))
    steps = [
        _step(
            "calc",
            0,
            tool_name="calculator",
            tool_args={"expression": "365*24"},
            end="2026-12-01T00:00:01+00:00",
        ),
        _step(
            "time",
            1,
            tool_name="get_current_time",
            tool_args={"timezone": "Asia/Shanghai"},
            start="2026-12-01T00:00:01+00:00",
            end="2026-12-01T00:00:02+00:00",
        ),
    ]
    summary = "8760"
    if include_time:
        summary += " at Asia/Shanghai 2026-12-01T10:30:00+08:00"
    answer = json.dumps(
        {
            "summary": summary,
            "tool_results": [
                {"tool_call_id": "c1", "data": {"value": 8760}},
                {"tool_call_id": "c2", "data": time_output},
            ],
        }
    )
    return _result("Q3", steps=steps, calls=calls, results=results, final_answer=answer)


def _q1_result(*, value: int = 5187) -> dict[str, Any]:
    steps = [_step("calc", 0, tool_name="calculator")]
    calls = [_call("c1", "calculator", "step-calc", expression="(128*36)+579")]
    results = [
        _tool_result(
            "c1",
            {
                "value": value,
                "display": str(value),
                "expression": "(128*36)+579",
            },
        )
    ]
    answer = json.dumps({"summary": f"the result is {value}"})
    return _result("Q1", steps=steps, calls=calls, results=results, final_answer=answer)


def test_q1_passes_with_calculator_result() -> None:
    verdict = evaluate_scenario(_q1_result())
    assert verdict["verdict"] == "PASS"


def test_q1_fails_with_wrong_result() -> None:
    verdict = evaluate_scenario(_q1_result(value=123))
    assert verdict["verdict"] == "FAIL"
    assert "calculator_value_5187" in verdict["failed_checks"]


def test_q2_passes_with_two_calculations_and_dependency() -> None:
    verdict = evaluate_scenario(_q2_result())
    assert verdict["verdict"] == "PASS"


def test_q2_partial_when_multi_step_dependency_is_missing() -> None:
    verdict = evaluate_scenario(_q2_result(summary_depends=False))
    assert verdict["verdict"] == "PARTIAL"
    assert "dependency_edges_present" in verdict["failed_checks"]


def test_q2_fails_when_expected_value_is_missing() -> None:
    result = _q2_result()
    result["database"]["tool_results"] = [_tool_result("c1", {"value": 294})]
    result["tool_results"] = result["database"]["tool_results"]
    verdict = evaluate_scenario(result)
    assert verdict["verdict"] == "FAIL"
    assert "calculator_value_12" in verdict["failed_checks"]


def test_q3_passes_with_two_tools_and_time_reference() -> None:
    verdict = evaluate_scenario(_q3_result())
    assert verdict["verdict"] == "PASS"


def test_q3_partial_when_final_answer_omits_time() -> None:
    result = _q3_result()
    result["database"]["task"]["final_answer"] = json.dumps({"summary": "8760"})
    result["task"]["final_answer"] = result["database"]["task"]["final_answer"]
    verdict = evaluate_scenario(result)
    assert verdict["verdict"] == "PARTIAL"
    assert "final_answer_mentions_time" in verdict["failed_checks"]


def test_q3_fails_without_time_tool() -> None:
    verdict = evaluate_scenario(_q3_result(include_time=False))
    assert verdict["verdict"] == "FAIL"
    assert "time_tool_succeeded" in verdict["failed_checks"]


def test_failed_run_fails_acceptance() -> None:
    result = _q1_result()
    result["database"]["run"]["status"] = "failed"
    result["run"]["status"] = "failed"
    verdict = evaluate_scenario(result)
    assert verdict["verdict"] == "FAIL"
    assert "run_completed" in verdict["failed_checks"]


def test_token_usage_total_must_match_parts() -> None:
    result = _q1_result()
    result["database"]["run"]["token_usage"]["total_tokens"] = 999
    result["run"]["token_usage"]["total_tokens"] = 999
    verdict = evaluate_scenario(result)
    assert verdict["verdict"] == "FAIL"
    assert "token_usage_parts_match_total" in verdict["failed_checks"]


def test_q2_partial_when_summary_depends_only_on_one_calculation() -> None:
    result = _q2_result()
    for step in result["database"]["steps"]:
        if step["logical_id"] == "summary":
            step["depends_on_logical"] = ["calc1"]
    verdict = evaluate_scenario(result)
    assert verdict["verdict"] == "PARTIAL"
    assert "summary_depends_on_both_calculations" in verdict["failed_checks"]


def test_q2_fails_when_294_comes_from_wrong_expression() -> None:
    result = _q2_result()
    for call in result["database"]["tool_calls"]:
        if call["id"] == "c1":
            call["input_params"]["expression"] = "100+194"
    for item in result["database"]["tool_results"]:
        if item["tool_call_id"] == "c1":
            item["output_data"]["expression"] = "100+194"
    verdict = evaluate_scenario(result)
    assert verdict["verdict"] == "FAIL"
    assert "calculator_expression_294" in verdict["failed_checks"]


def test_q2_fails_when_calculator_call_links_to_wrong_step() -> None:
    result = _q2_result()
    for call in result["database"]["tool_calls"]:
        if call["id"] == "c1":
            call["step_id"] = "step-summary"
    verdict = evaluate_scenario(result)
    assert verdict["verdict"] == "FAIL"
    assert "tool_calls_linked_to_steps" in verdict["failed_checks"]


def test_q2_fails_when_both_calculations_share_one_step() -> None:
    result = _q2_result()
    for call in result["database"]["tool_calls"]:
        if call["id"] == "c2":
            call["step_id"] = "step-calc1"
    verdict = evaluate_scenario(result)
    assert verdict["verdict"] == "FAIL"
    assert "calculator_calls_on_distinct_steps" in verdict["failed_checks"]


def test_q2_fails_when_calculator_calls_are_linked_to_swapped_steps() -> None:
    result = _q2_result()
    for call in result["database"]["tool_calls"]:
        if call["id"] == "c1":
            call["step_id"] = "step-calc2"
        elif call["id"] == "c2":
            call["step_id"] = "step-calc1"
    verdict = evaluate_scenario(result)
    assert verdict["verdict"] == "FAIL"
    assert "tool_calls_linked_to_steps" in verdict["failed_checks"]


def test_q2_fails_when_expected_number_only_appears_in_wrong_tool_result() -> None:
    result = _q2_result()
    for step in result["database"]["steps"]:
        if step["logical_id"] == "calc1":
            step["tool_args"] = {"expression": "(24+18)*7"}
    # Keep the calculator expression valid but wrong its persisted value, then
    # place the "correct" number in an unrelated tool result.
    for item in result["database"]["tool_results"]:
        if item["tool_call_id"] == "c1":
            item["output_data"]["value"] = 295
            item["output_data"]["display"] = "295"
    steps = result["database"]["steps"]
    steps.append(
        _step(
            "time",
            3,
            tool_name="get_current_time",
            tool_args={"timezone": "Asia/Shanghai"},
            start="2026-12-01T00:00:03+00:00",
            end="2026-12-01T00:00:04+00:00",
        )
    )
    result["database"]["tool_calls"].append(_call("c3", "get_current_time", "step-time"))
    result["database"]["tool_results"].append(_tool_result("c3", {"value": 294}))
    result["steps"] = steps
    result["tool_calls"] = result["database"]["tool_calls"]
    result["tool_results"] = result["database"]["tool_results"]
    verdict = evaluate_scenario(result)
    assert verdict["verdict"] == "FAIL"
    assert "calculator_value_294" in verdict["failed_checks"]
    assert "calculator_expression_294" in verdict["failed_checks"]


def test_q2_partial_when_final_answer_only_contains_numbers() -> None:
    result = _q2_result()
    answer = json.dumps({"summary": "294 12"})
    result["database"]["task"]["final_answer"] = answer
    result["task"]["final_answer"] = answer
    verdict = evaluate_scenario(result)
    assert verdict["verdict"] == "PARTIAL"
    assert "final_answer_proves_calculations" in verdict["failed_checks"]


def test_q2_partial_when_summary_starts_before_calculations() -> None:
    result = _q2_result()
    for step in result["database"]["steps"]:
        if step["logical_id"] == "summary":
            step["started_at"] = "2026-12-01T00:00:00+00:00"
    verdict = evaluate_scenario(result)
    assert verdict["verdict"] == "PARTIAL"
    assert "summary_started_after_calculations" in verdict["failed_checks"]


def test_q2_fails_when_task_completed_without_tool_evidence() -> None:
    result = _q2_result()
    result["database"]["tool_calls"] = []
    result["database"]["tool_results"] = []
    result["tool_calls"] = []
    result["tool_results"] = []
    verdict = evaluate_scenario(result)
    assert verdict["verdict"] == "FAIL"
    assert "calculator_value_294" in verdict["failed_checks"]


def test_q3_fails_when_time_offset_is_wrong() -> None:
    result = _q3_result()
    time_output = result["database"]["tool_results"][1]["output_data"]
    time_output["iso8601"] = "2026-12-01T10:30:00+09:00"
    time_output["utc_iso8601"] = "2026-12-01T01:30:00+00:00"
    time_output["utc_offset_seconds"] = 32400
    verdict = evaluate_scenario(result)
    assert verdict["verdict"] == "FAIL"
    assert "time_offset_plus_8" in verdict["failed_checks"]
    assert "time_iso_offset_matches_timezone" in verdict["failed_checks"]


def test_q3_fails_when_calculator_expression_is_wrong() -> None:
    result = _q3_result()
    result["database"]["tool_calls"][0]["input_params"]["expression"] = "1+8759"
    result["database"]["tool_results"][0]["output_data"]["expression"] = "1+8759"
    verdict = evaluate_scenario(result)
    assert verdict["verdict"] == "FAIL"
    assert "calculator_expression_8760" in verdict["failed_checks"]


def test_all_completed_requires_acceptance_pass() -> None:
    q1 = {"scenario_id": "Q1", "status": "completed", "acceptance": {"verdict": "PASS"}}
    q2 = {"scenario_id": "Q2", "status": "completed", "acceptance": {"verdict": "PASS"}}
    q3 = {"scenario_id": "Q3", "status": "completed", "acceptance": {"verdict": "PASS"}}
    q6 = {"scenario_id": "Q6", "status": "PASS"}
    assert _all_completed([q1, q2, q3, q6], ["Q1", "Q2", "Q3"])
    q2["acceptance"]["verdict"] = "PARTIAL"
    assert not _all_completed([q1, q2, q3, q6], ["Q1", "Q2", "Q3"])


def test_all_completed_q2_q3_does_not_require_q6() -> None:
    q2 = {"scenario_id": "Q2", "status": "completed", "acceptance": {"verdict": "PASS"}}
    q3 = {"scenario_id": "Q3", "status": "completed", "acceptance": {"verdict": "PASS"}}
    assert _all_completed([q2, q3], ["Q2", "Q3"])


def test_all_completed_rejects_partial_q6_when_present() -> None:
    q3 = {"scenario_id": "Q3", "status": "completed", "acceptance": {"verdict": "PASS"}}
    q6 = {"scenario_id": "Q6", "status": "PARTIAL"}
    assert not _all_completed([q3, q6], ["Q3"])
