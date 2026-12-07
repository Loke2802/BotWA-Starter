from dataclasses import dataclass
from typing import Protocol

from app.domain.integration_management.contracts import (
    AvailabilityRequest,
    CalendarAvailability,
    CalendarEventDraft,
    CalendarMetadata,
)


class IntegrationProviderError(RuntimeError):
    pass


class IntegrationProviderAuthError(IntegrationProviderError):
    pass


class IntegrationProviderUnreachableError(IntegrationProviderError):
    pass


class IntegrationProviderResponseError(IntegrationProviderError):
    pass


class IntegrationProviderWriteNotGrantedError(IntegrationProviderAuthError):
    """The stored grant predates PRD-025 or the owner unticked event access."""


@dataclass(frozen=True)
class OAuthTokenResult:
    access_token: str
    refresh_token: str | None
    granted_scopes: frozenset[str] | None = None


class CalendarIntegrationAdapter(Protocol):
    provider: str

    def build_authorization_url(
        self, state: str, *, write_access: bool = False
    ) -> str: ...

    def exchange_authorization_code(self, code: str) -> OAuthTokenResult: ...

    def get_health(self, refresh_token: str) -> str | None: ...

    def get_health_with_access_token(self, access_token: str) -> None: ...

    def list_calendars(self, refresh_token: str) -> list[CalendarMetadata]: ...

    def get_calendar_metadata(
        self, refresh_token: str, calendar_id: str
    ) -> CalendarMetadata: ...

    def get_availability(
        self, refresh_token: str, request: AvailabilityRequest
    ) -> list[CalendarAvailability]: ...

    def create_event(
        self, refresh_token: str, calendar_id: str, event: CalendarEventDraft
    ) -> str: ...

    def cancel_event(
        self, refresh_token: str, calendar_id: str, event_id: str
    ) -> None: ...
