import hashlib
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import structlog
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.application.channel.messaging import (
    ChannelMessageHandler,
    ChannelMessageSender,
)
from app.application.channel.resolver import ChannelResolutionError
from app.application.channel.text_splitter import split_outbound_message
from app.application.contacts.follow_up import CRM_FOLLOW_UP_PREFIX
from app.application.conversation_management.service import (
    ConversationManagementService,
)
from app.application.whatsapp_configuration.repository import (
    WhatsAppConfigurationRepository,
)
from app.application.whatsapp_configuration.resolver import (
    WhatsAppChannelResolver,
)
from app.application.whatsapp_live.adviser_alert import (
    ALERT_PREFIX,
    build_adviser_template,
    configuration_digest,
)
from app.application.whatsapp_live.crm_follow_up import (
    CrmFollowUpDelivery,
    prepare_crm_follow_up,
)
from app.application.whatsapp_live.repository import (
    InboundMessageReceiptRepository,
    OutboundMessageAttemptRepository,
)
from app.application.whatsapp_live.sender import WhatsAppChannelDeliveryError
from app.application.whatsapp_live.website_reminders import (
    DELIVERY_LEASE,
    FIRST_DELAY,
    LAST_DELAY,
    REMINDER_PREFIX,
    REMINDER_STEPS,
    REMINDER_TEXT,
    prepare_reminder,
    reminder_key,
)
from app.channels.whatsapp.live_mapper import WhatsAppInboundMessageMapper
from app.domain.channel.contracts import (
    ChannelDeliveryResult,
    MessageProcessingResult,
    OutboundChannelMessage,
    ResolvedChannelContext,
)
from app.domain.generative_ai.contracts import ProviderError
from app.domain.whatsapp_live.contracts import (
    AdviserAlertConfig,
    WhatsAppInboundCandidate,
    WhatsAppParsedWebhook,
    WhatsAppStatusEvent,
    WhatsAppTemplateMessage,
)
from app.infrastructure.models.message import MessageModel
from app.infrastructure.models.whatsapp_channel_configuration import (
    WhatsAppChannelConfigurationModel,
)
from app.infrastructure.models.whatsapp_message_transport import (
    InboundMessageReceiptModel,
    OutboundMessageAttemptModel,
)
from app.infrastructure.unit_of_work import atomic_transport
from app.observability.metrics import safe_metric
from app.security.secret_cipher import SecretCipher, SecretCipherError

logger = structlog.get_logger(__name__)


class WhatsAppRuntimeRoutingError(ValueError):
    pass


class WhatsAppLiveMessageProcessor:
    def __init__(
        self,
        *,
        configuration_repository: WhatsAppConfigurationRepository,
        receipt_repository: InboundMessageReceiptRepository,
        outbound_repository: OutboundMessageAttemptRepository,
        resolver: WhatsAppChannelResolver,
        mapper: WhatsAppInboundMessageMapper,
        handler: ChannelMessageHandler,
        sender: ChannelMessageSender,
        secret_cipher: SecretCipher,
        session: Session,
        max_text_chars: int,
        max_attempts: int,
        retry_base_seconds: float,
        retry_max_seconds: float,
        conversation_management: ConversationManagementService | None = None,
        outbound_enabled: bool = True,
        outbound_recipient_allowlist: frozenset[str] | None = None,
        scoped_recipient_allowed: (
            Callable[[str, ResolvedChannelContext], bool] | None
        ) = None,
        now: Callable[[], datetime] | None = None,
        notification_recipients_for: (
            Callable[[ResolvedChannelContext], tuple[str, ...]] | None
        ) = None,
        adviser_alert_scopes: dict[str, AdviserAlertConfig] | None = None,
        template_sender: (
            Callable[
                [
                    OutboundChannelMessage,
                    ResolvedChannelContext,
                    WhatsAppTemplateMessage,
                ],
                Awaitable[ChannelDeliveryResult],
            ]
            | None
        ) = None,
    ) -> None:
        self._configuration_repository = configuration_repository
        self._receipt_repository = receipt_repository
        self._outbound_repository = outbound_repository
        self._resolver = resolver
        self._mapper = mapper
        self._handler = handler
        self._sender = sender
        self._secret_cipher = secret_cipher
        self._session = session
        self._max_text_chars = max_text_chars
        self._max_attempts = max_attempts
        self._retry_base_seconds = retry_base_seconds
        self._retry_max_seconds = retry_max_seconds
        self._conversation_management = conversation_management
        self._outbound_enabled = outbound_enabled
        self._outbound_recipient_allowlist = outbound_recipient_allowlist
        self._scoped_recipient_allowed = scoped_recipient_allowed
        self._notification_recipients_for = notification_recipients_for
        self._adviser_alert_scopes = adviser_alert_scopes or {}
        self._template_sender = template_sender
        self._now = now or (lambda: datetime.now(UTC))

    async def process(
        self,
        payload: WhatsAppParsedWebhook,
        *,
        public_webhook_id: UUID,
        correlation_id: UUID,
    ) -> tuple[MessageProcessingResult, ...]:
        configuration = self._configuration_repository.get_active_by_public_webhook_id(
            public_webhook_id,
        )
        if configuration is None:
            raise WhatsAppRuntimeRoutingError(
                "WhatsApp webhook configuration was not resolved",
            )
        expected_configuration_id = configuration.id
        results: list[MessageProcessingResult] = []
        # A human intervention in the same envelope must fence automation before
        # processing any client message. These are outbound observations, never
        # inbound receipts or work to deliver again.
        for echo in payload.echoes:
            context = self._resolve_expected(
                echo.phone_number_id, expected_configuration_id
            )
            from app.application.whatsapp_live.coexistence import (
                BusinessAppEchoService,
            )

            with atomic_transport(self._session):
                created = BusinessAppEchoService(
                    self._session, self._secret_cipher
                ).record(echo, context)
            self._session.commit()
            safe_metric(
                "record_whatsapp_message",
                "business_app_echo",
                "processed" if created else "duplicate",
            )
        for status_event in payload.statuses:
            self._process_status(
                status_event,
                expected_configuration_id=expected_configuration_id,
                correlation_id=correlation_id,
            )

        for candidate in payload.messages:
            started = time.monotonic()
            context = self._resolve_expected(
                candidate.phone_number_id,
                expected_configuration_id,
            )
            message = self._mapper.map(candidate, context)
            if message is None:
                logger.info(
                    "whatsapp.message.unsupported",
                    correlation_id=str(correlation_id),
                    organization_id=str(context.organization_id),
                    bot_id=str(context.bot_id),
                    configuration_id=str(context.channel_configuration_id),
                    message_type=candidate.message_type,
                )
                safe_metric("record_whatsapp_message", "inbound", "ignored")
                results.append(MessageProcessingResult(status="ignored"))
                continue

            receipt = InboundMessageReceiptModel(
                id=uuid4(),
                channel_type=message.channel_type,
                external_message_id=message.external_message_id,
                organization_id=context.organization_id,
                bot_id=context.bot_id,
                channel_configuration_id=context.channel_configuration_id,
                payload_ciphertext=self._secret_cipher.encrypt(
                    candidate.model_dump_json(exclude_none=True)
                ),
                status="received",
                attempt_count=0,
                received_at=self._now(),
                created_at=self._now(),
                updated_at=self._now(),
            )
            receipt, created = self._receipt_repository.create_or_get(receipt)
            self._session.commit()
            if (
                receipt.organization_id != context.organization_id
                or receipt.bot_id != context.bot_id
                or receipt.channel_configuration_id != context.channel_configuration_id
            ):
                raise WhatsAppRuntimeRoutingError(
                    "WhatsApp receipt identity does not match resolved channel",
                )
            if not self._receipt_repository.acquire_for_processing(
                receipt.id,
                now=self._now(),
                max_attempts=self._max_attempts,
            ):
                self._session.commit()
                if receipt.status == "failed":
                    from app.application.generative_ai.policy import (
                        configuration as ai_configuration,
                    )
                    from app.infrastructure.settings import get_settings

                    if (
                        ai_configuration(
                            self._session,
                            get_settings(),
                            context.organization_id,
                            context.bot_id,
                        )
                        is not None
                    ):
                        from fastapi import HTTPException

                        raise HTTPException(
                            status_code=503, detail="message acceptance pending"
                        )
                logger.info(
                    "whatsapp.message.duplicate",
                    correlation_id=str(correlation_id),
                    receipt_id=str(receipt.id),
                    organization_id=str(context.organization_id),
                    bot_id=str(context.bot_id),
                    configuration_id=str(context.channel_configuration_id),
                    status=receipt.status,
                )
                safe_metric("record_whatsapp_message", "inbound", "duplicate")
                results.append(
                    MessageProcessingResult(
                        status="duplicate",
                        receipt_id=receipt.id,
                    )
                )
                continue
            # Keep the receipt row lock until handler state and the complete outbox
            # commit together. A crash rolls this work back to a recoverable receipt.
            try:
                with self._session.begin_nested(), atomic_transport(self._session):
                    if receipt.payload_ciphertext:
                        original = WhatsAppInboundCandidate.model_validate_json(
                            self._secret_cipher.decrypt(receipt.payload_ciphertext)
                        )
                        message = self._mapper.map(original, context)
                        if message is None:
                            raise ValueError("stored inbound message is unsupported")
                    message = message.model_copy(
                        update={
                            "metadata": {
                                **message.metadata,
                                "receipt_id": str(receipt.id),
                            }
                        }
                    )
                    outbound = self._handler.handle(message)
                    attempt_ids: tuple[UUID, ...] = ()
                    for recipient in _notification_recipients(outbound):
                        if self._outbound_enabled and self._recipient_is_allowed(
                            recipient, context
                        ):
                            notification = OutboundChannelMessage(
                                channel_type=outbound.channel_type,
                                external_recipient_id=recipient,
                                text=str(outbound.metadata["lead_notification_text"]),
                                metadata={
                                    "conversation_id": str(
                                        outbound.metadata["conversation_id"]
                                    ),
                                    "lead_notification": True,
                                },
                            )
                            attempt_ids += self._enqueue_outbound(
                                receipt.id, context, notification
                            )
                    if (
                        self._outbound_enabled
                        and self._recipient_is_allowed(
                            outbound.external_recipient_id, context
                        )
                        and not outbound.metadata.get("handoff_blocked")
                        and not outbound.metadata.get("ai_queued")
                    ):
                        attempt_ids += self._enqueue_outbound(
                            receipt.id, context, outbound
                        )
                    self._receipt_repository.mark_processed(receipt.id, self._now())
                    receipt.next_attempt_at = None
                    receipt.payload_ciphertext = None
            except Exception:
                from app.application.generative_ai.policy import (
                    configuration as ai_configuration,
                )
                from app.infrastructure.settings import get_settings

                is_ai = (
                    ai_configuration(
                        self._session,
                        get_settings(),
                        context.organization_id,
                        context.bot_id,
                    )
                    is not None
                )
                # The work savepoint rolls back; the receipt lock still belongs to
                # us, so another worker cannot steal it before recording failure.
                self._receipt_repository.mark_failed(receipt.id, "PROCESSING_FAILED")
                receipt.next_attempt_at = self._now() + timedelta(
                    seconds=min(
                        self._retry_base_seconds
                        * 2 ** max(receipt.attempt_count - 1, 0),
                        self._retry_max_seconds,
                    )
                )
                if is_ai:
                    receipt.next_attempt_at = self._now()
                self._session.commit()
                if is_ai:
                    from fastapi import HTTPException

                    raise HTTPException(
                        status_code=503, detail="message acceptance failed"
                    ) from None
                safe_metric("record_whatsapp_message", "inbound", "failed")
                results.append(
                    MessageProcessingResult(
                        status="failed",
                        receipt_id=receipt.id,
                        error_code="PROCESSING_FAILED",
                    )
                )
                continue

            self._session.commit()
            # Provider failure cannot rerun committed business work.
            for attempt_id in attempt_ids:
                await self.retry_attempt(attempt_id, correlation_id=correlation_id)

            logger.info(
                "whatsapp.message.processing_completed",
                correlation_id=str(correlation_id),
                receipt_id=str(receipt.id),
                organization_id=str(context.organization_id),
                bot_id=str(context.bot_id),
                configuration_id=str(context.channel_configuration_id),
                status="processed",
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            safe_metric("record_whatsapp_message", "inbound", "accepted")
            results.append(
                MessageProcessingResult(
                    status="processed",
                    receipt_id=receipt.id,
                    outbound_attempt_ids=attempt_ids,
                )
            )
        return tuple(results)

    def _recipient_is_allowed(
        self, recipient_id: str, context: ResolvedChannelContext
    ) -> bool:
        if self._outbound_recipient_allowlist is None:
            return True
        if recipient_id in self._outbound_recipient_allowlist:
            return True
        if (
            self._scoped_recipient_allowed is not None
            and self._scoped_recipient_allowed(recipient_id, context)
        ):
            return True
        logger.info(
            "whatsapp.outbound.suppressed",
            recipient_hash=_identifier_hash(recipient_id),
            reason="RECIPIENT_NOT_ALLOWED",
        )
        safe_metric("record_whatsapp_message", "outbound", "suppressed")
        return False

    async def retry_attempt(
        self,
        attempt_id: UUID,
        *,
        correlation_id: UUID | None = None,
    ) -> bool:
        attempt = self._outbound_repository.get(attempt_id, for_update=True)
        is_reminder = attempt is not None and (
            attempt.idempotency_key or ""
        ).startswith(REMINDER_PREFIX)
        is_crm = attempt is not None and (attempt.idempotency_key or "").startswith(
            CRM_FOLLOW_UP_PREFIX
        )
        if (
            attempt is not None
            and (is_reminder or is_crm)
            and attempt.status == "pending"
            and attempt.delivery_token is not None
            and attempt.delivery_started_at is not None
            and _utc(attempt.delivery_started_at) < self._now() - DELIVERY_LEASE
        ):
            self._outbound_repository.mark_failed(attempt.id, "DELIVERY_UNKNOWN")
            self._session.commit()
            self._sync_outbound_attempt(attempt.id)
            return False
        if (
            attempt is None
            or attempt.delivery_token is not None
            or attempt.status != "pending"
            or attempt.attempt_count >= self._max_attempts
            or (
                attempt.next_attempt_at is not None
                and _utc(attempt.next_attempt_at) > self._now()
            )
        ):
            self._session.rollback()
            return False
        from app.infrastructure.models.ai_generation import AIJobModel
        from app.infrastructure.settings import get_settings

        reminder = None
        if is_reminder:
            try:
                reminder = prepare_reminder(
                    self._session, get_settings(), attempt, self._now()
                )
            except ProviderError as exc:
                self._outbound_repository.mark_failed(attempt.id, exc.code)
                self._session.commit()
                self._sync_outbound_attempt(attempt.id)
                return False
            if reminder is None:
                self._session.commit()
                return False
        crm: CrmFollowUpDelivery | None = None
        if is_crm:
            try:
                crm = prepare_crm_follow_up(
                    self._session, self._secret_cipher, attempt, self._now()
                )
            except ProviderError as exc:
                self._outbound_repository.mark_failed(attempt.id, exc.code)
                self._session.commit()
                self._sync_outbound_attempt(attempt.id)
                return False
            if crm is None:
                self._session.commit()
                return False
        job = self._session.scalar(
            select(AIJobModel).where(AIJobModel.outbound_id == attempt.id)
        )
        if (
            not is_reminder
            and not is_crm
            and (
                job is not None
                or (
                    attempt.idempotency_key
                    and attempt.idempotency_key.startswith("ai:")
                )
            )
        ):
            from app.application.generative_ai.policy import (
                configuration as ai_configuration,
            )
            from app.application.generative_ai.policy import (
                conversation_allowed,
                job_policy_hash,
                job_route_matches,
                pending_handoff_notice,
                recipient_allowed,
            )
            from app.application.generative_ai.service import AIService, blocked
            from app.infrastructure.models.conversation import ConversationModel

            config = ai_configuration(
                self._session, get_settings(), attempt.organization_id, attempt.bot_id
            )
            conversation = (
                self._session.get(
                    ConversationModel, job.conversation_id, with_for_update=True
                )
                if job is not None
                else None
            )
            job_channel = (
                self._session.get(
                    WhatsAppChannelConfigurationModel, job.configuration_id
                )
                if job is not None
                else None
            )
            try:
                key = attempt.idempotency_key or ""
                is_handoff_notice = (
                    job is not None
                    and config is not None
                    and config.handoff_adviser_name is not None
                    and key.startswith(f"ai:{job.id}:handoff:")
                    and pending_handoff_notice(self._session, job, key)
                )
                if (
                    job is None
                    or job.status != "ready"
                    or job.organization_id != attempt.organization_id
                    or job.bot_id != attempt.bot_id
                    or conversation is None
                    or job_channel is None
                    or job_channel.status != "active"
                    or not job_channel.webhook_enabled
                    or conversation.organization_id != job.organization_id
                    or conversation.bot_id != job.bot_id
                    or not job_route_matches(self._session, job, conversation)
                    or attempt.channel_configuration_id != job.configuration_id
                    or attempt.inbound_receipt_id != job.receipt_id
                    or (key != f"ai:{job.id}" and not is_handoff_notice)
                    or attempt.notification
                    or conversation.inbound_message_count != job.sequence
                    or config is None
                    or not recipient_allowed(
                        config, conversation.external_customer_id or ""
                    )
                    or job_policy_hash(
                        config,
                        conversation,
                        job.configuration_id,
                        job.receipt_id,
                        job.sequence,
                        job_channel.phone_number_id,
                    )
                    != job.config_hash
                    or not conversation_allowed(
                        config, conversation, job.configuration_id
                    )
                    or (blocked(self._session, job) and not is_handoff_notice)
                ):
                    raise ProviderError("AI_POLICY_CHANGED")
                recipient = self._secret_cipher.decrypt(
                    attempt.external_recipient_ciphertext
                )
                if (
                    recipient != conversation.external_customer_id
                    or _identifier_hash(recipient) != attempt.external_recipient_hash
                ):
                    raise ProviderError("AI_RECIPIENT_MISMATCH")
                if attempt.reply_to_external_message_id is not None:
                    source_receipt = self._session.get(
                        InboundMessageReceiptModel, job.receipt_id
                    )
                    if (
                        source_receipt is None
                        or attempt.reply_to_external_message_id
                        != source_receipt.external_message_id
                    ):
                        raise ProviderError("AI_REPLY_CONTEXT_MISMATCH")
                AIService.check_sources(self._session, job, job.sources)
                from app.application.generative_ai.response_pipeline import check_memory
                from app.application.generative_ai.response_validation import digest
                from app.infrastructure.models.ai_generation import (
                    AIResponseCheckpointModel,
                )

                checkpoint = self._session.get(AIResponseCheckpointModel, job.id)
                if checkpoint and checkpoint.committed_revision is not None:
                    check_memory(self._session, job, checkpoint, committed=True)
                    if checkpoint.outcome == "approved" and (
                        not config.conversational_response.enabled
                        or checkpoint.response_revoked
                    ):
                        raise ProviderError("RESPONSE_DISABLED")
                    if (
                        digest(self._secret_cipher.decrypt(attempt.message_ciphertext))
                        != checkpoint.reply_digest
                    ):
                        raise ProviderError("RESPONSE_CHANGED")
            except (ProviderError, SecretCipherError) as exc:
                code = (
                    exc.code
                    if isinstance(exc, ProviderError)
                    else "PAYLOAD_UNAVAILABLE"
                )
                self._outbound_repository.mark_failed(attempt.id, code)
                self._session.commit()
                return False
        configuration = self._configuration_repository.get_scoped(
            attempt.channel_configuration_id,
            attempt.organization_id,
            attempt.bot_id,
        )
        if configuration is None:
            self._outbound_repository.mark_failed(
                attempt.id,
                "CHANNEL_UNAVAILABLE",
            )
            self._session.commit()
            return False
        context = ResolvedChannelContext(
            channel_type="whatsapp",
            organization_id=attempt.organization_id,
            bot_id=attempt.bot_id,
            channel_configuration_id=attempt.channel_configuration_id,
            external_channel_id=configuration.phone_number_id,
        )
        try:
            message = OutboundChannelMessage(
                channel_type="whatsapp",
                external_recipient_id=self._secret_cipher.decrypt(
                    attempt.external_recipient_ciphertext,
                ),
                text=self._secret_cipher.decrypt(attempt.message_ciphertext),
                reply_to_external_message_id=attempt.reply_to_external_message_id,
                metadata={"lead_notification": bool(attempt.notification)},
            )
        except (SecretCipherError, ValidationError):
            self._outbound_repository.mark_failed(attempt.id, "PAYLOAD_UNAVAILABLE")
            self._session.commit()
            self._sync_outbound_attempt(attempt.id)
            return False
        if reminder is not None:
            if (
                message.external_recipient_id != reminder.recipient
                or message.text != reminder.text
                or message.reply_to_external_message_id is not None
            ):
                self._outbound_repository.mark_failed(
                    attempt.id, "REMINDER_PAYLOAD_CHANGED"
                )
                self._session.commit()
                self._sync_outbound_attempt(attempt.id)
                return False
            message.metadata["conversation_id"] = str(reminder.conversation_id)
            with atomic_transport(self._session):
                self._record_outbound(message, attempt, context)
        if crm is not None:
            if (
                message.external_recipient_id != crm.recipient
                or message.text != crm.text
                or message.reply_to_external_message_id is not None
            ):
                self._outbound_repository.mark_failed(
                    attempt.id, "CRM_FOLLOW_UP_PAYLOAD_CHANGED"
                )
                self._session.commit()
                self._sync_outbound_attempt(attempt.id)
                return False
            message.metadata["conversation_id"] = str(crm.conversation_id)
            with atomic_transport(self._session):
                self._record_outbound(message, attempt, context)
        delivered = await self._deliver(
            attempt.id,
            context,
            message,
            correlation_id or uuid4(),
            template=crm.template if crm is not None else None,
        )
        self._sync_outbound_attempt(attempt.id)
        return delivered

    async def send_human_reply(
        self,
        *,
        conversation_id: UUID,
        organization_id: UUID,
        bot_id: UUID,
        channel_configuration_id: UUID,
        recipient_id: str,
        text: str,
        idempotency_key: str,
        author_user_id: UUID,
    ) -> OutboundMessageAttemptModel:
        existing = self._session.scalars(
            select(OutboundMessageAttemptModel).where(
                OutboundMessageAttemptModel.organization_id == organization_id,
                OutboundMessageAttemptModel.idempotency_key == idempotency_key,
            )
        ).one_or_none()
        if existing is not None:
            return existing
        configuration = self._configuration_repository.get_scoped(
            channel_configuration_id, organization_id, bot_id
        )
        if configuration is None:
            raise WhatsAppRuntimeRoutingError("channel configuration was not resolved")
        context = ResolvedChannelContext(
            channel_type="whatsapp",
            organization_id=organization_id,
            bot_id=bot_id,
            channel_configuration_id=channel_configuration_id,
            external_channel_id=configuration.phone_number_id,
        )
        message = OutboundChannelMessage(
            channel_type="whatsapp",
            external_recipient_id=recipient_id,
            text=text,
            metadata={"conversation_id": str(conversation_id)},
        )
        attempt = OutboundMessageAttemptModel(
            id=uuid4(),
            organization_id=organization_id,
            bot_id=bot_id,
            channel_configuration_id=channel_configuration_id,
            external_recipient_hash=_identifier_hash(recipient_id),
            external_recipient_ciphertext=self._secret_cipher.encrypt(recipient_id),
            message_ciphertext=self._secret_cipher.encrypt(text),
            idempotency_key=idempotency_key,
            status="pending",
            attempt_count=0,
            created_at=self._now(),
            updated_at=self._now(),
        )
        try:
            self._outbound_repository.create_pending(attempt)
            self._session.commit()
        except Exception:
            self._session.rollback()
            existing = self._session.scalars(
                select(OutboundMessageAttemptModel).where(
                    OutboundMessageAttemptModel.organization_id == organization_id,
                    OutboundMessageAttemptModel.idempotency_key == idempotency_key,
                )
            ).one_or_none()
            if existing is not None:
                return existing
            raise
        self._record_outbound(message, attempt, context)
        record = self._session.scalars(
            select(MessageModel).where(MessageModel.outbound_attempt_id == attempt.id)
        ).one_or_none()
        if record is not None:
            record.author_user_id = author_user_id
            self._session.commit()
        await self._deliver(attempt.id, context, message, uuid4())
        self._sync_outbound_attempt(attempt.id)
        return self._outbound_repository.get(attempt.id) or attempt

    def enqueue_ai_reply(
        self,
        receipt_id: UUID,
        context: ResolvedChannelContext,
        outbound: OutboundChannelMessage,
        *,
        handoff_key: str | None = None,
    ) -> tuple[UUID, ...]:
        return self._enqueue_outbound(
            receipt_id, context, outbound, idempotency_key=handoff_key
        )

    def enqueue_website_reminders(
        self,
        receipt_id: UUID,
        context: ResolvedChannelContext,
        recipient: str,
        job_id: UUID,
        texts: tuple[str, ...] = (),
    ) -> None:
        """Queue the fixed follow-ups; empty texts keep the website defaults."""
        texts = texts or tuple(REMINDER_TEXT[step] for step in REMINDER_STEPS)
        if any(len(text) > self._max_text_chars for text in texts):
            return
        now = self._now()
        for step, delay, text in zip(
            REMINDER_STEPS, (FIRST_DELAY, LAST_DELAY), texts, strict=False
        ):
            self._enqueue_outbound(
                receipt_id,
                context,
                OutboundChannelMessage(
                    channel_type="whatsapp",
                    external_recipient_id=recipient,
                    text=text,
                ),
                idempotency_key=reminder_key(job_id, step),
                deliver_after=now + delay,
            )

    def _enqueue_outbound(
        self,
        receipt_id: UUID,
        context: ResolvedChannelContext,
        outbound: OutboundChannelMessage,
        *,
        idempotency_key: str | None = None,
        deliver_after: datetime | None = None,
    ) -> tuple[UUID, ...]:
        chunks = split_outbound_message(
            outbound,
            max_length=self._max_text_chars,
        )
        attempt_ids: list[UUID] = []
        for chunk in chunks:
            attempt = OutboundMessageAttemptModel(
                id=uuid4(),
                idempotency_key=(
                    idempotency_key
                    or (
                        f"ai:{outbound.metadata['ai_job_id']}"
                        if outbound.metadata.get("ai_job_id")
                        else None
                    )
                ),
                inbound_receipt_id=receipt_id,
                notification=bool(outbound.metadata.get("lead_notification")),
                organization_id=context.organization_id,
                bot_id=context.bot_id,
                channel_configuration_id=context.channel_configuration_id,
                external_recipient_hash=_identifier_hash(
                    chunk.external_recipient_id,
                ),
                external_recipient_ciphertext=self._secret_cipher.encrypt(
                    chunk.external_recipient_id,
                ),
                message_ciphertext=self._secret_cipher.encrypt(chunk.text),
                reply_to_external_message_id=chunk.reply_to_external_message_id,
                status="pending",
                attempt_count=0,
                next_attempt_at=deliver_after,
                created_at=self._now(),
                updated_at=self._now(),
            )
            self._outbound_repository.create_pending(attempt)
            self._session.flush()
            attempt_ids.append(attempt.id)
            self._record_outbound(chunk, attempt, context)
        return tuple(attempt_ids)

    def _record_outbound(
        self,
        message: OutboundChannelMessage,
        attempt: OutboundMessageAttemptModel,
        context: ResolvedChannelContext,
    ) -> None:
        if self._conversation_management is None:
            return
        conversation_id = message.metadata.get("conversation_id")
        if not isinstance(conversation_id, str):
            return
        self._conversation_management.record_outbound(
            message,
            UUID(conversation_id),
            context.organization_id,
            context.bot_id,
            attempt.id,
            self._now(),
        )

    def _sync_outbound_attempt(self, attempt_id: UUID) -> None:
        if self._conversation_management is None:
            return
        attempt = self._outbound_repository.get(attempt_id)
        if attempt is not None:
            self._conversation_management.sync_outbound_attempt(
                attempt.id,
                attempt.status,
                attempt.provider_message_id,
            )

    async def _deliver(
        self,
        attempt_id: UUID,
        context: ResolvedChannelContext,
        message: OutboundChannelMessage,
        correlation_id: UUID,
        *,
        template: WhatsAppTemplateMessage | None = None,
    ) -> bool:
        attempt = self._outbound_repository.claim_delivery(
            attempt_id, self._now(), self._max_attempts
        )
        if attempt is None:
            self._session.rollback()
            return False
        token = attempt.delivery_token
        self._session.commit()
        logger.info(
            "whatsapp.outbound.started",
            correlation_id=str(correlation_id),
            receipt_id=(
                str(attempt.inbound_receipt_id)
                if attempt.inbound_receipt_id is not None
                else None
            ),
            organization_id=str(context.organization_id),
            bot_id=str(context.bot_id),
            configuration_id=str(context.channel_configuration_id),
            status="pending",
        )
        try:
            if (
                attempt.organization_id != context.organization_id
                or attempt.bot_id != context.bot_id
                or attempt.channel_configuration_id != context.channel_configuration_id
                or _identifier_hash(message.external_recipient_id)
                != attempt.external_recipient_hash
                or message.external_recipient_id
                != self._secret_cipher.decrypt(attempt.external_recipient_ciphertext)
                or message.text
                != self._secret_cipher.decrypt(attempt.message_ciphertext)
                or message.reply_to_external_message_id
                != attempt.reply_to_external_message_id
                or bool(message.metadata.get("lead_notification"))
                != bool(attempt.notification)
            ):
                raise WhatsAppChannelDeliveryError("DELIVERY_CONTEXT_MISMATCH")
            if not self._outbound_enabled:
                raise WhatsAppChannelDeliveryError("OUTBOUND_DISABLED")
            if not self._recipient_is_allowed(message.external_recipient_id, context):
                raise WhatsAppChannelDeliveryError("RECIPIENT_NOT_ALLOWED")
            if (attempt.idempotency_key or "").startswith(ALERT_PREFIX):
                config = self._adviser_alert_scopes.get(
                    f"{context.organization_id}:{context.bot_id}:{context.channel_configuration_id}"
                )
                if (
                    config is None
                    or self._template_sender is None
                    or config.recipient != message.external_recipient_id
                    or configuration_digest(config) != message.text
                ):
                    raise WhatsAppChannelDeliveryError("ADVISER_ALERT_NOT_AUTHORIZED")
                alert = build_adviser_template(
                    self._session, self._secret_cipher, attempt, config
                )
                if alert is None:
                    raise WhatsAppChannelDeliveryError("ADVISER_HANDOFF_NOT_PENDING")
                delivery = await self._template_sender(message, context, alert)
            elif template is not None:
                # Only a revalidated CRM follow-up outside the 24 h window gets here.
                if self._template_sender is None or not (
                    attempt.idempotency_key or ""
                ).startswith(CRM_FOLLOW_UP_PREFIX):
                    raise WhatsAppChannelDeliveryError("TEMPLATE_NOT_AUTHORIZED")
                delivery = await self._template_sender(message, context, template)
            else:
                if message.metadata.get("lead_notification") and (
                    self._notification_recipients_for is None
                    or message.external_recipient_id
                    not in self._notification_recipients_for(context)
                ):
                    raise WhatsAppChannelDeliveryError("NOTIFICATION_NOT_AUTHORIZED")
                delivery = await self._sender.send(message, context)
        except WhatsAppChannelDeliveryError as exc:
            current = self._outbound_repository.get(attempt_id, for_update=True)
            if current is None or current.delivery_token != token:
                self._session.rollback()
                return False
            if exc.retryable and attempt.attempt_count < self._max_attempts:
                delay = min(
                    self._retry_base_seconds * (2 ** max(attempt.attempt_count - 1, 0)),
                    self._retry_max_seconds,
                )
                self._outbound_repository.schedule_retry(
                    attempt_id,
                    exc.code,
                    self._now() + timedelta(seconds=delay),
                )
                final_status = "pending"
            else:
                self._outbound_repository.mark_failed(attempt_id, exc.code)
                final_status = "failed"
            self._session.commit()
            logger.warning(
                "whatsapp.outbound.failed",
                correlation_id=str(correlation_id),
                organization_id=str(context.organization_id),
                bot_id=str(context.bot_id),
                configuration_id=str(context.channel_configuration_id),
                status=final_status,
                error_code=exc.code,
            )
            safe_metric(
                "record_whatsapp_message",
                "outbound",
                "retry_scheduled" if final_status == "pending" else "failed",
            )
            safe_metric(
                "record_provider_retry",
                "meta",
                "send_message",
                "scheduled" if final_status == "pending" else "exhausted",
            )
            return True
        except Exception:
            self._session.rollback()
            current = self._outbound_repository.get(attempt_id, for_update=True)
            if current is not None and current.delivery_token == token:
                self._outbound_repository.mark_failed(attempt_id, "DELIVERY_UNKNOWN")
                self._session.commit()
            return True
        current = self._outbound_repository.get(attempt_id, for_update=True)
        if current is None or current.delivery_token != token:
            self._session.rollback()
            return False
        self._outbound_repository.mark_sent(
            attempt_id,
            delivery.provider_message_id,
            self._now(),
        )
        self._session.commit()
        logger.info(
            "whatsapp.outbound.sent",
            correlation_id=str(correlation_id),
            organization_id=str(context.organization_id),
            bot_id=str(context.bot_id),
            configuration_id=str(context.channel_configuration_id),
            status="sent",
        )
        safe_metric("record_whatsapp_message", "outbound", "sent")
        return True

    def _process_status(
        self,
        status_event: WhatsAppStatusEvent,
        *,
        expected_configuration_id: UUID,
        correlation_id: UUID,
    ) -> None:
        context = self._resolve_expected(
            status_event.phone_number_id,
            expected_configuration_id,
        )
        attempt = self._outbound_repository.get_by_provider_message_id(
            status_event.provider_message_id,
        )
        if attempt is not None and (
            attempt.organization_id != context.organization_id
            or attempt.bot_id != context.bot_id
            or attempt.channel_configuration_id != context.channel_configuration_id
        ):
            raise WhatsAppRuntimeRoutingError(
                "WhatsApp status identity does not match outbound attempt",
            )
        updated = self._outbound_repository.update_provider_status(
            status_event.provider_message_id,
            status_event.status,
            status_event.timestamp,
            status_event.error_code,
        )
        self._session.commit()
        if updated and attempt is not None:
            self._sync_outbound_attempt(attempt.id)
        if updated:
            logger.info(
                "whatsapp.outbound.status_updated",
                correlation_id=str(correlation_id),
                organization_id=str(context.organization_id),
                bot_id=str(context.bot_id),
                configuration_id=str(context.channel_configuration_id),
                status=status_event.status,
                error_code=status_event.error_code,
            )

    def _resolve_expected(
        self,
        phone_number_id: str,
        expected_configuration_id: UUID,
    ) -> ResolvedChannelContext:
        try:
            context = self._resolver.resolve(phone_number_id)
        except ChannelResolutionError as exc:
            raise WhatsAppRuntimeRoutingError(
                "WhatsApp runtime channel was not resolved",
            ) from exc
        if context.channel_configuration_id != expected_configuration_id:
            raise WhatsAppRuntimeRoutingError(
                "WhatsApp webhook and channel identity do not match",
            )
        return context


def _identifier_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _notification_recipients(message: OutboundChannelMessage) -> tuple[str, ...]:
    raw = message.metadata.get("lead_notification_recipients")
    if not isinstance(raw, str):
        return ()
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
