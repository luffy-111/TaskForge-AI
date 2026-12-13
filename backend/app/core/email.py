"""Canonical email normalization for account identifiers."""

from __future__ import annotations


def normalize_email(email: str) -> str:
    """Normalize an account email identifier to canonical lowercase form."""
    return email.strip().lower()
