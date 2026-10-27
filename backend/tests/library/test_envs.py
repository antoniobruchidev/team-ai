import sys

import pytest

from app.library.envs import EnvError, LibraryEnvs, pins_key


def test_pins_key_is_order_independent_and_base_for_none():
    assert pins_key([]) == "base"
    assert pins_key(["a==1", "b==2"]) == pins_key(["b==2", "a==1"])
    assert pins_key(["a==1"]) != pins_key(["a==2"])
    assert len(pins_key(["a==1"])) == 16


async def test_ensure_builds_one_env_per_pin_set_and_reuses_it(tmp_path):
    calls = []

    async def run(cmd):
        calls.append(cmd)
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
        return (1, "ERROR: no matching distribution") if "pip" in cmd else (0, "")

    envs = LibraryEnvs(tmp_path, run=run)
    with pytest.raises(EnvError, match="no matching distribution"):
        await envs.ensure(["nope==1"])
    assert not any(tmp_path.iterdir())


async def test_purge_keeps_only_the_named_envs(tmp_path):
    async def run(cmd):
        return 0, ""

    envs = LibraryEnvs(tmp_path, run=run)
    await envs.ensure(["a==1"])
    await envs.ensure(["b==1"])
    envs.purge({pins_key(["a==1"])})
    assert [p.name for p in tmp_path.iterdir()] == [pins_key(["a==1"])]


async def test_a_real_env_with_no_network_for_no_packages():
    assert await LibraryEnvs(__import__("pathlib").Path("/nonexistent")).ensure([]) == sys.executable
