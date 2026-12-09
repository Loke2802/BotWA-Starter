"""Connects an owner's WhatsApp number from Meta's Embedded Signup popup.

Reuses WhatsAppConfigurationService for permissions, plan limits, encryption and
audit; this only adds the Graph API steps around it.
"""

import secrets
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from app.application.whatsapp_configuration.service import (
    WhatsAppConfigurationForbiddenError,
    WhatsAppConfigurationService,
)
from app.domain.access.contracts import Permission
from app.domain.user.contracts import User
from app.domain.whatsapp_configuration.contracts import (
    WhatsAppChannelConfiguration,
    WhatsAppChannelConfigurationCreate,
    WhatsAppEmbeddedSignupRequest,
)
from app.security.authorization import AuthorizationError, require_scoped_permission


class MetaOnboardingError(ValueError):
    """A Graph API step failed; `step` says which one, never any secret."""

    def __init__(self, step: str, meta_code: int | None = None) -> None:
        super().__init__(f"Meta onboarding step failed: {step}")
        self.step = step
        self.meta_code = meta_code


class EmbeddedSignupUnavailableError(ValueError):
    pass


class EmbeddedSignupPhoneError(ValueError):
    pass


@dataclass(frozen=True)
class MetaPhoneNumber:
    id: str
    display_phone_number: str
    verified_name: str


class MetaOnboardingPort(Protocol):
    def exchange_code(self, code: str) -> str: ...
    def phone_numbers(self, waba_id: str, token: str) -> list[MetaPhoneNumber]: ...
    def phone_number(self, phone_number_id: str, token: str) -> MetaPhoneNumber: ...
    def register(self, phone_number_id: str, token: str, pin: str) -> None: ...
    def subscribe(
        self, waba_id: str, token: str, callback_uri: str, verify_token: str
    ) -> None: ...


class WhatsAppEmbeddedSignupService:
    def __init__(
        self,
        configurations: WhatsAppConfigurationService,
        meta: MetaOnboardingPort | None,
        *,
        app_secret: str,
        public_api_base_url: str,
    ) -> None:
        self._configurations = configurations
        self._meta = meta
        self._app_secret = app_secret
        self._base_url = public_api_base_url.rstrip("/")

    def connect(
        self,
        organization_id: UUID,
        bot_id: UUID,
        request: WhatsAppEmbeddedSignupRequest,
        actor: User,
    ) -> WhatsAppChannelConfiguration:
        if self._meta is None or not self._app_secret or not self._base_url:
            raise EmbeddedSignupUnavailableError("embedded signup is not configured")
        # Check every permission the steps need before spending the 5-minute code.
        needed: tuple[Permission, ...] = (
            "whatsapp_config.create",
            "whatsapp_config.rotate_secrets",
            "whatsapp_config.activate",
        )
        for permission in needed:
            try:
                require_scoped_permission(actor, permission, organization_id)
            except AuthorizationError as exc:
                raise WhatsAppConfigurationForbiddenError("permission denied") from exc
        self._configurations.list(
            organization_id,
            bot_id,
            actor,
            status=None,
            phone_number_id=None,
            search=None,
            page=1,
            page_size=1,
        )

        waba_id = request.whatsapp_business_account_id
        token = self._meta.exchange_code(request.code)
        phone = self._phone(waba_id, request.phone_number_id, token)
        if not request.coexistence:
            assert request.pin is not None  # guaranteed by the request model
            self._meta.register(phone.id, token, request.pin)

        verify_token = secrets.token_urlsafe(32)
        configuration = self._configurations.create(
            organization_id,
            bot_id,
            WhatsAppChannelConfigurationCreate(
                display_name=(
                    phone.verified_name or phone.display_phone_number or "WhatsApp"
                )[:200],
                phone_number_id=phone.id,
                whatsapp_business_account_id=waba_id,
                webhook_enabled=True,
                verify_token=verify_token,
                access_token=token,
                app_secret=self._app_secret,
            ),
            actor,
        )
        try:
            # Active first: Meta checks the callback with a GET while subscribing.
            self._configurations.activate(
                organization_id, bot_id, configuration.id, actor
            )
            self._meta.subscribe(
                waba_id,
                token,
                f"{self._base_url}/webhooks/whatsapp/{configuration.public_webhook_id}",
                verify_token,
            )
        except Exception:
            # A half-connected number would look fine but never receive messages.
            self._configurations.delete(
                organization_id, bot_id, configuration.id, actor
            )
            raise
        return self._configurations.get(
            organization_id, bot_id, configuration.id, actor
        )

    def _phone(
        self, waba_id: str, phone_number_id: str | None, token: str
    ) -> MetaPhoneNumber:
        assert self._meta is not None
        if phone_number_id is not None:
            phone = self._meta.phone_number(phone_number_id, token)
            return MetaPhoneNumber(
                phone_number_id, phone.display_phone_number, phone.verified_name
            )
        # Older coexistence sessions only send the WABA id.
        numbers = [n for n in self._meta.phone_numbers(waba_id, token) if n.id]
        if len(numbers) != 1:
            raise EmbeddedSignupPhoneError(
                "expected exactly one phone number in the WhatsApp account"
            )
        return numbers[0]
