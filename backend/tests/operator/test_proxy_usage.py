from pathlib import Path

import pytest

from app.operator.proxy.usage import StreamUsage, Usage, cost, usage_from_body

FX = Path(__file__).parent / "fixtures" / "proxy"

CASES = [
    ("anthropic", "messages?beta=true", "anthropic_messages", Usage(19, 7)),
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
    assert cost(Usage(1_000_000, 500_000), 3.0, 15.0) == pytest.approx(10.5)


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
