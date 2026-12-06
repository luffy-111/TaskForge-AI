"""Data retention metadata for C-D (events, tool logs, checkpoints).

Revision ID: 0007_data_retention
Revises: 0006_account_job_claim
Create Date: 2026-12-06

Adds only the minimum durable metadata required to purge historical execution
evidence safely:

- ``event_history_floor`` lets SSE distinguish purged history from a gap.
- ``checkpoint_deleted_at`` records successful official thread deletion.
- tool log counters record what the retention worker removed or retained for
  approval audit, without deleting Task/Run core rows or final answers.

Downgrade removes only 0007 additions; it never deletes evidence rows.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_data_retention"
down_revision: str | None = "0006_account_job_claim"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "execution_runs",
        sa.Column(
            "event_history_floor",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "execution_runs",
        sa.Column("checkpoint_deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "execution_runs",
        sa.Column("tool_logs_cleared_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "execution_runs",
        sa.Column(
            "tool_logs_cleared_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "execution_runs",
        sa.Column(
            "tool_logs_retained_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.create_check_constraint(
        "ck_execution_runs_event_history_floor",
        "execution_runs",
        "event_history_floor >= 0",
    )
    op.create_check_constraint(
        "ck_execution_runs_tool_history_counts",
        "execution_runs",
        "tool_logs_cleared_count >= 0 AND tool_logs_retained_count >= 0",
    )
    op.create_index(
        "idx_execution_runs_terminal_completed",
        "execution_runs",
        ["completed_at"],
        postgresql_where=sa.text("status IN ('completed', 'failed', 'cancelled')"),
    )


def downgrade() -> None:
    op.drop_index("idx_execution_runs_terminal_completed", table_name="execution_runs")
    op.drop_constraint(
        "ck_execution_runs_tool_history_counts",
        "execution_runs",
        type_="check",
    )
    op.drop_constraint(
        "ck_execution_runs_event_history_floor",
        "execution_runs",
        type_="check",
    )
    op.drop_column("execution_runs", "tool_logs_retained_count")
    op.drop_column("execution_runs", "tool_logs_cleared_count")
    op.drop_column("execution_runs", "tool_logs_cleared_at")
    op.drop_column("execution_runs", "checkpoint_deleted_at")
    op.drop_column("execution_runs", "event_history_floor")
