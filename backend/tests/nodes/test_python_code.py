import asyncio
import time
from types import SimpleNamespace

import pytest

from app.nodes.base import NodeError
from app.nodes.builtin.python_code import PythonCode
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
    with pytest.raises(NodeError, match="timed out after 1s"):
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
