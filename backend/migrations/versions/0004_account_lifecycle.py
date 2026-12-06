"""Account lifecycle audit and cancellation-job tables (Phase 03-C C-A).

Revision ID: 0004_account_lifecycle
Revises: 0003_runtime_domain
Create Date: 2026-12-06

C-A persists account status audit evidence and a durable cancellation job for
the later C-C consumer. No task cancellation or job runner is implemented here.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_account_lifecycle"
down_revision: str | None = "0003_runtime_domain"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "account_audit_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("actor_type", sa.String(length=20), nullable=False, server_default="cli"),
        sa.Column("actor_id", sa.String(length=200), nullable=False),
        sa.Column("action", sa.String(length=30), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("old_status", sa.String(length=20), nullable=False),
        sa.Column("new_status", sa.String(length=20), nullable=False),
        sa.Column("old_token_version", sa.Integer(), nullable=False),
        sa.Column("new_token_version", sa.Integer(), nullable=False),
        sa.Column("revoked_session_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("operation_id", sa.String(length=128), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "actor_type IN ('cli', 'system', 'self')", name="ck_account_audit_actor_type"
        ),
        sa.CheckConstraint(
            "action IN ('disable_user', 'enable_user', 'revoke_sessions')",
            name="ck_account_audit_action",
        ),
        sa.CheckConstraint(
            "old_status IN ('active', 'locked', 'disabled') "
            "AND new_status IN ('active', 'locked', 'disabled')",
            name="ck_account_audit_status",
        ),
        sa.CheckConstraint(
            "old_token_version >= 0 AND new_token_version >= old_token_version",
            name="ck_account_audit_token_version",
        ),
        sa.CheckConstraint("revoked_session_count >= 0", name="ck_account_audit_revoked_count"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_account_audit_user_created",
        "account_audit_events",
        ["user_id", "created_at"],
    )
    op.create_index(
        "uk_account_audit_operation",
        "account_audit_events",
        ["operation_id"],
        unique=True,
    )

    op.create_table(
        "account_lifecycle_jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("audit_event_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "action", sa.String(length=30), nullable=False, server_default="cancel_active_tasks"
        ),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("action = 'cancel_active_tasks'", name="ck_account_jobs_action"),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed')",
            name="ck_account_jobs_status",
        ),
        sa.CheckConstraint("attempts >= 0", name="ck_account_jobs_attempts"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["audit_event_id"], ["account_audit_events.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("audit_event_id", name="uk_account_jobs_audit_event"),
    )
    op.create_index(
        "idx_account_jobs_user_status",
        "account_lifecycle_jobs",
        ["user_id", "status"],
    )
    op.create_index(
        "uk_account_jobs_unfinished",
        "account_lifecycle_jobs",
        ["user_id", "action"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'running', 'failed')"),
    )


def downgrade() -> None:
    op.drop_index("uk_account_jobs_unfinished", table_name="account_lifecycle_jobs")
    op.drop_index("idx_account_jobs_user_status", table_name="account_lifecycle_jobs")
    op.drop_table("account_lifecycle_jobs")
    op.drop_index("uk_account_audit_operation", table_name="account_audit_events")
    op.drop_index("idx_account_audit_user_created", table_name="account_audit_events")
    op.drop_table("account_audit_events")
