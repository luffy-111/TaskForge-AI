"""Refresh Session Family and password-change audit action (Phase 03-C C-B).

Revision ID: 0005_refresh_session_family
Revises: 0004_account_lifecycle
Create Date: 2026-12-06

The migration deliberately invalidates every pre-migration credential:

- historical refresh sessions get an independent family UUID (no historical
  rotation chain is reconstructed);
- every still-unrevoked refresh session is revoked without overwriting an
  existing revocation timestamp;
- every user's token_version is incremented so access tokens issued before the
  migration stop working even for users with no refresh session row.

Downgrade removes the Family column. The widened audit check is intentionally
kept: audit rows are immutable history, so narrowing the check could fail or
require deleting ``password_change`` history. Keeping the superset is safe for
the previous application version, which never writes that action. Downgrade
never restores revoked sessions or token_version.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_refresh_session_family"
down_revision: str | None = "0004_account_lifecycle"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "refresh_sessions",
        sa.Column("family_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    # Independent UUIDs per historical row. This is intentionally not id=family
    # and does not claim to reconstruct historical rotation chains.
    op.execute(
        "UPDATE refresh_sessions SET family_id = gen_random_uuid() " "WHERE family_id IS NULL"
    )
    # Preserve existing revoked_at values; only revoke rows still unrevoked.
    op.execute("UPDATE refresh_sessions SET revoked_at = now() WHERE revoked_at IS NULL")
    # Access tokens are stateless; invalidate every account, including accounts
    # with no refresh session row.
    op.execute("UPDATE users SET token_version = token_version + 1")
    op.alter_column(
        "refresh_sessions",
        "family_id",
        existing_type=postgresql.UUID(as_uuid=True),
        nullable=False,
    )
    op.create_index(
        "idx_refresh_sessions_user_family_revoked",
        "refresh_sessions",
        ["user_id", "family_id", "revoked_at"],
    )
    op.drop_constraint("ck_account_audit_action", "account_audit_events", type_="check")
    op.create_check_constraint(
        "ck_account_audit_action",
        "account_audit_events",
        "action IN ('disable_user', 'enable_user', 'revoke_sessions', 'password_change')",
    )


def downgrade() -> None:
    # Audit history is immutable; the widened check remains a safe superset for
    # the previous application version and avoids failing after password use.
    op.drop_index("idx_refresh_sessions_user_family_revoked", table_name="refresh_sessions")
    op.drop_column("refresh_sessions", "family_id")
