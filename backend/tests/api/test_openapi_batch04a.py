"""OpenAPI 契约验收：新增路由、JWT、响应 Schema 与内部字段隔离。"""

from __future__ import annotations

from typing import Any

from httpx import AsyncClient

NEW_PATHS = (
    "/api/v1/tasks/{task_id}/runs",
    "/api/v1/runs/{run_id}",
    "/api/v1/runs/{run_id}/steps",
    "/api/v1/runs/{run_id}/tool-calls",
    "/api/v1/runs/{run_id}/tool-results",
    "/api/v1/approvals",
    "/api/v1/approvals/{approval_id}",
    "/api/v1/approvals/{approval_id}/approve",
    "/api/v1/approvals/{approval_id}/reject",
)


async def test_openapi_registers_new_apis_with_jwt_and_schemas(client: AsyncClient) -> None:
    response = await client.get("/openapi.json")
    assert response.status_code == 200
    spec: dict[str, Any] = response.json()
    paths = spec["paths"]
    for path in NEW_PATHS:
        assert path in paths, path
        for operation in paths[path].values():
            assert operation["summary"]
            assert operation.get("security"), path

    schemas = spec["components"]["schemas"]
    run_detail = schemas["RunDetail"]["properties"]
    assert set(run_detail) == {
        "id",
        "task_id",
        "run_number",
        "status",
        "retry_count",
        "replan_count",
        "token_usage",
        "started_at",
        "completed_at",
        "tool_history_status",
    }
    assert "execution_owner" not in run_detail
    assert "lease_generation" not in run_detail
    tool_call = schemas["ToolCallOut"]["properties"]
    assert "request_hash" not in tool_call
    assert "idempotency_key" not in tool_call
    assert "input" in tool_call
    approval = schemas["ApprovalListItem"]["properties"]
    assert "request_hash" not in approval
    assert "user_id" not in approval
    decision = schemas["ApprovalDecisionOut"]["properties"]
    assert set(decision) == {"id", "status", "decided_at"}

    # 既有 API 契约仍然注册。
    assert "/api/v1/tasks" in paths
    assert "/api/v1/tasks/{task_id}" in paths
    assert "/api/v1/conversations/{conversation_id}/messages" in paths
    for path in ("/api/v1/tasks/{task_id}", "/api/v1/conversations/{conversation_id}"):
        assert "delete" in paths[path]
        assert paths[path]["delete"].get("security")
    assert "/api/v1/auth/login" in paths


async def test_openapi_pagination_and_approval_constraints(client: AsyncClient) -> None:
    spec = (await client.get("/openapi.json")).json()
    run_params = spec["paths"]["/api/v1/tasks/{task_id}/runs"]["get"]["parameters"]
    by_name = {item["name"]: item for item in run_params}
    assert by_name["page"]["schema"]["minimum"] == 1
    assert by_name["page_size"]["schema"]["maximum"] == 100
    approval_params = spec["paths"]["/api/v1/approvals"]["get"]["parameters"]
    status_param = next(item for item in approval_params if item["name"] == "status")
    assert status_param["schema"]["default"] == "pending"
    approve_body = spec["paths"]["/api/v1/approvals/{approval_id}/approve"]["post"]["requestBody"][
        "content"
    ]["application/json"]["schema"]
    refs = [item["$ref"] for item in approve_body.get("anyOf", []) if "$ref" in item]
    assert any(ref.endswith("/ApprovalDecisionRequest") for ref in refs)
