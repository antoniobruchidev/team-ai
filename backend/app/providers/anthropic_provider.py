from __future__ import annotations

from typing import AsyncIterator

import anthropic

from app.providers.base import Done, ProviderError, ProviderEvent, ProviderRequest, TextDelta, ToolCall, Usage

FALLBACK_BETA = "server-side-fallback-2026-07-01"
SERVER_TOOLS = {"web_search": {"type": "web_search_20260209", "name": "web_search", "max_uses": 5}}
# A turn the API paused in its own server-tool loop is sent back as it stands, at most this many times.
MAX_CONTINUATIONS = 5


def _messages(req: ProviderRequest) -> list[dict]:
    out: list[dict] = []
    for m in req.messages:
        if m.role == "system":
            continue
        if m.role == "tool":
            block = {"type": "tool_result", "tool_use_id": m.tool_call_id, "content": m.content}
            if m.is_error:
                block["is_error"] = True
            # Parallel tool results go back together in one user turn.
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list) \
                    and out[-1]["content"][0]["type"] == "tool_result":
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
        elif m.role == "assistant" and m.tool_calls:
            blocks: list[dict] = [{"type": "text", "text": m.content}] if m.content else []
            blocks += [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments} for c in m.tool_calls]
            out.append({"role": "assistant", "content": blocks})
        else:
            out.append({"role": m.role, "content": m.content})
    return out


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
            messages=_messages(req),
            output_config=output_config,
        )
        tools = [{"name": t.name, "description": t.description, "input_schema": t.input_schema}
                 for t in req.tools or []]
        tools += [SERVER_TOOLS[name] for name in dict.fromkeys(req.server_tools)]
        if tools:
            kwargs["tools"] = tools
        if system:
            kwargs["system"] = system
        if self._fallbacks:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        return kwargs

    async def stream(self, req: ProviderRequest) -> AsyncIterator[ProviderEvent]:
        kwargs = self._kwargs(req)
        content: list = []  # the blocks of every paused turn, then of the last one
        usage = Usage()
        for continuation in range(MAX_CONTINUATIONS + 1):
            try:
                async with self._client.beta.messages.stream(**kwargs) as stream:
                    async for text in stream.text_stream:
                        yield TextDelta(text=text)
                    final = await stream.get_final_message()
            except anthropic.APIStatusError as e:
                raise ProviderError(str(e), status=e.status_code) from e
            except anthropic.APIConnectionError as e:
                raise ProviderError(str(e), status=None) from e
            except ValueError as e:  # the SDK could not parse a tool call's streamed input_json
                raise ProviderError(f"malformed tool call input: {e}") from e
            if final.stop_reason == "refusal":
                raise ProviderError(f"refused: {getattr(final.stop_details, 'category', None)}")
            content += final.content
            usage = Usage(
                input_tokens=usage.input_tokens + final.usage.input_tokens,
                output_tokens=usage.output_tokens + final.usage.output_tokens,
                cache_write_tokens=usage.cache_write_tokens
                + (getattr(final.usage, "cache_creation_input_tokens", None) or 0),
                cache_read_tokens=usage.cache_read_tokens + (getattr(final.usage, "cache_read_input_tokens", None) or 0),
            )
            if final.stop_reason != "pause_turn" or continuation == MAX_CONTINUATIONS:
                break
            # A server tool's loop paused: the paused turn goes back as it is, and the API resumes it.
            kwargs = {**kwargs, "messages": [*kwargs["messages"], {"role": "assistant", "content": final.content}]}
        yield Done(
            text="".join(b.text for b in content if b.type == "text"),
            usage=usage,
            stop_reason=final.stop_reason,
            model=final.model,
            tool_calls=[
                ToolCall(id=b.id, name=b.name, arguments=b.input) for b in content if b.type == "tool_use"
            ],
        )
