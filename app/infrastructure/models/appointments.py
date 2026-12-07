"""PRD-025 appointment booking tables."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from app.infrastructure.database import Base


def _now() -> datetime:
    return datetime.now(UTC)


class BookableServiceModel(Base):
    __tablename__ = "bookable_service"
    __table_args__ = (
        UniqueConstraint("bot_id", "name", name="uq_bookable_service_bot_name"),
        CheckConstraint(
            "duration_minutes BETWEEN 5 AND 480", name="bookable_service_duration"
        ),
        CheckConstraint(
            "buffer_minutes BETWEEN 0 AND 240", name="bookable_service_buffer"
        ),
        CheckConstraint(
            "min_notice_minutes BETWEEN 0 AND 10080",
            name="bookable_service_min_notice",
        ),
        CheckConstraint(
            "max_advance_days BETWEEN 1 AND 180",
            name="bookable_service_max_advance",
        ),
        CheckConstraint("version > 0", name="bookable_service_version"),
        Index("ix_bookable_service_org_bot", "organization_id", "bot_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("organization.id"), nullable=False
    )
    bot_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("bot.id"), nullable=False)
    integration_connection_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("integration_connection.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    buffer_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    min_notice_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    max_advance_days: Mapped[int] = mapped_column(Integer, nullable=False)
    reminders_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by_user_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("app_user.id"), nullable=False
    )
    updated_by_user_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("app_user.id"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, onupdate=_now
    )


class AppointmentModel(Base):
    __tablename__ = "appointment"
    __table_args__ = (
        CheckConstraint(
            "status IN ('confirmed', 'cancelled', 'attended', 'no_show')",
            name="appointment_status",
        ),
        CheckConstraint("source IN ('portal', 'whatsapp')", name="appointment_source"),
        CheckConstraint("starts_at < ends_at", name="appointment_window"),
        CheckConstraint("version > 0", name="appointment_version"),
        UniqueConstraint(
            "organization_id",
            "idempotency_key",
            name="uq_appointment_org_idempotency",
        ),
        Index(
            "uq_appointment_bot_start_confirmed",
            "bot_id",
            "starts_at",
            unique=True,
            postgresql_where=text("status = 'confirmed'"),
            sqlite_where=text("status = 'confirmed'"),
        ),
        Index("ix_appointment_org_bot_start", "organization_id", "bot_id", "starts_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("organization.id"), nullable=False
    )
    bot_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("bot.id"), nullable=False)
    bookable_service_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("bookable_service.id"), nullable=False
    )
    integration_connection_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("integration_connection.id"), nullable=False
    )
    calendar_id: Mapped[str] = mapped_column(String(500), nullable=False)
    google_event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    conversation_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("conversation.id"), nullable=True
    )
    customer_name: Mapped[str] = mapped_column(String(120), nullable=False)
    customer_phone: Mapped[str] = mapped_column(String(20), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(120), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by_user_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("app_user.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, onupdate=_now
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AppointmentReminderModel(Base):
    __tablename__ = "appointment_reminder"
    __table_args__ = (
        CheckConstraint("step IN ('24h', '2h')", name="appointment_reminder_step"),
        CheckConstraint(
            "status IN ('scheduled', 'sent', 'cancelled', 'failed')",
            name="appointment_reminder_status",
        ),
        UniqueConstraint("appointment_id", "step", name="uq_appointment_reminder_step"),
        Index("ix_appointment_reminder_status_due", "status", "due_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("organization.id"), nullable=False
    )
    appointment_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("appointment.id"), nullable=False
    )
    step: Mapped[str] = mapped_column(String(8), nullable=False)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, onupdate=_now
    )
