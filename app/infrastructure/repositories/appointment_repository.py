"""PRD-025 persistence for bookable services, appointments and reminders."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.infrastructure.models.appointments import (
    AppointmentModel,
    AppointmentReminderModel,
    BookableServiceModel,
)
from app.infrastructure.models.bot import BotModel
from app.infrastructure.models.conversation import ConversationModel


class AppointmentRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def bot_belongs_to(self, organization_id: UUID, bot_id: UUID) -> bool:
        return (
            self.session.scalar(
                select(BotModel.id).where(
                    BotModel.organization_id == organization_id,
                    BotModel.id == bot_id,
                )
            )
            is not None
        )

    def lock_bot(self, organization_id: UUID, bot_id: UUID) -> bool:
        """Serialize bookings per bot so two requests cannot take one slot."""
        return (
            self.session.scalar(
                select(BotModel.id)
                .where(
                    BotModel.organization_id == organization_id, BotModel.id == bot_id
                )
                .with_for_update()
            )
            is not None
        )

    def conversation_belongs_to(
        self, organization_id: UUID, bot_id: UUID, conversation_id: UUID
    ) -> bool:
        return (
            self.session.scalar(
                select(ConversationModel.id).where(
                    ConversationModel.organization_id == organization_id,
                    ConversationModel.bot_id == bot_id,
                    ConversationModel.id == conversation_id,
                )
            )
            is not None
        )

    def service(
        self, organization_id: UUID, service_id: UUID, *, lock: bool = False
    ) -> BookableServiceModel | None:
        stmt = select(BookableServiceModel).where(
            BookableServiceModel.organization_id == organization_id,
            BookableServiceModel.id == service_id,
        )
        if lock:
            stmt = stmt.with_for_update()
        return self.session.scalar(stmt)

    def services(
        self, organization_id: UUID, bot_id: UUID | None
    ) -> list[BookableServiceModel]:
        stmt = select(BookableServiceModel).where(
            BookableServiceModel.organization_id == organization_id
        )
        if bot_id is not None:
            stmt = stmt.where(BookableServiceModel.bot_id == bot_id)
        return list(
            self.session.scalars(
                stmt.order_by(BookableServiceModel.name, BookableServiceModel.id)
            )
        )

    def appointment(
        self, organization_id: UUID, appointment_id: UUID, *, lock: bool = False
    ) -> AppointmentModel | None:
        stmt = select(AppointmentModel).where(
            AppointmentModel.organization_id == organization_id,
            AppointmentModel.id == appointment_id,
        )
        if lock:
            stmt = stmt.with_for_update()
        return self.session.scalar(stmt)

    def appointment_by_idempotency(
        self, organization_id: UUID, key: str
    ) -> AppointmentModel | None:
        return self.session.scalar(
            select(AppointmentModel).where(
                AppointmentModel.organization_id == organization_id,
                AppointmentModel.idempotency_key == key,
            )
        )

    def confirmed_between(
        self, organization_id: UUID, bot_id: UUID, start: datetime, end: datetime
    ) -> list[AppointmentModel]:
        return list(
            self.session.scalars(
                select(AppointmentModel).where(
                    AppointmentModel.organization_id == organization_id,
                    AppointmentModel.bot_id == bot_id,
                    AppointmentModel.status == "confirmed",
                    AppointmentModel.starts_at < end,
                    AppointmentModel.ends_at > start,
                )
            )
        )

    def appointments(
        self,
        organization_id: UUID,
        *,
        bot_id: UUID | None,
        starts_from: datetime | None,
        starts_before: datetime | None,
        status: str | None,
        offset: int,
        limit: int,
    ) -> tuple[list[AppointmentModel], int]:
        stmt = select(AppointmentModel).where(
            AppointmentModel.organization_id == organization_id
        )
        if bot_id is not None:
            stmt = stmt.where(AppointmentModel.bot_id == bot_id)
        if starts_from is not None:
            stmt = stmt.where(AppointmentModel.starts_at >= starts_from)
        if starts_before is not None:
            stmt = stmt.where(AppointmentModel.starts_at < starts_before)
        if status is not None:
            stmt = stmt.where(AppointmentModel.status == status)
        total = self.session.scalar(select(func.count()).select_from(stmt.subquery()))
        rows = self.session.scalars(
            stmt.order_by(AppointmentModel.starts_at, AppointmentModel.id)
            .offset(offset)
            .limit(limit)
        )
        return list(rows), int(total or 0)

    def reminders(
        self, organization_id: UUID, appointment_ids: list[UUID]
    ) -> list[AppointmentReminderModel]:
        if not appointment_ids:
            return []
        return list(
            self.session.scalars(
                select(AppointmentReminderModel)
                .where(
                    AppointmentReminderModel.organization_id == organization_id,
                    AppointmentReminderModel.appointment_id.in_(appointment_ids),
                )
                .order_by(AppointmentReminderModel.due_at)
            )
        )
