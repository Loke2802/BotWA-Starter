"""Lead stage derived from what Luri already extracted; no extra AI calls."""

import json
import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from uuid import UUID

from app.domain.generative_ai.contracts import AIConfig, NeedDefinition
from app.infrastructure.models.ai_generation import AIMemoryModel
from app.infrastructure.models.bot import BotModel
from app.infrastructure.models.conversation import ConversationModel
from app.infrastructure.models.human_handoff import HandoffSessionModel
from app.infrastructure.models.message import MessageModel
from app.security.secret_cipher import SecretCipher
from pydantic import ValidationError
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

ORDER = ("curious", "interested", "qualified")


@dataclass
class LeadInsight:
    stage: str
    reason: str
    needs: list[tuple[str, str]] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    # A handoff is not interest: it also happens on quota, owner replies, etc.
    handed_off: bool = False
    # Only a suggestion: the team confirms it with one click.
    suggestion: str | None = None
    suggestion_reason: str | None = None


PROPOSAL_WORDS = re.compile(
    r"\b(?:propuesta|cotizaci[oó]n|presupuesto)\b|s/\.?\s?\d|\b\d[\d.,]*\s?soles\b",
    re.I,
)
# Ambiguous replies ("ok", "dale") are deliberately not closing signals.
CLOSING_WORDS = re.compile(
    r"\b(?:acepto|aceptamos|de acuerdo|trato hecho|cerramos|"
    r"ya (?:te |les )?(?:pagu[eé]|deposit[eé]|transfer[ií]|yape[eé]|plinee?)|"
    r"(?:a )?qu[eé] (?:n[uú]mero de )?cuenta|n[uú]mero de cuenta|"
    r"c[oó]mo (?:te |les )?(?:pago|deposito)|el adelanto)\b",
    re.I,
)


@dataclass(frozen=True)
class ChatEvent:
    adviser: bool
    message_type: str
    text: str
    at: datetime | None
    # Same adviser text in several chats: a price list or greeting, not a proposal.
    standard: bool = False


STANDARD_CHATS = 3


def _normal(text: str) -> str:
    return " ".join(text.lower().split())


def mark_standard(events: dict[UUID, list[ChatEvent]]) -> dict[UUID, list[ChatEvent]]:
    """Flag adviser texts sent the same way to STANDARD_CHATS or more chats."""
    chats: dict[str, set[UUID]] = {}
    for conversation_id, items in events.items():
        for event in items:
            if event.adviser and event.text:
                chats.setdefault(_normal(event.text), set()).add(conversation_id)
    repeated = {text for text, ids in chats.items() if len(ids) >= STANDARD_CHATS}
    if not repeated:
        return events
    return {
        conversation_id: [
            (
                replace(event, standard=True)
                if event.adviser and event.text and _normal(event.text) in repeated
                else event
            )
            for event in items
        ]
        for conversation_id, items in events.items()
    }


def suggest(events: list[ChatEvent]) -> tuple[str, str] | None:
    """Proposal from what the adviser sent; customer only after a proposal."""
    proposal: str | None = None
    for event in events:
        day = event.at.strftime("%d/%m") if event.at else "sin fecha"
        if event.adviser and proposal is None:
            if event.message_type == "document":
                proposal = f"El asesor envió un documento el {day}."
            elif not event.standard and PROPOSAL_WORDS.search(event.text):
                proposal = f"El asesor habló de propuesta o precio el {day}."
        elif not event.adviser and proposal and CLOSING_WORDS.search(event.text):
            return "customer", f"El cliente respondió con una señal de cierre el {day}."
    return ("proposal", proposal) if proposal else None


def label(need: NeedDefinition) -> str:
    return need.key.replace("_", " ").capitalize()


def lead_stage(
    needs: list[NeedDefinition], memory: dict[str, Any], handed_off: bool
) -> LeadInsight:
    known = [n for n in needs if n.key in memory]
    found = [(label(n), str(memory[n.key].get("value", ""))) for n in known]
    # Required questions first, then the rest, so "falta" leads with what matters.
    missing = [
        label(n)
        for n in sorted(needs, key=lambda n: not n.required)
        if n.key not in memory
    ]
    required_done = all(n.key in memory for n in needs if n.required)
    names = ", ".join(name for name, _ in found)
    if known and required_done and len(known) >= max(2, (len(needs) + 1) // 2):
        stage, reason = "qualified", f"Dio {names}."
    elif known:
        stage = "interested"
        reason = f"Dio {names}; falta {', '.join(missing[:3]) or 'más detalle'}."
    else:
        stage, reason = "curious", "Aún no dijo qué necesita."
    return LeadInsight(stage, reason, found, missing, handed_off)


def load_insights(
    session: Session, cipher: SecretCipher, org: UUID
) -> dict[UUID, LeadInsight]:
    """Most advanced stage per contact across its conversations in this tenant."""
    # shortcut: computed per request for the whole tenant; store it if a tenant
    # passes a few thousand contacts.
    conversations = session.execute(
        select(
            ConversationModel.id, ConversationModel.contact_id, ConversationModel.bot_id
        ).where(
            ConversationModel.organization_id == org,
            ConversationModel.contact_id.is_not(None),
        )
    ).all()
    if not conversations:
        return {}
    memories = {
        m.conversation_id: m
        for m in session.scalars(
            select(AIMemoryModel).where(AIMemoryModel.organization_id == org)
        )
    }
    handed_off = set(
        session.scalars(
            select(HandoffSessionModel.conversation_id).where(
                HandoffSessionModel.organization_id == org,
                HandoffSessionModel.requested_at.is_not(None),
            )
        )
    )
    needs: dict[UUID, list[NeedDefinition]] = {}
    for bot_id, settings in session.execute(
        select(BotModel.id, BotModel.settings).where(BotModel.organization_id == org)
    ):
        try:
            needs[bot_id] = AIConfig.model_validate(
                (settings or {}).get("generative_ai", {})
            ).needs
        except ValidationError:
            needs[bot_id] = []
    events: dict[UUID, list[ChatEvent]] = {}
    if handed_off:
        # shortcut: reads the chats of handed-off conversations per request.
        for row in session.execute(
            select(
                MessageModel.conversation_id,
                MessageModel.role,
                MessageModel.author_user_id,
                MessageModel.direction,
                MessageModel.message_type,
                MessageModel.text_ciphertext,
                MessageModel.occurred_at,
            )
            .where(
                MessageModel.organization_id == org,
                MessageModel.conversation_id.in_(handed_off),
                or_(
                    MessageModel.role == "human",
                    MessageModel.author_user_id.is_not(None),
                    MessageModel.direction == "inbound",
                ),
            )
            .order_by(MessageModel.occurred_at, MessageModel.created_at)
        ):
            events.setdefault(row.conversation_id, []).append(
                ChatEvent(
                    adviser=row.direction != "inbound",
                    message_type=row.message_type or "text",
                    text=(
                        cipher.decrypt(row.text_ciphertext)
                        if row.text_ciphertext
                        else ""
                    ),
                    at=row.occurred_at,
                )
            )
    events = mark_standard(events)
    result: dict[UUID, LeadInsight] = {}
    for conversation_id, contact_id, bot_id in conversations:
        stored = memories.get(conversation_id)
        memory = json.loads(cipher.decrypt(stored.ciphertext)) if stored else {}
        insight = lead_stage(
            needs.get(bot_id, []), memory, conversation_id in handed_off
        )
        hint = suggest(events.get(conversation_id, []))
        if hint:
            insight.suggestion, insight.suggestion_reason = hint
        current = result.get(contact_id)
        if current is None or ORDER.index(insight.stage) > ORDER.index(current.stage):
            insight, other = insight, current
            result[contact_id] = insight
        else:
            insight, other = current, insight
        if other:
            insight.handed_off |= other.handed_off
            # "customer" outranks "proposal" across a contact's conversations.
            if other.suggestion and insight.suggestion != "customer":
                insight.suggestion = other.suggestion
                insight.suggestion_reason = other.suggestion_reason
    return result
