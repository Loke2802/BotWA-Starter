"""PRD-025 appointment booking on the bot's Google Calendar.

Google Calendar stays the source of occupancy: every booking re-reads free/busy
right before writing, under a per-bot lock, and writes the event with a
client-chosen id so a retry can never create a second event.
"""

import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.application.audit.writer import append_user_audit
from app.application.business_calendar.service import BusinessCalendarService
from app.application.integration_management.service import (
    BookingCalendar,
    IntegrationConflictError,
    IntegrationCredentialError,
    IntegrationManagementError,
    IntegrationManagementService,
    IntegrationNotFoundError,
    IntegrationProviderOperationError,
    IntegrationValidationError,
)
from app.domain.access.contracts import Permission
from app.domain.appointments.contracts import (
    SLOT_STEP_MINUTES,
    AppointmentCreate,
    AppointmentReminderResponse,
    AppointmentResponse,
    AppointmentSource,
    AppointmentStatus,
    BookableServiceCreate,
    BookableServiceResponse,
    BookableServiceUpdate,
    ReminderStatus,
    ReminderStep,
    Slot,
    SlotListResponse,
    SlotQuery,
)
from app.domain.appointments.slots import (
    Interval,
    SlotRules,
    compute_slots,
    slot_is_bookable,
)
from app.domain.audit.contracts import (
    AuditAction,
    AuditChangedField,
    AuditResourceType,
    ChangedFieldsMetadata,
    StatusTransitionMetadata,
)
from app.domain.audit.ports import AuditWriter
from app.domain.integration_management.contracts import CalendarEventDraft
from app.domain.user.contracts import User
from app.infrastructure.models.appointments import (
    AppointmentModel,
    AppointmentReminderModel,
    BookableServiceModel,
)
from app.infrastructure.repositories.appointment_repository import (
    AppointmentRepository,
)
from app.security.authorization import AuthorizationError, require_scoped_permission

REMINDER_OFFSETS: tuple[tuple[ReminderStep, timedelta], ...] = (
    ("24h", timedelta(hours=24)),
    ("2h", timedelta(hours=2)),
)


class AppointmentError(ValueError):
    safe_code = "APPOINTMENT_ERROR"

    def __init__(self, message: str, *, safe_code: str | None = None) -> None:
        super().__init__(message)
        if safe_code is not None:
            self.safe_code = safe_code


class AppointmentNotFoundError(AppointmentError):
    safe_code = "APPOINTMENT_NOT_FOUND"


class AppointmentForbiddenError(AppointmentError):
    safe_code = "APPOINTMENT_FORBIDDEN"


class AppointmentValidationError(AppointmentError):
    safe_code = "APPOINTMENT_INVALID"


class AppointmentConflictError(AppointmentError):
    safe_code = "APPOINTMENT_CONFLICT"


class SlotUnavailableError(AppointmentConflictError):
    safe_code = "APPOINTMENT_SLOT_UNAVAILABLE"


class BusinessHoursMissingError(AppointmentValidationError):
    safe_code = "APPOINTMENT_BUSINESS_HOURS_MISSING"


class AppointmentProviderError(AppointmentError):
    """Google failed; safe_code is the integration's safe code."""


def _integration_error(
    exc: IntegrationManagementError, message: str
) -> AppointmentError:
    """Keep the integration's safe code; only real provider failures are 502s."""
    if isinstance(exc, IntegrationNotFoundError):
        return AppointmentValidationError(
            message, safe_code="APPOINTMENT_INTEGRATION_INVALID"
        )
    if isinstance(
        exc,
        IntegrationValidationError
        | IntegrationConflictError
        | IntegrationCredentialError,
    ) or (
        isinstance(exc, IntegrationProviderOperationError)
        and exc.safe_code == "INTEGRATION_AUTH_REQUIRED"
    ):
        return AppointmentConflictError(message, safe_code=exc.safe_code)
    return AppointmentProviderError(message, safe_code=exc.safe_code)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class AppointmentService:
    def __init__(
        self,
        repository: AppointmentRepository,
        session: Session,
        integrations: IntegrationManagementService,
        business_calendar: BusinessCalendarService,
        audit_writer: AuditWriter,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.repository = repository
        self.session = session
        self.integrations = integrations
        self.business_calendar = business_calendar
        self.audit_writer = audit_writer
        self.clock = clock

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def _authorize(actor: User, permission: Permission, organization_id: UUID) -> None:
        try:
            require_scoped_permission(actor, permission, organization_id)
        except AuthorizationError as exc:
            raise AppointmentForbiddenError("appointment access denied") from exc

    def _commit(self) -> None:
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise AppointmentConflictError("appointment data conflicts") from exc
        except SQLAlchemyError as exc:
            self.session.rollback()
            raise AppointmentError("appointment persistence failed") from exc

    def _service_row(
        self, organization_id: UUID, service_id: UUID, *, lock: bool = False
    ) -> BookableServiceModel:
        row = self.repository.service(organization_id, service_id, lock=lock)
        if row is None:
            raise AppointmentNotFoundError("service not found")
        return row

    def _booking_calendar(self, row: BookableServiceModel) -> BookingCalendar:
        try:
            return self.integrations.booking_calendar(
                row.organization_id, row.integration_connection_id, row.bot_id
            )
        except IntegrationManagementError as exc:
            raise _integration_error(exc, "booking calendar unavailable") from exc

    @staticmethod
    def _rules(row: BookableServiceModel) -> SlotRules:
        return SlotRules(
            duration=timedelta(minutes=row.duration_minutes),
            buffer=timedelta(minutes=row.buffer_minutes),
            min_notice=timedelta(minutes=row.min_notice_minutes),
            max_advance=timedelta(days=row.max_advance_days),
            step=timedelta(minutes=min(SLOT_STEP_MINUTES, row.duration_minutes)),
        )

    def _open_intervals(
        self, row: BookableServiceModel, start: datetime, end: datetime
    ) -> tuple[str, list[Interval]]:
        resolved = self.business_calendar.applicable_open_intervals(
            row.organization_id, row.bot_id, start, end
        )
        if resolved is None:
            raise BusinessHoursMissingError("bot has no active business hours")
        return resolved

    def _busy(
        self,
        row: BookableServiceModel,
        calendar: BookingCalendar,
        start: datetime,
        end: datetime,
    ) -> list[Interval]:
        try:
            remote = self.integrations.booking_busy(
                row.organization_id, calendar, start, end
            )
        except IntegrationManagementError as exc:
            raise _integration_error(exc, "calendar availability failed") from exc
        local = self.repository.confirmed_between(
            row.organization_id, row.bot_id, start, end
        )
        return [(_utc(item.start), _utc(item.end)) for item in remote] + [
            (_utc(item.starts_at), _utc(item.ends_at)) for item in local
        ]

    def _audit(
        self,
        actor: User,
        organization_id: UUID,
        action: AuditAction,
        resource_type: AuditResourceType,
        resource_id: UUID,
        metadata: ChangedFieldsMetadata | StatusTransitionMetadata | None = None,
    ) -> None:
        append_user_audit(
            self.audit_writer,
            organization_id=organization_id,
            actor=actor,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            metadata=metadata,
            occurred_at=self.clock(),
        )

    def _appointment_response(
        self,
        row: AppointmentModel,
        reminders: list[AppointmentReminderModel] | None = None,
    ) -> AppointmentResponse:
        if reminders is None:
            reminders = self.repository.reminders(row.organization_id, [row.id])
        return AppointmentResponse(
            id=row.id,
            organization_id=row.organization_id,
            bot_id=row.bot_id,
            service_id=row.bookable_service_id,
            conversation_id=row.conversation_id,
            customer_name=row.customer_name,
            customer_phone=row.customer_phone,
            starts_at=_utc(row.starts_at),
            ends_at=_utc(row.ends_at),
            status=cast(AppointmentStatus, row.status),
            source=cast(AppointmentSource, row.source),
            google_event_id=row.google_event_id,
            reminders=[
                AppointmentReminderResponse(
                    step=cast(ReminderStep, item.step),
                    due_at=_utc(item.due_at),
                    status=cast(ReminderStatus, item.status),
                )
                for item in reminders
                if item.appointment_id == row.id
            ],
            created_at=_utc(row.created_at),
            cancelled_at=_utc(row.cancelled_at) if row.cancelled_at else None,
        )

    # -- bookable services -------------------------------------------------

    def create_service(
        self, organization_id: UUID, payload: BookableServiceCreate, actor: User
    ) -> BookableServiceResponse:
        self._authorize(actor, "appointments.configure", organization_id)
        if not self.repository.bot_belongs_to(organization_id, payload.bot_id):
            raise AppointmentValidationError("bot scope is invalid")
        try:
            self.integrations.booking_calendar(
                organization_id, payload.integration_id, payload.bot_id
            )
        except IntegrationManagementError as exc:
            raise _integration_error(exc, "booking calendar unavailable") from exc
        row = BookableServiceModel(
            id=uuid4(),
            organization_id=organization_id,
            bot_id=payload.bot_id,
            integration_connection_id=payload.integration_id,
            name=payload.name,
            duration_minutes=payload.duration_minutes,
            buffer_minutes=payload.buffer_minutes,
            min_notice_minutes=payload.min_notice_minutes,
            max_advance_days=payload.max_advance_days,
            reminders_enabled=payload.reminders_enabled,
            active=True,
            version=1,
            created_by_user_id=actor.id,
            updated_by_user_id=actor.id,
        )
        self.session.add(row)
        self._audit(
            actor,
            organization_id,
            "appointment_service.created",
            "appointment_service",
            row.id,
        )
        self._commit()
        return BookableServiceResponse.model_validate(self._service_fields(row))

    @staticmethod
    def _service_fields(row: BookableServiceModel) -> dict[str, object]:
        return {
            "id": row.id,
            "organization_id": row.organization_id,
            "bot_id": row.bot_id,
            "integration_id": row.integration_connection_id,
            "name": row.name,
            "duration_minutes": row.duration_minutes,
            "buffer_minutes": row.buffer_minutes,
            "min_notice_minutes": row.min_notice_minutes,
            "max_advance_days": row.max_advance_days,
            "reminders_enabled": row.reminders_enabled,
            "active": row.active,
            "version": row.version,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

    def list_services(
        self, organization_id: UUID, actor: User, *, bot_id: UUID | None = None
    ) -> list[BookableServiceResponse]:
        self._authorize(actor, "appointments.read", organization_id)
        return [
            BookableServiceResponse.model_validate(self._service_fields(row))
            for row in self.repository.services(organization_id, bot_id)
        ]

    def update_service(
        self,
        organization_id: UUID,
        service_id: UUID,
        payload: BookableServiceUpdate,
        actor: User,
    ) -> BookableServiceResponse:
        self._authorize(actor, "appointments.configure", organization_id)
        row = self._service_row(organization_id, service_id, lock=True)
        if row.version != payload.expected_version:
            self.session.rollback()
            raise AppointmentConflictError(
                "service version is stale", safe_code="APPOINTMENT_VERSION_CONFLICT"
            )
        data = payload.model_dump(exclude_unset=True, exclude={"expected_version"})
        changed: list[AuditChangedField] = []
        rule_fields = (
            "duration_minutes",
            "buffer_minutes",
            "min_notice_minutes",
            "max_advance_days",
        )
        if "name" in data and data["name"] is not None:
            row.name = data["name"]
            changed.append("name")
        if any(data.get(field) is not None for field in rule_fields):
            for field in rule_fields:
                if data.get(field) is not None:
                    setattr(row, field, data[field])
            changed.append("booking_rules")
        if data.get("reminders_enabled") is not None:
            row.reminders_enabled = bool(data["reminders_enabled"])
            changed.append("reminders_enabled")
        if data.get("active") is not None:
            row.active = bool(data["active"])
            changed.append("active")
        if changed:
            row.version += 1
            row.updated_by_user_id = actor.id
            row.updated_at = self.clock()
            self._audit(
                actor,
                organization_id,
                "appointment_service.updated",
                "appointment_service",
                row.id,
                ChangedFieldsMetadata(changed_fields=tuple(changed)),
            )
        self._commit()
        return BookableServiceResponse.model_validate(self._service_fields(row))

    # -- availability ------------------------------------------------------

    def list_slots(
        self,
        organization_id: UUID,
        service_id: UUID,
        query: SlotQuery,
        actor: User,
    ) -> SlotListResponse:
        self._authorize(actor, "appointments.read", organization_id)
        row = self._service_row(organization_id, service_id)
        if not row.active:
            raise AppointmentConflictError(
                "service is inactive", safe_code="APPOINTMENT_SERVICE_INACTIVE"
            )
        rules = self._rules(row)
        start, end = _utc(query.start), _utc(query.end)
        timezone, open_intervals = self._open_intervals(row, start, end)
        calendar = self._booking_calendar(row)
        busy = self._busy(row, calendar, start - rules.buffer, end + rules.buffer)
        slots = compute_slots(
            rules=rules,
            now=self.clock(),
            window_start=start,
            window_end=end,
            open_intervals=open_intervals,
            busy=busy,
        )
        return SlotListResponse(
            service_id=row.id,
            timezone=timezone,
            slots=[
                Slot(start=slot_start, end=slot_end) for slot_start, slot_end in slots
            ],
        )

    # -- booking -----------------------------------------------------------

    @staticmethod
    def _request_hash(payload: AppointmentCreate) -> str:
        canonical = payload.model_dump(mode="json", exclude={"idempotency_key"})
        canonical["start"] = _utc(payload.start).isoformat()
        encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def book(
        self, organization_id: UUID, payload: AppointmentCreate, actor: User
    ) -> AppointmentResponse:
        self._authorize(actor, "appointments.book", organization_id)
        return self._book(organization_id, payload, actor=actor, source="portal")

    def _book(
        self,
        organization_id: UUID,
        payload: AppointmentCreate,
        *,
        actor: User,
        source: AppointmentSource,
    ) -> AppointmentResponse:
        request_hash = self._request_hash(payload)
        existing = self.repository.appointment_by_idempotency(
            organization_id, payload.idempotency_key
        )
        if existing is not None:
            if existing.request_hash != request_hash:
                raise AppointmentConflictError(
                    "idempotency key reused",
                    safe_code="APPOINTMENT_IDEMPOTENCY_CONFLICT",
                )
            return self._appointment_response(existing)

        row = self._service_row(organization_id, payload.service_id)
        if not row.active:
            raise AppointmentConflictError(
                "service is inactive", safe_code="APPOINTMENT_SERVICE_INACTIVE"
            )
        if payload.conversation_id is not None and not (
            self.repository.conversation_belongs_to(
                organization_id, row.bot_id, payload.conversation_id
            )
        ):
            raise AppointmentValidationError("conversation scope is invalid")
        rules = self._rules(row)
        start = _utc(payload.start)
        end = start + rules.duration
        calendar = self._booking_calendar(row)

        # Serialize bookings for this bot until commit, then re-read occupancy.
        self.repository.lock_bot(organization_id, row.bot_id)
        timezone, open_intervals = self._open_intervals(row, start, end)
        busy = self._busy(row, calendar, start - rules.buffer, end + rules.buffer)
        now = self.clock()
        if not slot_is_bookable(
            rules=rules,
            now=now,
            start=start,
            open_intervals=open_intervals,
            busy=busy,
        ):
            self.session.rollback()
            raise SlotUnavailableError("slot is no longer available")

        appointment_id = uuid4()
        event_id = appointment_id.hex
        description = (
            f"Cliente: {payload.customer_name}\nWhatsApp: +{payload.customer_phone}"
        )
        if payload.note:
            description += f"\nNota: {payload.note}"
        description += "\nAgendado por Luri"
        draft = CalendarEventDraft(
            event_id=event_id,
            summary=f"{row.name} - {payload.customer_name}",
            description=description,
            start=start,
            end=end,
            timezone=timezone,
            appointment_id=appointment_id,
        )
        try:
            self.integrations.booking_create_event(organization_id, calendar, draft)
        except IntegrationManagementError as exc:
            self.session.rollback()
            raise _integration_error(
                exc, "calendar event could not be created"
            ) from exc

        appointment = AppointmentModel(
            id=appointment_id,
            organization_id=organization_id,
            bot_id=row.bot_id,
            bookable_service_id=row.id,
            integration_connection_id=calendar.integration_id,
            calendar_id=calendar.calendar_id,
            google_event_id=event_id,
            conversation_id=payload.conversation_id,
            customer_name=payload.customer_name,
            customer_phone=payload.customer_phone,
            note=payload.note,
            starts_at=start,
            ends_at=end,
            status="confirmed",
            source=source,
            idempotency_key=payload.idempotency_key,
            request_hash=request_hash,
            version=1,
            created_by_user_id=actor.id,
        )
        reminders: list[AppointmentReminderModel] = []
        if row.reminders_enabled:
            for step, offset in REMINDER_OFFSETS:
                due_at = start - offset
                if due_at > now:
                    reminders.append(
                        AppointmentReminderModel(
                            id=uuid4(),
                            organization_id=organization_id,
                            appointment_id=appointment_id,
                            step=step,
                            due_at=due_at,
                            status="scheduled",
                        )
                    )
        try:
            self.session.add(appointment)
            self.session.flush()
            self.session.add_all(reminders)
            self._audit(
                actor,
                organization_id,
                "appointment.booked",
                "appointment",
                appointment_id,
            )
            self._commit()
        except (AppointmentError, SQLAlchemyError) as exc:
            self.session.rollback()
            self._compensate(organization_id, calendar, event_id)
            if isinstance(exc, IntegrityError | AppointmentConflictError):
                raise SlotUnavailableError("slot is no longer available") from exc
            if isinstance(exc, AppointmentError):
                raise
            raise AppointmentError("appointment persistence failed") from exc
        return self._appointment_response(appointment, reminders)

    def _compensate(
        self, organization_id: UUID, calendar: BookingCalendar, event_id: str
    ) -> None:
        """Best effort: never leave a Google event without its appointment."""
        try:
            self.integrations.booking_cancel_event(organization_id, calendar, event_id)
        except IntegrationManagementError:
            return

    # -- reading and cancelling ---------------------------------------------

    def list_appointments(
        self,
        organization_id: UUID,
        actor: User,
        *,
        bot_id: UUID | None,
        starts_from: datetime | None,
        starts_before: datetime | None,
        status: AppointmentStatus | None,
        offset: int,
        limit: int,
    ) -> tuple[list[AppointmentResponse], int]:
        self._authorize(actor, "appointments.read", organization_id)
        rows, total = self.repository.appointments(
            organization_id,
            bot_id=bot_id,
            starts_from=_utc(starts_from) if starts_from else None,
            starts_before=_utc(starts_before) if starts_before else None,
            status=status,
            offset=offset,
            limit=limit,
        )
        reminders = self.repository.reminders(organization_id, [row.id for row in rows])
        return [self._appointment_response(row, reminders) for row in rows], total

    def get_appointment(
        self, organization_id: UUID, appointment_id: UUID, actor: User
    ) -> AppointmentResponse:
        self._authorize(actor, "appointments.read", organization_id)
        row = self.repository.appointment(organization_id, appointment_id)
        if row is None:
            raise AppointmentNotFoundError("appointment not found")
        return self._appointment_response(row)

    def cancel(
        self, organization_id: UUID, appointment_id: UUID, actor: User
    ) -> AppointmentResponse:
        self._authorize(actor, "appointments.book", organization_id)
        row = self.repository.appointment(organization_id, appointment_id, lock=True)
        if row is None:
            raise AppointmentNotFoundError("appointment not found")
        if row.status == "cancelled":
            self.session.rollback()
            return self._appointment_response(row)
        if row.status != "confirmed":
            self.session.rollback()
            raise AppointmentConflictError(
                "appointment is already closed", safe_code="APPOINTMENT_CLOSED"
            )
        calendar = BookingCalendar(row.integration_connection_id, row.calendar_id)
        try:
            self.integrations.booking_cancel_event(
                organization_id, calendar, row.google_event_id
            )
        except IntegrationManagementError as exc:
            self.session.rollback()
            raise _integration_error(
                exc, "calendar event could not be cancelled"
            ) from exc
        now = self.clock()
        row.status = "cancelled"
        row.cancelled_at = now
        row.version += 1
        reminders = self.repository.reminders(organization_id, [row.id])
        for reminder in reminders:
            if reminder.status == "scheduled":
                reminder.status = "cancelled"
        self._audit(
            actor,
            organization_id,
            "appointment.cancelled",
            "appointment",
            row.id,
            StatusTransitionMetadata(from_status="confirmed", to_status="cancelled"),
        )
        self._commit()
        return self._appointment_response(row, reminders)
