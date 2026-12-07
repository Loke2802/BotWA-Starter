"""PRD-026: CRM follow-ups that Luri sends by WhatsApp at the scheduled time.

Scheduling writes one pending outbox attempt whose ``next_attempt_at`` is the
follow-up time. The WhatsApp worker revalidates everything just before sending
(``app.application.whatsapp_live.crm_follow_up``). The attempt's own status is
the follow-up status, so nothing has to be kept in sync afterwards.
"""

import hashlib
import re
import unicodedata
from contextlib import suppress
from datetime import datetime
from uuid import UUID, uuid4

from app.domain.contacts.crm_contracts import FollowUpStatus
from app.infrastructure.models.contact import ContactModel
from app.infrastructure.models.conversation import ConversationModel
from app.infrastructure.models.customer_profile import CustomerProfileModel
from app.infrastructure.models.whatsapp_message_transport import (
    OutboundMessageAttemptModel,
)
from app.security.secret_cipher import SecretCipher
from sqlalchemy import select
from sqlalchemy.orm import Session

# Older workers fail orphan "ai:" attempts instead of sending them as plain
# replies, so a rollback can never deliver a follow-up without its checks.
CRM_FOLLOW_UP_PREFIX = "ai:crm-follow-up:"
# Codes for a send that Luri decided not to make; any other failure is WhatsApp's.
CANCELLED_PREFIX = "CRM_"
SENT = ("sent", "delivered", "read")

# Whole-message phrases only: "¿cómo me doy de baja de X?" is not an opt-out.
_COURTESY = r"(?:(?:por favor|porfa|gracias|ok) )*"
_OPT_OUT = re.compile(
    _COURTESY + r"(?:baja|stop|darme de baja|dame de baja|quiero darme de baja|"
    r"no me escriban(?: mas)?|no me escribas(?: mas)?|no me escriba(?: mas)?|"
    r"no quiero (?:recibir )?(?:mas )?mensajes|no me envien (?:mas )?mensajes|"
    r"eliminen mi numero|borren mi numero)" + r"(?: (?:por favor|porfa|gracias|ok))*"
)


class FollowUpError(ValueError):
    """A schedule the portal must explain to the user, in Spanish."""


class FollowUpBusy(ValueError):
    pass


def follow_up_key(contact_id: UUID, version: int) -> str:
    return f"{CRM_FOLLOW_UP_PREFIX}{contact_id}:{version}"


def parse_follow_up_key(key: str) -> UUID | None:
    if not key.startswith(CRM_FOLLOW_UP_PREFIX):
        return None
    parts = key.removeprefix(CRM_FOLLOW_UP_PREFIX).split(":")
    if len(parts) != 2 or not parts[1].isdigit():
        return None
    try:
        return UUID(parts[0])
    except ValueError:
        return None


def recipient_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def is_opt_out(text: str) -> bool:
    plain = "".join(
        c
        for c in unicodedata.normalize("NFKD", text.casefold())
        if not unicodedata.combining(c)
    )
    plain = " ".join(re.sub(r"[^\w\s]", " ", plain).split())
    return _OPT_OUT.fullmatch(plain) is not None


def latest_whatsapp_conversation(
    session: Session, org: UUID, contact_id: UUID
) -> ConversationModel | None:
    """The line the customer last wrote to is the one the follow-up uses."""
    return session.scalar(
        select(ConversationModel)
        .where(
            ConversationModel.organization_id == org,
            ConversationModel.contact_id == contact_id,
            ConversationModel.channel == "whatsapp",
            ConversationModel.bot_id.is_not(None),
            ConversationModel.channel_configuration_id.is_not(None),
            ConversationModel.external_customer_id.is_not(None),
            ConversationModel.management_status != "archived",
        )
        .order_by(
            ConversationModel.last_inbound_at.desc().nulls_last(),
            ConversationModel.id,
        )
        .limit(1)
    )


def follow_up_state(
    attempt: OutboundMessageAttemptModel | None,
) -> tuple[FollowUpStatus | None, str | None]:
    if attempt is None:
        return None, None
    if attempt.status == "pending":
        return "scheduled", None
    if attempt.status in SENT:
        return "sent", None
    code = attempt.last_error_code or "UNKNOWN"
    if code.startswith(CANCELLED_PREFIX):
        return "cancelled", code
    return "failed", code


def load_attempts(
    session: Session, org: UUID, ids: list[UUID]
) -> dict[UUID, OutboundMessageAttemptModel]:
    if not ids:
        return {}
    return {
        a.id: a
        for a in session.scalars(
            select(OutboundMessageAttemptModel).where(
                OutboundMessageAttemptModel.organization_id == org,
                OutboundMessageAttemptModel.id.in_(ids),
            )
        )
    }


def detach(
    session: Session, profile: CustomerProfileModel, code: str, now: datetime
) -> None:
    """Cancel the current send if it has not started, and forget it."""
    if profile.follow_up_outbound_id is None:
        return
    attempt = session.get(
        OutboundMessageAttemptModel, profile.follow_up_outbound_id, with_for_update=True
    )
    if attempt is not None and attempt.status == "pending":
        if attempt.delivery_token is not None:
            raise FollowUpBusy(
                "El seguimiento se está enviando en este momento. "
                "Espera un minuto y vuelve a guardar."
            )
        attempt.status = "failed"
        attempt.last_error_code = code
        attempt.next_attempt_at = None
        attempt.updated_at = now
    profile.follow_up_outbound_id = None


def schedule(
    session: Session,
    cipher: SecretCipher,
    contact: ContactModel,
    profile: CustomerProfileModel,
    text: str,
    now: datetime,
) -> None:
    """Queue the send for ``profile.next_follow_up_at`` on the customer's line."""
    if profile.do_not_contact:
        raise FollowUpError(
            "Este contacto pidió no recibir mensajes. Quita la marca "
            "«No contactar» solo si volvió a autorizarlo."
        )
    if contact.status != "active" or profile.classification == "inactive":
        raise FollowUpError(
            "No se envían seguimientos a contactos archivados o inactivos."
        )
    if profile.next_follow_up_at is None:
        raise FollowUpError("Elige la fecha y hora del seguimiento.")
    conversation = latest_whatsapp_conversation(
        session, contact.organization_id, contact.id
    )
    if conversation is None or not conversation.external_customer_id:
        raise FollowUpError(
            "Luri solo puede enviar seguimientos a contactos que ya le escribieron "
            "por WhatsApp. Usa «Solo recordarme» para este contacto."
        )
    assert conversation.bot_id and conversation.channel_configuration_id
    recipient = conversation.external_customer_id
    attempt = OutboundMessageAttemptModel(
        id=uuid4(),
        idempotency_key=follow_up_key(contact.id, profile.version),
        inbound_receipt_id=None,
        notification=False,
        organization_id=contact.organization_id,
        bot_id=conversation.bot_id,
        channel_configuration_id=conversation.channel_configuration_id,
        external_recipient_hash=recipient_hash(recipient),
        external_recipient_ciphertext=cipher.encrypt(recipient),
        message_ciphertext=cipher.encrypt(text),
        status="pending",
        attempt_count=0,
        next_attempt_at=profile.next_follow_up_at,
        created_at=now,
        updated_at=now,
    )
    session.add(attempt)
    session.flush()
    profile.follow_up_outbound_id = attempt.id


def record_opt_out(
    session: Session, org: UUID, contact_id: UUID | None, text: str, now: datetime
) -> bool:
    """Mark "No contactar" when a customer's whole message asks to stop."""
    if contact_id is None or not is_opt_out(text):
        return False
    profile = session.scalar(
        select(CustomerProfileModel)
        .where(
            CustomerProfileModel.contact_id == contact_id,
            CustomerProfileModel.organization_id == org,
        )
        .with_for_update()
    )
    if profile is None:
        profile = CustomerProfileModel(
            contact_id=contact_id, organization_id=org, version=0
        )
        session.add(profile)
    elif profile.do_not_contact:
        return False
    # A send already handed to Meta stays; the flag still stops every later one.
    with suppress(FollowUpBusy):
        detach(session, profile, "CRM_DO_NOT_CONTACT", now)
    profile.do_not_contact = True
    profile.version += 1
    profile.updated_at = now
    return True
