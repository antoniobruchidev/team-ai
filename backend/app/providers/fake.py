from __future__ import annotations

import asyncio
from typing import AsyncIterator, Callable

from app.providers.base import Done, ProviderError, ProviderEvent, ProviderRequest, TextDelta, Usage


# A fake model that streams slowly, so a run is long enough to watch and to stop by hand.
SLOW_MODEL = "fake-slow"
CHUNK_DELAY_S = 0.5


class FakeProvider:
    name = "fake"

    def __init__(
        self, reply: str | Callable[[ProviderRequest], str] | None = None, script: list[Done] | None = None
    ) -> None:
        self._reply = reply
        self._script = list(script) if script is not None else None

    def _text(self, req: ProviderRequest) -> str:
        if callable(self._reply):
            return self._reply(req)
        if self._reply is not None:
            return self._reply
        return next((m.content for m in reversed(req.messages) if m.role == "user"), "")

    async def stream(self, req: ProviderRequest) -> AsyncIterator[ProviderEvent]:
        scripted: Done | None = None
        if self._script is not None:
            if not self._script:
                raise ProviderError("fake script exhausted")
            scripted = self._script.pop(0)
        text = scripted.text if scripted else self._text(req)
        size = -(-len(text) // 3)  # ceil
        for i in range(3):
            if req.model == SLOW_MODEL:
                await asyncio.sleep(CHUNK_DELAY_S)
            yield TextDelta(text=text[i * size:(i + 1) * size])
        if scripted:
            yield scripted
            return
        yield Done(text=text, usage=Usage(input_tokens=10, output_tokens=5), stop_reason="end_turn", model=req.model)
