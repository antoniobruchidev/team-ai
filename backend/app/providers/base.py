from __future__ import annotations

from typing import AsyncIterator, Literal, Protocol

from pydantic import BaseModel


class ToolSpec(BaseModel):
    name: str
    description: str
    input_schema: dict


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict


class Message(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str
    tool_calls: list[ToolCall] = []  # assistant turns that requested tools
    tool_call_id: str | None = None  # tool turns: the call this result answers
    is_error: bool = False  # tool turns: the call failed


class ProviderRequest(BaseModel):
    model: str
    messages: list[Message]
    max_tokens: int = 16000
    temperature: float | None = None
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    json_schema: dict | None = None
    tools: list[ToolSpec] | None = None
    # The provider's own tools, run on its side: Anthropic's web search. Every other provider ignores them.
    server_tools: list[Literal["web_search"]] = []


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    images: int = 0
    input_images: int = 0
    seconds: float = 0
    resolution: str | None = None
    reported_cost: float | None = None


class TextDelta(BaseModel):
    text: str


class Done(BaseModel):
    text: str
    usage: Usage
    stop_reason: str | None = None
    model: str
    tool_calls: list[ToolCall] = []  # non-empty: the model wants these run


ProviderEvent = TextDelta | Done


class ProviderError(Exception):
    """A provider call failed; `status` is the HTTP status when there was one."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class Provider(Protocol):
    name: str

    def stream(self, req: ProviderRequest) -> AsyncIterator[ProviderEvent]: ...
