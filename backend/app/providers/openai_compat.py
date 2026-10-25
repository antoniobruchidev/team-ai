from __future__ import annotations

import json
from typing import AsyncIterator

import httpx

from app.providers.base import Done, ProviderError, ProviderEvent, ProviderRequest, TextDelta, Usage


class OpenAICompatProvider:
    def __init__(self, name: str, base_url: str, api_key: str | None, http: httpx.AsyncClient | None = None) -> None:
        self.name = name
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._api_key = api_key
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(600, connect=30))

    def _body(self, req: ProviderRequest) -> dict:
        body: dict = {
            "model": req.model,
            "messages": [m.model_dump() for m in req.messages],
            "stream": True,
            "stream_options": {"include_usage": True},
            "max_tokens": req.max_tokens,
        }
        if req.temperature is not None:
            body["temperature"] = req.temperature
        if req.json_schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "out", "schema": req.json_schema}}
        return body

    async def stream(self, req: ProviderRequest) -> AsyncIterator[ProviderEvent]:
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        parts: list[str] = []
        usage = Usage()
        stop_reason: str | None = None
        try:
            async with self._http.stream("POST", self._url, json=self._body(req), headers=headers) as resp:
                if resp.status_code >= 300:
                    body = (await resp.aread()).decode(errors="replace")
                    raise ProviderError(body, status=resp.status_code)
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[len("data:"):].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        raise ProviderError(f"malformed stream chunk: {data[:200]}", status=None) from None
                    if not isinstance(chunk, dict):
                        raise ProviderError(f"malformed stream chunk: {data[:200]}", status=None)
                    if chunk.get("error"):
                        err = chunk["error"]
                        msg = err.get("message") if isinstance(err, dict) else None
                        raise ProviderError(str(msg or err), status=None)
                    if chunk.get("usage"):
                        usage = Usage(
                            input_tokens=chunk["usage"].get("prompt_tokens") or 0,
                            output_tokens=chunk["usage"].get("completion_tokens") or 0,
                        )
                    for choice in chunk.get("choices") or []:
                        if choice.get("index", 0) != 0:
                            continue
                        content = (choice.get("delta") or {}).get("content")
                        if content:
                            parts.append(content)
                            yield TextDelta(text=content)
                        if choice.get("finish_reason"):
                            stop_reason = choice["finish_reason"]
        except httpx.TransportError as e:
            raise ProviderError(str(e), status=None) from e
        yield Done(text="".join(parts), usage=usage, stop_reason=stop_reason, model=req.model)
