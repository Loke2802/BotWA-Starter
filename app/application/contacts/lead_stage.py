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

ORDER = ("curious", "interested", "qualified", "with_adviser")


@dataclass
class LeadInsight:
    stage: str
    reason: str
    needs: list[tuple[str, str]] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)


def label(need: NeedDefinition) -> str:
    return need.key.replace("_", " ").capitalize()


def lead_stage(
    needs: list[NeedDefinition], memory: dict[str, Any], handed_off: bool
) -> LeadInsight:
    known = [n for n in needs if n.key in memory]
    found = [(label(n), str(memory[n.key].get("value", ""))) for n in known]
    required = [n for n in needs if n.required]
    missing = [label(n) for n in (required or needs) if n.key not in memory]
    if handed_off:
        return LeadInsight("with_adviser", "Luri lo derivó al asesor.", found, missing)
    names = ", ".join(name for name, _ in found)
    if known and (
        not missing if required else len(known) >= max(2, (len(needs) + 1) // 2)
    ):
        return LeadInsight("qualified", f"Dio {names}.", found, missing)
    if known:
        pending = ", ".join(missing) or "más detalle"
        return LeadInsight(
            "interested", f"Dio {names}; falta {pending}.", found, missing
        )
    return LeadInsight("curious", "Aún no dijo qué necesita.", found, missing)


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
            result[contact_id] = insight
    return result
