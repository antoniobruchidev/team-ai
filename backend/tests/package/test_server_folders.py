import json
import os
from pathlib import Path

import pytest

from app.config import Settings
from app.engine.wiring import StorageWire, wire_mount
from app.nodes.base import NodeError
from app.package.engine import package_settings
from app.package.home import PackageHome, PackageSettings
from tests.package.test_engine import HOOK, _code, _done, _edge, engine_and_jobs

STORAGE = {"id": "files", "type": "storage",
           "config": {"kind": "server", "server": "site", "folder": "site-content", "cap_gb": 1}}
CODE = "result = open(inputs['src'] + '/embargo.yaml').read()"


def test_package_settings_take_folders():
    s = PackageSettings.model_validate({"folders": {"site-content": "/srv/site/content"}})
    assert s.folders == {"site-content": "/srv/site/content"} and PackageSettings().folders == {}
    with pytest.raises(ValueError):
        PackageSettings.model_validate({"folders": {"Bad_Name": "/srv/x"}})
    with pytest.raises(ValueError):
        PackageSettings.model_validate({"folders": {"site-content": "content"}})


def test_the_package_settings_carry_the_folders(tmp_path):
    home = PackageHome(tmp_path / "home")
    settings = package_settings(tmp_path / "archive", home, PackageSettings(folders={"a": "/srv/a"}), "x")
    assert settings.package_folders == {"a": "/srv/a"}
    assert package_settings(tmp_path / "archive", home, PackageSettings(), "x").package_folders == {}


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")


def _wire(folder="site-content"):
    return StorageWire("src", "files", "server", "", "read", 1, "site", folder)


def test_the_wire_mounts_the_settings_path_read_only(tmp_path):
    real = tmp_path / "content"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    mount = wire_mount(_wire(), Settings(package_folders={"site-content": str(link)}), "s")
    assert mount.host == real.resolve() and mount.writable is False and mount.inside == "/storage/src"


def test_a_folder_not_in_settings_is_named(tmp_path):
    with pytest.raises(NodeError, match="storage src: folder site-content is not in this package's settings"):
        wire_mount(_wire(), Settings(package_folders={}), "s")


def test_a_folder_that_cannot_be_read_is_named(tmp_path):
    (tmp_path / "file").write_text("x")
    for path in (tmp_path / "missing", tmp_path / "file"):
        with pytest.raises(NodeError, match="storage src: folder site-content cannot be read on this server"):
            wire_mount(_wire(), Settings(package_folders={"site-content": str(path)}), "s")


def _refused(path, settings=None):
    settings = settings or Settings(package_folders={"site-content": str(path)})
    settings.package_folders = {"site-content": str(path)}
    with pytest.raises(NodeError) as e:
        wire_mount(_wire(), settings, "s")
    return str(e.value)


def test_an_ordinary_folder_still_mounts(tmp_path):
    folder = tmp_path / "srv" / "site" / "content"
    folder.mkdir(parents=True)
    mount = wire_mount(_wire(), Settings(package_folders={"site-content": str(folder)}), "s")
    assert mount.host == folder.resolve()


@pytest.mark.parametrize("path, reason", [
    ("/", "a system folder"), ("/etc", "a system folder"), ("/etc/ssl", "a system folder"),
    ("/proc/self", "a system folder"), ("/var", "a system folder"), ("/var/lib/x", "a system folder"),
    ("/root", "a system folder"), ("/run", "a system folder"),
])
def test_system_folders_are_refused(path, reason):
    msg = _refused(path)
    assert msg == f"storage src: folder site-content may not be mounted: {reason}"


def test_the_users_home_and_what_holds_it_are_refused(tmp_path):
    (tmp_path / "home" / "docs").mkdir(parents=True)
    for p in (tmp_path / "home", tmp_path / "home" / "docs", tmp_path):
        assert _refused(p).endswith("may not be mounted: the server user's home")


def test_the_users_passwd_home_is_refused_too(tmp_path, monkeypatch):
    import pwd
    from types import SimpleNamespace
    real = tmp_path / "pwhome"
    (real / "docs").mkdir(parents=True)
    link = tmp_path / "pwlink"
    link.symlink_to(real)
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(link)))  # $HOME says otherwise
    for p in (real, real / "docs", link / "docs"):
        assert _refused(p).endswith("may not be mounted: the server user's home")
    sibling = tmp_path / "srv"
    sibling.mkdir()
    assert wire_mount(_wire(), Settings(package_folders={"site-content": str(sibling)}), "s").host == sibling


def test_the_packages_own_data_and_secrets_are_refused(tmp_path):
    data, tokens = tmp_path / "pkg" / "data", tmp_path / "pkg" / "secrets"
    data.mkdir(parents=True)
    tokens.mkdir()
    settings = Settings(data_dir=data, tokens_dir=tokens)
    for p in (data, data / "storage", tokens, tokens / "provider-keys", tmp_path / "pkg"):
        assert _refused(p, settings).endswith("may not be mounted: it holds this package's secrets")


def test_a_keys_folder_is_refused_even_through_a_link(tmp_path):
    keys = tmp_path / "srv" / ".ssh"
    keys.mkdir(parents=True)
    link = tmp_path / "srv" / "innocent"
    link.symlink_to(keys)
    for p in (keys, link):
        assert _refused(p).endswith("may not be mounted: a keys folder")


def _package(make_package):
    return make_package("Folders", [HOOK, STORAGE, _code(CODE, storage=["src"])],
                        [_edge(1, "hook", "body", "code", "input"), _edge(2, "files", "files", "code", "src")])


async def _run(archive, home):
    async with engine_and_jobs(archive, home) as (engine, jobs):
        job = await _done(engine, await jobs.submit({"q": 1}))
        run = await engine.run_store.get_run(job["run_id"])
        events = await engine.run_store.events(run.id)
        return run, events


def _settings(home, folders):
    h = PackageHome(home)
    h.make()
    h.settings_path.write_text(json.dumps({"folders": folders}))


async def test_the_package_mounts_the_settings_path(client, make_package, home, tmp_path, monkeypatch):
    (tmp_path / "content").mkdir()
    (tmp_path / "content" / "embargo.yaml").write_text("active: true\n")
    archive = _package(make_package)
    _settings(home, {"site-content": str(tmp_path / "content")})
    seen = []
    import app.engine.wiring as wiring
    real = wiring.wire_mount

    def spy(w, settings, slug):
        mount = real(w, settings, slug)
        seen.append(mount)
        return mount
    monkeypatch.setattr("app.engine.runner.wire_mount", spy)
    run, events = await _run(archive, home)
    assert seen and seen[0].host == (tmp_path / "content").resolve() and seen[0].writable is False
    errors = [e.payload.get("error") for e in events if e.type == "node_failed"]
    assert run.status == "completed", errors
    out = next(e.payload["outputs"] for e in events if e.type == "node_finished" and e.node_id == "code")
    assert out["result"] == "active: true\n"


async def _failure(archive, home):
    run, events = await _run(archive, home)
    assert run.status == "failed"
    return next(e.payload["error"] for e in events if e.type == "node_failed")


async def test_a_missing_folder_fails_the_node_naming_it(client, make_package, home, tmp_path):
    archive = _package(make_package)
    _settings(home, {"site-content": str(tmp_path / "gone")})
    assert "folder site-content cannot be read on this server" in await _failure(archive, home)


async def test_a_folder_not_in_settings_fails_the_node_naming_it(client, make_package, home):
    archive = _package(make_package)
    _settings(home, {"other": "/srv/other"})
    assert "folder site-content is not in this package's settings" in await _failure(archive, home)
