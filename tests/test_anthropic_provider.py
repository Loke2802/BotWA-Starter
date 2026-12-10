import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from app.domain.generative_ai.contracts import AIModel, Discovery, ProviderError
from app.infrastructure.generative_ai.anthropic_provider import (
    AnthropicProvider,
    claude_schema,
)
from app.infrastructure.generative_ai.openai_provider import OpenAIProvider
from app.infrastructure.settings import Settings
from app.operations.ai_consumer import build_provider
from pydantic import SecretStr

KEY = "fake-anthropic-test-key"


def message(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": [
            {"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "text", "text": "{}"},
        ],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {
            "input_tokens": 10,
            "output_tokens": 20,
            "cache_creation_input_tokens": 5,
            "cache_read_input_tokens": 100,
        },
    }
    return body | overrides


def provider(
    handler: Callable[[httpx.Request], httpx.Response],
    key: str = KEY,
    model: str = "claude-haiku-5-5",
) -> AnthropicProvider:
    return AnthropicProvider(
        SecretStr(key), 2, 1000, httpx.MockTransport(handler), model=model
    )


async def test_strict_json_request_with_cache_and_low_effort() -> None:
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=message(model="claude-sonnet-5-5"))

    result = await provider(respond, model="claude-sonnet-5-5").generate(
        stage="discovery", context='{"a": 1}', schema=Discovery
    )
    assert result.data == "{}"
    # Cached prompt tokens are billed, so they count as input.
    assert result.usage.input_tokens == 115
    assert result.usage.output_tokens == 20
    assert result.usage.model == "claude-sonnet-5-5"

    request = seen[0]
    assert str(request.url) == "https://api.anthropic.com/v1/messages"
    assert request.headers["x-api-key"] == KEY
    assert request.headers["anthropic-version"] == "2026-10-21"
    assert request.headers["anthropic-beta"] == "server-side-fallback-2026-07-01"
    body = json.loads(request.content)
    assert body["model"] == "claude-sonnet-5-5"
    assert body["fallbacks"] == "default"
    assert body["max_tokens"] == 1000
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert body["output_config"]["effort"] == "low"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert body["messages"] == [
        {"role": "user", "content": 'Etapa: discovery\nDatos: {"a": 1}'}
    ]
    assert KEY not in request.content.decode()


@pytest.mark.parametrize(
    "stop_reason,code", [("refusal", "REFUSAL"), ("max_tokens", "INCOMPLETE")]
)
async def test_unfinished_answers_are_not_used(stop_reason: str, code: str) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=message(stop_reason=stop_reason))

    with pytest.raises(ProviderError) as failure:
        await provider(respond).generate(
            stage="discovery", context="{}", schema=Discovery
        )
    assert failure.value.code == code
    assert failure.value.retryable is False


async def test_two_text_blocks_are_invalid() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        text = {"type": "text", "text": "{}"}
        return httpx.Response(200, json=message(content=[text, text]))

    with pytest.raises(ProviderError, match="INVALID_OUTPUT"):
        await provider(respond).generate(
            stage="discovery", context="{}", schema=Discovery
        )


@pytest.mark.parametrize(
    "status,retryable",
    [(401, False), (403, False), (429, True), (500, True), (529, True)],
)
async def test_provider_errors_are_sanitized(status: int, retryable: bool) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status,
            json={"type": "error", "error": {"type": "x", "message": "private"}},
        )

    with pytest.raises(ProviderError) as failure:
        await provider(respond).generate(
            stage="discovery", context="{}", schema=Discovery
        )
    assert failure.value.code == f"HTTP_{status}"
    assert failure.value.retryable == retryable
    assert "private" not in str(failure.value) and KEY not in str(failure.value)


async def test_timeout_is_retryable() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(ProviderError) as failure:
        await provider(respond).generate(
            stage="discovery", context="{}", schema=Discovery
        )
    assert failure.value.code == "TIMEOUT" and failure.value.retryable


async def test_missing_key_never_makes_http_request() -> None:
    def forbidden(request: httpx.Request) -> httpx.Response:
        raise AssertionError("must not use HTTP")

    with pytest.raises(ProviderError, match="MISSING_PROVIDER_KEY"):
        await provider(forbidden, key="").generate(
            stage="discovery", context="{}", schema=Discovery
        )


def test_each_model_gets_its_own_provider_and_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BOTWA_AI_MODEL", "claude-haiku-5-5")
    monkeypatch.setenv("BOTWA_AI_OPENAI_API_KEY", "openai-key")
    monkeypatch.setenv("BOTWA_AI_ANTHROPIC_API_KEY", "anthropic-key")
    current = Settings(_env_file=None)
    assert current.ai_model == "claude-haiku-5-5"

    claude_models: tuple[AIModel, ...] = ("claude-haiku-5-5", "claude-sonnet-5-5")
    openai_models: tuple[AIModel, ...] = ("gpt-6-luna", "gpt-6.1-terra")
    for model in claude_models:
        claude = build_provider(current, model)
        assert isinstance(claude, AnthropicProvider) and claude.model == model
        assert claude.key.get_secret_value() == "anthropic-key"
    for model in openai_models:
        openai = build_provider(current, model)
        assert isinstance(openai, OpenAIProvider) and openai.model == model
        assert openai.key.get_secret_value() == "openai-key"


def walk(node: Any) -> list[dict[str, Any]]:
    if isinstance(node, dict):
        return [node, *(n for value in node.values() for n in walk(value))]
    if isinstance(node, list):
        return [n for value in node for n in walk(value)]
    return []


def test_schema_keeps_only_what_structured_outputs_accept() -> None:
    unsupported = {"minLength", "maxLength", "minimum", "maximum", "pattern"}
    unsupported |= {"default", "maxItems", "exclusiveMinimum", "exclusiveMaximum"}
    for node in walk(claude_schema(Discovery.model_json_schema())):
        assert not unsupported & set(node), node
        if node.get("type") == "object":
            assert node["additionalProperties"] is False


def test_unsupported_rules_move_into_the_description() -> None:
    schema = claude_schema(
        {
            "type": "object",
            "properties": {
                "name": {"type": "string", "maxLength": 40, "description": "Name"},
                "tags": {"type": "array", "items": {"type": "string"}, "minItems": 2},
            },
            "required": ["name"],
        }
    )
    assert schema["properties"]["name"] == {
        "type": "string",
        "description": "Name\n\n{maxLength: 40}",
    }
    assert schema["properties"]["tags"]["description"] == "{minItems: 2}"
    assert schema["required"] == ["name"] and schema["additionalProperties"] is False
