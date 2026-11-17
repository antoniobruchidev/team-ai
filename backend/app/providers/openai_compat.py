from __future__ import annotations

import json
import uuid
from typing import AsyncIterator

import httpx

from app.providers.base import (
    Done,
    Message,
    ProviderError,
    ProviderEvent,
    ProviderRequest,
    TextDelta,
    ToolCall,
    Usage,
)


def _message(m: Message) -> dict:
    if m.role == "assistant" and m.tool_calls:
        return {
            "role": "assistant",
            "content": m.content or None,
            "tool_calls": [
                {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": json.dumps(c.arguments)}}
                for c in m.tool_calls
            ],
        }
    if m.role == "tool":
        return {"role": "tool", "tool_call_id": m.tool_call_id, "content": m.content}
    return {"role": m.role, "content": m.content}


class OpenAICompatProvider:
    def __init__(self, name: str, base_url: str, api_key: str | None, http: httpx.AsyncClient | None = None) -> None:
        self.name = name
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._api_key = api_key
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(600, connect=30))

    def _body(self, req: ProviderRequest) -> dict:
        body: dict = {
            "model": req.model,
            "messages": [_message(m) for m in req.messages],
            "stream": True,
            "stream_options": {"include_usage": True},
            "max_tokens": req.max_tokens,
        }
        if req.temperature is not None:
            body["temperature"] = req.temperature
        if req.json_schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "out", "schema": req.json_schema}}
        if req.tools:
            body["tools"] = [
                {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.input_schema}}
                for t in req.tools
            ]
        return body

    async def stream(self, req: ProviderRequest) -> AsyncIterator[ProviderEvent]:
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        parts: list[str] = []
        usage = Usage()
        stop_reason: str | None = None
        pending: dict[int, dict] = {}  # tool calls by stream index: id, name, argument chunks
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
                        u = chunk["usage"]
                        details = u.get("prompt_tokens_details")
                        cached = (details.get("cached_tokens") if isinstance(details, dict) else 0) or 0
                        usage = Usage(
                            input_tokens=(u.get("prompt_tokens") or 0) - cached,
                            output_tokens=u.get("completion_tokens") or 0,
                            cache_read_tokens=cached,
                        )
                    for choice in chunk.get("choices") or []:
                        if choice.get("index", 0) != 0:
                            continue
                        delta = choice.get("delta") or {}
                        for tc in delta.get("tool_calls") or []:
                            slot = pending.setdefault(tc.get("index", 0), {"id": "", "name": "", "args": []})
                            slot["id"] = tc.get("id") or slot["id"]
                            fn = tc.get("function") or {}
                            slot["name"] = fn.get("name") or slot["name"]
                            if fn.get("arguments"):
                                slot["args"].append(fn["arguments"])
                        content = delta.get("content")
                        if content:
                            parts.append(content)
                            yield TextDelta(text=content)
                        if choice.get("finish_reason"):
                            stop_reason = choice["finish_reason"]
        except httpx.TransportError as e:
            raise ProviderError(str(e), status=None) from e
        calls: list[ToolCall] = []
        for index in sorted(pending):
            slot = pending[index]
            if not slot["name"]:
                raise ProviderError(f"tool call {index} has no name")
            if not slot["id"]:
                slot["id"] = f"call_{index}_{uuid.uuid4().hex[:8]}"
            raw = "".join(slot["args"]).strip()
            try:
                args = json.loads(raw) if raw else {}
            except ValueError:
                raise ProviderError(f"malformed tool call arguments for {slot['name']}: {raw[:200]}") from None
            if not isinstance(args, dict):
                raise ProviderError(f"tool call arguments for {slot['name']} are not an object")
            calls.append(ToolCall(id=slot["id"], name=slot["name"], arguments=args))
        yield Done(text="".join(parts), usage=usage, stop_reason=stop_reason, model=req.model, tool_calls=calls)
