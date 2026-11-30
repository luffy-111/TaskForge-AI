"""Local controlled OpenAI-compatible service for acceptance tests.

It never talks to Qwen. It exists to exercise the real QwenProvider, Adapter,
RunBudgetGuard, acceptance wrapper and AuditedTransport with real sockets.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from app.agent.semantic_verifier import SEMANTIC_VERIFIER_MARKER

MODEL = "qwen3.7-plus"
PLAN_CONTENT = json.dumps(
    {
        "steps": [
            {
                "id": "calc",
                "name": "计算",
                "description": "使用 calculator 计算 (128*36)+579",
                "tool_name": "calculator",
                "tool_args": {"expression": "(128*36)+579"},
                "depends_on": [],
                "completion_criteria": ["返回 5187"],
            }
        ],
        "acceptance_criteria": ["最终结果为 5187"],
    },
    ensure_ascii=False,
)


def _verifier_content(body: dict[str, Any]) -> str:
    messages = body.get("messages", [])
    user = next(
        (message.get("content") for message in reversed(messages) if message.get("role") == "user"),
        None,
    )
    if not isinstance(user, str) or "{" not in user:
        raise AssertionError("verifier request has no JSON prompt")
    payload = json.loads(user[user.index("{") :])
    data = payload["evidence_catalog_data"]
    current = data["current_steps"]
    if not current:
        raise AssertionError("verifier request has no current step")
    evidence = [{"kind": "step", "id": current[0]["id"]}]
    succeeded = [
        result for result in data.get("tool_results", []) if result.get("outcome") == "succeeded"
    ]
    if not succeeded:
        raise AssertionError("verifier request has no successful tool result")
    evidence.append({"kind": "tool_result", "id": succeeded[0]["id"]})
    return json.dumps(
        {
            "status": "target_achieved",
            "summary": "本地受控服务：持久化证据满足验收标准。",
            "unmet_criteria": [],
            "failure_reason": None,
            "evidence": evidence,
            "replannable": False,
            "answer_basis": ["calculator 的持久化结果满足验收标准。"],
        },
        ensure_ascii=False,
    )


@dataclass
class LocalQwenServer:
    """A real HTTP server with an independent request counter."""

    fail_first: int = 0
    fail_status: int = 429
    missing_usage_for: str = ""
    usage: dict[str, int] = field(
        default_factory=lambda: {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}
    )
    requests: list[dict[str, Any]] = field(default_factory=list)
    _server: ThreadingHTTPServer | None = None
    _thread: threading.Thread | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _failures_left: int = 0

    def start(self) -> str:
        self._failures_left = self.fail_first
        server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler_class())
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, daemon=True)
        self._thread.start()
        return f"http://127.0.0.1:{server.server_port}"

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=3)

    @property
    def request_count(self) -> int:
        with self._lock:
            return len(self.requests)

    def _handler_class(self) -> type[BaseHTTPRequestHandler]:
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - stdlib handler name
                length = int(self.headers.get("content-length", "0"))
                raw = self.rfile.read(length)
                body = json.loads(raw)
                with owner._lock:
                    verifier = any(
                        isinstance(message.get("content"), str)
                        and SEMANTIC_VERIFIER_MARKER in message["content"]
                        for message in body.get("messages", [])
                    )
                    owner.requests.append(
                        {
                            "model": body.get("model"),
                            "verifier": verifier,
                        }
                    )
                    failure = owner._failures_left > 0
                    if failure:
                        owner._failures_left -= 1
                if failure:
                    payload: dict[str, Any] = {"error": {"message": "temporary"}}
                    self._send(owner.fail_status, payload)
                    return
                content = _verifier_content(body) if verifier else PLAN_CONTENT
                payload = {
                    "id": "local-chatcmpl",
                    "model": body.get("model", MODEL),
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": content},
                            "finish_reason": "stop",
                        }
                    ],
                }
                if owner.missing_usage_for != ("verifier" if verifier else "planner"):
                    payload["usage"] = dict(owner.usage)
                self._send(200, payload)

            def _send(self, status: int, payload: dict[str, Any]) -> None:
                encoded = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, _format: str, *_args: object) -> None:
                return None

        return Handler


__all__ = ["LocalQwenServer", "MODEL", "PLAN_CONTENT"]
