"""Add Gemini-generated farming schedules and tasks.

Revision ID: 20261213_0010
Revises: 20261112_0009
Create Date: 2026-12-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261213_0010"
down_revision: str | None = "20261112_0009"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    farming_task_priority = postgresql.ENUM(
        "low",
        "medium",
        "high",
        name="farming_task_priority",
        create_type=False,
    )
    farming_task_status = postgresql.ENUM(
        "pending",
        "completed",
        name="farming_task_status",
        create_type=False,
    )
    farming_task_priority.create(op.get_bind(), checkfirst=True)
    farming_task_status.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "farming_schedules",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "farm_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("farms.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "farmer_crop_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("farmer_crops.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("generation_model", sa.String(120), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column(
            "source_documents",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "context_summary",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "generated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.UniqueConstraint("farm_id", name="uq_farming_schedules_farm"),
    )
    op.create_index(
        "ix_farming_schedules_user_generated",
        "farming_schedules",
        ["user_id", "generated_at"],
    )

    op.create_table(
        "farming_tasks",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "schedule_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("farming_schedules.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "farm_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("farms.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "farmer_crop_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("farmer_crops.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("suggested_date", sa.Date(), nullable=False),
        sa.Column("frequency", sa.String(80), nullable=False),
        sa.Column("priority", farming_task_priority, nullable=False),
        sa.Column("status", farming_task_status, nullable=False),
        sa.Column("source_supported", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "source_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_farming_tasks_user_suggested",
        "farming_tasks",
        ["user_id", "suggested_date"],
    )
    op.create_index(
        "ix_farming_tasks_farm_status",
        "farming_tasks",
        ["farm_id", "status"],
    )


def downgrade() -> None:
    op.drop_index("ix_farming_tasks_farm_status", table_name="farming_tasks")
    op.drop_index("ix_farming_tasks_user_suggested", table_name="farming_tasks")
    op.drop_table("farming_tasks")
    op.drop_index("ix_farming_schedules_user_generated", table_name="farming_schedules")
    op.drop_table("farming_schedules")
    postgresql.ENUM(name="farming_task_status").drop(op.get_bind(), checkfirst=True)
    postgresql.ENUM(name="farming_task_priority").drop(op.get_bind(), checkfirst=True)
