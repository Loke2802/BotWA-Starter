import re
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.generative_ai.contracts import AIModel

BotStatus = Literal["active", "inactive"]

_SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_LANGUAGE_PATTERN = re.compile(r"^[a-z]{2}(?:-[A-Z]{2})?$")


def normalize_slug(value: str) -> str:
    return re.sub(r"[\s_]+", "-", value.strip().lower()).strip("-")


def validate_slug(value: str) -> str:
    slug = normalize_slug(value)
    if not slug or _SLUG_PATTERN.fullmatch(slug) is None:
        raise ValueError("slug must be URL-safe")
    return slug


def validate_language(value: str) -> str:
    language = value.strip()
    if _LANGUAGE_PATTERN.fullmatch(language) is None:
        raise ValueError("default_language must be a simple locale")
    return language


def validate_timezone(value: str) -> str:
    timezone = value.strip()
    try:
        ZoneInfo(timezone)
    except ZoneInfoNotFoundError as exc:
        raise ValueError("timezone must be a valid IANA name") from exc
    return timezone


class Bot(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: UUID = Field(default_factory=uuid4)
    organization_id: UUID
    name: str = Field(min_length=1)
    slug: str
    description: str | None = None
    status: BotStatus = "inactive"
    default_language: str = "es"
    timezone: str = "America/Lima"
    welcome_message: str | None = None
    away_message: str | None = None
    settings: dict[str, object] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    activated_at: datetime | None = None
    deactivated_at: datetime | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        name = value.strip()
        if not name:
            raise ValueError("name cannot be empty")
        return name

    @field_validator("slug")
    @classmethod
    def normalize_and_validate_slug(cls, value: str) -> str:
        return validate_slug(value)

    @field_validator("default_language")
    @classmethod
    def validate_default_language(cls, value: str) -> str:
        return validate_language(value)

    @field_validator("timezone")
    @classmethod
    def validate_bot_timezone(cls, value: str) -> str:
        return validate_timezone(value)


class BotAIModelUpdate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    model: AIModel | None
    expected_model: AIModel | None


def ai_messages_snapshot(ai: dict[str, object]) -> dict[str, object]:
    """What the portal form shows; the portal sends it back as `expected`."""
    needs = ai.get("needs")
    return {
        "opening_reply": ai.get("opening_reply"),
        "follow_up_replies": ai.get("follow_up_replies") or [],
        "required_needs": sorted(
            str(n.get("key"))
            for n in (needs if isinstance(needs, list) else [])
            if isinstance(n, dict) and n.get("required")
        ),
    }


class BotAIMessagesUpdate(BaseModel):
    """Owner-editable fixed messages and required questions; the rest stays."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    opening_reply: str | None = Field(default=None, max_length=1000)
    follow_up_replies: list[str] = Field(default_factory=list, max_length=2)
    required_needs: list[str] = Field(default_factory=list, max_length=20)
    # Optimistic check: the values the form was opened with.
    expected: dict[str, object]


def ai_questions_snapshot(ai: dict[str, object]) -> dict[str, object]:
    """What the questionnaire shows; sent back as `expected`."""
    needs = ai.get("needs")
    return {
        "questions": [
            {
                "key": n.get("key"),
                "question": n.get("question"),
                "required": bool(n.get("required")),
            }
            for n in (needs if isinstance(needs, list) else [])
            if isinstance(n, dict)
        ],
        "adviser_name": ai.get("handoff_adviser_name"),
    }


class BotAIQuestion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    # An existing or template key; none for the owner's own new question.
    key: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,39}$")
    question: str = Field(min_length=1, max_length=200)
    required: bool = False


class BotAIQuestionsUpdate(BaseModel):
    """Owner-editable qualification questions and adviser name; the rest stays."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    questions: list[BotAIQuestion] = Field(default_factory=list, max_length=20)
    adviser_name: str | None = Field(default=None, max_length=60)
    expected: dict[str, object]


class AISettingsValidation(BaseModel):
    @field_validator("settings", check_fields=False)
    @classmethod
    def validate_ai_settings(
        cls, value: dict[str, object] | None
    ) -> dict[str, object] | None:
        from app.domain.generative_ai.contracts import AIConfig

        if value is not None and "generative_ai" in value:
            AIConfig.model_validate(value["generative_ai"])
        return value


class BotCreate(AISettingsValidation):
    model_config = ConfigDict(frozen=True)

    organization_id: UUID | None = None
    name: str = Field(min_length=1)
    slug: str
    description: str | None = None
    default_language: str = "es"
    timezone: str = "America/Lima"
    welcome_message: str | None = None
    away_message: str | None = None
    settings: dict[str, object] = Field(default_factory=dict)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        name = value.strip()
        if not name:
            raise ValueError("name cannot be empty")
        return name

    @field_validator("slug")
    @classmethod
    def normalize_and_validate_slug(cls, value: str) -> str:
        return validate_slug(value)

    @field_validator("default_language")
    @classmethod
    def validate_default_language(cls, value: str) -> str:
        return validate_language(value)

    @field_validator("timezone")
    @classmethod
    def validate_bot_timezone(cls, value: str) -> str:
        return validate_timezone(value)


class BotUpdate(AISettingsValidation):
    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_id: UUID | None = None
    name: str | None = Field(default=None, min_length=1)
    slug: str | None = None
    description: str | None = None
    default_language: str | None = None
    timezone: str | None = None
    welcome_message: str | None = None
    away_message: str | None = None
    settings: dict[str, object] | None = None

    @field_validator("name")
    @classmethod
    def validate_optional_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        name = value.strip()
        if not name:
            raise ValueError("name cannot be empty")
        return name

    @field_validator("slug")
    @classmethod
    def normalize_optional_slug(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_slug(value)

    @field_validator("default_language")
    @classmethod
    def validate_optional_language(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_language(value)

    @field_validator("timezone")
    @classmethod
    def validate_optional_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_timezone(value)


class BotResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    bot: Bot


class BotListResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    bots: list[Bot]
    total: int
