"""Prepaid AI credits: one package per organization and an append-only ledger."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from app.infrastructure.database import Base


class CreditPlanModel(Base):
    __tablename__ = "credit_plan"
    __table_args__ = (
        CheckConstraint(
            "weekly_credits >= 0 AND monthly_credits >= weekly_credits",
            name="credit_plan_amounts",
        ),
        CheckConstraint(
            "overdraft_percent >= 0 AND overdraft_percent <= 50",
            name="credit_plan_overdraft",
        ),
    )
    organization_id: Mapped[UUID] = mapped_column(
        ForeignKey("organization.id"), primary_key=True
    )
    package_name: Mapped[str] = mapped_column(String(80))
    monthly_credits: Mapped[int] = mapped_column(Integer)
    weekly_credits: Mapped[int] = mapped_column(Integer)
    overdraft_percent: Mapped[int] = mapped_column(Integer, default=10)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[UUID | None] = mapped_column(ForeignKey("app_user.id"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class CreditLedgerModel(Base):
    __tablename__ = "credit_ledger"
    __table_args__ = (
        CheckConstraint("kind IN ('grant','adjustment')", name="credit_ledger_kind"),
        CheckConstraint("credits <> 0", name="credit_ledger_credits"),
        Index("ix_credit_ledger_org_created", "organization_id", "created_at"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(ForeignKey("organization.id"))
    kind: Mapped[str] = mapped_column(String(20))
    credits: Mapped[int] = mapped_column(Integer)
    note: Mapped[str] = mapped_column(String(200))
    actor_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("app_user.id"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
