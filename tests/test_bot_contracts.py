from uuid import uuid4

import pytest
from app.domain.bot.contracts import BotCreate, BotUpdate
from pydantic import ValidationError


def test_bot_create_normalizes_slug() -> None:
    request = BotCreate(
        organization_id=uuid4(),
        name="Support Bot",
        slug="Support Bot",
    )

    assert request.slug == "support-bot"


def test_bot_create_rejects_empty_name() -> None:
    with pytest.raises(ValidationError):
        BotCreate(
            organization_id=uuid4(),
            name="   ",
            slug="support",
        )


def test_bot_create_rejects_invalid_slug() -> None:
    with pytest.raises(ValidationError):
        BotCreate(
            organization_id=uuid4(),
            name="Support",
            slug="Invalid!",
        )


def test_bot_create_rejects_invalid_language_and_timezone() -> None:
    with pytest.raises(ValidationError):
        BotCreate(
            organization_id=uuid4(),
            name="Support",
            slug="support",
            default_language="spanish",
        )

    with pytest.raises(ValidationError):
        BotCreate(
            organization_id=uuid4(),
            name="Support",
            slug="support",
            timezone="Mars/Olympus",
        )


def test_bot_update_rejects_internal_fields() -> None:
    with pytest.raises(ValidationError):
        BotUpdate(id=uuid4())  # type: ignore[call-arg]


def test_question_key_for_owner_questions() -> None:
    from app.domain.bot.question_templates import question_key, template_needs

    assert question_key("¿Tienes alguna alergia?", set()) == "tienes_alguna_alergia"
    assert question_key("¿2 personas?", set()) == "p_2_personas"
    assert question_key("¿?", set()) == "pregunta"
    assert question_key("Servicio", set(template_needs())) == "servicio_2"
    assert len(question_key("x" * 200, set())) <= 40
