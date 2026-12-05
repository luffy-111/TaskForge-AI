"""Rate-limit identities derived only from trusted server data."""

from __future__ import annotations

import hashlib
import ipaddress
from collections.abc import Sequence

from app.ratelimit.policies import Dimension


def normalize_ip(client: Sequence[object] | None) -> str:
    """Normalize ASGI client address; never inspect proxy headers here."""
    if client is None or len(client) < 1:
        return "unknown"
    raw = client[0]
    if not isinstance(raw, str) or not raw.strip():
        return "unknown"
    try:
        address = ipaddress.ip_address(raw.strip())
    except ValueError:
        return "unknown"
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.compressed


def subject_hash(dimension: Dimension, subject: str) -> str:
    """Stable opaque subject hash; this reduces, but does not erase, correlation."""
    material = f"{dimension.value}:{subject}".encode()
    return hashlib.sha256(material).hexdigest()[:32]


__all__ = ["normalize_ip", "subject_hash"]
