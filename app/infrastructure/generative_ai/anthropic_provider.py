import asyncio

import anthropic
import httpx2
from pydantic import BaseModel, SecretStr

from app.domain.generative_ai.contracts import Generation, ProviderError, Usage
from app.infrastructure.generative_ai.openai_provider import (
    INSTRUCTIONS,
    PROMPT_VERSION,
)
from app.infrastructure.generative_ai.response_prompts import PROMPTS

# "default" lets the server pick a substitute model when one declines for policy
# reasons; models without a fallback configuration run alone (Haiku).
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicProvider:
    """Same contract as OpenAIProvider: one strict-JSON answer per stage."""

    def __init__(
        self,
        key: SecretStr,
        timeout: float,
        max_output_tokens: int,
        http_client: httpx2.AsyncClient | None = None,
        *,
        model: str,
    ) -> None:
        self.key, self.timeout, self.max_output_tokens = key, timeout, max_output_tokens
        self.http_client, self.model = http_client, model

    async def generate(
        self, *, stage: str, context: str, schema: type[BaseModel]
    ) -> Generation:
        if not self.key.get_secret_value():
            raise ProviderError("MISSING_PROVIDER_KEY")
        instructions = PROMPTS.get(stage, (PROMPT_VERSION, INSTRUCTIONS))[1]
        try:
            async with asyncio.timeout(self.timeout):
                # Retries stay with the AI job (ai_max_attempts), as with OpenAI.
                async with anthropic.AsyncAnthropic(
                    api_key=self.key.get_secret_value(),
                    timeout=self.timeout,
                    max_retries=0,
                    http_client=self.http_client,
                ) as client:
                    message = await client.beta.messages.create(
                        model=self.model,
                        max_tokens=self.max_output_tokens,
                        betas=[FALLBACK_BETA],
                        fallbacks="default",
                        system=[
                            {
                                "type": "text",
                                "text": instructions,
                                "cache_control": {"type": "ephemeral"},
                            }
                        ],
                        messages=[
                            {
                                "role": "user",
                                "content": f"Etapa: {stage}\nDatos: {context}",
                            }
                        ],
                        output_config={
                            "effort": "low",
                            "format": {
                                "type": "json_schema",
                                "schema": anthropic.transform_schema(schema),
                            },
                        },
                    )
        except (TimeoutError, anthropic.APITimeoutError) as exc:
            raise ProviderError("TIMEOUT", True) from exc
        except anthropic.APIConnectionError as exc:
            raise ProviderError("NETWORK", True) from exc
        except anthropic.APIStatusError as exc:
            code = exc.status_code
            raise ProviderError(f"HTTP_{code}", code == 429 or code >= 500) from None
        if message.stop_reason == "refusal":
            raise ProviderError("REFUSAL")
        if message.stop_reason != "end_turn":
            raise ProviderError("INCOMPLETE")
        texts = [block.text for block in message.content if block.type == "text"]
        if len(texts) != 1 or len(texts[0]) > 32000:
            raise ProviderError("INVALID_OUTPUT")
        usage = message.usage
        return Generation(
            data=texts[0],
            usage=Usage(
                # Cached prompt tokens still count toward credits and cost.
                input_tokens=usage.input_tokens
                + (usage.cache_creation_input_tokens or 0)
                + (usage.cache_read_input_tokens or 0),
                output_tokens=usage.output_tokens,
                model=message.model,
            ),
        )
