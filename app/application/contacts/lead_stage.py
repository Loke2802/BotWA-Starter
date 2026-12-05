"""Lead stage derived from what Luri already extracted; no extra AI calls."""

import json
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from app.domain.generative_ai.contracts import AIConfig, NeedDefinition
from app.infrastructure.models.ai_generation import AIMemoryModel
from app.infrastructure.models.bot import BotModel
from app.infrastructure.models.conversation import ConversationModel
from app.infrastructure.models.human_handoff import HandoffSessionModel
from app.security.secret_cipher import SecretCipher
from pydantic import ValidationError
from sqlalchemy import select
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
    result: dict[UUID, LeadInsight] = {}
    for conversation_id, contact_id, bot_id in conversations:
        row = memories.get(conversation_id)
        memory = json.loads(cipher.decrypt(row.ciphertext)) if row else {}
        insight = lead_stage(
            needs.get(bot_id, []), memory, conversation_id in handed_off
        )
        current = result.get(contact_id)
        if current is None or ORDER.index(insight.stage) > ORDER.index(current.stage):
            insight.handed_off |= bool(current and current.handed_off)
            result[contact_id] = insight
        else:
            current.handed_off |= insight.handed_off
    return result
