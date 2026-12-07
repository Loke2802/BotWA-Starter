import base64
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from uuid import UUID as UUID_
from uuid import uuid4

import pytest
from app.api.crm_routes import get_crm_service
from app.api.dependencies import require_authenticated_user
from app.application.contacts.crm import CrmService
from app.application.contacts.identity import ContactIdentityHasher
from app.domain.contacts.contracts import ContactIdentityNormalizer
from app.domain.user.contracts import User
from app.infrastructure.database import Base
from app.infrastructure.models.contact import ContactModel
from app.infrastructure.models.customer_profile import CustomerProfileModel
from app.infrastructure.models.organization import OrganizationModel
from app.infrastructure.models.user import UserModel
from app.main import create_app
from app.security.secret_cipher import EnvironmentSecretCipher
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool


@pytest.fixture
def crm() -> Generator[tuple[TestClient, Session, User, User, CrmService]]:
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _):  # type: ignore[no-untyped-def]
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    with Session(engine) as session:
        org, other = uuid4(), uuid4()
        session.add_all(
            [
                OrganizationModel(
                    id=org, name="Kalivur test", slug="crm-test", status="active"
                ),
                OrganizationModel(
                    id=other, name="Other", slug="crm-other", status="active"
                ),
            ]
        )
        session.flush()
        actor = User(
            id=uuid4(),
            organization_id=org,
            email="crm@example.test",
            role="organization_admin",
        )
        other_actor = User(
            id=uuid4(),
            organization_id=other,
            email="other@example.test",
            role="organization_admin",
        )
        session.add_all(
            [
                UserModel(
                    id=u.id,
                    organization_id=u.organization_id,
                    email=u.email,
                    password_hash="not-a-login",
                    role=u.role,
                    first_name="Prueba",
                    status="active",
                )
                for u in [actor, other_actor]
            ]
        )
        session.commit()
        cipher = EnvironmentSecretCipher(base64.urlsafe_b64encode(b"c" * 32).decode())
        service = CrmService(
            session,
            cipher,
            ContactIdentityHasher(
                "crm-test-key-that-is-at-least-thirty-two-characters",
                ContactIdentityNormalizer(),
            ),
        )
        app = create_app()
        app.dependency_overrides[get_crm_service] = lambda: service
        app.dependency_overrides[require_authenticated_user] = lambda: actor
        with TestClient(app) as client:
            yield client, session, actor, other_actor, service


def payload(**changes: object) -> dict[str, object]:
    return {
        "display_name": "Cliente ficticio",
        "whatsapp": "+12025550147",
        "notes": "Consulta privada",
        "service_interest": "luri",
        **changes,
    }


def test_create_persists_encrypted_and_deduplicates(crm):  # type: ignore[no-untyped-def]
    client, session, actor, _, service = crm
    url = f"/organizations/{actor.organization_id}/crm/customers"
    response = client.post(url, json=payload())
    assert response.status_code == 201, response.text
    record = response.json()
    assert record["version"] == 1
    session.expire_all()
    contact = session.scalar(select(ContactModel))
    assert contact.display_name_ciphertext != "Cliente ficticio"
    assert "12025550147" not in contact.external_identifier_ciphertext
    assert service.cipher.decrypt(contact.notes_ciphertext) == "Consulta privada"
    assert (
        client.get(url + "/" + record["id"]).json()["display_name"]
        == "Cliente ficticio"
    )
    assert client.post(url, json=payload(display_name="Duplicate")).status_code == 409
    assert client.get(url).json()["total"] == 1


def test_update_conflict_and_follow_up_filters(crm):  # type: ignore[no-untyped-def]
    client, session, actor, _, _ = crm
    url = f"/organizations/{actor.organization_id}/crm/customers"
    created = client.post(url, json=payload()).json()
    update = {
        "display_name": "Cliente atendido",
        "version": 1,
        "classification": "customer",
        "service_interest": "site",
        "next_follow_up_at": "2020-01-01T10:00:00-05:00",
        "assigned_user_id": str(actor.id),
        "notes": "Nuevo acuerdo",
    }
    assert client.put(url + "/" + created["id"], json=update).status_code == 200
    assert client.put(url + "/" + created["id"], json=update).status_code == 409
    session.expire_all()
    assert client.get(url + "?classification=customer&due=true").json()["total"] == 1
    assert client.get(url + "?classification=lead").json()["total"] == 0
    summary = client.get(f"/organizations/{actor.organization_id}/crm/summary").json()
    assert summary["customers"] == 1 and summary["follow_ups_due"] == 1


def test_tenant_and_responsible_isolation(crm):  # type: ignore[no-untyped-def]
    client, session, actor, other, _ = crm
    url = f"/organizations/{actor.organization_id}/crm/customers"
    assert (
        client.post(url, json=payload(assigned_user_id=str(other.id))).status_code
        == 400
    )
    assert (
        client.get(f"/organizations/{other.organization_id}/crm/customers").status_code
        == 403
    )
    created = client.post(url, json=payload()).json()
    client.app.dependency_overrides[require_authenticated_user] = lambda: other
    assert (
        client.get(
            f"/organizations/{other.organization_id}/crm/customers/{created['id']}"
        ).status_code
        == 404
    )
    assert (
        client.get(f"/organizations/{other.organization_id}/crm/customers").json()[
            "total"
        ]
        == 0
    )
    assert (
        client.post(
            f"/organizations/{other.organization_id}/crm/customers", json=payload()
        ).status_code
        == 201
    )


def test_viewer_cannot_write_or_read_sensitive(crm):  # type: ignore[no-untyped-def]
    client, _, actor, _, _ = crm
    url = f"/organizations/{actor.organization_id}/crm/customers"
    created = client.post(url, json=payload()).json()
    viewer = actor.model_copy(update={"role": "viewer"})
    client.app.dependency_overrides[require_authenticated_user] = lambda: viewer
    detail = client.get(url + "/" + created["id"]).json()
    assert detail["notes"] is None and detail["external_identifier"] is None
    assert detail["can_edit"] is False
    assert client.post(url, json=payload()).status_code == 403
    assert (
        client.put(
            url + "/" + created["id"], json={"display_name": "Changed", "version": 1}
        ).status_code
        == 403
    )
    assert client.get(url + "?identifier=12025550147").status_code == 403


def test_existing_contacts_are_visible_without_profile(crm):  # type: ignore[no-untyped-def]
    client, session, actor, _, service = crm
    identity = service.hasher.identify(actor.organization_id, "whatsapp", "12025550148")
    contact = ContactModel(
        organization_id=actor.organization_id,
        channel_type="whatsapp",
        external_identifier_hash=identity.external_identifier_hash,
        external_identifier_ciphertext=service.cipher.encrypt(
            identity.normalized_identifier
        ),
        display_name_ciphertext=service.cipher.encrypt("Anterior"),
    )
    session.add(contact)
    session.commit()
    url = f"/organizations/{actor.organization_id}/crm/customers"
    listed = client.get(url).json()["items"][0]
    assert listed["version"] == 0 and listed["classification"] == "lead"
    assert (
        client.put(
            url + "/" + listed["id"],
            json={"display_name": "Anterior actualizado", "version": 0},
        ).status_code
        == 200
    )


def test_database_rejects_cross_tenant_profile(crm):  # type: ignore[no-untyped-def]
    client, session, actor, other, _ = crm
    created = client.post(
        f"/organizations/{actor.organization_id}/crm/customers", json=payload()
    ).json()
    from uuid import UUID

    profile = session.get(CustomerProfileModel, UUID(created["id"]))
    profile.organization_id = other.organization_id
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


@pytest.mark.parametrize(
    "change",
    [
        {"whatsapp": "123"},
        {"display_name": " "},
        {"classification": "invalid"},
        {"next_follow_up_at": "2026-09-20T14:00:00"},
        {"organization_id": str(uuid4())},
    ],
)
def test_invalid_input_is_rejected(crm, change):  # type: ignore[no-untyped-def]
    client, _, actor, _, _ = crm
    assert (
        client.post(
            f"/organizations/{actor.organization_id}/crm/customers",
            json=payload(**change),
        ).status_code
        == 422
    )


def test_lead_stage_rules() -> None:
    from app.application.contacts.lead_stage import lead_stage
    from app.domain.generative_ai.contracts import NeedDefinition

    needs = [
        NeedDefinition(key="servicio", question="¿Qué?", required=True, attribute="s"),
        NeedDefinition(
            key="fecha_limite", question="¿Cuándo?", required=True, attribute="f"
        ),
        NeedDefinition(key="presupuesto", question="¿Cuánto?", attribute="p"),
    ]
    one = {"servicio": {"value": "web"}}
    both = {**one, "fecha_limite": {"value": "enero"}}
    assert lead_stage(needs, {}, False).stage == "curious"
    interested = lead_stage(needs, one, False)
    assert interested.stage == "interested"
    assert interested.missing == ["Fecha limite", "Presupuesto"]
    assert lead_stage(needs, both, False).stage == "qualified"
    # A handoff alone is not interest (quota, owner replies…).
    handed = lead_stage(needs, {}, True)
    assert handed.stage == "curious" and handed.handed_off
    optional = [n.model_copy(update={"required": False}) for n in needs]
    assert lead_stage(optional, one, False).stage == "interested"
    assert lead_stage(optional, both, False).stage == "qualified"
    assert lead_stage([], {"x": {"value": "y"}}, False).stage == "curious"
    # KMP shape: one required question among six is not enough on its own.
    kmp = [
        NeedDefinition(key=k, question="?", required=k == "objetivo", attribute="a")
        for k in (
            "objetivo",
            "situacion",
            "negocio",
            "funciones",
            "materiales",
            "fecha",
        )
    ]
    objetivo = {"objetivo": {"value": "vender"}}
    assert lead_stage(kmp, objetivo, False).stage == "interested"
    three = {**objetivo, "negocio": {"value": "ropa"}, "funciones": {"value": "pagos"}}
    assert lead_stage(kmp, three, False).stage == "qualified"
    no_goal = {
        "negocio": {"value": "ropa"},
        "funciones": {"value": "x"},
        "fecha": {"value": "y"},
    }
    assert lead_stage(kmp, no_goal, False).stage == "interested"


def test_crm_shows_luri_stage_and_manual_wins(crm):  # type: ignore[no-untyped-def]
    import json

    from app.infrastructure.models.ai_generation import AIMemoryModel
    from app.infrastructure.models.bot import BotModel
    from app.infrastructure.models.conversation import ConversationModel
    from app.infrastructure.models.human_handoff import HandoffSessionModel

    client, session, actor, other, service = crm
    org = actor.organization_id
    bot = BotModel(
        id=uuid4(),
        organization_id=org,
        name="Luri",
        slug="luri",
        settings={
            "generative_ai": {
                "needs": [
                    {
                        "key": "servicio",
                        "question": "¿Qué?",
                        "required": True,
                        "attribute": "s",
                    },
                    {
                        "key": "plazo",
                        "question": "¿Cuándo?",
                        "required": True,
                        "attribute": "p",
                    },
                ]
            }
        },
    )
    session.add(bot)
    url = f"/organizations/{org}/crm/customers"
    ids = [
        client.post(url, json=payload(whatsapp=f"+5195500000{n}")).json()["id"]
        for n in range(4)
    ]
    from uuid import UUID

    memories = [
        {},
        {"servicio": {"value": "tienda online"}},
        {"servicio": {"value": "web"}, "plazo": {"value": "marzo"}},
        {},
    ]
    for n, (contact_id, memory) in enumerate(zip(ids, memories, strict=True)):
        conversation = ConversationModel(
            id=uuid4(),
            company_id="kmp",
            customer_id=f"c{n}",
            organization_id=org,
            bot_id=bot.id,
            contact_id=UUID(contact_id),
        )
        session.add(conversation)
        session.flush()
        if memory:
            session.add(
                AIMemoryModel(
                    conversation_id=conversation.id,
                    organization_id=org,
                    bot_id=bot.id,
                    revision=1,
                    ciphertext=service.cipher.encrypt(json.dumps(memory)),
                )
            )
        if n == 3:
            session.add(
                HandoffSessionModel(
                    conversation_id=conversation.id,
                    organization_id=org,
                    bot_id=bot.id,
                    status="waiting_human",
                    requested_at=datetime.now(UTC),
                    last_activity_at=datetime.now(UTC),
                )
            )
    session.commit()

    summary = client.get(f"/organizations/{org}/crm/summary").json()
    assert summary["stages"] == {"curious": 2, "interested": 1, "qualified": 1}
    handed = client.get(f"{url}/{ids[3]}").json()
    assert handed["lead_stage"] == "curious" and handed["lead_handed_off"]
    qualified = client.get(url, params={"stage": "qualified"}).json()
    assert qualified["total"] == 1 and qualified["items"][0]["id"] == ids[2]
    detail = client.get(f"{url}/{ids[1]}").json()
    assert detail["lead_stage"] == "interested"
    assert detail["lead_needs"] == [{"label": "Servicio", "value": "tienda online"}]
    assert detail["lead_missing"] == ["Plazo"]

    # Manual "proposal sent" overrides Luri's stage in filters and counts.
    edit = {
        "display_name": "Cliente ficticio",
        "classification": "proposal",
        "version": 1,
    }
    assert client.put(f"{url}/{ids[2]}", json=edit).status_code == 200
    assert client.get(url, params={"stage": "qualified"}).json()["total"] == 0
    assert (
        client.get(url, params={"stage": "proposal"}).json()["items"][0]["id"] == ids[2]
    )
    assert client.get(f"/organizations/{org}/crm/summary").json()["proposals"] == 1

    # Another tenant never sees these stages.
    client.app.dependency_overrides[require_authenticated_user] = lambda: other
    assert client.get(f"/organizations/{org}/crm/summary").status_code == 403


def test_viewer_sees_stage_but_not_what_customer_said(crm, monkeypatch):  # type: ignore[no-untyped-def]
    from app.application.contacts.lead_stage import LeadInsight

    client, _, actor, _, _ = crm
    created = client.post(
        f"/organizations/{actor.organization_id}/crm/customers", json=payload()
    ).json()
    insight = LeadInsight("interested", "Dio Servicio.", [("Servicio", "web")], [])
    monkeypatch.setattr(
        "app.application.contacts.crm.load_insights",
        lambda *_: {UUID_(created["id"]): insight},
    )
    viewer = actor.model_copy(update={"role": "viewer"})
    client.app.dependency_overrides[require_authenticated_user] = lambda: viewer
    detail = client.get(
        f"/organizations/{actor.organization_id}/crm/customers/{created['id']}"
    ).json()
    assert detail["lead_stage"] == "interested"
    assert detail["lead_needs"] == []


def test_stage_suggestions_rules() -> None:
    from app.application.contacts.lead_stage import ChatEvent, suggest

    at = datetime(2026, 12, 3, 15, tzinfo=UTC)

    def adviser(text: str = "", kind: str = "text") -> ChatEvent:
        return ChatEvent(True, kind, text, at)

    def customer(text: str) -> ChatEvent:
        return ChatEvent(False, "text", text, at)

    def kind(events: list[ChatEvent]) -> str | None:
        hint = suggest(events)
        return hint[0] if hint else None

    assert suggest([]) is None
    assert suggest([adviser("Hola, ¿cómo estás?"), customer("acepto")]) is None
    assert suggest([adviser(kind="document")]) == (
        "proposal",
        "El asesor envió un documento el 03/12.",
    )
    assert kind([adviser("Te paso la cotización: S/ 1500")]) == "proposal"
    assert kind([adviser("Serían 800 soles")]) == "proposal"
    # Closing words only count after a proposal, and "ok"/"dale" never do.
    assert (
        kind([customer("¿a qué cuenta deposito?"), adviser(kind="document")])
        == "proposal"
    )
    assert kind([adviser(kind="document"), customer("dale ok")]) == "proposal"
    for closing in ("Acepto la propuesta", "¿A qué número de cuenta?", "ya te yapeé"):
        assert kind([adviser(kind="document"), customer(closing)]) == "customer"


def test_standard_adviser_messages_are_not_proposals() -> None:
    from app.application.contacts.lead_stage import ChatEvent, mark_standard, suggest

    at = datetime(2026, 11, 17, 15, tzinfo=UTC)
    prices = "Nuestros planes desde S/ 500 al mes."
    chats = [uuid4() for _ in range(3)]
    events = {c: [ChatEvent(True, "text", prices, at)] for c in chats}
    # Spacing and case do not make a copy-paste a different message.
    events[chats[2]] = [
        ChatEvent(True, "text", "  nuestros PLANES desde s/ 500 al mes. ", at)
    ]
    personal = uuid4()
    events[personal] = [ChatEvent(True, "text", "Para ti serían S/ 800, ¿te va?", at)]
    marked = mark_standard(events)
    assert all(suggest(marked[c]) is None for c in chats)
    assert suggest(marked[personal]) == (
        "proposal",
        "El asesor habló de propuesta o precio el 17/11.",
    )
    # Sent to only two chats: still treated as a possible proposal.
    two = {c: [ChatEvent(True, "text", prices, at)] for c in chats[:2]}
    assert all(suggest(m) for m in mark_standard(two).values())


def test_crm_suggests_but_never_changes_classification(crm):  # type: ignore[no-untyped-def]
    from app.infrastructure.models.bot import BotModel
    from app.infrastructure.models.conversation import ConversationModel
    from app.infrastructure.models.human_handoff import HandoffSessionModel
    from app.infrastructure.models.message import MessageModel

    client, session, actor, _, service = crm
    org = actor.organization_id
    bot = BotModel(
        id=uuid4(), organization_id=org, name="Luri", slug="luri", settings={}
    )
    session.add(bot)
    url = f"/organizations/{org}/crm/customers"
    contact_id = client.post(url, json=payload()).json()["id"]
    conversation = ConversationModel(
        id=uuid4(),
        company_id="kmp",
        customer_id="c1",
        organization_id=org,
        bot_id=bot.id,
        contact_id=UUID_(contact_id),
    )
    session.add(conversation)
    session.flush()
    session.add(
        HandoffSessionModel(
            conversation_id=conversation.id,
            organization_id=org,
            bot_id=bot.id,
            status="human_active",
            requested_at=datetime.now(UTC),
            last_activity_at=datetime.now(UTC),
        )
    )
    start = datetime(2026, 12, 3, 15, tzinfo=UTC)

    def message(role: str, direction: str, text: str, kind: str, minutes: int) -> None:
        session.add(
            MessageModel(
                conversation_id=conversation.id,
                role=role,
                content="",
                organization_id=org,
                bot_id=bot.id,
                direction=direction,
                message_type=kind,
                text_ciphertext=service.cipher.encrypt(text),
                occurred_at=start + timedelta(minutes=minutes),
            )
        )

    message("human", "outbound", "[contenido no disponible]", "document", 1)
    session.commit()
    item = client.get(url).json()["items"][0]
    assert item["classification"] == "lead"
    assert item["lead_suggestion"] == "proposal"
    summary_url = f"/organizations/{org}/crm/summary"
    assert client.get(summary_url).json()["suggestions"] == 1
    suggested = client.get(url, params={"suggested": "true"}).json()
    assert [i["id"] for i in suggested["items"]] == [contact_id]
    assert suggested["total"] == 1

    message("user", "inbound", "Perfecto, ¿a qué cuenta deposito?", "text", 2)
    session.commit()
    detail = client.get(f"{url}/{contact_id}").json()
    assert detail["lead_suggestion"] == "customer"
    assert detail["classification"] == "lead"

    edit = {
        "display_name": "Cliente ficticio",
        "classification": "customer",
        "version": 1,
    }
    assert client.put(f"{url}/{contact_id}", json=edit).status_code == 200
    assert client.get(f"{url}/{contact_id}").json()["lead_suggestion"] is None
    assert client.get(summary_url).json()["suggestions"] == 0
    assert client.get(url, params={"suggested": "true"}).json()["total"] == 0


def test_detail_links_the_latest_conversation(crm):  # type: ignore[no-untyped-def]
    from app.infrastructure.models.conversation import ConversationModel

    client, session, actor, other_actor, _ = crm
    org = actor.organization_id
    url = f"/organizations/{org}/crm/customers"
    contact_id = client.post(url, json=payload()).json()["id"]
    assert client.get(url + "/" + contact_id).json()["conversation_id"] is None
    now = datetime.now(UTC)
    old, latest, foreign = uuid4(), uuid4(), uuid4()
    session.add_all(
        [
            ConversationModel(
                id=conversation_id,
                company_id="kmp",
                customer_id=f"c{n}",
                organization_id=owner,
                contact_id=UUID_(contact_id),
                last_message_at=at,
            )
            for n, (conversation_id, owner, at) in enumerate(
                [
                    (old, org, now - timedelta(days=3)),
                    (latest, org, now - timedelta(hours=1)),
                    # Another tenant's row never leaks, even with the same contact.
                    (foreign, other_actor.organization_id, now),
                ]
            )
        ]
    )
    session.commit()
    assert client.get(url + "/" + contact_id).json()["conversation_id"] == str(latest)


def test_activity_counts_days_in_business_timezone_and_luri_only(crm):  # type: ignore[no-untyped-def]
    from app.infrastructure.models.bot import BotModel
    from app.infrastructure.models.conversation import ConversationModel
    from app.infrastructure.models.human_handoff import HandoffSessionModel
    from app.infrastructure.models.message import MessageModel

    client, session, actor, other_actor, _ = crm
    org = actor.organization_id
    now = datetime.now(UTC)
    bot = BotModel(
        id=uuid4(), organization_id=org, name="Luri", slug="luri", settings={}
    )
    session.add(bot)
    rows = {
        "luri": (org, now - timedelta(hours=1)),
        "team": (org, now - timedelta(hours=2)),
        "handed": (org, now - timedelta(hours=3)),
        "silent": (org, now - timedelta(hours=4)),
        "previous": (org, now - timedelta(days=9)),
        "old": (org, now - timedelta(days=20)),
        "foreign": (other_actor.organization_id, now),
    }
    ids = {name: uuid4() for name in rows}
    session.add_all(
        [
            ConversationModel(
                id=ids[name],
                company_id="kmp",
                customer_id=name,
                organization_id=owner,
                started_at=at,
                last_message_at=at,
            )
            for name, (owner, at) in rows.items()
        ]
    )
    session.flush()
    later = iter(range(100))
    for name, role in [
        ("luri", "assistant"),
        ("team", "assistant"),
        ("team", "human"),
        ("handed", "assistant"),
        ("handed", "user"),
        ("foreign", "assistant"),
    ]:
        session.add(
            MessageModel(
                conversation_id=ids[name],
                role=role,
                content="",
                organization_id=rows[name][0],
                direction="inbound" if role == "user" else "outbound",
                message_type="text",
                occurred_at=now + timedelta(seconds=next(later)),
            )
        )
    session.add(
        HandoffSessionModel(
            conversation_id=ids["handed"],
            organization_id=org,
            bot_id=bot.id,
            status="waiting_human",
            requested_at=now,
            last_activity_at=now,
        )
    )
    session.commit()
    url = f"/organizations/{org}/crm/activity"
    result = client.get(url, params={"tz": "America/Lima"}).json()
    assert len(result["days"]) == 7
    assert result["conversations"] == 4 and result["previous"] == 1
    assert result["luri_only"] == 1
    assert result["waiting"] == 1  # "handed": the customer wrote last
    assert sum(d["conversations"] for d in result["days"]) == 4
    assert client.get(url, params={"tz": "Mars/Base"}).status_code == 422


def test_whatsapp_follow_up_needs_a_conversation(crm):  # type: ignore[no-untyped-def]
    client, _, actor, _, _ = crm
    url = f"/organizations/{actor.organization_id}/crm/customers"
    created = client.post(url, json=payload()).json()
    response = client.put(
        f"{url}/{created['id']}",
        json={
            "display_name": "Cliente ficticio",
            "version": created["version"],
            "next_follow_up_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
            "follow_up_mode": "whatsapp",
            "follow_up_message": "¿Seguimos?",
        },
    )
    assert response.status_code == 400
    assert "ya le escribieron" in response.json()["detail"]
    detail = client.get(f"{url}/{created['id']}").json()
    assert detail["follow_up_mode"] == "reminder"
    assert detail["follow_up_line_ready"] is False
    assert (
        client.post(
            url, json=payload(whatsapp="+12025550148", follow_up_mode="whatsapp")
        ).status_code
        == 400
    )
