"""Rate-limit identity normalization tests (Batch 03-B-A2)."""

from __future__ import annotations

from app.ratelimit.identity import normalize_ip, subject_hash
from app.ratelimit.policies import Dimension


def test_ipv4_ipv6_and_mapped_addresses_are_normalized() -> None:
    assert normalize_ip(("127.0.0.1", 1)) == "127.0.0.1"
    assert normalize_ip(("::1", 1)) == "::1"
    assert normalize_ip(("::ffff:127.0.0.1", 1)) == "127.0.0.1"
    assert normalize_ip(("2001:DB8::1", 1)) == "2001:db8::1"


def test_missing_or_invalid_client_uses_one_fixed_identity() -> None:
    assert normalize_ip(None) == "unknown"
    assert normalize_ip(()) == "unknown"
    assert normalize_ip(("", 1)) == "unknown"
    assert normalize_ip(("not-an-ip", 1)) == "unknown"


def test_subject_hash_is_stable_and_dimension_scoped() -> None:
    first = subject_hash(Dimension.USER, "user-1")
    assert first == subject_hash(Dimension.USER, "user-1")
    assert first != subject_hash(Dimension.IP, "user-1")
    assert first != subject_hash(Dimension.USER, "user-2")
    assert len(first) == 32
    assert "user-1" not in first
