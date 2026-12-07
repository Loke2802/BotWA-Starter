"""Revalidate a scheduled CRM follow-up just before WhatsApp delivery (PRD-026)."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.application.contacts.follow_up import (
    latest_whatsapp_conversation,
    parse_follow_up_key,
    recipient_hash,
)
from app.application.whatsapp_live.website_reminders import next_sending_time
from app.domain.generative_ai.contracts import ProviderError
from app.domain.whatsapp_live.contracts import WhatsAppTemplateMessage
from app.infrastructure.models.bot import BotModel
from app.infrastructure.models.contact import ContactModel
from app.infrastructure.models.customer_profile import CustomerProfileModel
from app.infrastructure.models.whatsapp_channel_configuration import (
    WhatsAppChannelConfigurationModel,
)
from app.infrastructure.models.whatsapp_message_transport import (
    OutboundMessageAttemptModel,
)
from app.security.secret_cipher import SecretCipher, SecretCipherError

# Meta's customer service window, with a margin for queue and network delay.
SERVICE_WINDOW = timedelta(hours=24) - timedelta(minutes=10)


@dataclass(frozen=True)
class CrmFollowUpDelivery:
    conversation_id: UUID
    recipient: str
    text: str
    template: WhatsAppTemplateMessage | None


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def template_text(value: str, limit: int) -> str:
    """Meta rejects template parameters with line breaks, tabs or long spaces."""
    return " ".join(value.split())[:limit]


def prepare_crm_follow_up(
    session: Session,
    cipher: SecretCipher,
    attempt: OutboundMessageAttemptModel,
    now: datetime,
) -> CrmFollowUpDelivery | None:
    """Return what to send, None to wait for sending hours, or raise to cancel.

    Every ``CRM_`` code is shown in the CRM as a cancelled follow-up.
    """
    contact_id = parse_follow_up_key(attempt.idempotency_key or "")
    if (
        contact_id is None
        or attempt.notification
        or attempt.inbound_receipt_id is not None
        or attempt.reply_to_external_message_id is not None
    ):
        raise ProviderError("CRM_FOLLOW_UP_ROUTE_CHANGED")
    org = attempt.organization_id
    profile = session.scalar(
        select(CustomerProfileModel)
        .where(
            CustomerProfileModel.contact_id == contact_id,
            CustomerProfileModel.organization_id == org,
        )
        .with_for_update()
    )
    if (
        profile is None
        or profile.follow_up_outbound_id != attempt.id
        or profile.follow_up_mode != "whatsapp"
    ):
        raise ProviderError("CRM_FOLLOW_UP_REPLACED")
    if profile.do_not_contact:
        raise ProviderError("CRM_DO_NOT_CONTACT")
    contact = session.get(ContactModel, contact_id)
    if (
        contact is None
        or contact.organization_id != org
        or contact.status != "active"
        or profile.classification == "inactive"
    ):
        raise ProviderError("CRM_CONTACT_INACTIVE")
    conversation = latest_whatsapp_conversation(session, org, contact_id)
    if (
        conversation is None
        or conversation.bot_id != attempt.bot_id
        or conversation.channel_configuration_id != attempt.channel_configuration_id
        or not conversation.external_customer_id
        or recipient_hash(conversation.external_customer_id)
        != attempt.external_recipient_hash
    ):
        raise ProviderError("CRM_LINE_CHANGED")
    channel = session.get(
        WhatsAppChannelConfigurationModel, attempt.channel_configuration_id
    )
    bot = session.get(BotModel, attempt.bot_id)
    if (
        channel is None
        or bot is None
        or channel.organization_id != org
        or channel.bot_id != attempt.bot_id
        or channel.status != "active"
        or not channel.webhook_enabled
    ):
        raise ProviderError("CRM_LINE_UNAVAILABLE")
    # Whatever the customer said since it was scheduled deserves a human look.
    if conversation.last_inbound_at is not None and _utc(
        conversation.last_inbound_at
    ) > _utc(attempt.created_at):
        raise ProviderError("CRM_CUSTOMER_REPLIED")
    try:
        zone = ZoneInfo(bot.timezone)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise ProviderError("CRM_INVALID_TIMEZONE") from exc
    due = next_sending_time(now, zone)
    if due > _utc(now):
        attempt.next_attempt_at = due
        return None
    try:
        text = cipher.decrypt(attempt.message_ciphertext)
        recipient = cipher.decrypt(attempt.external_recipient_ciphertext)
    except SecretCipherError as exc:
        raise ProviderError("PAYLOAD_UNAVAILABLE") from exc
    if recipient != conversation.external_customer_id:
        raise ProviderError("CRM_LINE_CHANGED")
    window_open = (
        conversation.last_inbound_at is not None
        and _utc(now) < _utc(conversation.last_inbound_at) + SERVICE_WINDOW
    )
    template = None
    if not window_open:
        if not channel.follow_up_template_name or not (
            channel.follow_up_template_language
        ):
            raise ProviderError("CRM_TEMPLATE_MISSING")
        name = ""
        if contact.display_name_ciphertext:
            try:
                name = cipher.decrypt(contact.display_name_ciphertext)
            except SecretCipherError:
                name = ""
        first = template_text(name, 60).split(" ")[0] or "cliente"
        template = WhatsAppTemplateMessage(
            name=channel.follow_up_template_name,
            language=channel.follow_up_template_language,
            parameters=(first, template_text(text, 1000)),
        )
    return CrmFollowUpDelivery(conversation.id, recipient, text, template)
