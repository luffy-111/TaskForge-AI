"""Phase 02 Batch 01 runtime domain and safety constraints.

Revision ID: 0003_runtime_domain
Revises: 0002_messages
Create Date: 2026-11-25

This migration is intentionally explicit: runtime tables, cross-table ownership
constraints, active-run uniqueness, unknown-cost semantics and idempotency
fingerprints are all defined here. Checkpoint tables are NOT created here; they
are owned by LangGraph's AsyncPostgresSaver.setup().
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_runtime_domain"
down_revision: str | None = "0002_messages"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _fingerprint(objective: str, conversation_id: Any, config: Any) -> str:
    """Historical v1 fingerprint. Must match app.core.idempotency exactly."""
    payload = {
        "objective": objective.strip(),
        "conversation_id": str(conversation_id) if conversation_id is not None else None,
        "config": dict(config) if config else {},
    }
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def upgrade() -> None:
    # ---- ownership keys required by composite foreign keys -----------------
    op.create_unique_constraint("uk_conversations_id_user", "conversations", ["id", "user_id"])
    op.create_unique_constraint("uk_tasks_id_user", "tasks", ["id", "user_id"])
    op.create_unique_constraint("uk_execution_runs_id_task", "execution_runs", ["id", "task_id"])

    # ---- tasks: unknown cost, idempotency fingerprint, owner binding --------
    op.drop_constraint("tasks_conversation_id_fkey", "tasks", type_="foreignkey")
    op.create_foreign_key(
        "fk_tasks_conversation_owner",
        "tasks",
        "conversations",
        ["conversation_id", "user_id"],
        ["id", "user_id"],
        ondelete="SET NULL (conversation_id)",
    )
    op.alter_column(
        "tasks",
        "total_cost",
        existing_type=sa.Numeric(precision=10, scale=6),
        nullable=True,
    )
    op.execute("UPDATE tasks SET total_cost = NULL")
    op.add_column(
        "tasks",
        sa.Column(
            "cost_status",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'unknown'"),
        ),
    )
    op.alter_column("tasks", "cost_status", server_default=None)
    op.add_column(
        "tasks", sa.Column("idempotency_fingerprint", sa.String(length=64), nullable=True)
    )
    op.drop_constraint("ck_tasks_total_cost", "tasks", type_="check")
    op.create_check_constraint(
        "ck_tasks_total_cost", "tasks", "total_cost IS NULL OR total_cost >= 0"
    )
    op.create_check_constraint(
        "ck_tasks_cost_status",
        "tasks",
        "cost_status IN ('unknown', 'unpriced', 'estimated', 'actual')",
    )
    op.create_check_constraint(
        "ck_tasks_cost_consistency",
        "tasks",
        "(cost_status IN ('unknown', 'unpriced') AND total_cost IS NULL) OR "
        "(cost_status IN ('estimated', 'actual') AND total_cost IS NOT NULL)",
    )
    op.create_check_constraint(
        "ck_tasks_idempotency_fingerprint",
        "tasks",
        "idempotency_fingerprint IS NULL OR length(idempotency_fingerprint) = 64",
    )

    # ---- messages: task binding + owner consistency -------------------------
    op.drop_constraint("messages_conversation_id_fkey", "messages", type_="foreignkey")
    op.add_column("messages", sa.Column("task_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key(
        "fk_messages_conversation_owner",
        "messages",
        "conversations",
        ["conversation_id", "user_id"],
        ["id", "user_id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_messages_task_owner",
        "messages",
        "tasks",
        ["task_id", "user_id"],
        ["id", "user_id"],
        ondelete="SET NULL (task_id)",
    )
    op.create_index(
        "idx_messages_task_id",
        "messages",
        ["task_id"],
        postgresql_where=sa.text("task_id IS NOT NULL"),
    )
    op.create_index(
        "uk_messages_task_user_message",
        "messages",
        ["task_id"],
        unique=True,
        postgresql_where=sa.text("task_id IS NOT NULL AND role = 'user'"),
    )

    # ---- execution runs: one active run per task ----------------------------
    op.create_index(
        "uk_execution_runs_active_task",
        "execution_runs",
        ["task_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'running', 'waiting_approval')"),
    )
    op.create_index(
        "idx_execution_runs_recovery",
        "execution_runs",
        ["status", "lease_expires_at"],
        postgresql_where=sa.text("status IN ('pending', 'running', 'waiting_approval')"),
    )

    # ---- execution_steps ----------------------------------------------------
    op.create_table(
        "execution_steps",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("logical_id", sa.String(length=100), nullable=False),
        sa.Column("plan_version", sa.Integer(), nullable=False),
        sa.Column("step_index", sa.Integer(), nullable=False),
        sa.Column("step_type", sa.String(length=50), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("input_data", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("output_data", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("depends_on", postgresql.ARRAY(postgresql.UUID(as_uuid=True)), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed', 'skipped')",
            name="ck_execution_steps_status",
        ),
        sa.CheckConstraint("plan_version >= 1", name="ck_execution_steps_plan_version"),
        sa.CheckConstraint("step_index >= 0", name="ck_execution_steps_step_index"),
        sa.CheckConstraint("attempt_count >= 0", name="ck_execution_steps_attempt_count"),
        sa.ForeignKeyConstraint(["run_id"], ["execution_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "run_id", "plan_version", "step_index", name="uk_execution_steps_run_plan_index"
        ),
        sa.UniqueConstraint(
            "run_id", "plan_version", "logical_id", name="uk_execution_steps_run_plan_logical"
        ),
        sa.UniqueConstraint("id", "run_id", name="uk_execution_steps_id_run"),
    )
    op.create_index("idx_execution_steps_run_status", "execution_steps", ["run_id", "status"])
    op.create_index("idx_execution_steps_run_plan", "execution_steps", ["run_id", "plan_version"])

    # ---- tool_calls ---------------------------------------------------------
    op.create_table(
        "tool_calls",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("step_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("logical_call_id", sa.String(length=100), nullable=False),
        sa.Column("model_tool_call_id", sa.String(length=255), nullable=True),
        sa.Column("tool_name", sa.String(length=100), nullable=False),
        sa.Column("tool_version", sa.String(length=20), nullable=True),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column("cross_run_idempotency_key", sa.String(length=255), nullable=True),
        sa.Column("input_params", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("retry_count", sa.Integer(), nullable=False),
        sa.Column("max_retries", sa.Integer(), nullable=False),
        sa.Column("retry_policy", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False),
        sa.Column("risk_level", sa.String(length=20), nullable=False),
        sa.Column("requires_approval", sa.Boolean(), nullable=False),
        sa.Column("supports_idempotency", sa.Boolean(), nullable=False),
        sa.Column("lease_generation", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed', 'timeout', 'uncertain')",
            name="ck_tool_calls_status",
        ),
        sa.CheckConstraint(
            "risk_level IN ('low', 'medium', 'high', 'critical')",
            name="ck_tool_calls_risk_level",
        ),
        sa.CheckConstraint("retry_count >= 0", name="ck_tool_calls_retry_count"),
        sa.CheckConstraint("retry_count <= max_retries", name="ck_tool_calls_retry_budget"),
        sa.CheckConstraint("max_retries >= 0", name="ck_tool_calls_max_retries"),
        sa.CheckConstraint("timeout_seconds > 0", name="ck_tool_calls_timeout"),
        sa.CheckConstraint("lease_generation >= 0", name="ck_tool_calls_lease_generation"),
        sa.CheckConstraint("length(request_hash) = 64", name="ck_tool_calls_request_hash"),
        sa.ForeignKeyConstraint(["run_id"], ["execution_runs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["step_id", "run_id"],
            ["execution_steps.id", "execution_steps.run_id"],
            name="fk_tool_calls_step_run",
            ondelete="SET NULL (step_id)",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "logical_call_id", name="uk_tool_calls_run_logical"),
        sa.UniqueConstraint(
            "id", "run_id", "request_hash", name="uk_tool_calls_id_run_request_hash"
        ),
    )
    op.create_index(
        "uk_tool_calls_idempotency_key",
        "tool_calls",
        ["idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )
    op.create_index(
        "idx_tool_calls_cross_run_key",
        "tool_calls",
        ["cross_run_idempotency_key"],
        postgresql_where=sa.text("cross_run_idempotency_key IS NOT NULL"),
    )
    op.create_index("idx_tool_calls_run_id", "tool_calls", ["run_id"])
    op.create_index("idx_tool_calls_step_id", "tool_calls", ["step_id"])
    op.create_index("idx_tool_calls_tool_name", "tool_calls", ["tool_name"])
    op.create_index("idx_tool_calls_status", "tool_calls", ["status"])

    # ---- tool_results: one row per physical attempt -------------------------
    op.create_table(
        "tool_results",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tool_call_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("outcome", sa.String(length=20), nullable=False),
        sa.Column("output_data", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error_type", sa.String(length=50), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("execution_time_ms", sa.Integer(), nullable=True),
        sa.Column("raw_response", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "outcome IN ('succeeded', 'failed', 'uncertain')",
            name="ck_tool_results_outcome",
        ),
        sa.CheckConstraint("attempt_number >= 1", name="ck_tool_results_attempt_number"),
        sa.CheckConstraint(
            "execution_time_ms IS NULL OR execution_time_ms >= 0",
            name="ck_tool_results_execution_time",
        ),
        sa.ForeignKeyConstraint(["tool_call_id"], ["tool_calls.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tool_call_id", "attempt_number", name="uk_tool_results_call_attempt"),
    )
    op.create_index("idx_tool_results_outcome", "tool_results", ["outcome"])
    op.create_index("idx_tool_results_created", "tool_results", ["created_at"])

    # ---- approvals: exact operation + parameter binding ---------------------
    op.create_table(
        "approvals",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("task_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tool_call_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("approval_type", sa.String(length=50), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("risk_level", sa.String(length=20), nullable=False),
        sa.Column("request_data", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("decision_reason", sa.Text(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "risk_level IN ('low', 'medium', 'high', 'critical')",
            name="ck_approvals_risk_level",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'expired')",
            name="ck_approvals_status",
        ),
        sa.CheckConstraint("version >= 0", name="ck_approvals_version"),
        sa.CheckConstraint("expires_at > created_at", name="ck_approvals_expiry"),
        sa.CheckConstraint("length(request_hash) = 64", name="ck_approvals_request_hash"),
        sa.CheckConstraint(
            "(status = 'pending' AND decided_at IS NULL) OR "
            "(status IN ('approved', 'rejected', 'expired') AND decided_at IS NOT NULL)",
            name="ck_approvals_decision_consistency",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "task_id"],
            ["execution_runs.id", "execution_runs.task_id"],
            name="fk_approvals_run_task",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["task_id", "user_id"],
            ["tasks.id", "tasks.user_id"],
            name="fk_approvals_task_user",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tool_call_id", "run_id", "request_hash"],
            ["tool_calls.id", "tool_calls.run_id", "tool_calls.request_hash"],
            name="fk_approvals_tool_call_params",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uk_approvals_run_tool_type",
        "approvals",
        ["run_id", "tool_call_id", "approval_type"],
        unique=True,
        postgresql_where=sa.text("tool_call_id IS NOT NULL"),
    )
    op.create_index("idx_approvals_task_id", "approvals", ["task_id"])
    op.create_index("idx_approvals_run_id", "approvals", ["run_id"])
    op.create_index("idx_approvals_user_id", "approvals", ["user_id"])
    op.create_index("idx_approvals_user_status", "approvals", ["user_id", "status"])
    op.create_index("idx_approvals_status_expires", "approvals", ["status", "expires_at"])

    # ---- task_events: run must belong to the event's task -------------------
    op.drop_constraint("task_events_run_id_fkey", "task_events", type_="foreignkey")
    op.create_foreign_key(
        "fk_task_events_run_task",
        "task_events",
        "execution_runs",
        ["run_id", "task_id"],
        ["id", "task_id"],
        ondelete="CASCADE",
    )

    # ---- historical idempotency fingerprints --------------------------------
    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT id, objective, conversation_id, config FROM tasks "
            "WHERE idempotency_key IS NOT NULL"
        )
    )
    for row in rows:
        fingerprint = _fingerprint(row.objective, row.conversation_id, row.config)
        bind.execute(
            sa.text("UPDATE tasks SET idempotency_fingerprint = :fp WHERE id = :id"),
            {"fp": fingerprint, "id": row.id},
        )


def downgrade() -> None:
    op.drop_table("approvals")
    op.drop_table("tool_results")
    op.drop_table("tool_calls")
    op.drop_table("execution_steps")

    op.drop_constraint("fk_task_events_run_task", "task_events", type_="foreignkey")
    op.create_foreign_key(
        "task_events_run_id_fkey",
        "task_events",
        "execution_runs",
        ["run_id"],
        ["id"],
        ondelete="CASCADE",
    )

    op.drop_index("uk_messages_task_user_message", table_name="messages")
    op.drop_index("idx_messages_task_id", table_name="messages")
    op.drop_constraint("fk_messages_task_owner", "messages", type_="foreignkey")
    op.drop_constraint("fk_messages_conversation_owner", "messages", type_="foreignkey")
    op.drop_column("messages", "task_id")
    op.create_foreign_key(
        "messages_conversation_id_fkey",
        "messages",
        "conversations",
        ["conversation_id"],
        ["id"],
        ondelete="CASCADE",
    )

    op.drop_index("idx_execution_runs_recovery", table_name="execution_runs")
    op.drop_index("uk_execution_runs_active_task", table_name="execution_runs")
    op.drop_constraint("uk_execution_runs_id_task", "execution_runs", type_="unique")

    op.drop_constraint("fk_tasks_conversation_owner", "tasks", type_="foreignkey")
    op.drop_constraint("uk_tasks_id_user", "tasks", type_="unique")
    op.drop_constraint("ck_tasks_idempotency_fingerprint", "tasks", type_="check")
    op.drop_constraint("ck_tasks_cost_consistency", "tasks", type_="check")
    op.drop_constraint("ck_tasks_cost_status", "tasks", type_="check")
    op.drop_constraint("ck_tasks_total_cost", "tasks", type_="check")
    op.execute("UPDATE tasks SET total_cost = 0 WHERE total_cost IS NULL")
    op.alter_column(
        "tasks",
        "total_cost",
        existing_type=sa.Numeric(precision=10, scale=6),
        nullable=False,
    )
    op.drop_column("tasks", "idempotency_fingerprint")
    op.drop_column("tasks", "cost_status")
    op.create_check_constraint("ck_tasks_total_cost", "tasks", "total_cost >= 0")
    op.create_foreign_key(
        "tasks_conversation_id_fkey",
        "tasks",
        "conversations",
        ["conversation_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.drop_constraint("uk_conversations_id_user", "conversations", type_="unique")
