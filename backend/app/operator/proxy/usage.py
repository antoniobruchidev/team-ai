"""Token usage from provider responses, for the Operator key proxy: non-streamed bodies and SSE."""

import json
from dataclasses import dataclass


@dataclass
class Usage:
    input_tokens: int
    output_tokens: int
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0


def _fmt(kind: str, path: str) -> str:
    p = path.split("?", 1)[0].strip("/")
    if kind == "anthropic":
        return "anthropic"
    if p.endswith("responses"):
        return "responses"
    return "chat"


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _int(v) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def _cached(details) -> int:
    return _int(details.get("cached_tokens")) if isinstance(details, dict) else 0


def _from_usage(fmt: str, u) -> Usage | None:
    if not isinstance(u, dict):
        return None
    keys = {"anthropic": ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens",
                          "output_tokens"),
            "chat": ("prompt_tokens", "completion_tokens"),
            "responses": ("input_tokens", "output_tokens")}[fmt]
    if not any(_is_int(u.get(k)) for k in keys):
        return None  # no numbers: not usage, so the caller falls back to its estimate
    if fmt == "anthropic":
        return Usage(_int(u.get("input_tokens")), _int(u.get("output_tokens")),
                     _int(u.get("cache_creation_input_tokens")), _int(u.get("cache_read_input_tokens")))
    if fmt == "chat":
        cached = _cached(u.get("prompt_tokens_details"))
        return Usage(max(_int(u.get("prompt_tokens")) - cached, 0), _int(u.get("completion_tokens")), 0, cached)
    cached = _cached(u.get("input_tokens_details"))
    return Usage(max(_int(u.get("input_tokens")) - cached, 0), _int(u.get("output_tokens")), 0, cached)


def usage_from_body(kind: str, path: str, body: bytes) -> Usage | None:
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    fmt = _fmt(kind, path)
    return _from_usage(fmt, data.get("usage"))


class StreamUsage:
    def __init__(self, kind: str, path: str, strip_usage_chunk: bool = False):
        self._fmt = _fmt(kind, path)
        self._strip = strip_usage_chunk and self._fmt == "chat"
        self._buf = b""
        self._in = 0
        self._out = 0
        self._cw = 0
        self._cr = 0
        self._seen = False

    def feed(self, chunk: bytes) -> bytes:
        self._buf += chunk
        out = b""
        while True:
            # an SSE event ends at a blank line (LF or CRLF)
            cuts = [(i, n) for sep, n in ((b"\n\n", 2), (b"\r\n\r\n", 4))
                    if (i := self._buf.find(sep)) >= 0]
            if not cuts:
                break
            i, n = min(cuts)
            event, self._buf = self._buf[:i + n], self._buf[i + n:]
            if self._strip and self._read(event):
                continue
            if self._strip:
                out += event
            else:
                self._read(event)
        # Without stripping the bytes go straight through; only the parse buffer waits for the
        # rest of an event. With stripping, a partial event waits (it may be the chunk to drop).
        return out if self._strip else chunk

    def flush(self) -> bytes:
        """The unfinished tail held back while stripping; call once when the stream ends."""
        rest, self._buf = (self._buf, b"") if self._strip else (b"", b"")
        return rest

    def _read(self, event: bytes) -> bool:
        """Record usage from one event. True when the event is to be dropped."""
        data = b"\n".join(line[5:].strip() for line in event.splitlines() if line.startswith(b"data:"))
        if not data or data == b"[DONE]":
            return False
        try:
            obj = json.loads(data)
        except (ValueError, UnicodeDecodeError):
            return False
        if not isinstance(obj, dict):
            return False
        if self._fmt == "anthropic":
            t = obj.get("type")
            if t == "message_start":
                u = _from_usage("anthropic", (obj.get("message") or {}).get("usage"))
                if u:
                    self._in, self._seen = u.input_tokens, True
                    self._out = u.output_tokens
                    self._cw, self._cr = u.cache_write_tokens, u.cache_read_tokens
            elif t == "message_delta":
                u = obj.get("usage")
                if isinstance(u, dict) and _is_int(u.get("output_tokens")):
                    self._out, self._seen = _int(u["output_tokens"]), True
        elif self._fmt == "chat":
            u = _from_usage("chat", obj.get("usage"))
            if u:
                self._in, self._out, self._seen = u.input_tokens, u.output_tokens, True
                self._cw, self._cr = u.cache_write_tokens, u.cache_read_tokens
                return self._strip and obj.get("choices") == []
        elif obj.get("type") in ("response.completed", "response.incomplete", "response.failed"):
            u = _from_usage("responses", (obj.get("response") or {}).get("usage"))
            if u:
                self._in, self._out, self._seen = u.input_tokens, u.output_tokens, True
                self._cw, self._cr = u.cache_write_tokens, u.cache_read_tokens
        return False

    def result(self) -> Usage | None:
        return Usage(self._in, self._out, self._cw, self._cr) if self._seen else None


def cost(usage: Usage, grant) -> float:
    w = grant.input_per_m if grant.cache_write_per_m is None else grant.cache_write_per_m
    r = grant.input_per_m if grant.cache_read_per_m is None else grant.cache_read_per_m
    return (usage.input_tokens * grant.input_per_m + usage.output_tokens * grant.output_per_m
            + usage.cache_write_tokens * w + usage.cache_read_tokens * r) / 1_000_000
