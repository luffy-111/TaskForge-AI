"""Tests for REV-P2-04 trusted reverse-proxy header governance and rate-limit isolation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import Request
from starlette.types import Receive, Scope, Send

from app.core.config import SecurityConfigurationError, Settings
from app.core.proxy_headers import TrustedProxyHeadersMiddleware, parse_trusted_proxy_networks
from app.main import create_app
from app.ratelimit.decision import RateLimitDecision
from app.ratelimit.middleware import IPRateLimitMiddleware
from app.ratelimit.policies import Policy
from app.ratelimit.service import RateLimitService

STRONG_SECRET = "proxy-test-secret-0123456789abcdef0123456789abcdef"
STRONG_DB = "postgresql+asyncpg://app:strong-password-123@postgres:5432/taskforge"
STRONG_REDIS = "proxy-redis-password-0123456789abcdef"


def _prod(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "_env_file": None,
        "environment": "production",
        "jwt_secret_key": STRONG_SECRET,
        "database_url": STRONG_DB,
        "redis_password": STRONG_REDIS,
        "cors_origins": "",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


class _InMemoryRateLimitBackend:
    def __init__(self) -> None:
        self.counts: dict[tuple[str, str], int] = {}

    async def evaluate(self, policy: Policy, subject: str) -> RateLimitDecision:
        key = (policy.name, subject)
        current = self.counts.get(key, 0)
        allowed = current < policy.limit
        if allowed:
            current += 1
            self.counts[key] = current
        return RateLimitDecision(
            allowed=allowed,
            limit=policy.limit,
            remaining=max(0, policy.limit - current),
            reset_at_ms=1_800_000_000_000,
            retry_after_ms=0 if allowed else 60_000,
            policy_name=policy.name,
        )

    async def close(self) -> None:
        return None


async def _run_proxy_middleware(
    *,
    trusted: str,
    peer_ip: str,
    headers: list[tuple[bytes, bytes]],
    scheme: str = "http",
) -> tuple[tuple[str, int], str]:
    captured: dict[str, Any] = {}

    async def _inner(scope: Scope, receive: Receive, send: Send) -> None:
        captured["client"] = scope["client"]
        captured["scheme"] = scope["scheme"]

    mw = TrustedProxyHeadersMiddleware(
        _inner,
        trusted_networks=parse_trusted_proxy_networks(trusted),
    )
    scope: Scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/v1/health",
        "scheme": scheme,
        "client": (peer_ip, 54321),
        "headers": headers,
    }

    async def _receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def _send(_message: dict[str, Any]) -> None:
        return None

    await mw(scope, _receive, _send)
    return captured["client"], captured["scheme"]


# ---- Settings validation ---------------------------------------------------


@pytest.mark.parametrize(
    "bad_allow",
    [
        "*",
        "172.28.240.10,*",
        "0.0.0.0/0",
        "::/0",
        "172.20.0.0/16",
        "10.0.0.0/8",
        "2001:db8::/32",
        "not-an-ip",
        "172.28.240.10, ",
        "172.28.240.10 172.28.240.11",
    ],
)
def test_proxy_headers_rejects_wildcard_broad_and_invalid_allowlist(bad_allow: str) -> None:
    for enabled in (True, False):
        settings = _prod(proxy_headers_enabled=enabled, forwarded_allow_ips=bad_allow)
        with pytest.raises(SecurityConfigurationError, match="TASKFORGE_FORWARDED_ALLOW_IPS"):
            settings.validate_security()


def test_proxy_headers_enabled_requires_non_empty_allowlist() -> None:
    settings = _prod(proxy_headers_enabled=True, forwarded_allow_ips="")
    with pytest.raises(SecurityConfigurationError, match="TASKFORGE_FORWARDED_ALLOW_IPS"):
        settings.validate_security()


def test_proxy_headers_default_disabled_and_valid_narrow_allowlist_passes() -> None:
    default_prod = _prod()
    assert default_prod.proxy_headers_enabled is False
    default_prod.validate_security()

    single_ip = _prod(proxy_headers_enabled=True, forwarded_allow_ips="172.28.240.10")
    single_ip.validate_security()

    narrow_cidr = _prod(proxy_headers_enabled=True, forwarded_allow_ips="172.28.240.0/24")
    narrow_cidr.validate_security()


# ---- Middleware resolution & anti-spoofing ---------------------------------


async def test_trusted_peer_resolves_xff_and_xfp() -> None:
    client, scheme = await _run_proxy_middleware(
        trusted="172.28.240.10",
        peer_ip="172.28.240.10",
        headers=[
            (b"x-forwarded-for", b"203.0.113.42"),
            (b"x-forwarded-proto", b"https"),
        ],
    )
    assert client == ("203.0.113.42", 54321)
    assert scheme == "https"


async def test_untrusted_peer_cannot_spoof_xff_or_xfp() -> None:
    # Simulates an untrusted container (172.28.240.99 != Edge 172.28.240.10)
    client, scheme = await _run_proxy_middleware(
        trusted="172.28.240.10",
        peer_ip="172.28.240.99",
        headers=[
            (b"x-forwarded-for", b"198.51.100.7"),
            (b"x-forwarded-proto", b"https"),
        ],
        scheme="http",
    )
    assert client == ("172.28.240.99", 54321)
    assert scheme == "http"


async def test_multi_value_and_malformed_xff_handling() -> None:
    # Rightmost untrusted IP wins even if earlier forged values exist
    client, _ = await _run_proxy_middleware(
        trusted="172.28.240.10,10.66.0.1",
        peer_ip="172.28.240.10",
        headers=[
            (b"x-forwarded-for", b"1.2.3.4, 203.0.113.55, 10.66.0.1"),
        ],
    )
    assert client == ("203.0.113.55", 54321)

    # Malformed rightmost entry fails closed (retains direct peer IP)
    client_bad, scheme_bad = await _run_proxy_middleware(
        trusted="172.28.240.10",
        peer_ip="172.28.240.10",
        headers=[
            (b"x-forwarded-for", b"203.0.113.55, garbage-not-ip"),
            (b"x-forwarded-proto", b"javascript"),
        ],
        scheme="http",
    )
    assert client_bad == ("172.28.240.10", 54321)
    assert scheme_bad == "http"


# ---- Rate-limit integration with TrustedProxyHeadersMiddleware -------------


async def test_rate_limit_isolates_real_client_ips_and_blocks_forged_headers() -> None:
    settings = _prod(
        proxy_headers_enabled=True,
        forwarded_allow_ips="172.28.240.10",
        rate_limit_login_per_minute=2,
    )
    backend = _InMemoryRateLimitBackend()
    rl_service = RateLimitService(settings, backend=backend)

    async def _ok_app(scope: Scope, receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    rl_mw = IPRateLimitMiddleware(_ok_app, settings=settings)
    proxy_mw = TrustedProxyHeadersMiddleware(
        rl_mw,
        trusted_networks=parse_trusted_proxy_networks("172.28.240.10"),
    )

    class _FakeState:
        rate_limit = rl_service

    class _FakeApp:
        state = _FakeState()

    async def _call(peer: str, xff: bytes | None) -> int:
        status_holder: list[int] = []
        hdrs = [(b"x-forwarded-for", xff)] if xff is not None else []
        scope: Scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/auth/login",
            "scheme": "https",
            "client": (peer, 12345),
            "headers": hdrs,
            "app": _FakeApp(),
        }

        async def _recv() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def _send(msg: dict[str, Any]) -> None:
            if msg["type"] == "http.response.start":
                status_holder.append(int(msg["status"]))

        await proxy_mw(scope, _recv, _send)
        return status_holder[0]

    # 1. Real IP A hits limit after 2 requests even if forged prefix rotates each time
    assert await _call("172.28.240.10", b"10.0.0.1, 203.0.113.10") == 200
    assert await _call("172.28.240.10", b"10.0.0.2, 203.0.113.10") == 200
    assert await _call("172.28.240.10", b"10.0.0.3, 203.0.113.10") == 429

    # 2. Distinct real IP B behind the SAME Edge proxy is NOT affected by IP A's bucket
    assert await _call("172.28.240.10", b"198.51.100.20") == 200

    # 3. Untrusted container peer rotating forged XFF still shares its own peer bucket
    assert await _call("172.28.240.99", b"203.0.113.101") == 200
    assert await _call("172.28.240.99", b"203.0.113.102") == 200
    assert await _call("172.28.240.99", b"203.0.113.103") == 429


async def test_create_app_wires_proxy_headers_only_when_enabled() -> None:
    app_disabled = create_app(_prod(proxy_headers_enabled=False))
    assert not any(m.cls is TrustedProxyHeadersMiddleware for m in app_disabled.user_middleware)

    app_enabled_v4 = create_app(
        _prod(proxy_headers_enabled=True, forwarded_allow_ips="172.28.240.10")
    )
    assert app_enabled_v4.user_middleware[0].cls is TrustedProxyHeadersMiddleware
    transport = httpx.ASGITransport(app=app_enabled_v4)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        res = await client.get("/health/live")
        assert res.status_code == 200

    app_enabled_v6 = create_app(
        _prod(proxy_headers_enabled=True, forwarded_allow_ips="2001:db8:1::/64")
    )
    assert app_enabled_v6.user_middleware[0].cls is TrustedProxyHeadersMiddleware


@pytest.mark.parametrize(
    "enabled,bad_allow",
    [
        (True, "*"),
        (True, "not-an-ip"),
        (True, "172.20.0.0/16"),
        (True, "2001:db8::/32"),
        (True, ""),
        (True, "   "),
        (False, "*"),
        (False, "not-an-ip"),
        (False, "10.0.0.0/8"),
    ],
)
def test_create_app_raises_security_configuration_error_on_invalid_proxy_config(
    enabled: bool,
    bad_allow: str,
) -> None:
    settings = _prod(proxy_headers_enabled=enabled, forwarded_allow_ips=bad_allow)
    with pytest.raises(SecurityConfigurationError, match="TASKFORGE_FORWARDED_ALLOW_IPS"):
        create_app(settings)


async def test_full_asgi_app_proxy_headers_and_ip_rate_limit_end_to_end() -> None:
    """Exercise real create_app() + TrustedProxyHeadersMiddleware + IPRateLimitMiddleware."""
    settings = _prod(
        proxy_headers_enabled=True,
        forwarded_allow_ips="172.28.240.10,10.66.0.1",
        rate_limit_enabled=True,
        rate_limit_login_per_minute=2,
        rate_limit_ip_general_per_minute=100,
    )
    from app.api.deps import get_db

    app = create_app(settings)
    backend = _InMemoryRateLimitBackend()
    app.state.settings = settings
    app.state.rate_limit = RateLimitService(settings, backend=backend)

    async def _noop_db() -> object:
        return object()

    app.dependency_overrides[get_db] = _noop_db

    seen: list[tuple[str | None, str]] = []

    @app.post("/api/v1/auth/_proxy_probe")
    async def _probe(request: Request) -> dict[str, str | None]:
        host = request.client.host if request.client else None
        seen.append((host, request.url.scheme))
        return {"client": host, "scheme": request.url.scheme}

    # 1. Trusted proxy forwards real IP & HTTPS scheme (including multi-hop trusted proxy)
    trusted_transport = httpx.ASGITransport(app=app, client=("172.28.240.10", 40000))
    async with httpx.AsyncClient(transport=trusted_transport, base_url="http://testserver") as c:
        r1 = await c.post(
            "/api/v1/auth/_proxy_probe",
            headers={
                "X-Forwarded-For": "198.51.100.7, 203.0.113.50, 10.66.0.1",
                "X-Forwarded-Proto": "https",
            },
        )
        assert r1.status_code == 200
        assert r1.json() == {"client": "203.0.113.50", "scheme": "https"}

    # 2. Untrusted peer spoofing XFF & XFP is ignored (client stays peer IP, scheme stays http)
    untrusted_transport = httpx.ASGITransport(app=app, client=("172.28.240.99", 40001))
    async with httpx.AsyncClient(transport=untrusted_transport, base_url="http://testserver") as c:
        r2 = await c.post(
            "/api/v1/auth/_proxy_probe",
            headers={
                "X-Forwarded-For": "198.51.100.250",
                "X-Forwarded-Proto": "https",
            },
        )
        assert r2.status_code == 200
        assert r2.json() == {"client": "172.28.240.99", "scheme": "http"}

    # 3. IPRateLimitMiddleware on real /api/v1/auth/login route:
    #    - Same real IP behind trusted Edge cannot bypass limit by rotating forged XFF prefix
    #    - Different real IP behind same trusted Edge gets its own independent bucket
    async with httpx.AsyncClient(transport=trusted_transport, base_url="http://testserver") as c:
        for forged_prefix in ("10.0.0.1", "10.0.0.2"):
            res = await c.post(
                "/api/v1/auth/login",
                json={"email": "not-an-email"},
                headers={"X-Forwarded-For": f"{forged_prefix}, 203.0.113.77"},
            )
            assert res.status_code == 422  # passed IP rate limit, hit schema validation
        blocked = await c.post(
            "/api/v1/auth/login",
            json={"email": "not-an-email"},
            headers={"X-Forwarded-For": "10.0.0.3, 203.0.113.77"},
        )
        assert blocked.status_code == 429

        other_ip = await c.post(
            "/api/v1/auth/login",
            json={"email": "not-an-email"},
            headers={"X-Forwarded-For": "198.51.100.88"},
        )
        assert other_ip.status_code == 422

    # 4. Untrusted peer rotating forged XFF still hits its own peer IP bucket on /api/v1/auth/login
    async with httpx.AsyncClient(transport=untrusted_transport, base_url="http://testserver") as c:
        for spoofed in ("203.0.113.101", "203.0.113.102"):
            res = await c.post(
                "/api/v1/auth/login",
                json={"email": "not-an-email"},
                headers={"X-Forwarded-For": spoofed},
            )
            assert res.status_code == 422
        blocked_untrusted = await c.post(
            "/api/v1/auth/login",
            json={"email": "not-an-email"},
            headers={"X-Forwarded-For": "203.0.113.103"},
        )
        assert blocked_untrusted.status_code == 429


# ---- Deployment proxy & SSE template static contract checks ----------------


def test_nginx_and_compose_proxy_templates_satisfy_security_contract() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    edge_conf = (repo_root / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    tokyo_tpl = (
        repo_root / "deploy" / "prod" / "nginx" / "tokyo-task.wgqiang.com.conf.example"
    ).read_text(encoding="utf-8")
    wg_compose = (repo_root / "deploy" / "prod" / "docker-compose.public-wg.yml").read_text(
        encoding="utf-8"
    )
    base_compose = (repo_root / "deploy" / "prod" / "docker-compose.yml").read_text(
        encoding="utf-8"
    )

    # Edge overwrites XFF (no blind append) and gates XFP case-insensitively on raw 10.66.0.1
    assert "$proxy_add_x_forwarded_for" not in edge_conf
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in edge_conf
    assert (
        'map "$realip_remote_addr:$http_x_forwarded_proto" $taskforge_forwarded_proto' in edge_conf
    )
    assert r"~*^10\.66\.0\.1:https$ https;" in edge_conf
    assert "default $scheme;" in edge_conf

    # Tokyo validates raw TCP peer via $realip_remote_addr, overwrites XFF, SSE 960s unbuffered
    assert "geo $realip_remote_addr $taskforge_cf_peer" in tokyo_tpl
    assert "real_ip_header CF-Connecting-IP;" in tokyo_tpl
    assert "$proxy_add_x_forwarded_for" not in tokyo_tpl
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in tokyo_tpl
    assert "location ~ ^/api/v1/runs/[^/]+/stream$" in tokyo_tpl
    assert "proxy_buffering off;" in tokyo_tpl
    assert "proxy_cache off;" in tokyo_tpl
    assert "proxy_read_timeout 960s;" in tokyo_tpl

    # WG public override is opt-in (absent from default compose) and pins single IP /24
    assert "10.66.0.2:8081" not in base_compose
    assert "172.28.240.0/24" in wg_compose
    assert 'TASKFORGE_FORWARDED_ALLOW_IPS: "172.28.240.10"' in wg_compose
    assert 'TASKFORGE_FORWARDED_ALLOW_IPS: "*"' not in wg_compose
