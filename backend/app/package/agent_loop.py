"""A model with tools, in a loop: how a package's agents work with no Operator. The shape of the
`llm_call` node's tool loop: it keys on the calls themselves, and a call that fails goes back to the
model as an `is_error` tool message it can act on."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterable

from app.nodes.base import cut_text
from app.providers.base import Done, Message, Provider, ProviderError, ProviderRequest, ToolSpec

log = logging.getLogger(__name__)

RETRIES = 2  # a transient provider error (no status, or 5xx) is retried this many times per turn
MAX_CALLS = 20  # tool calls run in one turn; the rest get an error
TOO_MANY = "error: too many tool calls in one turn"


class AgentDone(Exception):
    """Raised by a tool to end the loop: run_agent returns `value`."""

    def __init__(self, value: Any = None) -> None:
        super().__init__("the agent is done")
        self.value = value


class ToolFailed(Exception):
    """A tool call that could not be done; the reason goes back to the model."""


@dataclass(frozen=True)
class AgentTool:
    spec: ToolSpec
    call: Callable[[dict], Awaitable[str]]


async def _turn(provider: Provider, req: ProviderRequest) -> Done:
    attempt = 0
    while True:
        try:
            done = None
            async for event in provider.stream(req):
                if isinstance(event, Done):
                    done = event
            if done is None:
                raise ProviderError("provider stream ended without completion")
            return done
        except ProviderError as err:
            if (err.status is not None and err.status < 500) or attempt >= RETRIES:
                raise
            attempt += 1
            log.warning("provider error (%s); retry %d/%d", err, attempt, RETRIES)
            await asyncio.sleep(attempt)


async def _run_tool(tools: dict[str, AgentTool], name: str, arguments: dict) -> tuple[str, bool]:
    tool = tools.get(name)
    if tool is None:
        return f"error: there is no tool named {name}", True
    try:
        return cut_text(await tool.call(arguments)), False
    except AgentDone:
        raise
    except (ToolFailed, ValueError, OSError, TypeError, KeyError) as exc:
        return cut_text(f"error: {exc}"), True


async def run_agent(provider: Provider, model: str, system: str, prompt: str, tools: list[AgentTool], *,
                    max_rounds: int, max_tokens: int, server_tools: Iterable[str] = ()) -> Any:
    """The model's final text; the value a tool ended the loop with (AgentDone); or None when
    `max_rounds` model turns went by and it still wanted tools. ProviderError when the provider fails."""
    by_name = {t.spec.name: t for t in tools}
    messages = [Message(role="system", content=system)] if system else []
    messages.append(Message(role="user", content=prompt))
    req = ProviderRequest(model=model, messages=messages, max_tokens=max_tokens,
                          tools=[t.spec for t in tools] or None, server_tools=list(server_tools))
    for _ in range(max_rounds):
        done = await _turn(provider, req)
        if not done.tool_calls:  # keyed on the calls, never on stop_reason (providers word it differently)
            return done.text
        messages.append(Message(role="assistant", content=done.text, tool_calls=done.tool_calls))
        for i, call in enumerate(done.tool_calls):
            if i >= MAX_CALLS:
                content, failed = TOO_MANY, True
            else:
                try:
                    content, failed = await _run_tool(by_name, call.name, call.arguments)
                except AgentDone as finished:
                    return finished.value
            messages.append(Message(role="tool", content=content, tool_call_id=call.id, is_error=failed))
        req = req.model_copy(update={"messages": list(messages)})
    return None
