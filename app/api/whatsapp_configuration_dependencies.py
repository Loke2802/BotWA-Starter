from collections.abc import Generator
from typing import Annotated

from fastapi import Depends, HTTPException, status

from app.application.plans.service import PlanEnforcementService
from app.application.whatsapp_configuration.embedded_signup import (
    MetaOnboardingPort,
    WhatsAppEmbeddedSignupService,
)
from app.application.whatsapp_configuration.resolver import (
    WhatsAppChannelResolver,
)
from app.application.whatsapp_configuration.service import (
    WhatsAppConfigurationService,
)
from app.application.whatsapp_configuration.signature import (
    WhatsAppWebhookSignatureVerifier,
)
from app.application.whatsapp_configuration.webhook import (
    WhatsAppWebhookValidationService,
)
from app.infrastructure.database import get_session
from app.infrastructure.repositories.audit_repository import SqlAlchemyAuditRepository
from app.infrastructure.repositories.bot_repository import BotRepository
from app.infrastructure.repositories.organization_repository import (
    OrganizationRepository,
)
from app.infrastructure.repositories.plan_repository import SqlAlchemyPlanRepository
from app.infrastructure.repositories.whatsapp_configuration_repository import (
    SqlAlchemyWhatsAppConfigurationRepository,
)
from app.infrastructure.settings import Settings, get_settings
from app.infrastructure.whatsapp.meta_onboarding_client import MetaOnboardingClient
from app.security.secret_cipher import (
    EnvironmentSecretCipher,
    SecretCipher,
    SecretCipherConfigurationError,
)


def get_whatsapp_secret_cipher() -> SecretCipher:
    try:
        return EnvironmentSecretCipher.from_settings(get_settings())
    except SecretCipherConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="WhatsApp secret encryption is unavailable",
        ) from exc


def get_whatsapp_configuration_service() -> Generator[WhatsAppConfigurationService]:
    session_generator = get_session()
    session = next(session_generator)
    try:
        yield WhatsAppConfigurationService(
            repository=SqlAlchemyWhatsAppConfigurationRepository(session),
            bot_repository=BotRepository(session),
            organization_repository=OrganizationRepository(session),
            secret_cipher=get_whatsapp_secret_cipher(),
            session=session,
            plan_enforcement=PlanEnforcementService(SqlAlchemyPlanRepository(session)),
            audit_writer=SqlAlchemyAuditRepository(session),
        )
    finally:
        session_generator.close()


def get_whatsapp_channel_resolver() -> Generator[WhatsAppChannelResolver]:
    session_generator = get_session()
    session = next(session_generator)
    try:
        yield WhatsAppChannelResolver(
            SqlAlchemyWhatsAppConfigurationRepository(session),
        )
    finally:
        session_generator.close()


def get_whatsapp_webhook_validation_service() -> (
    Generator[WhatsAppWebhookValidationService]
):
    session_generator = get_session()
    session = next(session_generator)
    try:
        yield WhatsAppWebhookValidationService(
            repository=SqlAlchemyWhatsAppConfigurationRepository(session),
            secret_cipher=get_whatsapp_secret_cipher(),
            signature_verifier=WhatsAppWebhookSignatureVerifier(),
        )
    finally:
        session_generator.close()


def embedded_signup_enabled(settings: Settings) -> bool:
    return bool(
        settings.meta_app_id
        and settings.meta_app_secret is not None
        and settings.meta_app_secret.get_secret_value()
        and settings.meta_embedded_signup_config_id
        and settings.public_api_base_url
    )


def get_meta_onboarding_client() -> MetaOnboardingPort | None:
    settings = get_settings()
    if not embedded_signup_enabled(settings):
        return None
    assert settings.meta_app_secret is not None
    return MetaOnboardingClient(
        app_id=settings.meta_app_id,
        app_secret=settings.meta_app_secret.get_secret_value(),
        api_version=settings.whatsapp_api_version,
        timeout_seconds=settings.whatsapp_meta_timeout_seconds,
    )


def get_whatsapp_embedded_signup_service(
    configurations: Annotated[
        WhatsAppConfigurationService, Depends(get_whatsapp_configuration_service)
    ],
    meta: Annotated[MetaOnboardingPort | None, Depends(get_meta_onboarding_client)],
) -> WhatsAppEmbeddedSignupService:
    settings = get_settings()
    secret = settings.meta_app_secret
    return WhatsAppEmbeddedSignupService(
        configurations,
        meta,
        app_secret=secret.get_secret_value() if secret is not None else "",
        public_api_base_url=settings.public_api_base_url,
    )
