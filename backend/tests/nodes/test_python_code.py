import asyncio
import os
import time
from types import SimpleNamespace

import pytest

from app.nodes.base import NodeError, Port
from app.nodes.builtin.python_code import PythonCode, PythonCodeConfig
from app.nodes.subprocess_runner import run_python


def never():
    return False


async def run(code, inputs=None, outputs=("result",), timeout_s=10, cancelled=never, logs=None):
    logs = logs if logs is not None else []
    return await run_python(
        code, inputs or {}, list(outputs), timeout_s, on_log=logs.append, cancelled=cancelled
    )


async def test_returns_declared_outputs():
    out = await run("result = inputs['x'] * 2\nother = 1", {"x": 21}, ["result", "other"])
    assert out == {"result": 42, "other": 1}


async def test_goal_bound():
    out = await run_python(
        "result = goal['objective']", {}, ["result"], 10,
        on_log=lambda m: None, cancelled=never, goal={"objective": "g"},
    )
    assert out == {"result": "g"}


async def test_stdout_forwarded_to_log():
    logs = []
    out = await run("print('hello')\nresult = 1", logs=logs)
    assert out == {"result": 1}
    assert "hello" in logs


async def test_exception_becomes_node_error_with_traceback():
    with pytest.raises(NodeError) as e:
        await run("raise ValueError('boom')")
    assert "ValueError" in str(e.value) and "boom" in str(e.value)


async def test_traceback_shows_the_nodes_own_line_not_the_runners():
    """The runner's own -c source is also '<string>': a traceback used to print its line for the node's number."""
    with pytest.raises(NodeError) as e:
        await run("x = 1\n" * 30 + "raise ValueError('boom')")
    assert 'File "<node code>", line 31' in str(e.value)
    assert "raise ValueError('boom')" in str(e.value)
    assert "recv" not in str(e.value)


async def test_missing_output_is_error():
    with pytest.raises(NodeError) as e:
        await run("x = 1")
    assert "missing output: result" in str(e.value)


async def test_cancel_kills_sleeping_process_within_2s():
    flag = {"v": False}

    async def flip():
        await asyncio.sleep(0.2)
        flag["v"] = True

    task = asyncio.create_task(flip())
    start = time.monotonic()
    with pytest.raises(NodeError):
        await run("import time; time.sleep(30)", cancelled=lambda: flag["v"])
    assert time.monotonic() - start < 2
    await task


async def test_timeout_kills_process():
    start = time.monotonic()
    with pytest.raises(NodeError, match="timed out after 1 s"):
        await run("import time; time.sleep(5)", timeout_s=1)
    assert time.monotonic() - start < 4


def test_ports_derived_from_config():
    node = PythonCode()
    cfg = node.Config(inputs=["a", "b"], outputs=["c"])
    ins, outs = node.ports(cfg)
    assert [p.name for p in ins] == ["a", "b"]
    assert [p.name for p in outs] == ["c"]
    assert all(p.type == "any" for p in ins + outs)


async def test_node_run():
    node = PythonCode()
    ctx = SimpleNamespace(goal=None, log=lambda *a, **k: None, cancelled=never)
    out = await node.run(ctx, {"input": 3}, node.Config(code="result = inputs['input'] + 1"))
    assert out == {"result": 4}


async def test_large_result_line_round_trips():
    start = time.monotonic()
    out = await run("result = 'x' * (1024 * 1024)", timeout_s=20)
    assert out == {"result": "x" * (1024 * 1024)}
    assert time.monotonic() - start < 10


async def test_reader_error_does_not_hang():
    import subprocess

    start = time.monotonic()
    with pytest.raises(NodeError):
        await run(
            "import os, time\nos.write(1, b'RESULT {not json\\n')\ntime.sleep(30)",
            timeout_s=20,
        )
    assert time.monotonic() - start < 3
    left = subprocess.run(["pgrep", "-P", str(os.getpid())], capture_output=True)
    assert left.returncode == 1


async def test_double_cancel_still_kills_sigterm_ignoring_child():
    pids = []

    def on_log(m):
        if m.startswith("pid "):
            pids.append(int(m.split()[1]))

    code = (
        "import os, signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "print('pid', os.getpid(), flush=True)\ntime.sleep(30)\n"
    )
    task = asyncio.create_task(run_python(code, {}, [], 20, on_log, never))
    deadline = time.monotonic() + 5
    while not pids:
        assert time.monotonic() < deadline
        await asyncio.sleep(0.02)
    task.cancel()
    await asyncio.sleep(0.1)  # task is now waiting on terminate inside its cleanup
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    deadline = time.monotonic() + 2
    while True:
        try:
            os.kill(pids[0], 0)
        except ProcessLookupError:
            break
        if time.monotonic() > deadline:
            os.kill(pids[0], 9)
            pytest.fail("SIGTERM-ignoring child survived a double cancel")
        await asyncio.sleep(0.05)


def test_old_hash_kept():
    assert PythonCode().code_texts(PythonCodeConfig(code="x=1", effect="read")) == ["effect:read\nx=1"]


def test_network_and_limits_in_text():
    cfg = PythonCodeConfig(code="x=1", effect="read", network=True, limits={"memory_mb": 2048})
    assert PythonCode().code_texts(cfg) == [
        "effect:read\nnetwork:on\nlimits:memory_mb=2048,cpus=1.0,tasks=64,scratch_mb=512\nx=1"]
    only_limits = PythonCodeConfig(code="x=1", limits={"cpus": 2})
    assert PythonCode().code_texts(only_limits) == ["effect:read\nlimits:memory_mb=1024,cpus=2.0,tasks=64,scratch_mb=512\nx=1"]


def test_over_bound_limits_are_invalid():
    with pytest.raises(ValueError):
        PythonCodeConfig(limits={"tasks": 300})


def test_storage_ports():
    ins, _ = PythonCode().ports(PythonCodeConfig(inputs=["a"], storage=["media"]))
    assert ins == [Port("a", "any"), Port("media", "storage")]
    with pytest.raises(ValueError):
        PythonCodeConfig(inputs=["media"], storage=["media"])


def test_description():
    assert PythonCode.description == "Runs Python code in a sandbox"


def test_lan_text():
    cfg = PythonCodeConfig(code="x=1", effect="read", network=True, lan=True)
    assert PythonCode().code_texts(cfg) == ["effect:read\nnetwork:on\nlan:on\nx=1"]
    assert PythonCode().code_texts(PythonCodeConfig(code="x=1", network=True)) == ["effect:read\nnetwork:on\nx=1"]
    with pytest.raises(ValueError):
        PythonCodeConfig(code="x=1", lan=True)


async def test_lan_reaches_the_sandbox(monkeypatch):
    from sandbox_fake import RecordingSandbox
    import app.nodes.subprocess_runner as runner

    sb = RecordingSandbox()
    monkeypatch.setattr(runner, "get_sandbox", lambda: sb)
    await runner.run_python("result = 1", {}, ["result"], 30, lambda m: None, lambda: False, network=True, lan=True)
    assert sb.calls[-1]["network"] is True and sb.calls[-1]["lan"] is True


@pytest.mark.parametrize("name", ["../usr", "", "a b", "1x"])
def test_storage_names_must_be_identifiers(name):
    with pytest.raises(ValueError, match="identifiers"):
        PythonCodeConfig(storage=[name])


def test_library_storage_input_names_must_be_identifiers():
    from app.library.spec import LibrarySpec
    with pytest.raises(ValueError, match="identifiers"):
        LibrarySpec(name="n", title="t", description="d", effect="read", code="",
                    inputs=[{"name": "../usr", "type": "storage", "description": "x"}], outputs=[])
