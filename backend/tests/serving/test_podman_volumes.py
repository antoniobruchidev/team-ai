import json
import sys
from pathlib import Path

import pytest

from app.serving import volumes
from app.serving.volumes import VolumeError, create_volume, remove_volume, volume_bytes, volume_exists

FAKE = str(Path(__file__).parent.parent / "nodes" / "fake_podman.py")


@pytest.fixture
def fake_volumes(tmp_path, monkeypatch):
    state = tmp_path / "podman"
    state.mkdir()
    monkeypatch.setattr(volumes, "podman_argv", lambda args: [sys.executable, "-I", FAKE, str(state), *args])
    return state


def _calls(state: Path) -> list[list[str]]:
    log = state / "argv.log"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


async def test_create_exists_size_remove_go_through_the_wrapper(fake_volumes):
    await create_volume("v1", {"teamai.slug": "wf"})
    assert _calls(fake_volumes) == [["volume", "create", "--label", "teamai.slug=wf", "v1"]]
    assert await volume_exists("v1") is True
    assert await volume_exists("v2") is False
    (fake_volumes / "v1.size").write_text("12345")
    assert await volume_bytes("v1") == 12345
    mount = str(fake_volumes / "v1.mnt")
    assert _calls(fake_volumes)[-2:] == [["volume", "inspect", "--format", "{{.Mountpoint}}", "v1"],
                                         ["unshare", "du", "-sb", mount]]
    with pytest.raises(VolumeError, match="volume inspect"):
        await volume_bytes("v2")
    assert _calls(fake_volumes)[-1][:2] == ["volume", "inspect"]  # no du for a volume that is not there
    await remove_volume("v1")
    assert _calls(fake_volumes)[-1] == ["volume", "rm", "v1"]
    await remove_volume("v1")  # already gone: not an error
    assert await volume_exists("v1") is False


async def test_a_failing_call_is_a_volume_error_naming_it(fake_volumes):
    (fake_volumes / "fail-volume").touch()
    with pytest.raises(VolumeError, match="volume create"):
        await create_volume("v1", {})
    with pytest.raises(VolumeError, match="volume exists"):
        await volume_exists("v1")
    with pytest.raises(VolumeError, match="volume rm"):
        await remove_volume("v1")
    with pytest.raises(VolumeError, match="volume inspect"):
        await volume_bytes("v1")


async def test_du_output_that_is_not_a_number_is_a_volume_error(fake_volumes):
    await create_volume("v1", {})
    (fake_volumes / "du-out").write_text("du: cannot read\n")
    with pytest.raises(VolumeError, match="du"):
        await volume_bytes("v1")


async def test_the_fake_refuses_a_contract_podman_5_rejects(fake_volumes):
    # Podman 5.7 refuses `system df -v --format json`; the fake must not answer it either.
    code, _, err = await volumes._run(["system", "df", "-v", "--format", "json"])
    assert code == 125 and "unknown command" in err


async def test_on_a_mac_a_volume_says_that_it_does_not_work_there(fake_volumes, monkeypatch):
    monkeypatch.setattr(volumes.podman, "_MAC", True)
    with pytest.raises(VolumeError, match="do not work on a Mac"):
        await create_volume("v1", {})
    assert _calls(fake_volumes) == []


async def test_a_missing_wrapper_is_a_volume_error(tmp_path, monkeypatch):
    monkeypatch.setattr(volumes, "podman_argv", lambda args: [str(tmp_path / "nope"), *args])
    with pytest.raises(VolumeError, match="volume exists"):
        await volume_exists("v1")
