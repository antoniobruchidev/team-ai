from __future__ import annotations

import asyncio
import json
from typing import Literal

from pydantic import BaseModel

from app.nodes.base import NodeError, NodeType, Port, ToolRefused, tool_error
from app.providers.base import Done, Message, ProviderError, ProviderRequest, TextDelta
from app.templating import render


class LlmCallConfig(BaseModel):
    provider: str = "anthropic"
    model: str = "claude-opus-5-5"
    system: str = ""
    prompt: str = "{{input}}"
    inputs: list[str] = ["input"]
    output_format: Literal["text", "json"] = "text"
    json_schema: dict | None = None
    max_tokens: int = 16000
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    temperature: float = 0.7
    include_goal: bool = True
    retries: int = 2
    max_tool_rounds: int = 8


TOOL_RESULT_MAX = 20000  # characters of a tool's outputs the model reads


def _tool_text(outputs: dict) -> str:
    text = json.dumps(outputs, default=str)
    if len(text) <= TOOL_RESULT_MAX:
        return text
    return f"{text[:TOOL_RESULT_MAX]}\n[cut: {len(text) - TOOL_RESULT_MAX} more characters]"


def _goal_block(goal: dict) -> str:
    lines = [f"Goal: {goal.get('objective', '')}"]
    criteria = goal.get("criteria") or []
    if criteria:
        lines.append("Success criteria:")
        lines.extend(f"- {c}" for c in criteria)
    if goal.get("context"):
        lines.append(goal["context"])
    return "\n".join(lines)


class LlmCall(NodeType):
    family = "inference"
    name = "llm_call"
    title = "LLM call"
    description = "Calls a language model with a templated prompt, streaming the reply"
    Config = LlmCallConfig
    accepts_tools = True
    ui = {
        "color": "#c58cff",
        "widgets": {"system": "prompt", "prompt": "prompt", "json_schema": "code:json", "model": "model"},
    }

    def ports(self, config):
        config = config or LlmCallConfig()
        outputs = [Port("text", "text")]
        if config.output_format == "json":
            outputs.append(Port("json", "json"))
        return [Port(n, "any") for n in config.inputs], outputs

    async def _call(self, ctx, provider, req: ProviderRequest) -> Done:
        done = None
        async for ev in provider.stream(req):
            if isinstance(ev, TextDelta):
                ctx.chunk(ev.text)
            elif isinstance(ev, Done):
                done = ev
        if done is None:
            raise NodeError("provider stream ended without completion")
        return done

    async def _complete(self, ctx, provider, req: ProviderRequest, config) -> Done:
        """One model turn, retried on transient provider errors; records its usage."""
        attempt = 0
        while True:
            if attempt:
                ctx.reset_chunks()
            try:
                done = await self._call(ctx, provider, req)
                break
            except ProviderError as err:
                retryable = err.status is None or err.status >= 500
                if not retryable or attempt >= config.retries:
                    raise NodeError(f"{config.provider}/{config.model}: {err}") from err
                attempt += 1
                ctx.log(f"provider error ({err}); retry {attempt}/{config.retries}", level="warning")
                await asyncio.sleep(attempt)
        ctx.usage(done.usage.input_tokens, done.usage.output_tokens, done.model)
        return done

    async def run(self, ctx, inputs, config):
        variables = {k: ("" if v is None else v) for k, v in inputs.items()}
        variables["goal"] = ctx.goal
        parts = []
        if config.include_goal and ctx.goal:
            parts.append(_goal_block(ctx.goal))
        system = render(config.system, variables)
        if system:
            parts.append(system)
        system = "\n\n".join(parts)
        user = render(config.prompt, variables)

        messages = [Message(role="system", content=system)] if system else []
        messages.append(Message(role="user", content=user))
        tools = ctx.tools() if hasattr(ctx, "tools") else []  # bare test contexts offer none
        req = ProviderRequest(
            model=config.model,
            messages=messages,
            max_tokens=config.max_tokens,
            temperature=config.temperature,
            effort=config.effort,
            json_schema=config.json_schema if config.output_format == "json" else None,
            tools=tools or None,
        )

        provider = await ctx.provider(config.provider)
        done = await self._complete(ctx, provider, req, config)
        rounds = 0
        # Keyed on the calls themselves, never on stop_reason (providers word it differently).
        while done.tool_calls:
            if rounds >= config.max_tool_rounds:
                raise NodeError(f"tool rounds exhausted ({config.max_tool_rounds})")
            rounds += 1
            messages.append(Message(role="assistant", content=done.text, tool_calls=done.tool_calls))
            for call in done.tool_calls:
                try:
                    content, failed = _tool_text(await ctx.call_tool(call.name, call.arguments)), False
                except (ToolRefused, NodeError) as exc:
                    content, failed = tool_error(exc), True
                messages.append(Message(role="tool", content=content, tool_call_id=call.id, is_error=failed))
            req = req.model_copy(update={"messages": list(messages)})
            ctx.reset_chunks()  # the stream shows the answer being written, not the turns before it
            done = await self._complete(ctx, provider, req, config)

        out = {"text": done.text}
        if config.output_format == "json":
            try:
                out["json"] = json.loads(done.text)
            except ValueError as e:
                raise NodeError(f"model did not return valid JSON: {done.text[:200]}") from e
        return out
