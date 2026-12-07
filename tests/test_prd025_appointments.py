from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

import pytest
from app.application.appointments.service import (
    AppointmentConflictError,
    AppointmentForbiddenError,
    AppointmentProviderError,
    AppointmentService,
    AppointmentValidationError,
    BusinessHoursMissingError,
    SlotUnavailableError,
)
from app.application.business_calendar.service import BusinessCalendarService
from app.application.integration_management.oauth_state import OAuthStateSigner
from app.application.integration_management.providers import (
    IntegrationProviderUnreachableError,
    IntegrationProviderWriteNotGrantedError,
)
from app.application.integration_management.service import (
    IntegrationManagementService,
    IntegrationValidationError,
)
from app.domain.access.contracts import ROLE_PERMISSIONS
from app.domain.appointments.contracts import (
    AppointmentCreate,
    BookableServiceCreate,
    BookableServiceUpdate,
    SlotQuery,
)
from app.domain.integration_management.contracts import (
    AvailabilityRequest,
    BusyInterval,
    CalendarAvailability,
    CalendarEventDraft,
    GoogleCalendarConfiguration,
    IntegrationConnectionCreate,
    IntegrationConnectionUpdate,
    IntegrationCredentialInput,
)
from app.domain.user.contracts import User
from app.infrastructure.database import Base
from app.infrastructure.integrations.registry import IntegrationProviderRegistry
from app.infrastructure.models.appointments import AppointmentModel
from app.infrastructure.models.audit import AuditEventModel
from app.infrastructure.models.bot import BotModel
from app.infrastructure.models.organization import OrganizationModel
from app.infrastructure.models.user import UserModel
from app.infrastructure.repositories.appointment_repository import (
    AppointmentRepository,
)
from app.infrastructure.repositories.audit_repository import SqlAlchemyAuditRepository
from app.infrastructure.repositories.integration_management_repository import (
    IntegrationManagementRepository,
)
from app.security.secret_cipher import EnvironmentSecretCipher
from pydantic import SecretStr
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from tests.plan_support import allow_all_plan_enforcement
from tests.test_prd013_integration_management import (
    FakeGoogleCalendarAdapter,
    _actor,
    _key,
)

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)  # 07:00 in Lima
LIMA = "America/Lima"


class BookingAdapter(FakeGoogleCalendarAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.busy: list[BusyInterval] = []
        self.create_failure: Exception | None = None

    def get_availability(
        self, refresh_token: str, request: AvailabilityRequest
    ) -> list[CalendarAvailability]:
        return [
            CalendarAvailability(start=request.start, end=request.end, busy=self.busy)
        ]

    def create_event(
        self, refresh_token: str, calendar_id: str, event: CalendarEventDraft
    ) -> str:
        if self.create_failure is not None:
            raise self.create_failure
        return super().create_event(refresh_token, calendar_id, event)


class FakeBusinessHours:
    """Open 09:00-18:00 Lima (14:00-23:00 UTC) every day, unless disabled."""

    def __init__(self) -> None:
        self.configured = True

    def applicable_open_intervals(
        self,
        organization_id: UUID,
        bot_id: UUID,
        window_start: datetime,
        window_end: datetime,
    ) -> tuple[str, list[tuple[datetime, datetime]]] | None:
        if not self.configured:
            return None
        intervals = []
        day = window_start.astimezone(UTC).replace(hour=0, minute=0)
        while day < window_end:
            start = max(day + timedelta(hours=14), window_start)
            end = min(day + timedelta(hours=23), window_end)
            if start < end:
                intervals.append((start, end))
            day += timedelta(days=1)
        return LIMA, intervals


class World:
    def __init__(self, session: Session) -> None:
        organization_id, bot_id = uuid4(), uuid4()
        actor = _actor(organization_id)
        # Flush parents first so the foreign keys hold on PostgreSQL too.
        for row in (
            OrganizationModel(
                id=organization_id,
                name="Kalivur",
                slug=str(organization_id)[:12],
                status="active",
            ),
            BotModel(
                id=bot_id,
                organization_id=organization_id,
                name="Luri",
                slug="luri",
                status="active",
            ),
            UserModel(
                id=actor.id,
                organization_id=organization_id,
                email=actor.email,
                password_hash="x",
                role=actor.role,
                status="active",
            ),
        ):
            session.add(row)
            session.flush()
        session.commit()
        self.adapter = BookingAdapter()
        integrations = IntegrationManagementService(
            IntegrationManagementRepository(session),
            session,
            EnvironmentSecretCipher(_key()),
            OAuthStateSigner(secret_key="s" * 32),
            IntegrationProviderRegistry((self.adapter,)),
            SqlAlchemyAuditRepository(session),
            allow_all_plan_enforcement(),
        )
        self.session = session
        self.integrations = integrations
        self.actor = actor
        self.organization_id = organization_id
        self.bot_id = bot_id
        self.hours = FakeBusinessHours()
        self.service = AppointmentService(
            AppointmentRepository(session),
            session,
            integrations,
            cast(BusinessCalendarService, self.hours),
            SqlAlchemyAuditRepository(session),
            clock=lambda: NOW,
        )
        self.integration_id = self._connection()

    def _connection(self, *, write: bool = True) -> UUID:
        capabilities: list[str] = ["calendar.availability.read"]
        if write:
            capabilities.append("calendar.events.write")
        created = self.integrations.create(
            self.organization_id,
            IntegrationConnectionCreate.model_validate(
                {
                    "name": f"Agenda {uuid4()}",
                    "bot_id": self.bot_id,
                    "integration_type": "calendar",
                    "provider": "google_calendar",
                    "capabilities": capabilities,
                    "configuration": {
                        "calendar_id": "agenda@example.com",
                        "read_only": not write,
                    },
                }
            ),
            self.actor,
        )
        self.integrations.update_credentials(
            self.organization_id,
            created.id,
            IntegrationCredentialInput(refresh_token=SecretStr("refresh")),
            self.actor,
        )
        self.integrations.activate(self.organization_id, created.id, self.actor)
        return created.id

    def user(self, role: str) -> User:
        """A persisted actor, so audit and creator foreign keys hold on PostgreSQL."""
        actor = _actor(self.organization_id, role)
        self.session.add(
            UserModel(
                id=actor.id,
                organization_id=self.organization_id,
                email=actor.email,
                password_hash="x",
                role=actor.role,
                status="active",
            )
        )
        self.session.commit()
        return actor

    def create_service(self, **overrides: object) -> UUID:
        payload = {
            "bot_id": self.bot_id,
            "integration_id": self.integration_id,
            "name": "Consulta",
            "duration_minutes": 30,
            "buffer_minutes": 0,
            "min_notice_minutes": 60,
            "max_advance_days": 30,
            **overrides,
        }
        return self.service.create_service(
            self.organization_id,
            BookableServiceCreate.model_validate(payload),
            self.actor,
        ).id

    def booking(
        self, service_id: UUID, start: datetime, key: str = "key-0001"
    ) -> AppointmentCreate:
        return AppointmentCreate(
            service_id=service_id,
            start=start,
            customer_name="Ana",
            customer_phone="51999999999",
            idempotency_key=key,
        )


@pytest.fixture
def world() -> Generator[World]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    try:
        yield World(db)
    finally:
        db.close()
        engine.dispose()


def _tomorrow(hour_utc: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 8, hour_utc, minute, tzinfo=UTC)


def test_rbac_grants_booking_to_operators_and_configuration_to_admins() -> None:
    assert {"appointments.read", "appointments.book", "appointments.configure"} <= (
        ROLE_PERMISSIONS["organization_admin"]
    )
    assert {"appointments.read", "appointments.book"} <= ROLE_PERMISSIONS["operator"]
    assert "appointments.configure" not in ROLE_PERMISSIONS["operator"]
    assert ROLE_PERMISSIONS["viewer"] & {
        "appointments.read",
        "appointments.book",
        "appointments.configure",
    } == {"appointments.read"}


def test_service_requires_a_writable_bot_calendar(world: World) -> None:
    read_only = world._connection(write=False)
    with pytest.raises(AppointmentConflictError) as excinfo:
        world.create_service(integration_id=read_only)
    assert excinfo.value.safe_code == "INTEGRATION_CONFIGURATION_INVALID"
    with pytest.raises(AppointmentValidationError):
        world.create_service(integration_id=uuid4())
    with pytest.raises(AppointmentForbiddenError):
        world.service.create_service(
            world.organization_id,
            BookableServiceCreate(
                bot_id=world.bot_id,
                integration_id=world.integration_id,
                name="X",
                duration_minutes=30,
            ),
            _actor(world.organization_id, "operator"),
        )


def test_oauth_requests_event_access_only_for_write_connections(world: World) -> None:
    world.integrations.start_google_oauth(
        world.organization_id, world.integration_id, world.actor
    )
    assert world.adapter.write_access_requested is True
    read_only = world._connection(write=False)
    world.integrations.start_google_oauth(world.organization_id, read_only, world.actor)
    assert world.adapter.write_access_requested is False


def test_integration_update_keeps_write_contract_consistent(world: World) -> None:
    world.integrations.deactivate(
        world.organization_id, world.integration_id, world.actor
    )
    with pytest.raises(IntegrationValidationError):
        world.integrations.update(
            world.organization_id,
            world.integration_id,
            IntegrationConnectionUpdate(capabilities=["calendar.availability.read"]),
            world.actor,
        )
    updated = world.integrations.update(
        world.organization_id,
        world.integration_id,
        IntegrationConnectionUpdate(
            capabilities=["calendar.availability.read"],
            configuration=GoogleCalendarConfiguration(
                calendar_id="agenda@example.com", read_only=True
            ),
        ),
        world.actor,
    )
    assert updated.configuration.read_only is True


def test_slots_respect_hours_notice_buffer_and_google_busy_time(world: World) -> None:
    service_id = world.create_service(buffer_minutes=15)
    world.adapter.busy = [BusyInterval(start=_tomorrow(15), end=_tomorrow(16))]
    result = world.service.list_slots(
        world.organization_id,
        service_id,
        SlotQuery(start=_tomorrow(13), end=_tomorrow(17)),
        world.actor,
    )
    starts = [slot.start for slot in result.slots]
    assert result.timezone == LIMA
    # Opens 14:00 UTC; 15:00-16:00 busy plus 15 min buffer on both sides.
    assert starts == [
        _tomorrow(14),
        _tomorrow(14, 15),
        _tomorrow(16, 15),
        _tomorrow(16, 30),
    ]
    assert all(slot.end - slot.start == timedelta(minutes=30) for slot in result.slots)


def test_slots_need_business_hours(world: World) -> None:
    service_id = world.create_service()
    world.hours.configured = False
    with pytest.raises(BusinessHoursMissingError):
        world.service.list_slots(
            world.organization_id,
            service_id,
            SlotQuery(start=_tomorrow(13), end=_tomorrow(17)),
            world.actor,
        )


def test_book_creates_event_appointment_and_reminders(world: World) -> None:
    service_id = world.create_service()
    booked = world.service.book(
        world.organization_id, world.booking(service_id, _tomorrow(15)), world.actor
    )
    assert booked.status == "confirmed"
    assert booked.ends_at == _tomorrow(15, 30)
    assert booked.google_event_id == booked.id.hex
    calendar_id, event = world.adapter.created_events[-1]
    assert calendar_id == "agenda@example.com"
    assert event.event_id == booked.id.hex
    assert event.timezone == LIMA
    assert [(item.step, item.due_at) for item in booked.reminders] == [
        ("24h", _tomorrow(15) - timedelta(hours=24)),
        ("2h", _tomorrow(13)),
    ]
    actions = set(world.session.scalars(select(AuditEventModel.action)))
    assert {"appointment_service.created", "appointment.booked"} <= actions


def test_reminders_in_the_past_are_skipped_and_can_be_disabled(world: World) -> None:
    service_id = world.create_service()
    soon = world.service.book(
        world.organization_id,
        world.booking(service_id, datetime(2026, 12, 7, 15, tzinfo=UTC), "key-soon"),
        world.actor,
    )
    assert [item.step for item in soon.reminders] == ["2h"]
    quiet = world.create_service(name="Sin recordatorio", reminders_enabled=False)
    booked = world.service.book(
        world.organization_id,
        world.booking(quiet, _tomorrow(18), "key-quiet"),
        world.actor,
    )
    assert booked.reminders == []


def test_book_is_idempotent_and_rejects_reused_keys(world: World) -> None:
    service_id = world.create_service()
    request = world.booking(service_id, _tomorrow(15))
    first = world.service.book(world.organization_id, request, world.actor)
    again = world.service.book(world.organization_id, request, world.actor)
    assert again.id == first.id
    assert len(world.adapter.created_events) == 1
    with pytest.raises(AppointmentConflictError) as excinfo:
        world.service.book(
            world.organization_id,
            world.booking(service_id, _tomorrow(16)),
            world.actor,
        )
    assert excinfo.value.safe_code == "APPOINTMENT_IDEMPOTENCY_CONFLICT"


@pytest.mark.parametrize(
    "start",
    [
        _tomorrow(13),  # before opening
        _tomorrow(22, 45),  # runs past closing
        datetime(2026, 12, 7, 12, 30, tzinfo=UTC),  # inside minimum notice
        datetime(2027, 2, 1, 15, tzinfo=UTC),  # beyond max advance
    ],
)
def test_book_rejects_slots_outside_the_rules(world: World, start: datetime) -> None:
    service_id = world.create_service()
    with pytest.raises(SlotUnavailableError):
        world.service.book(
            world.organization_id, world.booking(service_id, start), world.actor
        )
    assert world.adapter.created_events == []


def test_book_never_double_books(world: World) -> None:
    service_id = world.create_service()
    world.service.book(
        world.organization_id, world.booking(service_id, _tomorrow(15)), world.actor
    )
    # Overlaps the local appointment even if Google has not reported it yet.
    with pytest.raises(SlotUnavailableError):
        world.service.book(
            world.organization_id,
            world.booking(service_id, _tomorrow(15, 15), "key-0002"),
            world.actor,
        )
    world.adapter.busy = [BusyInterval(start=_tomorrow(17), end=_tomorrow(18))]
    with pytest.raises(SlotUnavailableError):
        world.service.book(
            world.organization_id,
            world.booking(service_id, _tomorrow(17, 30), "key-0003"),
            world.actor,
        )
    assert len(world.adapter.created_events) == 1


def test_missing_write_grant_asks_to_reconnect(world: World) -> None:
    service_id = world.create_service()
    world.adapter.create_failure = IntegrationProviderWriteNotGrantedError("x")
    with pytest.raises(AppointmentConflictError) as excinfo:
        world.service.book(
            world.organization_id, world.booking(service_id, _tomorrow(15)), world.actor
        )
    assert excinfo.value.safe_code == "INTEGRATION_AUTH_REQUIRED"
    world.adapter.create_failure = IntegrationProviderUnreachableError("x")
    with pytest.raises(AppointmentProviderError) as provider_error:
        world.service.book(
            world.organization_id, world.booking(service_id, _tomorrow(15)), world.actor
        )
    assert provider_error.value.safe_code == "INTEGRATION_UNREACHABLE"
    assert world.session.scalars(select(AppointmentModel)).all() == []


def test_cancel_deletes_event_and_reminders_and_frees_the_slot(world: World) -> None:
    service_id = world.create_service()
    booked = world.service.book(
        world.organization_id, world.booking(service_id, _tomorrow(15)), world.actor
    )
    operator = world.user("operator")
    cancelled = world.service.cancel(world.organization_id, booked.id, operator)
    assert cancelled.status == "cancelled"
    assert cancelled.cancelled_at == NOW
    assert {item.status for item in cancelled.reminders} == {"cancelled"}
    assert world.adapter.cancelled_events == [("agenda@example.com", booked.id.hex)]
    # Cancelling twice is a no-op, and the slot can be booked again.
    world.service.cancel(world.organization_id, booked.id, operator)
    assert len(world.adapter.cancelled_events) == 1
    rebooked = world.service.book(
        world.organization_id,
        world.booking(service_id, _tomorrow(15), "key-again"),
        world.actor,
    )
    assert rebooked.status == "confirmed"
    listed, total = world.service.list_appointments(
        world.organization_id,
        world.actor,
        bot_id=world.bot_id,
        starts_from=None,
        starts_before=None,
        status="confirmed",
        offset=0,
        limit=10,
    )
    assert total == 1 and listed[0].id == rebooked.id


def test_inactive_services_and_stale_versions_are_rejected(world: World) -> None:
    service_id = world.create_service()
    updated = world.service.update_service(
        world.organization_id,
        service_id,
        BookableServiceUpdate(expected_version=1, active=False, duration_minutes=45),
        world.actor,
    )
    assert updated.version == 2 and updated.duration_minutes == 45
    with pytest.raises(AppointmentConflictError) as stale:
        world.service.update_service(
            world.organization_id,
            service_id,
            BookableServiceUpdate(expected_version=1, active=True),
            world.actor,
        )
    assert stale.value.safe_code == "APPOINTMENT_VERSION_CONFLICT"
    with pytest.raises(AppointmentConflictError) as inactive:
        world.service.book(
            world.organization_id, world.booking(service_id, _tomorrow(15)), world.actor
        )
    assert inactive.value.safe_code == "APPOINTMENT_SERVICE_INACTIVE"


def test_other_tenants_cannot_see_or_cancel(world: World) -> None:
    service_id = world.create_service()
    booked = world.service.book(
        world.organization_id, world.booking(service_id, _tomorrow(15)), world.actor
    )
    stranger = _actor(uuid4())
    with pytest.raises(AppointmentForbiddenError):
        world.service.cancel(world.organization_id, booked.id, stranger)
    with pytest.raises(AppointmentForbiddenError):
        world.service.list_services(world.organization_id, stranger)
    assert world.adapter.cancelled_events == []
    assert isinstance(world.integrations, IntegrationManagementService)
