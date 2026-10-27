import asyncio
import sys
from pathlib import Path

import pytest

from app.library.envs import EnvError, LibraryEnvs, pins_key


def fake_venv(cmd):
    if "venv" in cmd:
        py = Path(cmd[-1]) / "bin" / "python"
        py.parent.mkdir(parents=True)
        py.write_text("")


def test_pins_key_is_order_independent_and_base_for_none():
    assert pins_key([]) == "base"
    assert pins_key(["a==1", "b==2"]) == pins_key(["b==2", "a==1"])
    assert pins_key(["a==1"]) != pins_key(["a==2"])
    assert len(pins_key(["a==1"])) == 16


async def test_ensure_builds_one_env_per_pin_set_and_reuses_it(tmp_path):
    calls = []

    async def run(cmd):
        calls.append(cmd)
        fake_venv(cmd)
        return 0, ""

    envs = LibraryEnvs(tmp_path, base_python="/base/python", run=run)
    assert await envs.ensure([]) == "/base/python" and envs.python_for([]) == "/base/python"
    assert calls == []
    py = await envs.ensure(["requests==2.32.3"])
    assert py == envs.python_for(["requests==2.32.3"]) and py.startswith(str(tmp_path))
    assert [c[1:3] for c in calls] == [["-m", "venv"], ["-m", "pip"]]
    assert calls[1][3:5] == ["install", "--no-input"] and calls[1][5:] == ["requests==2.32.3"]
    assert await envs.ensure(["requests==2.32.3"]) == py
    assert len(calls) == 2
    await envs.ensure(["requests==2.31.0"])
    assert len(calls) == 4


async def test_a_failed_install_raises_env_error_with_the_output(tmp_path):
    async def run(cmd):
        fake_venv(cmd)
        return (1, "ERROR: no matching distribution") if "pip" in cmd else (0, "")

    envs = LibraryEnvs(tmp_path, run=run)
    with pytest.raises(EnvError, match="no matching distribution"):
        await envs.ensure(["nope==1"])
    assert not any(tmp_path.iterdir())


async def test_purge_keeps_only_the_named_envs(tmp_path):
    async def run(cmd):
        fake_venv(cmd)
        return 0, ""

    envs = LibraryEnvs(tmp_path, run=run)
    await envs.ensure(["a==1"])
    await envs.ensure(["b==1"])
    envs.purge({pins_key(["a==1"])})
    assert [p.name for p in tmp_path.iterdir()] == [pins_key(["a==1"])]


async def test_a_real_env_with_no_network_for_no_packages():
    assert await LibraryEnvs(Path("/nonexistent")).ensure([]) == sys.executable


async def test_purge_during_a_build_leaves_a_working_env(tmp_path):
    gate = asyncio.Event()

    async def run(cmd):
        fake_venv(cmd)
        if "pip" in cmd:
            await gate.wait()
        return 0, ""

    envs = LibraryEnvs(tmp_path, run=run)
    build = asyncio.create_task(envs.ensure(["a==1"]))
    await asyncio.sleep(0.05)
    envs.purge(set())  # the version is not stored yet, so nothing keeps this key
    gate.set()
    py = await build
    assert Path(py).exists() and (tmp_path / pins_key(["a==1"]) / ".ready").exists()


async def test_a_dir_without_ready_is_rebuilt(tmp_path):
    calls = []

    async def run(cmd):
        calls.append(cmd)
        fake_venv(cmd)
        return 0, ""

    envs = LibraryEnvs(tmp_path, run=run)
    half = tmp_path / pins_key(["a==1"])
    half.mkdir()
    (half / "junk").write_text("x")
    py = await envs.ensure(["a==1"])
    assert len(calls) == 2 and not (half / "junk").exists() and Path(py).exists()


async def test_a_build_that_hangs_times_out_and_leaves_nothing(tmp_path):
    async def run(cmd):
        fake_venv(cmd)
        await asyncio.sleep(30)
        return 0, ""

    envs = LibraryEnvs(tmp_path, run=run, timeout=0.1)
    with pytest.raises(EnvError, match="timed out"):
        await envs.ensure(["a==1"])
    assert not any(tmp_path.iterdir())
