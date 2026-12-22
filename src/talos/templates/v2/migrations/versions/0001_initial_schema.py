"""初始化业务表与 Procrastinate 队列表结构。

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-16
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from procrastinate.schema import SchemaManager
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Procrastinate 清理脚本：按函数 -> 表 -> 类型顺序彻底回滚，保证可重复 upgrade
_PROCRASTINATE_DROP_SQL = """
DROP FUNCTION IF EXISTS procrastinate_defer_jobs_v1(procrastinate_job_to_defer_v1[]) CASCADE;
DROP FUNCTION IF EXISTS procrastinate_defer_periodic_job_v2(
    character varying, character varying, character varying, character varying,
    integer, character varying, bigint, jsonb
) CASCADE;
DROP FUNCTION IF EXISTS procrastinate_fetch_job_v2(character varying[], bigint) CASCADE;
DROP FUNCTION IF EXISTS procrastinate_finish_job_v1(
    bigint, procrastinate_job_status, boolean
) CASCADE;
DROP FUNCTION IF EXISTS procrastinate_cancel_job_v1(bigint, boolean, boolean) CASCADE;
DROP FUNCTION IF EXISTS procrastinate_retry_job_v1(
    bigint, timestamp with time zone, integer, character varying, character varying
) CASCADE;
DROP FUNCTION IF EXISTS procrastinate_retry_job_v2(
    bigint, timestamp with time zone, integer, character varying, character varying
) CASCADE;
DROP FUNCTION IF EXISTS procrastinate_notify_queue_job_inserted_v1() CASCADE;
DROP FUNCTION IF EXISTS procrastinate_notify_queue_abort_job_v1() CASCADE;
DROP FUNCTION IF EXISTS procrastinate_trigger_function_status_events_insert_v1() CASCADE;
DROP FUNCTION IF EXISTS procrastinate_trigger_function_status_events_update_v1() CASCADE;
DROP FUNCTION IF EXISTS procrastinate_trigger_function_scheduled_events_v1() CASCADE;
DROP FUNCTION IF EXISTS procrastinate_trigger_abort_requested_events_procedure_v1() CASCADE;
DROP FUNCTION IF EXISTS procrastinate_unlink_periodic_defers_v1() CASCADE;
DROP FUNCTION IF EXISTS procrastinate_register_worker_v1() CASCADE;
DROP FUNCTION IF EXISTS procrastinate_unregister_worker_v1(bigint) CASCADE;
DROP FUNCTION IF EXISTS procrastinate_update_heartbeat_v1(bigint) CASCADE;
DROP FUNCTION IF EXISTS procrastinate_prune_stalled_workers_v1(double precision) CASCADE;

DROP TABLE IF EXISTS procrastinate_events CASCADE;
DROP TABLE IF EXISTS procrastinate_periodic_defers CASCADE;
DROP TABLE IF EXISTS procrastinate_jobs CASCADE;
DROP TABLE IF EXISTS procrastinate_workers CASCADE;

DROP TYPE IF EXISTS procrastinate_job_to_defer_v1 CASCADE;
DROP TYPE IF EXISTS procrastinate_job_event_type CASCADE;
DROP TYPE IF EXISTS procrastinate_job_status CASCADE;
"""


def upgrade() -> None:
    op.create_table(
        "tasks",
        sa.Column("task_id", sa.Text(), primary_key=True),
        sa.Column("task_type", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="pending"),
        sa.Column("queue_name", sa.Text(), nullable=False, server_default="interactive"),
        sa.Column("job_id", sa.BigInteger(), nullable=True),
        sa.Column("trace_id", sa.Text(), nullable=False, server_default=""),
        sa.Column("progress", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("input_tokens", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("failed_reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("error_message", sa.Text(), nullable=False, server_default=""),
        sa.Column("error_details", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
    )
    op.create_index(
        "ix_tasks_task_type_created_at",
        "tasks",
        ["task_type", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_tasks_status_created_at",
        "tasks",
        ["status", sa.text("created_at DESC")],
    )
    op.create_index("ix_tasks_created_at", "tasks", [sa.text("created_at DESC")])
    op.create_index("ix_tasks_job_id", "tasks", ["job_id"])

    op.create_table(
        "task_checkpoints",
        sa.Column(
            "task_id",
            sa.Text(),
            sa.ForeignKey("tasks.task_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("namespace", sa.Text(), nullable=False),
        sa.Column("unit_id", sa.Text(), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.Text(), nullable=False, server_default="done"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.PrimaryKeyConstraint("task_id", "namespace", "unit_id"),
    )
    op.create_index(
        "ix_task_checkpoints_task_namespace",
        "task_checkpoints",
        ["task_id", "namespace"],
    )

    op.create_table(
        "task_thinking_events",
        sa.Column("seq", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "task_id",
            sa.Text(),
            sa.ForeignKey("tasks.task_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("run_id", sa.Text(), nullable=False, server_default=""),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
    )
    op.create_index(
        "ix_task_thinking_events_task_seq",
        "task_thinking_events",
        ["task_id", "seq"],
    )
    op.create_index(
        "ix_task_thinking_events_task_run_seq",
        "task_thinking_events",
        ["task_id", "run_id", "seq"],
    )

    op.create_table(
        "auth_users",
        sa.Column("user_id", sa.Text(), primary_key=True),
        sa.Column("username", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("TRUE")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.UniqueConstraint("username", name="uq_auth_users_username"),
    )

    # 一次性创建 Procrastinate 队列表、函数与触发器；
    # psycopg 使用 % 占位符，需将 schema SQL 中的字面量 % 转义为 %%
    bind = op.get_bind()
    schema_sql = SchemaManager.get_schema().replace("%", "%%")
    bind.exec_driver_sql(schema_sql)


def downgrade() -> None:
    op.drop_table("auth_users")
    op.drop_table("task_thinking_events")
    op.drop_table("task_checkpoints")
    op.drop_table("tasks")
    op.get_bind().exec_driver_sql(_PROCRASTINATE_DROP_SQL)
