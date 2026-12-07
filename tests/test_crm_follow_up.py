"""PRD-026: CRM follow-ups sent by WhatsApp at the scheduled time."""

import os
from collections.abc import Generator
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from app.api.whatsapp_live_dependencies import get_whatsapp_live_message_processor
from app.application.contacts.crm import CrmService
from app.application.contacts.follow_up import (
    FollowUpError,
    is_opt_out,
    parse_follow_up_key,
)
from app.application.contacts.identity import ContactIdentityHasher
from app.domain.contacts.contracts import ContactIdentityNormalizer
from app.domain.contacts.crm_contracts import CustomerUpdate
from app.domain.user.contracts import User
from app.domain.whatsapp_configuration.contracts import (
    WhatsAppChannelConfigurationUpdate,
)
from app.domain.whatsapp_live.contracts import (
    WhatsAppSendResponse,
    WhatsAppTemplateMessage,
)
from app.infrastructure.database import Base
from app.infrastructure.models.bot import BotModel
from app.infrastructure.models.contact import ContactModel
from app.infrastructure.models.conversation import ConversationModel
from app.infrastructure.models.customer_profile import CustomerProfileModel
from app.infrastructure.models.message import MessageModel
from app.infrastructure.models.user import UserModel
from app.infrastructure.models.whatsapp_channel_configuration import (
    WhatsAppChannelConfigurationModel,
)
from app.infrastructure.models.whatsapp_message_transport import (
    OutboundMessageAttemptModel,
)
from app.infrastructure.whatsapp.fake_client import FakeWhatsAppCloudApiClient
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from tests.test_luri_stabilization import seed_channel, settings
from tests.test_whatsapp_live_processor_repository import cipher, parsed

CUSTOMER = "51999999999"


class TemplateClient(FakeWhatsAppCloudApiClient):
    def __init__(self) -> None:
        super().__init__()
        self.templates: list[WhatsAppTemplateMessage] = []

    async def send_template_message(
        self,
        *,
        phone_number_id: str,
        access_token: str,
        recipient_id: str,
        template: WhatsAppTemplateMessage,
    ) -> WhatsAppSendResponse:
        self.templates.append(template)
        return WhatsAppSendResponse(provider_message_id=f"tpl-{uuid4()}")


@dataclass
class World:
    session: Session
    channel: WhatsAppChannelConfigurationModel
    actor: User
    crm: CrmService
    client: TemplateClient
    contact_id: UUID
    conversation_id: UUID

    async def inbound(self, message_id: str, text: str, at: datetime) -> None:
        # Unique per test: receipts are global in a shared PostgreSQL.
        message_id = f"{message_id}.{self.channel.id}"
        payload = parsed(self.channel.phone_number_id, message_id)
        payload = payload.model_copy(
            update={
                "messages": (
                    payload.messages[0].model_copy(
                        update={"text": text, "timestamp": at}
                    ),
                )
            }
        )
        processor = get_whatsapp_live_message_processor(
            self.session, cipher(), FakeWhatsAppCloudApiClient(), settings()
        )
        await processor.process(
            payload,
            public_webhook_id=self.channel.public_webhook_id,
            correlation_id=uuid4(),
        )
        self.session.expire_all()

    def profile(self) -> CustomerProfileModel | None:
        self.session.expire_all()
        return self.session.get(CustomerProfileModel, self.contact_id)

    def edit(self, **changes: Any) -> None:
        current = self.crm.detail(
            self.channel.organization_id, self.contact_id, self.actor
        )
        when = current.next_follow_up_at
        if when is not None and when.tzinfo is None:  # SQLite drops the offset
            when = when.replace(tzinfo=UTC)
        data = {
            "display_name": "María Pérez",
            "classification": current.classification,
            "service_interest": current.service_interest,
            "next_follow_up_at": when,
            "version": current.version,
            **changes,
        }
        self.crm.update(
            self.channel.organization_id,
            self.contact_id,
            self.actor,
            CustomerUpdate.model_validate(data),
        )

    def attempt(self) -> OutboundMessageAttemptModel:
        profile = self.profile()
        assert profile is not None and profile.follow_up_outbound_id
        attempt = self.session.get(
            OutboundMessageAttemptModel, profile.follow_up_outbound_id
        )
        assert attempt is not None
        return attempt

    def last_inbound(self, at: datetime) -> None:
        conversation = self.session.get(ConversationModel, self.conversation_id)
        assert conversation is not None
        conversation.last_inbound_at = at
        self.session.commit()

    def scheduled_at(self, at: datetime) -> None:
        attempt = self.attempt()
        attempt.created_at = at
        self.session.commit()

    async def run(self, clock: datetime) -> bool:
        processor = get_whatsapp_live_message_processor(
            self.session, cipher(), self.client, settings(restrict=False)
        )
        processor._now = lambda: clock
        result = await processor.retry_attempt(self.attempt().id)
        self.session.expire_all()
        return result


def due_at(hour_utc: int = 15) -> datetime:
    """10:00 in Lima, two days ahead, so scheduling is always in the future."""
    day = (datetime.now(UTC) + timedelta(days=2)).date()
    return datetime.combine(day, time(hour_utc), UTC)


@pytest.fixture
def world(tmp_path: Any) -> Generator[World]:
    # BOTWA_CRM_POSTGRES_URL runs the same checks on a migrated PostgreSQL.
    url = os.getenv("BOTWA_CRM_POSTGRES_URL")
    engine = create_engine(url or f"sqlite:///{tmp_path / 'crm-follow-up.db'}")
    if not url:
        Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, autoflush=False)
    with sessions() as session:
        if url:
            from tests.integration.test_transport_postgresql import seed

            channel = seed(session)
        else:
            channel = seed_channel(session, str(int(uuid4()) % 10**12))
        bot = session.get(BotModel, channel.bot_id)
        assert bot is not None
        bot.timezone = "America/Lima"
        actor = User(
            id=uuid4(),
            organization_id=channel.organization_id,
            email=f"crm-{channel.id}@example.test",
            role="organization_admin",
        )
        session.add(
            UserModel(
                id=actor.id,
                organization_id=actor.organization_id,
                email=actor.email,
                password_hash="not-a-login",
                role=actor.role,
                first_name="Prueba",
                status="active",
            )
        )
        session.commit()
        crm = CrmService(
            session,
            cipher(),
            ContactIdentityHasher(
                "audit-test-identity-key-at-least-32-characters",
                ContactIdentityNormalizer(),
            ),
        )
        world = World(session, channel, actor, crm, TemplateClient(), uuid4(), uuid4())
        yield world
    engine.dispose()


async def start(world: World) -> None:
    await world.inbound("wamid.first", "Hola, quiero información", datetime.now(UTC))
    conversation = world.session.scalars(
        select(ConversationModel).where(
            ConversationModel.organization_id == world.channel.organization_id
        )
    ).one()
    assert conversation.contact_id is not None
    world.contact_id = conversation.contact_id
    world.conversation_id = conversation.id


def crm_attempts(world: World) -> list[OutboundMessageAttemptModel]:
    return [
        a
        for a in world.session.scalars(
            select(OutboundMessageAttemptModel).where(
                OutboundMessageAttemptModel.organization_id
                == world.channel.organization_id
            )
        )
        if parse_follow_up_key(a.idempotency_key or "")
    ]


async def test_inside_window_sends_text_and_records_it(world: World) -> None:
    await start(world)
    due = due_at()
    world.edit(
        next_follow_up_at=due,
        follow_up_mode="whatsapp",
        follow_up_message="¿Pudiste revisar\nla propuesta?",
    )
    attempt = world.attempt()
    assert attempt.status == "pending" and attempt.next_attempt_at is not None
    assert attempt.idempotency_key and attempt.idempotency_key.startswith("ai:")
    world.scheduled_at(due - timedelta(hours=3))
    world.last_inbound(due - timedelta(hours=4))

    # Before its time nothing happens.
    assert not await world.run(due - timedelta(minutes=1))
    assert not world.client.calls

    assert await world.run(due)
    assert len(world.client.calls) == 1 and not world.client.templates
    assert world.attempt().status == "sent"
    item = world.crm.detail(
        world.channel.organization_id, world.contact_id, world.actor
    )
    assert item.follow_up_status == "sent"
    assert item.follow_up_message == "¿Pudiste revisar\nla propuesta?"
    recorded = world.session.scalar(
        select(MessageModel).where(
            MessageModel.outbound_attempt_id == world.attempt().id
        )
    )
    assert recorded is not None and recorded.conversation_id == world.conversation_id
    # Sent once: a second run does nothing.
    assert not await world.run(due + timedelta(minutes=5))
    assert len(world.client.calls) == 1


async def test_outside_window_uses_the_lines_template(world: World) -> None:
    await start(world)
    due = due_at()
    world.edit(
        next_follow_up_at=due,
        follow_up_mode="whatsapp",
        follow_up_message="Te escribo   por la propuesta.\n¿Avanzamos?",
    )
    world.scheduled_at(due - timedelta(days=1))
    world.last_inbound(due - timedelta(days=3))
    item = world.crm.detail(
        world.channel.organization_id, world.contact_id, world.actor
    )
    assert item.follow_up_line_ready and not item.follow_up_template_ready

    channel = world.session.get(WhatsAppChannelConfigurationModel, world.channel.id)
    assert channel is not None
    channel.follow_up_template_name = "seguimiento_crm"
    channel.follow_up_template_language = "es"
    world.session.commit()

    assert await world.run(due)
    assert not world.client.calls
    [template] = world.client.templates
    assert template.name == "seguimiento_crm" and template.language == "es"
    assert template.parameters == (
        "María",
        "Te escribo por la propuesta. ¿Avanzamos?",
    )
    assert world.attempt().status == "sent"


async def test_outside_window_without_template_is_cancelled(world: World) -> None:
    await start(world)
    due = due_at()
    world.edit(
        next_follow_up_at=due, follow_up_mode="whatsapp", follow_up_message="Hola"
    )
    world.scheduled_at(due - timedelta(days=1))
    world.last_inbound(due - timedelta(days=3))
    assert not await world.run(due)
    assert not world.client.calls and not world.client.templates
    item = world.crm.detail(
        world.channel.organization_id, world.contact_id, world.actor
    )
    assert (item.follow_up_status, item.follow_up_reason) == (
        "cancelled",
        "CRM_TEMPLATE_MISSING",
    )
    summary = world.crm.summary(world.channel.organization_id, world.actor)
    assert summary.follow_ups_failed == 1
    listed = world.crm.list_customers(
        world.channel.organization_id,
        world.actor,
        classification=None,
        status="active",
        due=False,
        failed=True,
        identifier=None,
        page=1,
        page_size=20,
    )
    assert [i.id for i in listed.items] == [world.contact_id]
    assert listed.items[0].follow_up_reason == "CRM_TEMPLATE_MISSING"


async def test_night_time_waits_for_eight_in_the_bots_timezone(world: World) -> None:
    await start(world)
    due = due_at(hour_utc=7)  # 02:00 in Lima
    world.edit(
        next_follow_up_at=due, follow_up_mode="whatsapp", follow_up_message="Hola"
    )
    world.scheduled_at(due - timedelta(hours=1))
    world.last_inbound(due - timedelta(hours=2))
    assert not await world.run(due)
    attempt = world.attempt()
    assert attempt.status == "pending" and attempt.next_attempt_at is not None
    assert attempt.next_attempt_at.replace(tzinfo=UTC) == due.replace(hour=13)
    assert not world.client.calls


async def test_customer_reply_cancels_and_asks_for_a_human_look(world: World) -> None:
    await start(world)
    due = due_at()
    world.edit(
        next_follow_up_at=due, follow_up_mode="whatsapp", follow_up_message="Hola"
    )
    world.scheduled_at(due - timedelta(hours=5))
    world.last_inbound(due - timedelta(hours=1))
    assert not await world.run(due)
    assert not world.client.calls
    assert world.attempt().last_error_code == "CRM_CUSTOMER_REPLIED"


async def test_opt_out_marks_do_not_contact_and_cancels(world: World) -> None:
    await start(world)
    world.edit(
        next_follow_up_at=due_at(), follow_up_mode="whatsapp", follow_up_message="Hola"
    )
    [attempt] = crm_attempts(world)
    await world.inbound("wamid.stop", "No me escriban más, gracias!", datetime.now(UTC))
    profile = world.profile()
    assert profile is not None and profile.do_not_contact
    assert profile.follow_up_outbound_id is None
    world.session.refresh(attempt)
    assert (attempt.status, attempt.last_error_code) == ("failed", "CRM_DO_NOT_CONTACT")
    with pytest.raises(FollowUpError):
        world.edit(
            follow_up_message="Otra vez", next_follow_up_at=due_at() + timedelta(days=1)
        )
    # The team can lift the flag on purpose, and then schedule again.
    world.edit(do_not_contact=False, next_follow_up_at=due_at() + timedelta(days=1))
    assert world.attempt().status == "pending"


async def test_only_changes_to_what_or_when_replace_the_send(world: World) -> None:
    await start(world)
    due = due_at()
    world.edit(
        next_follow_up_at=due, follow_up_mode="whatsapp", follow_up_message="Hola"
    )
    first = world.attempt().id
    world.edit(display_name="María P.", service_interest="site")
    assert world.attempt().id == first
    world.edit(follow_up_message="Hola de nuevo")
    second = world.attempt().id
    assert second != first
    old = world.session.get(OutboundMessageAttemptModel, first)
    assert old is not None and old.last_error_code == "CRM_FOLLOW_UP_REPLACED"
    world.edit(follow_up_mode="reminder")
    profile = world.profile()
    assert profile is not None and profile.follow_up_outbound_id is None
    assert {a.status for a in crm_attempts(world)} == {"failed"}
    # Older clients that omit the new fields keep the stored choice.
    world.edit(follow_up_mode="whatsapp")
    world.edit(display_name="María")
    assert world.attempt().status == "pending"


async def test_reminders_keep_counting_as_due_but_sends_do_not(world: World) -> None:
    await start(world)
    profile = world.profile()
    assert profile is None or profile.follow_up_mode == "reminder"
    world.edit(next_follow_up_at=due_at())
    stored = world.profile()
    assert stored is not None
    stored.next_follow_up_at = datetime.now(UTC) - timedelta(hours=1)
    world.session.commit()
    org = world.channel.organization_id
    assert world.crm.summary(org, world.actor).follow_ups_due == 1
    stored.follow_up_mode = "whatsapp"
    world.session.commit()
    assert world.crm.summary(org, world.actor).follow_ups_due == 0


async def test_schedule_rules_are_explained(world: World) -> None:
    await start(world)
    with pytest.raises(FollowUpError, match="fecha y hora futuras"):
        world.edit(
            next_follow_up_at=datetime.now(UTC) - timedelta(minutes=1),
            follow_up_mode="whatsapp",
            follow_up_message="Hola",
        )
    with pytest.raises(FollowUpError, match="Escribe el mensaje"):
        world.edit(next_follow_up_at=due_at(), follow_up_mode="whatsapp")
    # A contact that never wrote to the line cannot get a send.
    contact = world.session.get(ContactModel, world.contact_id)
    assert contact is not None
    conversation = world.session.get(ConversationModel, world.conversation_id)
    assert conversation is not None
    conversation.contact_id = None
    world.session.commit()
    with pytest.raises(FollowUpError, match="ya le escribieron"):
        world.edit(
            next_follow_up_at=due_at(),
            follow_up_mode="whatsapp",
            follow_up_message="Hola",
        )
    assert not crm_attempts(world)


async def test_archived_contact_is_not_contacted(world: World) -> None:
    await start(world)
    due = due_at()
    world.edit(
        next_follow_up_at=due, follow_up_mode="whatsapp", follow_up_message="Hola"
    )
    world.scheduled_at(due - timedelta(hours=3))
    world.last_inbound(due - timedelta(hours=4))
    contact = world.session.get(ContactModel, world.contact_id)
    assert contact is not None
    contact.status = "archived"
    world.session.commit()
    assert not await world.run(due)
    assert world.attempt().last_error_code == "CRM_CONTACT_INACTIVE"
    assert not world.client.calls


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("BAJA", True),
        ("Stop.", True),
        ("no me escriban mas", True),
        ("No quiero recibir más mensajes!", True),
        ("¿Cómo me doy de baja del gimnasio?", False),
        ("La baja de precios me interesa", False),
        ("Por favor, no me escriban más. Gracias!", True),
        ("Hola", False),
    ],
)
def test_opt_out_needs_the_whole_message(text: str, expected: bool) -> None:
    assert is_opt_out(text) is expected


def test_template_settings_go_together() -> None:
    update = WhatsAppChannelConfigurationUpdate(
        follow_up_template_name="seguimiento_crm", follow_up_template_language="es_PE"
    )
    assert update.follow_up_template_language == "es_PE"
    cleared = WhatsAppChannelConfigurationUpdate(
        follow_up_template_name=None, follow_up_template_language=None
    )
    assert "follow_up_template_name" in cleared.model_fields_set
    for bad in (
        {"follow_up_template_name": "seguimiento_crm"},
        {
            "follow_up_template_name": "Seguimiento CRM",
            "follow_up_template_language": "es",
        },
        {"follow_up_template_name": "x", "follow_up_template_language": None},
    ):
        with pytest.raises(ValidationError):
            WhatsAppChannelConfigurationUpdate.model_validate(bad)
