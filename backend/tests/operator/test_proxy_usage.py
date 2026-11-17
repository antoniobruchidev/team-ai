from pathlib import Path

import pytest

from app.operator.proxy.grants import Grant
from app.operator.proxy.usage import StreamUsage, Usage, cost, usage_from_body

G = dict(slug="wf", provider="p", kind="anthropic", upstream="https://u", model="m",
         input_per_m=2.0, output_per_m=10.0, cap_usd=None)
FX = Path(__file__).parent / "fixtures" / "proxy"

CASES = [
    ("anthropic", "messages?beta=true", "anthropic_messages", Usage(11, 7, 3, 5)),
    ("openai_compat", "chat/completions", "openai_chat", Usage(21, 9)),
    ("openai_compat", "responses", "openai_responses", Usage(31, 13)),
]


def run(kind, path, data, size, strip=False):
    s = StreamUsage(kind, path, strip_usage_chunk=strip)
    out = b"".join(s.feed(data[i:i + size]) for i in range(0, len(data), size)) + s.flush()
    return s, out


@pytest.mark.parametrize("kind,path,name,want", CASES)
def test_body_usage(kind, path, name, want):
    assert usage_from_body(kind, path, (FX / f"{name}.json").read_bytes()) == want


@pytest.mark.parametrize("kind,path,name,want", CASES)
@pytest.mark.parametrize("size", [7, 1000000])
def test_stream_usage_and_passthrough(kind, path, name, want, size):
    data = (FX / f"{name}.sse").read_bytes()
    s, out = run(kind, path, data, size)
    assert s.result() == want
    assert out == data


def test_responses_stream_usage():
    s, _ = run("openai_compat", "responses", (FX / "openai_responses.sse").read_bytes(), 7)
    assert s.result() == Usage(31, 13)


def test_strip_usage_chunk():
    data = (FX / "openai_chat.sse").read_bytes()
    for size in (7, 1000000):
        s, out = run("openai_compat", "chat/completions", data, size, strip=True)
        assert s.result() == Usage(21, 9)
        assert b'"choices":[]' not in out and b"prompt_tokens" not in out
        dropped = [e for e in data.split(b"\n\n") if b'"choices":[]' in e][0] + b"\n\n"
        assert out == data.replace(dropped, b"")


def test_strip_only_applies_to_chat():
    data = (FX / "openai_responses.sse").read_bytes()
    _, out = run("openai_compat", "responses", data, 7, strip=True)
    assert out == data


def test_no_usage_is_none():
    assert usage_from_body("anthropic", "messages", b'{"content": []}') is None
    assert usage_from_body("openai_compat", "chat/completions", b"not json") is None
    s, _ = run("openai_compat", "chat/completions", b'data: {"choices":[{"delta":{}}]}\n\ndata: [DONE]\n\n', 7)
    assert s.result() is None


def test_cost():
    assert cost(Usage(1_000_000, 500_000), Grant(**{**G, 'input_per_m': 3.0, 'output_per_m': 15.0})) == pytest.approx(10.5)


EMPTY_BODIES = [
    ("anthropic", "messages", b'{"usage": {}}'),
    ("anthropic", "messages", b'{"usage": {"input_tokens": null, "output_tokens": null}}'),
    ("openai_compat", "chat/completions", b'{"usage": {}}'),
    ("openai_compat", "chat/completions", b'{"usage": {"prompt_tokens": null}}'),
    ("openai_compat", "responses", b'{"usage": {}}'),
    ("openai_compat", "responses", b'{"usage": {"input_tokens": null}}'),
]


@pytest.mark.parametrize("kind,path,body", EMPTY_BODIES)
def test_numberless_usage_body_is_none(kind, path, body):
    assert usage_from_body(kind, path, body) is None


EMPTY_STREAMS = [
    ("anthropic", "messages", b'data: {"type":"message_start","message":{"usage":{}}}\n\n'
                              b'data: {"type":"message_delta","usage":{"output_tokens":null}}\n\n'),
    ("openai_compat", "chat/completions", b'data: {"choices":[],"usage":{}}\n\n'
                                          b'data: {"choices":[],"usage":{"prompt_tokens":null}}\n\n'),
    ("openai_compat", "responses", b'data: {"type":"response.completed","response":{"usage":{}}}\n\n'),
]


@pytest.mark.parametrize("kind,path,data", EMPTY_STREAMS)
def test_numberless_usage_stream_is_none(kind, path, data):
    s, _ = run(kind, path, data, 7)
    assert s.result() is None


@pytest.mark.parametrize("end", ["incomplete", "failed"])
def test_responses_stream_counts_incomplete_and_failed(end):
    data = (FX / "openai_responses.sse").read_bytes().replace(b"response.completed", f"response.{end}".encode())
    s, out = run("openai_compat", "responses", data, 7)
    assert s.result() == Usage(31, 13)
    assert out == data


def test_responses_usage_only_from_terminal_events():
    data = (b'data: {"type":"response.created","response":{"usage":{"input_tokens":0,"output_tokens":0}}}\n\n'
            b'data: {"type":"response.output_text.delta","delta":"x"}\n\n')
    s, _ = run("openai_compat", "responses", data, 7)
    assert s.result() is None


def test_anthropic_cache_counts_split():
    body = (b'{"usage":{"input_tokens":10,"cache_creation_input_tokens":20,'
            b'"cache_read_input_tokens":30,"output_tokens":5}}')
    u = usage_from_body("anthropic", "messages", body)
    assert (u.input_tokens, u.output_tokens, u.cache_write_tokens, u.cache_read_tokens) == (10, 5, 20, 30)


def test_anthropic_stream_cache_counts_split():
    ev = (b'event: message_start\ndata: {"type":"message_start","message":{"usage":{"input_tokens":10,'
          b'"cache_creation_input_tokens":20,"cache_read_input_tokens":30,"output_tokens":1}}}\n\n'
          b'event: message_delta\ndata: {"type":"message_delta","usage":{"output_tokens":5}}\n\n')
    s, _ = run("anthropic", "messages", ev, 1000)
    u = s.result()
    assert (u.input_tokens, u.output_tokens, u.cache_write_tokens, u.cache_read_tokens) == (10, 5, 20, 30)


def test_chat_cached_tokens():
    body = (b'{"usage":{"prompt_tokens":100,"completion_tokens":5,'
            b'"prompt_tokens_details":{"cached_tokens":60}}}')
    u = usage_from_body("openai_compat", "chat/completions", body)
    assert (u.input_tokens, u.output_tokens, u.cache_write_tokens, u.cache_read_tokens) == (40, 5, 0, 60)


def test_responses_cached_tokens():
    body = (b'{"usage":{"input_tokens":100,"output_tokens":5,'
            b'"input_tokens_details":{"cached_tokens":60}}}')
    u = usage_from_body("openai_compat", "responses", body)
    assert (u.input_tokens, u.output_tokens, u.cache_write_tokens, u.cache_read_tokens) == (40, 5, 0, 60)


def test_cost_falls_back_to_input_price():
    u = Usage(0, 0, 1_000_000, 1_000_000)
    assert cost(u, Grant(**G)) == pytest.approx(4.0)
    g = Grant(**{**G, "cache_write_per_m": 2.5, "cache_read_per_m": 0.2})
    assert cost(u, g) == pytest.approx(2.7)
