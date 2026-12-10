"""IA lane inside the automation process, never the general recovery worker."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from threading import Event
from time import monotonic
from typing import get_args

import structlog
from pydantic import SecretStr
from sqlalchemy import and_, or_, select

from app.api.whatsapp_live_dependencies import (
    get_whatsapp_cloud_api_client,
    get_whatsapp_live_message_processor,
)
from app.application.generative_ai.policy import handoff_notice_key
from app.application.generative_ai.response_pipeline import check_memory
from app.application.generative_ai.response_validation import digest
from app.application.generative_ai.service import AIService, utc
from app.application.human_handoff.service import HumanHandoffService
from app.application.plans.service import PlanEnforcementService
from app.application.whatsapp_live.adviser_alert import (
    ALERT_PREFIX,
    enqueue_adviser_alert,
)
from app.application.whatsapp_live.website_reminders import (
    DELIVERY_LEASE,
    REMINDER_PREFIX,
)
from app.domain.channel.contracts import OutboundChannelMessage, ResolvedChannelContext
from app.domain.generative_ai.contracts import AIModel, ProviderError
from app.domain.generative_ai.ports import AIProvider
from app.infrastructure.database import SessionLocal
from app.infrastructure.generative_ai.anthropic_provider import AnthropicProvider
from app.infrastructure.generative_ai.openai_provider import OpenAIProvider
from app.infrastructure.models.ai_generation import (
    AIJobModel,
    AIResponseCheckpointModel,
)
from app.infrastructure.models.bot import BotModel
from app.infrastructure.models.conversation import ConversationModel
from app.infrastructure.models.whatsapp_channel_configuration import (
    WhatsAppChannelConfigurationModel,
)
from app.infrastructure.models.whatsapp_message_transport import (
    OutboundMessageAttemptModel,
)
from app.infrastructure.repositories.audit_repository import SqlAlchemyAuditRepository
from app.infrastructure.repositories.human_handoff_repository import (
    HumanHandoffRepository,
)
from app.infrastructure.repositories.plan_repository import SqlAlchemyPlanRepository
from app.infrastructure.settings import Settings, get_settings
from app.infrastructure.unit_of_work import atomic_transport
from app.security.secret_cipher import EnvironmentSecretCipher, SecretCipherError

logger = structlog.get_logger(__name__)


async def dispatch_one(service: AIService) -> bool:
    """Only handles outbox entries owned by ai_job; legacy recovery stays off."""
    with service.sessions() as session:
        job = session.scalar(
            select(AIJobModel)
            .where(
                AIJobModel.status == "ready",
                AIJobModel.available_at <= datetime.now(UTC),
            )
            .order_by(AIJobModel.created_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if job is None:
            return False
        now = datetime.now(UTC)
        job.available_at = now + timedelta(seconds=2)
        session.scalar(
            select(ConversationModel.id)
            .where(ConversationModel.id == job.conversation_id)
            .with_for_update()
        )
        processor = get_whatsapp_live_message_processor(
            session,
            service.cipher,
            get_whatsapp_cloud_api_client(service.settings),
            service.settings,
        )
        attempt = (
            session.get(OutboundMessageAttemptModel, job.outbound_id)
            if job.outbound_id
            else None
        )
        if attempt is not None:
            if attempt.status in {"sent", "delivered", "read"}:
                status = (
                    "handoff"
                    if (attempt.idempotency_key or "").startswith(
                        f"ai:{job.id}:handoff:"
                    )
                    else "sent"
                )
                job.status, job.sent_at = status, attempt.sent_at or now
                session.commit()
                return True
            if attempt.delivery_token is not None:
                if attempt.delivery_started_at and utc(
                    attempt.delivery_started_at
                ) < now - timedelta(seconds=120):
                    attempt.status, attempt.last_error_code = (
                        "failed",
                        "DELIVERY_UNKNOWN",
                    )
                    job.status, job.error_code = "delivery_unknown", "DELIVERY_UNKNOWN"
                    session.commit()
                session.commit()
                return False
            if attempt.status == "failed":
                job.status, job.error_code = "failed", attempt.last_error_code
                session.commit()
                return True
            if (attempt.idempotency_key or "").startswith(f"ai:{job.id}:handoff:"):
                # The transport revalidates the exact handoff version as well as
                # the regular AI route, scope and recipient before delivery.
                if attempt.next_attempt_at and utc(attempt.next_attempt_at) > now:
                    job.available_at = attempt.next_attempt_at
                    session.commit()
                    return False
                session.commit()
                return await processor.retry_attempt(attempt.id)
        try:
            config = service._eligible(session, job)
            if config is None:
                raise ProviderError("POLICY_CHANGED")
            service.check_sources(session, job, job.sources)
            checkpoint = session.get(AIResponseCheckpointModel, job.id)
            if checkpoint is not None and checkpoint.committed_revision is not None:
                check_memory(session, job, checkpoint, committed=True)
                if checkpoint.outcome == "approved" and (
                    not config.conversational_response.enabled
                    or checkpoint.response_revoked
                ):
                    if attempt is not None:
                        raise ProviderError("RESPONSE_DISABLED")
                    payload = json.loads(
                        service.cipher.decrypt(checkpoint.ciphertext or "")
                    )
                    job.result_ciphertext = service.cipher.encrypt(
                        json.dumps({"reply": payload["base_reply"], "handoff": False})
                    )
                    checkpoint.outcome, checkpoint.reason_code = (
                        "fallback",
                        "RESPONSE_DISABLED",
                    )
                    checkpoint.reply_digest = digest(payload["base_reply"])
        except ProviderError as exc:
            job.status, job.error_code = "cancelled", exc.code
            if attempt:
                attempt.status, attempt.last_error_code = "failed", exc.code
            session.commit()
            return True
        if attempt is None:
            assert job.result_ciphertext is not None
            result = json.loads(service.cipher.decrypt(job.result_ciphertext))
            if (
                checkpoint is not None
                and checkpoint.committed_revision is not None
                and checkpoint.reply_digest != digest(result["reply"])
            ):
                job.status, job.error_code = "cancelled", "RESPONSE_CHANGED"
                session.commit()
                return True
            notice_key = None
            if result["handoff"]:
                handoff = HumanHandoffService(
                    HumanHandoffRepository(session),
                    session,
                    SqlAlchemyAuditRepository(session),
                    PlanEnforcementService(SqlAlchemyPlanRepository(session)),
                )
                try:
                    with session.begin_nested(), atomic_transport(session):
                        handoff_state = handoff.request_assistant(
                            job.organization_id, job.bot_id, job.conversation_id
                        )
                except ValueError:
                    result["reply"] = (
                        "No puedo transferir esta conversación automáticamente. "
                        "Puedes contactar al negocio por su canal de atención habitual."
                    )
                else:
                    scope = f"{job.organization_id}:{job.bot_id}:{job.configuration_id}"
                    if alert_config := service.settings.handoff_alert_scopes.get(scope):
                        try:
                            with session.begin_nested():
                                enqueue_adviser_alert(
                                    session,
                                    service.cipher,
                                    job,
                                    handoff_state.id,
                                    handoff_state.version,
                                    alert_config,
                                )
                        except SecretCipherError:
                            logger.warning(
                                "adviser_alert_enqueue_failed",
                                error_code="PAYLOAD_UNAVAILABLE",
                            )
                    if config.handoff_adviser_name is None:
                        job.status = "handoff"
                        job.result_ciphertext = None
                        session.commit()
                        return True
                    notice_key = handoff_notice_key(
                        job, handoff_state.id, handoff_state.version
                    )
                    result["reply"] = (
                        f"Te dejo con {config.handoff_adviser_name}, quien puede "
                        "continuar contigo por aquí y revisar lo que ya nos contaste."
                    )
            channel = session.get(
                WhatsAppChannelConfigurationModel, job.configuration_id
            )
            conversation = session.get(ConversationModel, job.conversation_id)
            assert channel is not None and conversation is not None
            limit = service.settings.whatsapp_outbound_max_text_chars
            reply = result["reply"][:limit]
            if config.handoff_adviser_name and conversation.outbound_message_count == 0:
                bot = session.get(BotModel, job.bot_id)
                intro = (bot.welcome_message or "").strip() if bot else ""
                if intro and len(intro) + 2 + len(reply) <= limit:
                    reply = f"{intro}\n\n{reply}"
            if (
                checkpoint is not None
                and checkpoint.committed_revision is not None
                and (notice_key is not None or len(reply) > len(result["reply"]))
            ):
                checkpoint.reply_digest = digest(reply)
            context = ResolvedChannelContext(
                channel_type="whatsapp",
                organization_id=job.organization_id,
                bot_id=job.bot_id,
                channel_configuration_id=job.configuration_id,
                external_channel_id=channel.phone_number_id,
            )
            message = OutboundChannelMessage(
                channel_type="whatsapp",
                external_recipient_id=conversation.external_customer_id or "",
                text=reply,
                metadata={
                    "conversation_id": str(job.conversation_id),
                    "ai_job_id": str(job.id),
                },
            )
            with atomic_transport(session):
                ids = (
                    processor.enqueue_ai_reply(job.receipt_id, context, message)
                    if notice_key is None
                    else processor.enqueue_ai_reply(
                        job.receipt_id, context, message, handoff_key=notice_key
                    )
                )
                job.outbound_id = ids[0]
                if (
                    (config.website_sales_follow_up or config.follow_up_replies)
                    and result.get("website_follow_up")
                    and notice_key is None
                    and job.sequence == 1
                ):
                    processor.enqueue_website_reminders(
                        job.receipt_id,
                        context,
                        message.external_recipient_id,
                        job.id,
                        tuple(config.follow_up_replies),
                    )
                job.result_ciphertext = None
            attempt_id = job.outbound_id
        else:
            attempt_id = attempt.id
            if attempt.next_attempt_at and utc(attempt.next_attempt_at) > now:
                job.available_at = attempt.next_attempt_at
                session.commit()
                return False
        session.commit()
        await processor.retry_attempt(attempt_id)
        return True


async def dispatch_adviser_alert(service: AIService) -> bool:
    if not service.settings.handoff_alert_scopes:
        return False
    with service.sessions() as session:
        now = datetime.now(UTC)
        attempt = session.scalar(
            select(OutboundMessageAttemptModel)
            .where(
                OutboundMessageAttemptModel.idempotency_key.startswith(ALERT_PREFIX),
                OutboundMessageAttemptModel.status == "pending",
                or_(
                    and_(
                        OutboundMessageAttemptModel.delivery_token.is_(None),
                        OutboundMessageAttemptModel.attempt_count
                        < service.settings.whatsapp_outbound_max_attempts,
                        or_(
                            OutboundMessageAttemptModel.next_attempt_at.is_(None),
                            OutboundMessageAttemptModel.next_attempt_at <= now,
                        ),
                    ),
                    and_(
                        OutboundMessageAttemptModel.delivery_token.is_not(None),
                        OutboundMessageAttemptModel.delivery_started_at
                        < now
                        - timedelta(
                            seconds=max(
                                120, service.settings.whatsapp_meta_timeout_seconds + 30
                            )
                        ),
                    ),
                ),
            )
            .order_by(OutboundMessageAttemptModel.created_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if attempt is None:
            return False
        if attempt.delivery_token is not None:
            attempt.status = "failed"
            attempt.last_error_code = "DELIVERY_UNKNOWN"
            attempt.delivery_token = None
            attempt.delivery_started_at = None
            attempt.updated_at = now
            session.commit()
            return True
        attempt_id = attempt.id
        session.commit()
        processor = get_whatsapp_live_message_processor(
            session,
            service.cipher,
            get_whatsapp_cloud_api_client(service.settings),
            service.settings,
        )
        return await processor.retry_attempt(attempt_id)


async def dispatch_website_reminder(service: AIService) -> bool:
    with service.sessions() as session:
        now = datetime.now(UTC)
        attempt_id = session.scalar(
            select(OutboundMessageAttemptModel.id)
            .where(
                OutboundMessageAttemptModel.status == "pending",
                OutboundMessageAttemptModel.idempotency_key.startswith(REMINDER_PREFIX),
                or_(
                    and_(
                        OutboundMessageAttemptModel.delivery_token.is_(None),
                        OutboundMessageAttemptModel.next_attempt_at <= now,
                    ),
                    and_(
                        OutboundMessageAttemptModel.delivery_token.is_not(None),
                        OutboundMessageAttemptModel.delivery_started_at
                        < now - DELIVERY_LEASE,
                    ),
                ),
            )
            .order_by(OutboundMessageAttemptModel.next_attempt_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if attempt_id is None:
            return False
        processor = get_whatsapp_live_message_processor(
            session,
            service.cipher,
            get_whatsapp_cloud_api_client(service.settings),
            service.settings,
        )
        await processor.retry_attempt(attempt_id)
        return True


def report_queue(service: AIService) -> None:
    from app.operations.ai_metrics import snapshot

    with service.sessions() as session:
        metrics = snapshot(session)
    logger.info("ai_worker_metrics", **metrics)


def build_provider(settings: Settings, model: AIModel) -> AIProvider:
    if model.startswith("claude-"):
        return AnthropicProvider(
            settings.ai_anthropic_api_key or SecretStr(""),
            settings.ai_timeout_seconds,
            settings.ai_max_output_tokens,
            model=model,
        )
    return OpenAIProvider(
        settings.ai_openai_api_key or SecretStr(""),
        settings.ai_timeout_seconds,
        settings.ai_max_output_tokens,
        model=model,
    )


def run_ai_lane(stop_event: Event, *, once: bool = False) -> None:
    settings = get_settings()
    if not settings.ai_enabled:
        return
    default_key = (
        settings.ai_anthropic_api_key
        if settings.ai_model.startswith("claude-")
        else settings.ai_openai_api_key
    )
    if default_key is None:
        logger.error("ai_configuration_error", error_code="MISSING_PROVIDER_KEY")
    providers = {model: build_provider(settings, model) for model in get_args(AIModel)}
    service = AIService(
        SessionLocal,
        settings,
        EnvironmentSecretCipher.from_settings(settings),
        providers.pop(settings.ai_model),
        alternate_providers=providers,
    )

    async def loop() -> None:
        last_report = 0.0
        while not stop_event.is_set():
            try:
                dispatched = await dispatch_one(service)
                alert_dispatched = await dispatch_adviser_alert(service)
                dispatched = await dispatch_website_reminder(service) or dispatched
                worked = await service.run_once()
                if monotonic() - last_report >= 30:
                    report_queue(service)
                    last_report = monotonic()
            except Exception:
                logger.error("ai_lane_error", error_code="ITERATION_FAILED")
                dispatched = alert_dispatched = worked = False
            if once:
                await dispatch_one(service)
                await dispatch_adviser_alert(service)
                await dispatch_website_reminder(service)
                return
            if not dispatched and not alert_dispatched and not worked:
                await asyncio.to_thread(stop_event.wait, 1)

    asyncio.run(loop())
