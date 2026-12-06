"""Durable account cancellation job claim/lease support (Phase 03-C C-C).

Revision ID: 0006_account_job_claim
Revises: 0005_refresh_session_family
Create Date: 2026-12-06

Adds the minimum durable coordination fields required to consume
``account_lifecycle_jobs`` safely from both Recovery and the maintenance CLI:

- ``claimed_by`` / ``lease_generation`` / ``lease_expires_at`` fence stale workers;
- ``next_attempt_at`` provides bounded retry backoff without a separate table;
- due/lease indexes keep global scans bounded.

Existing jobs become claimable immediately. The audit action check is widened
for the historical-disabled reconciliation audit. Downgrade removes only the new
job columns/indexes; it keeps the wider immutable-audit check, consistent with
0005's downgrade contract.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_account_job_claim"
down_revision: str | None = "0005_refresh_session_family"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "account_lifecycle_jobs",
        sa.Column("claimed_by", sa.String(length=100), nullable=True),
    )
    op.add_column(
        "account_lifecycle_jobs",
        sa.Column(
            "lease_generation",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "account_lifecycle_jobs",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "account_lifecycle_jobs",
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_check_constraint(
        "ck_account_jobs_lease_generation",
        "account_lifecycle_jobs",
        "lease_generation >= 0",
    )
    op.create_index(
        "idx_account_jobs_due",
        "account_lifecycle_jobs",
        ["next_attempt_at", "created_at", "id"],
        postgresql_where=sa.text("status IN ('pending', 'failed')"),
    )
    op.create_index(
        "idx_account_jobs_lease",
        "account_lifecycle_jobs",
        ["lease_expires_at"],
        postgresql_where=sa.text("status = 'running'"),
    )
    op.drop_constraint("ck_account_audit_action", "account_audit_events", type_="check")
    op.create_check_constraint(
        "ck_account_audit_action",
        "account_audit_events",
        "action IN ('disable_user', 'enable_user', 'revoke_sessions', 'password_change', "
        "'reconcile_disabled')",
    )


def downgrade() -> None:
    # Audit history is immutable. Keep the wider action check so downgrade never
    # fails after reconciliation and never requires deleting audit evidence.
    op.drop_index("idx_account_jobs_lease", table_name="account_lifecycle_jobs")
    op.drop_index("idx_account_jobs_due", table_name="account_lifecycle_jobs")
    op.drop_constraint(
        "ck_account_jobs_lease_generation",
        "account_lifecycle_jobs",
        type_="check",
    )
    op.drop_column("account_lifecycle_jobs", "next_attempt_at")
    op.drop_column("account_lifecycle_jobs", "lease_expires_at")
    op.drop_column("account_lifecycle_jobs", "lease_generation")
    op.drop_column("account_lifecycle_jobs", "claimed_by")
