from __future__ import annotations

from typing import AsyncIterator

import anthropic

from app.providers.base import Done, ProviderError, ProviderEvent, ProviderRequest, TextDelta, Usage

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicProvider:
    name = "anthropic"

    def __init__(
        self,
        api_key: str | None = None,
        client: anthropic.AsyncAnthropic | None = None,
        fallbacks: bool = True,
    ) -> None:
        self._client = client or anthropic.AsyncAnthropic(api_key=api_key)
        self._fallbacks = fallbacks

    def _kwargs(self, req: ProviderRequest) -> dict:
        # Never pass temperature/top_p/top_k/thinking: the API rejects sampling params and thinking is adaptive.
        system = "\n\n".join(m.content for m in req.messages if m.role == "system")
        output_config: dict = {"effort": req.effort or "medium"}
        if req.json_schema:
            output_config["format"] = {"type": "json_schema", "schema": req.json_schema}
        kwargs: dict = dict(
            model=req.model,
            max_tokens=req.max_tokens,
            messages=[{"role": m.role, "content": m.content} for m in req.messages if m.role != "system"],
            output_config=output_config,
        )
        if system:
            kwargs["system"] = system
        if self._fallbacks:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        return kwargs

    async def stream(self, req: ProviderRequest) -> AsyncIterator[ProviderEvent]:
        try:
            async with self._client.beta.messages.stream(**self._kwargs(req)) as stream:
                async for text in stream.text_stream:
                    yield TextDelta(text=text)
                final = await stream.get_final_message()
        except anthropic.APIStatusError as e:
            raise ProviderError(str(e), status=e.status_code) from e
        except anthropic.APIConnectionError as e:
            raise ProviderError(str(e), status=None) from e
        if final.stop_reason == "refusal":
            raise ProviderError(f"refused: {getattr(final.stop_details, 'category', None)}")
        yield Done(
            text="".join(b.text for b in final.content if b.type == "text"),
            usage=Usage(input_tokens=final.usage.input_tokens, output_tokens=final.usage.output_tokens),
            stop_reason=final.stop_reason,
            model=final.model,
        )
