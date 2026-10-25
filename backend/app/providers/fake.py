from __future__ import annotations

from typing import AsyncIterator, Callable

from app.providers.base import Done, ProviderEvent, ProviderRequest, TextDelta, Usage


class FakeProvider:
    name = "fake"

    def __init__(self, reply: str | Callable[[ProviderRequest], str] | None = None) -> None:
        self._reply = reply

    def _text(self, req: ProviderRequest) -> str:
        if callable(self._reply):
            return self._reply(req)
        if self._reply is not None:
            return self._reply
        return next((m.content for m in reversed(req.messages) if m.role == "user"), "")

    async def stream(self, req: ProviderRequest) -> AsyncIterator[ProviderEvent]:
        text = self._text(req)
        size = -(-len(text) // 3)  # ceil
        for i in range(3):
            yield TextDelta(text=text[i * size:(i + 1) * size])
        yield Done(text=text, usage=Usage(input_tokens=10, output_tokens=5), stop_reason="end_turn", model=req.model)
