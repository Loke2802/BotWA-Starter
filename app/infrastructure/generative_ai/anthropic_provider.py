import asyncio
from typing import Any

import httpx
from pydantic import BaseModel, SecretStr

from app.domain.generative_ai.contracts import Generation, ProviderError, Usage
from app.infrastructure.generative_ai.openai_provider import (
    INSTRUCTIONS,
    PROMPT_VERSION,
)
from app.infrastructure.generative_ai.response_prompts import PROMPTS

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2026-10-21"
# "default" lets the server pick a substitute model when one declines for policy
# reasons; models without a fallback configuration run alone (Haiku).
FALLBACK_BETA = "server-side-fallback-2026-07-01"
STRING_FORMATS = {
    "date-time",
    "time",
    "date",
    "duration",
    "email",
    "hostname",
    "uri",
    "ipv4",
    "ipv6",
    "uuid",
}
# Kept as-is; anything else (minLength, maximum, pattern...) is unsupported by
# structured outputs and moves into the description. Luri validates it anyway.
KEPT = {"type", "enum", "const", "description", "title", "$ref", "required"}


def claude_schema(node: dict[str, Any]) -> dict[str, Any]:
    """Pydantic JSON schema -> the subset Claude structured outputs accept."""
    result: dict[str, Any] = {key: node[key] for key in KEPT if key in node}
    extra = {
        key: value
        for key, value in node.items()
        if key not in KEPT
        and key not in {"default", "properties", "additionalProperties", "items"}
        and key not in {"$defs", "anyOf", "oneOf", "allOf", "format", "minItems"}
    }
    if "$defs" in node:
        result["$defs"] = {k: claude_schema(v) for k, v in node["$defs"].items()}
    for key in ("anyOf", "oneOf", "allOf"):
        if key in node:
            result["allOf" if key == "allOf" else "anyOf"] = [
                claude_schema(item) for item in node[key]
            ]
    if node.get("type") == "object":
        result["properties"] = {
            key: claude_schema(value)
            for key, value in node.get("properties", {}).items()
        }
        result["additionalProperties"] = False
    if "items" in node:
        result["items"] = claude_schema(node["items"])
    if node.get("minItems") in (0, 1):
        result["minItems"] = node["minItems"]
    elif "minItems" in node:
        extra["minItems"] = node["minItems"]
    if node.get("format") in STRING_FORMATS:
        result["format"] = node["format"]
    elif "format" in node:
        extra["format"] = node["format"]
    if extra:
        rules = ", ".join(f"{key}: {value}" for key, value in sorted(extra.items()))
        result["description"] = (
            f"{result['description']}\n\n{{{rules}}}"
            if "description" in result
            else f"{{{rules}}}"
        )
    return result


class AnthropicProvider:
    """Same contract as OpenAIProvider: one strict-JSON answer per stage."""

    def __init__(
        self,
        key: SecretStr,
        timeout: float,
        max_output_tokens: int,
        transport: httpx.AsyncBaseTransport | None = None,
        *,
        model: str,
    ) -> None:
        self.key, self.timeout, self.max_output_tokens = key, timeout, max_output_tokens
        self.transport, self.model = transport, model

    async def generate(
        self, *, stage: str, context: str, schema: type[BaseModel]
    ) -> Generation:
        if not self.key.get_secret_value():
            raise ProviderError("MISSING_PROVIDER_KEY")
        instructions = PROMPTS.get(stage, (PROMPT_VERSION, INSTRUCTIONS))[1]
        try:
            async with asyncio.timeout(self.timeout):
                async with httpx.AsyncClient(
                    timeout=self.timeout,
                    transport=self.transport,
                    follow_redirects=False,
                ) as client:
                    response = await client.post(
                        API_URL,
                        headers={
                            "x-api-key": self.key.get_secret_value(),
                            "anthropic-version": API_VERSION,
                            "anthropic-beta": FALLBACK_BETA,
                        },
                        json={
                            "model": self.model,
                            "max_tokens": self.max_output_tokens,
                            "fallbacks": "default",
                            "system": [
                                {
                                    "type": "text",
                                    "text": instructions,
                                    "cache_control": {"type": "ephemeral"},
                                }
                            ],
                            "messages": [
                                {
                                    "role": "user",
                                    "content": f"Etapa: {stage}\nDatos: {context}",
                                }
                            ],
                            "output_config": {
                                "effort": "low",
                                "format": {
                                    "type": "json_schema",
                                    "schema": claude_schema(schema.model_json_schema()),
                                },
                            },
                        },
                    )
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise ProviderError("TIMEOUT", True) from exc
        except httpx.HTTPError as exc:
            raise ProviderError("NETWORK", True) from exc
        if response.status_code != 200:
            code = response.status_code
            # 529 is Anthropic's "overloaded".
            raise ProviderError(f"HTTP_{code}", code == 429 or code >= 500)
        try:
            body = response.json()
            if body["stop_reason"] == "refusal":
                raise ProviderError("REFUSAL")
            if body["stop_reason"] != "end_turn":
                raise ProviderError("INCOMPLETE")
            texts = [
                block["text"] for block in body["content"] if block["type"] == "text"
            ]
            if len(texts) != 1 or len(texts[0]) > 32000:
                raise ProviderError("INVALID_OUTPUT")
            usage = body["usage"]
            return Generation(
                data=texts[0],
                usage=Usage(
                    # Cached prompt tokens are still billed: count them as input.
                    input_tokens=usage["input_tokens"]
                    + (usage.get("cache_creation_input_tokens") or 0)
                    + (usage.get("cache_read_input_tokens") or 0),
                    output_tokens=usage["output_tokens"],
                    model=body["model"],
                ),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError("INVALID_OUTPUT") from exc
