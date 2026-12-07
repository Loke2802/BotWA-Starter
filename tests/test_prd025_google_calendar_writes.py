import json
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import httpx
import pytest
from app.application.integration_management.providers import (
    IntegrationProviderResponseError,
    IntegrationProviderWriteNotGrantedError,
)
from app.domain.integration_management.contracts import (
    CalendarEventDraft,
    GoogleCalendarConfiguration,
    IntegrationConnectionCreate,
)
from app.infrastructure.integrations.google_calendar import (
    GOOGLE_CALENDAR_SCOPES,
    GOOGLE_CALENDAR_WRITE_SCOPE,
    GoogleCalendarAdapter,
)
from pydantic import ValidationError

READ_AND_WRITE = " ".join((*GOOGLE_CALENDAR_SCOPES, GOOGLE_CALENDAR_WRITE_SCOPE))


def _adapter(handler: httpx.MockTransport) -> GoogleCalendarAdapter:
    return GoogleCalendarAdapter(
        client_id="client",
        client_secret="secret",
        redirect_uri="https://luri.example/callback",
        timeout_seconds=1,
        transport=handler,
    )


def _draft() -> CalendarEventDraft:
    appointment_id = uuid4()
    start = datetime(2026, 12, 10, 15, tzinfo=UTC)
    return CalendarEventDraft(
        event_id=appointment_id.hex,
        summary="Consulta - Ana",
        description="WhatsApp: +51999999999",
        start=start,
        end=start + timedelta(minutes=30),
        timezone="America/Lima",
        appointment_id=appointment_id,
    )


def _token(scope: str | None) -> httpx.Response:
    body: dict[str, object] = {"access_token": "access"}
    if scope is not None:
        body["scope"] = scope
    return httpx.Response(200, json=body)


def test_write_scope_is_requested_only_for_write_connections() -> None:
    adapter = _adapter(httpx.MockTransport(lambda _: httpx.Response(500)))
    read_only = parse_qs(urlparse(adapter.build_authorization_url("s")).query)
    write = parse_qs(
        urlparse(adapter.build_authorization_url("s", write_access=True)).query
    )
    assert GOOGLE_CALENDAR_WRITE_SCOPE not in read_only["scope"][0].split()
    assert GOOGLE_CALENDAR_WRITE_SCOPE in write["scope"][0].split()
    assert GOOGLE_CALENDAR_WRITE_SCOPE.endswith("calendar.events.owned")


def test_create_event_uses_client_id_and_skips_guest_notifications() -> None:
    seen: list[httpx.Request] = []
    draft = _draft()

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/token"):
            return _token(READ_AND_WRITE)
        return httpx.Response(200, json={"id": draft.event_id})

    assert _adapter(httpx.MockTransport(handler)).create_event(
        "refresh", "team@example.com", draft
    ) == (draft.event_id)
    insert = seen[1]
    assert insert.method == "POST"
    assert insert.url.raw_path.startswith(
        b"/calendar/v3/calendars/team%40example.com/events?"
    )
    assert insert.url.params["sendUpdates"] == "none"
    body = json.loads(insert.content)
    assert body["id"] == draft.event_id
    assert body["start"]["timeZone"] == "America/Lima"
    assert body["extendedProperties"]["private"]["luri_appointment_id"] == str(
        draft.appointment_id
    )


def test_create_event_conflict_means_the_retry_already_exists() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token"):
            return _token(READ_AND_WRITE)
        return httpx.Response(409, json={"error": "duplicate"})

    draft = _draft()
    assert (
        _adapter(httpx.MockTransport(handler)).create_event("r", "primary", draft)
        == draft.event_id
    )


@pytest.mark.parametrize("scope", [None, " ".join(GOOGLE_CALENDAR_SCOPES)])
def test_writes_require_the_granted_write_scope(scope: str | None) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return _token(scope)

    adapter = _adapter(httpx.MockTransport(handler))
    with pytest.raises(IntegrationProviderWriteNotGrantedError):
        adapter.create_event("r", "primary", _draft())
    with pytest.raises(IntegrationProviderWriteNotGrantedError):
        adapter.cancel_event("r", "primary", "abc12345")
    assert all(path.endswith("/token") for path in calls)


@pytest.mark.parametrize("status_code", [204, 404, 410])
def test_cancel_event_is_idempotent(status_code: int) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/token"):
            return _token(READ_AND_WRITE)
        return httpx.Response(status_code)

    _adapter(httpx.MockTransport(handler)).cancel_event("r", "primary", "abc12345")
    assert seen[1].method == "DELETE"
    assert seen[1].url.path == "/calendar/v3/calendars/primary/events/abc12345"


def test_cancel_event_provider_failure_is_safe() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token"):
            return _token(READ_AND_WRITE)
        return httpx.Response(500)

    with pytest.raises(IntegrationProviderResponseError):
        _adapter(httpx.MockTransport(handler)).cancel_event("r", "primary", "abc12345")


def test_write_capability_and_read_only_flag_must_agree() -> None:
    with pytest.raises(ValidationError):
        IntegrationConnectionCreate(
            name="Agenda",
            integration_type="calendar",
            provider="google_calendar",
            capabilities=["calendar.events.write"],
            configuration=GoogleCalendarConfiguration(read_only=True),
        )
    with pytest.raises(ValidationError):
        IntegrationConnectionCreate(
            name="Agenda",
            integration_type="calendar",
            provider="google_calendar",
            capabilities=["calendar.availability.read"],
            configuration=GoogleCalendarConfiguration(read_only=False),
        )
    created = IntegrationConnectionCreate(
        name="Agenda",
        integration_type="calendar",
        provider="google_calendar",
        capabilities=["calendar.availability.read", "calendar.events.write"],
        configuration=GoogleCalendarConfiguration(
            calendar_id="primary", read_only=False
        ),
    )
    assert created.configuration.read_only is False


def test_event_ids_must_be_google_base32hex() -> None:
    with pytest.raises(ValidationError):
        CalendarEventDraft(
            event_id="Not-Valid",
            summary="x",
            start=datetime(2026, 12, 10, 15, tzinfo=UTC),
            end=datetime(2026, 12, 10, 16, tzinfo=UTC),
            timezone="UTC",
            appointment_id=uuid4(),
        )
