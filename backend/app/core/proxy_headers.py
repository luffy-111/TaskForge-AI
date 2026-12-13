"""Trusted reverse-proxy header resolution (REV-P2-04).

Only requests whose direct TCP peer belongs to an explicitly configured narrow
IP/CIDR allowlist may supply ``X-Forwarded-For`` or ``X-Forwarded-Proto``.
Wildcard and overly broad CIDRs (IPv4 < /24, IPv6 < /64) are rejected at
configuration validation time.
"""

from __future__ import annotations

import ipaddress

from starlette.types import ASGIApp, Receive, Scope, Send

TrustedNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

MIN_IPV4_PREFIXLEN = 24
MIN_IPV6_PREFIXLEN = 64
_ALLOWED_SCHEMES = frozenset({"http", "https"})


def _normalize_ip(raw: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    text = raw.strip()
    if not text:
        return None
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


def parse_trusted_proxy_networks(raw: str) -> tuple[TrustedNetwork, ...]:
    """Parse and strictly validate ``TASKFORGE_FORWARDED_ALLOW_IPS``.

    Raises ``ValueError`` with a rule-only message when wildcard, empty,
    malformed, or overly broad subnets are supplied.
    """
    if not raw or not raw.strip():
        return ()

    networks: list[TrustedNetwork] = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            raise ValueError("TASKFORGE_FORWARDED_ALLOW_IPS must not contain empty entries")
        if token == "*" or "*" in token:
            raise ValueError("TASKFORGE_FORWARDED_ALLOW_IPS must not use wildcard '*'")
        if any(ch.isspace() for ch in token):
            raise ValueError("TASKFORGE_FORWARDED_ALLOW_IPS entries must not contain whitespace")
        try:
            network = ipaddress.ip_network(token, strict=False)
        except ValueError as exc:
            raise ValueError(
                "TASKFORGE_FORWARDED_ALLOW_IPS entries must be valid IP addresses or CIDRs"
            ) from exc

        if isinstance(network, ipaddress.IPv4Network):
            if network.prefixlen < MIN_IPV4_PREFIXLEN:
                raise ValueError(
                    f"TASKFORGE_FORWARDED_ALLOW_IPS IPv4 CIDR must be /{MIN_IPV4_PREFIXLEN} "
                    "or narrower"
                )
        else:
            if network.prefixlen < MIN_IPV6_PREFIXLEN:
                raise ValueError(
                    f"TASKFORGE_FORWARDED_ALLOW_IPS IPv6 CIDR must be /{MIN_IPV6_PREFIXLEN} "
                    "or narrower"
                )
        networks.append(network)

    return tuple(networks)


def _is_trusted(
    addr: ipaddress.IPv4Address | ipaddress.IPv6Address,
    trusted: tuple[TrustedNetwork, ...],
) -> bool:
    return any(addr in net for net in trusted)


def _extract_client_ip(
    xff_values: list[str],
    trusted: tuple[TrustedNetwork, ...],
) -> str | None:
    """Resolve rightmost untrusted valid IP from ``X-Forwarded-For`` headers.

    Traverses entries right-to-left: skips valid trusted proxy hops and returns
    the first untrusted valid IP. If a malformed entry is encountered before any
    untrusted valid IP, returns ``None`` (fail closed: keep direct peer IP) so
    an attacker cannot inject garbage to shift parsing leftward.
    """
    entries: list[str] = []
    for header_val in xff_values:
        entries.extend(header_val.split(","))

    for raw_entry in reversed(entries):
        parsed = _normalize_ip(raw_entry)
        if parsed is None:
            return None
        if _is_trusted(parsed, trusted):
            continue
        return parsed.compressed
    return None


def _extract_scheme(xfp_values: list[str]) -> str | None:
    entries: list[str] = []
    for header_val in xfp_values:
        entries.extend(header_val.split(","))
    for raw_entry in reversed(entries):
        candidate = raw_entry.strip().lower()
        if not candidate:
            continue
        if candidate in _ALLOWED_SCHEMES:
            return candidate
        return None
    return None


class TrustedProxyHeadersMiddleware:
    """Pure ASGI middleware resolving forwarded client IP/scheme from trusted proxies only."""

    def __init__(self, app: ASGIApp, *, trusted_networks: tuple[TrustedNetwork, ...]) -> None:
        self.app = app
        self.trusted_networks = trusted_networks

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"} or not self.trusted_networks:
            await self.app(scope, receive, send)
            return

        client = scope.get("client")
        if client is None or len(client) < 1:
            await self.app(scope, receive, send)
            return

        peer_addr = _normalize_ip(str(client[0]))
        if peer_addr is None or not _is_trusted(peer_addr, self.trusted_networks):
            await self.app(scope, receive, send)
            return

        xff_values: list[str] = []
        xfp_values: list[str] = []
        for raw_name, raw_value in scope.get("headers", ()):
            name = raw_name.lower()
            if name == b"x-forwarded-for":
                xff_values.append(raw_value.decode("latin-1"))
            elif name == b"x-forwarded-proto":
                xfp_values.append(raw_value.decode("latin-1"))

        updated_scope = scope
        if xff_values:
            resolved_ip = _extract_client_ip(xff_values, self.trusted_networks)
            if resolved_ip is not None:
                updated_scope = dict(updated_scope)
                port = int(client[1]) if len(client) > 1 and isinstance(client[1], int) else 0
                updated_scope["client"] = (resolved_ip, port)

        if xfp_values:
            resolved_scheme = _extract_scheme(xfp_values)
            if resolved_scheme is not None:
                if updated_scope is scope:
                    updated_scope = dict(updated_scope)
                updated_scope["scheme"] = resolved_scheme

        await self.app(updated_scope, receive, send)
