"""PRD-025: bookable services, appointments and their reminder schedule."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "20261207_0030"
down_revision = "20261204_0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timestamps() -> list[sa.Column[object]]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "bookable_service",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("bot_id", sa.Uuid(), nullable=False),
        sa.Column("integration_connection_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("duration_minutes", sa.Integer(), nullable=False),
        sa.Column("buffer_minutes", sa.Integer(), nullable=False),
        sa.Column("min_notice_minutes", sa.Integer(), nullable=False),
        sa.Column("max_advance_days", sa.Integer(), nullable=False),
        sa.Column("reminders_enabled", sa.Boolean(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("updated_by_user_id", sa.Uuid(), nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["organization_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(["bot_id"], ["bot.id"]),
        sa.ForeignKeyConstraint(
            ["integration_connection_id"], ["integration_connection.id"]
        ),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["app_user.id"]),
        sa.ForeignKeyConstraint(["updated_by_user_id"], ["app_user.id"]),
        sa.UniqueConstraint("bot_id", "name", name="uq_bookable_service_bot_name"),
        sa.CheckConstraint(
            "duration_minutes BETWEEN 5 AND 480", name="bookable_service_duration"
        ),
        sa.CheckConstraint(
            "buffer_minutes BETWEEN 0 AND 240", name="bookable_service_buffer"
        ),
        sa.CheckConstraint(
            "min_notice_minutes BETWEEN 0 AND 10080",
            name="bookable_service_min_notice",
        ),
        sa.CheckConstraint(
            "max_advance_days BETWEEN 1 AND 180",
            name="bookable_service_max_advance",
        ),
        sa.CheckConstraint("version > 0", name="bookable_service_version"),
    )
    op.create_index(
        "ix_bookable_service_org_bot", "bookable_service", ["organization_id", "bot_id"]
    )
    op.create_table(
        "appointment",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("bot_id", sa.Uuid(), nullable=False),
        sa.Column("bookable_service_id", sa.Uuid(), nullable=False),
        sa.Column("integration_connection_id", sa.Uuid(), nullable=False),
        sa.Column("calendar_id", sa.String(500), nullable=False),
        sa.Column("google_event_id", sa.String(64), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=True),
        sa.Column("customer_name", sa.String(120), nullable=False),
        sa.Column("customer_phone", sa.String(20), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("idempotency_key", sa.String(120), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        *_timestamps(),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["organization_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(["bot_id"], ["bot.id"]),
        sa.ForeignKeyConstraint(["bookable_service_id"], ["bookable_service.id"]),
        sa.ForeignKeyConstraint(
            ["integration_connection_id"], ["integration_connection.id"]
        ),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversation.id"]),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["app_user.id"]),
        sa.UniqueConstraint(
            "organization_id", "idempotency_key", name="uq_appointment_org_idempotency"
        ),
        sa.CheckConstraint(
            "status IN ('confirmed', 'cancelled', 'attended', 'no_show')",
            name="appointment_status",
        ),
        sa.CheckConstraint(
            "source IN ('portal', 'whatsapp')", name="appointment_source"
        ),
        sa.CheckConstraint("starts_at < ends_at", name="appointment_window"),
        sa.CheckConstraint("version > 0", name="appointment_version"),
    )
    op.create_index(
        "uq_appointment_bot_start_confirmed",
        "appointment",
        ["bot_id", "starts_at"],
        unique=True,
        postgresql_where=sa.text("status = 'confirmed'"),
    )
    op.create_index(
        "ix_appointment_org_bot_start",
        "appointment",
        ["organization_id", "bot_id", "starts_at"],
    )
    op.create_table(
        "appointment_reminder",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("appointment_id", sa.Uuid(), nullable=False),
        sa.Column("step", sa.String(8), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["organization_id"], ["organization.id"]),
        sa.ForeignKeyConstraint(["appointment_id"], ["appointment.id"]),
        sa.UniqueConstraint(
            "appointment_id", "step", name="uq_appointment_reminder_step"
        ),
        sa.CheckConstraint("step IN ('24h', '2h')", name="appointment_reminder_step"),
        sa.CheckConstraint(
            "status IN ('scheduled', 'sent', 'cancelled', 'failed')",
            name="appointment_reminder_status",
        ),
    )
    op.create_index(
        "ix_appointment_reminder_status_due",
        "appointment_reminder",
        ["status", "due_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_appointment_reminder_status_due", table_name="appointment_reminder"
    )
    op.drop_table("appointment_reminder")
    op.drop_index("ix_appointment_org_bot_start", table_name="appointment")
    op.drop_index("uq_appointment_bot_start_confirmed", table_name="appointment")
    op.drop_table("appointment")
    op.drop_index("ix_bookable_service_org_bot", table_name="bookable_service")
    op.drop_table("bookable_service")
