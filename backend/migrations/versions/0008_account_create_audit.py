"""Add create_user action to account_audit_events check constraint (DEP-2B-1).

Revision ID: 0008_account_create_audit
Revises: 0007_data_retention
Create Date: 2026-12-13

Supports immutable audit records for controlled maintenance CLI account creation
(``python -m app.cli.maintenance account create-user``) when public registration
is disabled in production. Downgrade keeps the widened audit check as a safe
superset because audit history is immutable (matching 0005_refresh_session_family).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0008_account_create_audit"
down_revision: str | None = "0007_data_retention"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_account_audit_action", "account_audit_events", type_="check")
    op.create_check_constraint(
        "ck_account_audit_action",
        "account_audit_events",
        "action IN ('create_user', 'disable_user', 'enable_user', 'revoke_sessions', "
        "'password_change', 'reconcile_disabled')",
    )


def downgrade() -> None:
    # Audit history is immutable; keeping the widened check constraint is safe
    # for earlier application versions and avoids failing when create_user rows exist.
    pass
