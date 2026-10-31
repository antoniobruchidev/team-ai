import pytest

import asyncio

from app.nodes.subprocess_runner import read_tail as runner_read_tail, run_python


async def test_a_printed_secret_is_masked_in_logs_and_outputs():
    logs: list[str] = []
    out = await run_python(
        "print('token is', secrets['T'])\nresult = {'k': [secrets['T'], 'x'], 'n': 1}\nseen = config['a']",
        {}, ["result", "seen"], 10, on_log=logs.append, cancelled=lambda: False,
        extra={"config": {"a": 5}}, secrets={"T": "abc123secret"},
    )
    assert logs == ["token is ***"]
    assert out == {"result": {"k": ["***", "x"], "n": 1}, "seen": 5}


async def test_secrets_namespace_absent_when_not_given():
    out = await run_python(
        "result = 'secrets' in globals()", {}, ["result"], 10,
        on_log=lambda _l: None, cancelled=lambda: False,
    )
    assert out == {"result": False}


PEM = "-----BEGIN KEY-----\nMIIEvQIBADANBgkq\n-----END KEY-----"


async def test_multiline_secret_is_hidden_in_logs_and_result():
    logs: list[str] = []
    out = await run_python(
        "print(secrets['K'])\nresult = {secrets['K']: secrets['K'].splitlines()[1]}",
        {}, ["result"], 10, on_log=logs.append, cancelled=lambda: False, secrets={"K": PEM},
    )
    blob = "\n".join(logs) + repr(out)
    for part in ("BEGIN", "MIIE", "END KEY"):
        assert part not in blob
    assert len(logs) == 3


async def test_secret_is_masked_in_stderr():
    from app.nodes.base import NodeError

    with pytest.raises(NodeError) as e:
        await run_python(
            "raise RuntimeError(secrets['T'])", {}, ["result"], 10,
            on_log=lambda _l: None, cancelled=lambda: False, secrets={"T": "abc123secret"},
        )
    assert "abc123secret" not in str(e.value) and "***" in str(e.value)


# --- sandbox ---------------------------------------------------------------

import app.sandbox  # noqa: E402
from app.sandbox import Limits, SandboxUnavailable, UnavailableSandbox, set_sandbox  # noqa: E402
from app.nodes.base import NodeError  # noqa: E402
from sandbox_fake import PassthroughSandbox, PassthroughSpawned, RecordingSandbox  # noqa: E402


@pytest.fixture
def use_sandbox():
    previous = app.sandbox.get_sandbox()
    yield set_sandbox
    set_sandbox(previous)


async def _go(code, timeout_s=10, **kw):
    return await run_python(code, {}, ["result"], timeout_s, on_log=lambda _l: None, cancelled=lambda: False, **kw)


async def test_runs_in_sandbox(use_sandbox):
    sb = RecordingSandbox()
    use_sandbox(sb)
    assert await _go("result = 1") == {"result": 1}
    (call,) = sb.calls
    assert call["network"] is False and call["limits"] == Limits() and call["mounts"] == []


async def test_unavailable_is_node_error(use_sandbox):
    use_sandbox(UnavailableSandbox("bubblewrap not installed"))
    with pytest.raises(NodeError) as e:
        await _go("result = 1")
    assert str(e.value) == "sandbox unavailable: bubblewrap not installed"


class LimitSpawned(PassthroughSpawned):
    def __init__(self, proc, message):
        super().__init__(proc)
        self.message = message
        self.kills = 0
        self.outcomes = 0

    async def kill(self):
        self.kills += 1
        await super().kill()

    async def outcome(self):
        self.outcomes += 1
        return self.message


class LimitSandbox(PassthroughSandbox):
    def __init__(self, message=None):
        self.message = message
        self.spawned = []

    async def spawn(self, argv, **kw):
        s = await super().spawn(argv, **kw)
        s = LimitSpawned(s.proc, self.message)
        self.spawned.append(s)
        return s


async def test_limit_message(use_sandbox):
    sb = LimitSandbox("out of memory (limit 1 GB)")
    use_sandbox(sb)
    with pytest.raises(NodeError) as e:
        await _go("import os, signal; os.kill(os.getpid(), signal.SIGKILL)")
    assert str(e.value) == "out of memory (limit 1 GB)"
    assert sb.spawned[0].outcomes == 1


async def test_timeout_message(use_sandbox):
    sb = LimitSandbox()
    use_sandbox(sb)
    with pytest.raises(NodeError) as e:
        await _go("while True: pass", timeout_s=1)
    assert str(e.value) == "timed out after 1 s"
    assert sb.spawned[0].kills >= 1


async def test_clean_run_still_asks_the_outcome(use_sandbox):
    sb = LimitSandbox()
    use_sandbox(sb)
    assert await _go("result = 2") == {"result": 2}
    assert sb.spawned[0].outcomes == 1


async def test_scratch_full(use_sandbox):
    use_sandbox(LimitSandbox())
    with pytest.raises(NodeError) as e:
        await _go("import sys; sys.stderr.write('OSError: No space left on device\\n'); sys.exit(1)")
    assert str(e.value) == "scratch space full (limit 512 MB)"


async def test_scratch_full_names_the_limit_in_force(use_sandbox):
    use_sandbox(LimitSandbox())
    with pytest.raises(NodeError) as e:
        await _go("import sys; sys.stderr.write('No space left on device'); sys.exit(1)", limits=Limits(scratch_mb=2048))
    assert str(e.value) == "scratch space full (limit 2 GB)"


async def test_network_and_limits_pass_through(use_sandbox):
    sb = RecordingSandbox()
    use_sandbox(sb)
    await _go("result = 1", network=True, limits=Limits(tasks=100))
    assert sb.calls[0]["network"] is True and sb.calls[0]["limits"] == Limits(tasks=100)


async def test_long_output_line_is_not_truncated(use_sandbox):
    use_sandbox(PassthroughSandbox())
    out = await _go("result = 'x' * 1_000_000")
    assert len(out["result"]) == 1_000_000


async def test_endless_line_without_newline_fails_the_node(use_sandbox, monkeypatch):
    import app.nodes.subprocess_runner as runner

    monkeypatch.setattr(runner, "MAX_LINE", 1024 * 1024)
    use_sandbox(PassthroughSandbox())
    with pytest.raises(NodeError, match="failed reading process output"):
        await _go("import sys\nwhile True: sys.__stdout__.write('x' * 100000); sys.__stdout__.flush()", timeout_s=20)


async def test_huge_stderr_keeps_only_the_tail(use_sandbox):
    use_sandbox(PassthroughSandbox())
    code = ("import sys\nsys.stderr.write('y' * 20_000_000)\nsys.stderr.flush()\n"
            "raise RuntimeError('the-final-words')")
    with pytest.raises(NodeError) as e:
        await _go(code, timeout_s=30)
    assert "the-final-words" in str(e.value) and len(str(e.value)) <= 1024 * 1024 + 100


async def test_read_tail_is_bounded():
    reader = asyncio.StreamReader()
    reader.feed_data(b"a" * 5000 + b"END")
    reader.feed_eof()
    assert await runner_read_tail(reader, 100) == b"a" * 97 + b"END"
