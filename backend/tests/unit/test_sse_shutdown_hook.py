"""SSE 停机信号钩子的安装/恢复单元验收（不发送真实信号）。"""

from __future__ import annotations

import signal
from typing import Any

import app.main as main_module
from app.services.sse import SSEConnectionManager


class _FakeUvicornServer:
    __module__ = "uvicorn.fake"

    def __init__(self) -> None:
        self.calls: list[int] = []

    def handle_exit(self, signum: int, frame: Any) -> None:
        self.calls.append(signum)


def test_install_and_restore_wraps_uvicorn_handle_exit(monkeypatch: Any) -> None:
    manager = SSEConnectionManager(max_connections_per_user=5, max_global_connections=1000)
    server = _FakeUvicornServer()
    previous = server.handle_exit
    recorded: list[tuple[int, Any]] = []

    def fake_getsignal(signum: int) -> Any:
        return previous if signum == signal.SIGTERM else None

    def fake_signal(signum: int, handler: Any) -> Any:
        recorded.append((signum, handler))
        return handler

    monkeypatch.setattr(main_module.signal, "getsignal", fake_getsignal)
    monkeypatch.setattr(main_module.signal, "signal", fake_signal)

    installed = main_module._install_sse_shutdown_signal_hook(manager)
    assert len(installed) == 1
    signum, handler = recorded[0]
    assert signum == signal.SIGTERM
    assert getattr(handler, "__sse_shutdown_hook__", False) is True

    handler(signal.SIGTERM, None)
    assert manager.shutting_down is True
    assert server.calls == [signal.SIGTERM]

    main_module._restore_signal_handlers(installed)
    assert recorded[-1] == (signal.SIGTERM, previous)


def test_non_uvicorn_handler_is_not_wrapped(monkeypatch: Any) -> None:
    manager = SSEConnectionManager(max_connections_per_user=5, max_global_connections=1000)

    def unrelated_handler(signum: int, frame: Any) -> None:
        return None

    def fake_getsignal(signum: int) -> Any:
        return unrelated_handler if signum == signal.SIGTERM else None

    installed_records: list[tuple[int, Any]] = []

    def fake_signal(signum: int, handler: Any) -> Any:
        installed_records.append((signum, handler))
        return handler

    monkeypatch.setattr(main_module.signal, "getsignal", fake_getsignal)
    monkeypatch.setattr(main_module.signal, "signal", fake_signal)

    installed = main_module._install_sse_shutdown_signal_hook(manager)
    assert installed == []
    assert installed_records == []
    assert manager.shutting_down is False
