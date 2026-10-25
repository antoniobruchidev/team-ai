from __future__ import annotations

import asyncio
import json
from typing import Literal

from pydantic import BaseModel

from app.nodes.base import NodeError, NodeType, Port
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
        req = ProviderRequest(
            model=config.model,
            messages=messages,
            max_tokens=config.max_tokens,
            temperature=config.temperature,
            effort=config.effort,
            json_schema=config.json_schema if config.output_format == "json" else None,
        )

        provider = await ctx.provider(config.provider)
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
        out = {"text": done.text}
        if config.output_format == "json":
            try:
                out["json"] = json.loads(done.text)
            except ValueError as e:
                raise NodeError(f"model did not return valid JSON: {done.text[:200]}") from e
        return out
