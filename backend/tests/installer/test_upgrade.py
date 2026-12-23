"""An upgrade, going back and recovering, with real folders under tmp_path. The commands that handle
files run for real there, without their sudo; systemd and TeamAI are made up."""
import dataclasses
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from app.installer import cli, service, subscription, upgrade
from app.installer.cli import Ctx
from app.installer.state import Paths, State, env_get
from app.installer.system import Declined, Result, StepFailed, System

from .fakes import ServiceSystem, made_paths

BACKEND = Path(__file__).resolve().parents[2]
OLD, NEW = "0.4.0", "0.5.0"
FILES = {"cp", "du", "git", "mkdir", "mv", "rm", "tar"}
PLACES = ("data", "config", "tickets", "operator_files")


class PowerCut(BaseException):
    """Nothing after it runs, as when the computer goes off."""


class Box(ServiceSystem):
    """The computer. A start runs the version that is in `app`: the new one changes everything that it
    stores, and a version in `broken` ends at once. `cut` counts down to a power cut."""

    def __init__(self, paths, answers=("y",) * 4, results=None, broken=(), running=True, cut=None):
        self.paths, self.broken, self.cut, self.versions = paths, broken, cut, []
        super().__init__(list(answers), {"journalctl": Result(0, "it broke\n", ""), **(results or {})})
        if running:
            ServiceSystem.started(self)

    def started(self) -> None:
        version = service.installed_version(self.paths)
        self.versions.append(version)
        if version == NEW:
            change(self.paths)
        super().started()
        if version in self.broken:
            self.active, self.pid, self.listeners = "failed", 0, []

    def moment(self) -> None:
        if self.cut is not None:
            self.cut -= 1
            if self.cut < 0:
                raise PowerCut

    def run(self, argv, **kwargs) -> Result:
        self.moment()
        result = super().run(argv, **kwargs)
        plain = argv[1:] if argv[0] == "sudo" else argv
        if plain[0] in FILES and result == Result(0, "", ""):
            root = str(self.paths.root.parent)
            assert all(word.startswith(root) for word in plain if word.startswith("/")), argv
            result = System.run(self, plain, **kwargs)
        self.moment()
        return result


def change(paths):
    """What a new version does to what is stored."""
    (paths.data / "runs.db").write_text("migrated")
    (paths.data / "made-by-new").mkdir(exist_ok=True)
    (paths.config / "extra").write_text("new")
    shutil.rmtree(paths.tickets / "open", ignore_errors=True)
    for file in paths.operator_files.glob("flow/memory/*"):
        file.unlink()


def release(folder: Path, version: str, setup="setup 1\n", codex="0.169.1", models="models: []\n"):
    for name, text in {
        "backend/pyproject.toml": f'[project]\nname = "x"\nversion = "{version}"\n',
        "backend/app/installer/subscription.py": f'CODEX_VERSION = "{codex}"  # one\n',
        "scripts/setup-operator-user.sh": setup, "config/models.yaml": models,
        "config/external-resources.yaml": "services: {}\n", ".env.example": "", "workflows/x.json": "{}",
    }.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)


def build(top: Path, token: str) -> Paths:
    """An installed TeamAI 0.4.0 with things in it, and 0.5.0 in app.next."""
    paths = made_paths(top)
    release(paths.app, OLD)
    release(paths.next, NEW)
    for argv in (["init", "-q"], ["add", "config"], ["commit", "-qm", "x"]):
        subprocess.run(["git", "-C", paths.app, "-c", "user.name=x", "-c", "user.email=x@example.com", *argv], check=True)
    (paths.app / ".env").write_text("HARNESS_PUBLIC_URL='https://box.example'\n")
    (paths.app / ".env").chmod(0o600)
    (paths.data / "flows").mkdir(parents=True)
    (paths.data / "runs.db").write_text("old")
    (paths.data / "flows/mine.json").write_text("{}")
    (paths.data / "link").symlink_to("runs.db")
    paths.data.chmod(0o700)
    (paths.tickets / "open").mkdir(parents=True)
    (paths.tickets / "open/one.md").write_text("ticket")
    memory = paths.operator_files / "flow/memory"
    memory.mkdir(parents=True)
    (memory / "MEMORY.md").write_text("notes")
    (memory / "MEMORY.md").chmod(0o640)
    memory.chmod(0o2770)
    paths.operator_files.chmod(0o2750)
    state = State.load(paths)
    state.version, state.finished, state.phone = OLD, True, "no"
    state.operator_python = subscription.python_version()
    state.save()
    (paths.config / "owner_token").write_text(token)
    paths.unit.write_text(service.unit_text(paths))
    paths.command.write_text(service.command_text(paths))
    return paths


def tree(folder: Path) -> dict:
    """Everything in a folder with its mode, itself included."""
    found = {}
    for path in [folder, *folder.rglob("*")]:
        content = (os.readlink(path) if path.is_symlink() else path.read_text() if path.is_file() else None)
        found[str(path.relative_to(folder))] = (stat.S_IMODE(path.lstat().st_mode), content)
    return found


def stored(paths) -> dict:
    return {name: tree(getattr(paths, name)) for name in PLACES if getattr(paths, name).exists()}


def leftovers(paths) -> list[str]:
    return sorted({p.name for name in PLACES for p in getattr(paths, name).parent.glob(".*.teamai-*")})


def backups(paths) -> list[str]:
    return sorted(p.name for p in paths.backups.iterdir()) if paths.backups.exists() else []


@pytest.fixture
def ready(tmp_path, teamai):
    return build(tmp_path, teamai.token)


@pytest.fixture(autouse=True)
def execs(monkeypatch):
    """The programs that would have taken this one's place."""
    made = []
    monkeypatch.setattr(cli, "hold_lock", lambda home: None)
    monkeypatch.setattr(upgrade.os, "execv", lambda file, argv: made.append((file, argv, os.getcwd())))
    monkeypatch.chdir(BACKEND)
    return made


@pytest.fixture(autouse=True)
def steps(monkeypatch):
    """Without the one for the computer, which has its own tests, and those with questions."""
    names = ("data folder and settings", "TeamAI running", "the teamai command")
    monkeypatch.setattr(cli, "STEPS", [step for step in cli.STEPS if step.name in names])


def run_upgrade(paths, box, to=NEW):
    upgrade.upgrade(Ctx(box, paths, State.load(paths)), to)


def run(command, box):
    return cli.main([command], box, box.paths)


def assert_old(paths, before):
    assert service.installed_version(paths) == OLD
    assert stored(paths) == before
    assert not paths.journal.exists() and not paths.previous.exists()
    # The journal's end; without one the upgrade had not begun, and nothing was changed.
    assert not paths.next.exists() or not any("systemctl" in line for line in log(paths))


def log(paths) -> list[str]:
    return paths.log.read_text().splitlines() if paths.log.exists() else []


# --- it works ---

def test_success(ready, execs):
    box = Box(ready)
    run_upgrade(ready, box)
    python = str(ready.app / "backend/.venv/bin/python")
    assert execs == [(python, [python, "-m", "app.installer", "finish-upgrade"], str(ready.app / "backend"))]
    assert upgrade.read_journal(ready).phase == upgrade.HEALTHY

    calls = len(box.calls)
    assert run("finish-upgrade", box) == 0, box.output.getvalue()
    assert box.calls[calls:] == []  # the new version is not started a second time
    assert service.installed_version(ready) == NEW and State.load(ready).version == NEW
    assert env_get(ready.app / ".env", "HARNESS_PUBLIC_URL") == "https://box.example"
    assert box.versions == [NEW] and (ready.data / "runs.db").read_text() == "migrated"
    assert not ready.journal.exists() and not ready.previous.exists() and not ready.next.exists()
    assert leftovers(ready) == [] and f"from {OLD} to {NEW}" in box.output.getvalue()


def test_the_backup_is_private_and_whole(ready):
    before = stored(ready)
    run_upgrade(ready, Box(ready))
    [name] = backups(ready)
    backup = ready.backups / name
    assert re.fullmatch(r"\d{8}-\d{6}-0\.4\.0", name)
    assert stat.S_IMODE(backup.stat().st_mode) == stat.S_IMODE(ready.backups.stat().st_mode) == 0o700
    assert {name: tree(backup / name) for name in ("data", "config", "tickets")} == {
        name: before[name] for name in ("data", "config", "tickets")}
    listed = subprocess.run(["tar", "-tf", backup / "operator_files.tar"], capture_output=True, text=True).stdout
    assert "operator/flow/memory/MEMORY.md" in listed
    assert (backup / "settings/.env").read_text() == "HARNESS_PUBLIC_URL='https://box.example'\n"
    assert (backup / "settings/config/models.yaml").exists()
    manifest = json.loads((backup / "backup.json").read_text())
    assert manifest["version"] == OLD
    assert manifest["folders"]["data"] == {"path": str(ready.data), "present": True}


def test_only_the_two_latest_backups_stay(ready):
    for name in ("20260101-000000-0.2.0", "20260201-000000-0.3.0", "20260301-000000-0.3.9.partial", "mine"):
        (ready.backups / name / "locked").mkdir(parents=True)
        (ready.backups / name / "locked/file").touch()
        (ready.backups / name / "locked").chmod(0o500)
    box = Box(ready)
    run_upgrade(ready, box)
    assert len(backups(ready)) == 5  # none goes before the new version works
    run("finish-upgrade", box)
    names = backups(ready)
    assert names[0] == "20260201-000000-0.3.0" and names[1].endswith("-0.4.0") and names[2:] == ["mine"]
    (ready.backups / "mine/locked").chmod(0o700)
    (ready.backups / names[0] / "locked").chmod(0o700)


def test_a_backup_from_a_clock_that_ran_ahead_does_not_push_this_one_out(ready):
    for year in (2098, 2099):
        (ready.backups / f"{year}0101-000000-0.3.0").mkdir(parents=True)
    box = Box(ready)
    run_upgrade(ready, box)
    run("finish-upgrade", box)
    assert len(backups(ready)) == 2 and backups(ready)[0].endswith("-0.4.0")


def test_the_program_path_does_not_change(ready):
    unit, command = ready.unit.read_text(), ready.command.read_text()
    box = Box(ready)
    run_upgrade(ready, box)
    run("finish-upgrade", box)
    assert (ready.unit.read_text(), ready.command.read_text()) == (unit, command)
    assert f"WorkingDirectory={ready.app}/backend" in unit


def test_folders_that_are_links_or_missing(ready, tmp_path):
    disk = tmp_path / "disk"
    disk.mkdir()
    ready.data.rename(disk / "teamai")
    ready.data.symlink_to(disk / "teamai")
    shutil.rmtree(ready.tickets)
    shutil.rmtree(ready.operator_files)
    before = tree(disk / "teamai")
    box = Box(ready, answers=(), broken=(NEW,))
    (ready.tickets.parent / "tickets-by-new").touch()
    with pytest.raises(StepFailed, match=f"TeamAI {OLD} runs again"):
        run_upgrade(ready, box)
    assert not any("sudo" in call for call in box.calls)  # there are no Operator files
    assert ready.data.is_symlink() and tree(disk / "teamai") == before
    assert not ready.tickets.exists() and [p.name for p in disk.iterdir()] == ["teamai"]


def test_going_back_without_a_ticket_ever_written(ready):
    """Then not even the folder above the tickets is there."""
    ready = dataclasses.replace(ready, tickets=ready.tickets.parent / "none/tickets")
    before = stored(ready)
    with pytest.raises(StepFailed, match=f"TeamAI {OLD} runs again"):
        run_upgrade(ready, Box(ready, broken=(NEW,)))
    assert_old(ready, before)
    assert not ready.tickets.parent.exists()


def test_a_link_to_a_disk_that_is_away_stops_it(ready):
    shutil.rmtree(ready.data)
    ready.data.symlink_to("/nonexistent/teamai")
    box = Box(ready)
    with pytest.raises(StepFailed, match="/nonexistent/teamai"):
        run_upgrade(ready, box)
    assert_untouched(ready, box)


# --- before anything changes ---

def assert_untouched(paths, box):
    assert service.installed_version(paths) == OLD and service.installed_version(paths, paths.next) == NEW
    assert not any("systemctl" in call for call in box.calls)
    assert not paths.journal.exists() and backups(paths) == []


def test_too_little_space(ready, monkeypatch):
    monkeypatch.setattr(upgrade, "free", lambda folder: 1000)
    box = Box(ready)
    with pytest.raises(StepFailed, match="free"):
        run_upgrade(ready, box)
    assert_untouched(ready, box)


def test_a_no_to_the_sudo_commands(ready):
    box = Box(ready, answers=[""])
    assert_stops(ready, box, Declined)
    shown = box.output.getvalue()
    assert "sudo tar" in shown and "sudo mv" in shown


def assert_stops(paths, box, error):
    with pytest.raises(error):
        run_upgrade(paths, box)
    assert_untouched(paths, box)


def test_what_cannot_be_read_is_found_before_teamai_stops(ready):
    (ready.data / "runs.db").chmod(0)
    box = Box(ready)
    with pytest.raises(StepFailed, match="runs.db"):
        run_upgrade(ready, box)
    assert_untouched(ready, box)


def test_a_folder_that_could_not_be_swapped_back_stops_it(ready, monkeypatch):
    monkeypatch.setattr(upgrade.os.path, "ismount", lambda path: str(path) == str(ready.data))
    box = Box(ready)
    with pytest.raises(StepFailed, match=str(ready.data)):
        run_upgrade(ready, box)
    assert_untouched(ready, box)


LIVE = [{"slug": "a", "name": "Leaflets", "run": "waiting", "operator": False},
        {"slug": "b", "name": "Quiet", "run": None, "operator": False},
        {"slug": "c", "name": "Posters", "run": None, "operator": True}]


def test_live_work_is_named_and_enter_means_no(ready, teamai):
    teamai.answers["/api/workflows"] = LIVE
    box = Box(ready, answers=[""])
    assert_stops(ready, box, StepFailed)
    shown = box.output.getvalue()
    assert "Leaflets" in shown and "Posters" in shown and "Quiet" not in shown
    run_upgrade(ready, Box(ready))
    assert service.installed_version(ready) == NEW


def test_a_stopped_teamai_is_not_asked_about_its_work(ready, teamai):
    teamai.answers["/api/workflows"] = LIVE
    box = Box(ready, answers=["y"], running=False)  # the one yes is for sudo
    run_upgrade(ready, box)
    assert "Leaflets" not in box.output.getvalue() and service.installed_version(ready) == NEW


def test_an_older_version_is_refused(ready):
    release(ready.next, "0.3.10")
    box = Box(ready)
    with pytest.raises(StepFailed, match="0.4.0.*0.3.10"):
        run_upgrade(ready, box, "0.3.10")
    assert box.calls == [] and service.installed_version(ready) == OLD


def test_versions_compare_as_numbers(ready):
    release(ready.next, "0.10.0")
    run_upgrade(ready, Box(ready), "0.10.0")
    assert service.installed_version(ready) == "0.10.0"


# --- it does not work ---

def test_not_healthy(ready, execs):
    before = stored(ready)
    unit = ready.unit.read_text() + "# from the old version\n"
    ready.unit.write_text(unit)
    box = Box(ready, broken=(NEW,))
    with pytest.raises(StepFailed, match=f"TeamAI {OLD} runs again"):
        run_upgrade(ready, box)
    assert_old(ready, before)
    assert box.versions == [NEW, OLD] and box.active == "active" and execs == []
    assert "it broke" in box.output.getvalue() and ready.unit.read_text() == unit
    assert leftovers(ready) == [] and len(backups(ready)) == 1
    assert box.output.getvalue().count("Allow these commands?") == 1


def test_what_a_version_that_does_not_run_leads_to(ready, monkeypatch):
    """Not to the same command again, which would download and try the same version."""
    monkeypatch.setattr(cli, "PROGRAM", ready.next)
    box = Box(ready, broken=(NEW,))
    assert run("install", box) == 1
    end = box.output.getvalue().split("Going back to")[1]
    assert f"TeamAI {OLD} runs again" in end and str(ready.log) in end and "newer release" in end
    assert service.PROBLEMS in end and cli.COMMAND not in end


def test_a_failed_backup_can_be_tried_again(ready, monkeypatch):
    monkeypatch.setattr(cli, "PROGRAM", ready.next)
    box = Box(ready, results={"cp -a --reflink": Result(1, "", "disk error")})
    assert run("install", box) == 1
    end = box.output.getvalue().split("Going back to")[1]
    assert cli.COMMAND in end and service.PROBLEMS not in end


def test_ctrl_c_goes_back(ready):
    before = stored(ready)

    class Stopped(Box):
        def started(self):
            super().started()
            if self.versions == [NEW]:
                raise KeyboardInterrupt

    with pytest.raises(StepFailed, match=f"TeamAI {OLD} runs again"):
        run_upgrade(ready, Stopped(ready))
    assert_old(ready, before)


@pytest.mark.parametrize("command", ["cp -a --reflink", "sudo tar", "sync"])
def test_a_backup_that_fails_leaves_everything(ready, command):
    before = stored(ready)
    box = Box(ready, results={command: Result(1, "", "disk error")})
    with pytest.raises(StepFailed):
        run_upgrade(ready, box)
    assert_old(ready, before)
    assert box.versions in ([], [OLD]) and box.active == "active" and backups(ready) == []


def test_the_old_version_does_not_start_either(ready):
    before = stored(ready)
    box = Box(ready, broken=(OLD, NEW))
    with pytest.raises(StepFailed, match=f"TeamAI {OLD}.*does not start") as failed:
        run_upgrade(ready, box)
    [name] = backups(ready)
    shown = str(failed.value) + box.output.getvalue()
    assert str(ready.backups / name) in str(failed.value) and "it broke" in str(failed.value)
    assert service.installed_version(ready) == OLD and stored(ready) == before and not ready.journal.exists()
    kept = leftovers(ready)
    assert len(kept) == 4 and all(place in shown for place in kept)
    repaired(ready, name)
    assert set(kept) <= set(leftovers(ready))


def repaired(paths, name):
    """A later release works, and leaves the backup that was kept, whatever the clock says."""
    for year in (2098, 2099):
        (paths.backups / f"{year}0101-000000-0.3.0").mkdir()
    shutil.rmtree(paths.next, ignore_errors=True)
    release(paths.next, "0.5.1")
    box = Box(paths, broken=(OLD,), running=False)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(upgrade.time, "strftime", lambda form: "20970101-000000")  # not within the same second
        run_upgrade(paths, box, "0.5.1")
    assert run("finish-upgrade", box) == 0
    assert service.installed_version(paths) == "0.5.1" and box.active == "active"
    assert (paths.backups / name / "data/runs.db").read_text() == "old"


@pytest.mark.parametrize("phase", ["START", "BACKUP"])
def test_recover_when_the_old_version_does_not_start(ready, phase):
    """The files are in order, so the installer goes on and a release that repairs it can come."""
    before = stored(ready)
    if phase == "START":
        run_cut_at_start(ready)
        [name] = backups(ready)
    else:
        journal = upgrade.Journal(OLD, NEW, str(ready.backups / f"20260101-000000-{OLD}"), upgrade.BACKUP)
        upgrade._write(ready, journal, upgrade.BACKUP)
    box = Box(ready, broken=(OLD,), running=False)
    assert run("recover", box) == 0
    shown = box.output.getvalue()
    assert "does not start" in shown and "it broke" in shown and "runs again" not in shown
    assert not ready.journal.exists() and stored(ready) == before
    if phase == "START":
        assert str(ready.backups / name) in shown
        repaired(ready, name)


# --- a full disk ---

def fill(box, monkeypatch):
    monkeypatch.setattr(box, "log", Path("/dev/null/install.log"))


def test_a_full_disk_during_the_backup(ready, monkeypatch):
    before, partials = stored(ready), []

    class Full(Box):
        def run(self, argv, **kwargs):
            if argv[0] == "cp" and "--reflink=auto" in argv:
                fill(self, monkeypatch)
                return Result(1, "", "No space left on device")
            return super().run(argv, **kwargs)

        def started(self):
            super().started()
            partials.append(backups(self.paths))

    box = Full(ready)
    with pytest.raises(StepFailed, match="runs again"):
        run_upgrade(ready, box)
    assert_old(ready, before)
    assert box.active == "active" and partials == [[]]  # gone before the start
    assert "No space left" in box.output.getvalue()


def test_recover_on_a_full_disk(ready, monkeypatch):
    before = stored(ready)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(upgrade, "sync", lambda sys, folder: None)
        patch.setattr(upgrade, "write_private", lambda path, text, real=upgrade.write_private:
                      cut_power() if path.name == "backup.json" else real(path, text))
        with pytest.raises(PowerCut):
            run_upgrade(ready, Box(ready))
    assert backups(ready)[0].endswith(".partial")
    box = Box(ready, running=False)
    fill(box, monkeypatch)
    assert run("recover", box) == 0, box.output.getvalue()
    assert_old(ready, before)
    assert backups(ready) == [] and box.active == "active"


def cut_power():
    raise PowerCut


def test_the_operators_closed_folders_count(ready, monkeypatch):
    """The person cannot see into them, so root measures them, before TeamAI stops."""
    closed = ready.operator_files / "flow/memory/closed"
    closed.mkdir()
    (closed / "big").write_bytes(b"x" * 3_000_000)
    monkeypatch.setattr(upgrade, "MARGIN", 0)
    monkeypatch.setattr(upgrade, "free", lambda folder: 3_000_000)
    seen = []

    class Sudo(Box):
        def run(self, argv, **kwargs):
            opened = argv[:2] == ["sudo", "du"]
            if opened:
                seen.append(argv)
                closed.chmod(0o700)
            try:
                return super().run(argv, **kwargs)
            finally:
                if opened:
                    closed.chmod(0)
    closed.chmod(0)
    try:
        box = Sudo(ready)
        with pytest.raises(StepFailed, match="free"):
            run_upgrade(ready, box)
        assert_untouched(ready, box)
        assert len(seen) == 1 and "sudo du" in box.output.getvalue()
    finally:
        closed.chmod(0o700)


def test_a_backup_of_the_same_name_is_not_touched(ready, monkeypatch):
    monkeypatch.setattr(upgrade.time, "strftime", lambda form: "20260101-000000")
    for place in (ready.backups / f"20260101-000000-{OLD}", ready.backups / f"20260101-000000-{OLD}.partial",
                  ready.data.parent / f".data.teamai-20260101-000000-{OLD}"):
        place.mkdir(parents=True)
        (place / "mine").touch()
        box = Box(ready)
        with pytest.raises(StepFailed, match="20260101-000000"):
            run_upgrade(ready, box)
        assert (place / "mine").exists() and not ready.journal.exists()
        assert not any("systemctl" in call for call in box.calls)
        shutil.rmtree(place)


def test_moves_by_root_are_on_the_disk_before_the_journal_says_so(ready, monkeypatch):
    order = []
    real = upgrade.sync_folder
    monkeypatch.setattr(upgrade, "sync_folder", lambda folder: (order.append(folder), real(folder)))

    class Seen(Box):
        def run(self, argv, **kwargs):
            if argv[:2] == ["sudo", "mv"]:
                order.append("move")
            return super().run(argv, **kwargs)
    with pytest.raises(StepFailed):
        run_upgrade(ready, Seen(ready, broken=(NEW,)))
    moves = [i for i, what in enumerate(order) if what == "move"]
    assert len(moves) == 2
    for i in moves:
        assert ready.operator_files.parent in order[i + 1:i + 3]


# --- recovering ---

@pytest.fixture
def moments(monkeypatch):
    """Makes each rename a moment at which a Box's power can go too."""
    now = []
    for name in ("rename", "replace"):
        real = getattr(os, name)

        def move(source, target, real=real):
            if now:
                now[0].moment()
            real(source, target)
            if now:
                now[0].moment()
        monkeypatch.setattr(os, name, move)
    return now


def cut_off(moments, box, act):
    """Runs it until the power goes. Whether it did."""
    moments[:] = [box]
    try:
        act()
    except PowerCut:
        return True
    except StepFailed:
        pass
    finally:
        moments.clear()
        box.cut = None
    return False


def boot(paths):
    """The computer starts again, and systemd starts what is in `app`."""
    box = Box(paths, running=False)
    if (paths.app / "backend").exists():
        box.started()
    return box


def settle(paths):
    """What the first stage does next time: `recover`, which may hand over to `finish-upgrade`."""
    box = boot(paths) if paths.root.parent.name.endswith("boot") else Box(paths, running=False)
    assert run("recover", box) == 0, box.output.getvalue()
    phase = journal.phase if (journal := upgrade.read_journal(paths)) else ""
    if phase == upgrade.HEALTHY:
        assert run("finish-upgrade", box) == 0, box.output.getvalue()
    assert box.active == "active"
    return phase


@pytest.mark.parametrize("restarted", ["", "boot"])
def test_recover_from_every_phase(tmp_path, teamai, moments, restarted):
    """The power goes at every command and rename of an upgrade in turn."""
    pattern = build(tmp_path / "pattern", teamai.token)
    before, phases, number = stored(pattern), [], 0
    while True:
        top = tmp_path / f"{number}{restarted}"
        shutil.copytree(tmp_path / "pattern", top, symlinks=True)
        paths = made_paths(top)
        paths.unit.write_text(service.unit_text(paths))  # it names the folders
        box = Box(paths, cut=number)
        if not cut_off(moments, box, lambda: run_upgrade(paths, box)):
            break
        if not paths.journal.exists():
            assert_old(paths, before)
            shutil.rmtree(top)
            number += 1
            continue
        phases.append(upgrade.read_journal(paths).phase)
        came_up = restarted and (paths.app / "backend").exists() and service.installed_version(paths) == NEW
        if settle(paths) == upgrade.HEALTHY:
            assert came_up or phases[-1] == upgrade.HEALTHY
            assert service.installed_version(paths) == NEW and (paths.data / "made-by-new").exists()
            assert not paths.journal.exists()
        else:
            assert not came_up
            assert_old(paths, before)
        shutil.rmtree(top)
        number += 1
    assert list(dict.fromkeys(phases)) == [upgrade.BACKUP, upgrade.SWITCH, upgrade.START, upgrade.HEALTHY]


@pytest.mark.parametrize("restarted", ["", "boot"])
def test_recover_that_is_cut_off_itself(tmp_path, teamai, moments, restarted):
    """From a start that failed, with the power going at every moment of `recover` in turn."""
    pattern = build(tmp_path / "pattern", teamai.token)
    before = stored(pattern)
    box = Box(pattern, cut=0)
    box.cut = None

    def start(*args, **kwargs):
        change(pattern)
        raise PowerCut
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(service, "start", start)
        with pytest.raises(PowerCut):
            run_upgrade(pattern, box)
    assert upgrade.read_journal(pattern).phase == upgrade.START
    # The journal and the backup name their folders, so each copy takes the pattern's place.
    kept = tmp_path / "kept"
    shutil.copytree(tmp_path / "pattern", kept, symlinks=True)
    phases, number = [], 0
    while True:
        shutil.rmtree(tmp_path / "pattern")
        shutil.copytree(kept, tmp_path / "pattern", symlinks=True)
        box = Box(pattern, running=False, cut=number)
        if not cut_off(moments, box, lambda: upgrade.recover(Ctx(box, pattern, State.load(pattern)))):
            break
        if pattern.journal.exists():
            if restarted and (pattern.app / "backend").exists() and pattern.data.exists() and pattern.config.exists():
                boot(pattern)
            again = Box(pattern, running=False)
            phases.append(upgrade.read_journal(pattern).phase)
            assert run("recover", again) == 0, again.output.getvalue()
        assert_old(pattern, before)
        aside = leftovers(pattern)
        assert len(aside) == 4 and (pattern.data.parent / aside[0] / "replaced/made-by-new").exists()
        number += 1
    assert list(dict.fromkeys(phases)) == [upgrade.START, upgrade.BACK, upgrade.RESTORED]


def test_a_data_folder_that_a_start_made_meanwhile_is_moved_aside_too(ready):
    """The power went between the two renames of the data folder, and the old version then started."""
    before = stored(ready)
    box = Box(ready, broken=(NEW,))
    real = os.rename

    def rename(source, target):
        real(source, target)
        if str(source) == str(ready.data):
            raise PowerCut
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "rename", rename)
        with pytest.raises(PowerCut):
            run_upgrade(ready, box)
    ready.data.mkdir()
    (ready.data / "runs.db").write_text("empty")
    box = Box(ready, running=False)
    assert run("recover", box) == 0
    assert_old(ready, before)
    [work] = ready.data.parent.glob(".data.teamai-*")
    assert sorted(p.name for p in work.iterdir()) == ["replaced", "replaced-2"]
    assert f"kept in {work}." in box.output.getvalue()  # the folder that holds both


def cut_and_booted(paths, phase, **how):
    """The new version came up with the computer."""
    run_cut_at_start(paths)
    if phase == "SWITCH":
        upgrade._write(paths, upgrade.read_journal(paths), upgrade.SWITCH)
    assert boot(paths).versions == [NEW]
    return Box(paths, **how)


@pytest.mark.parametrize("phase", ["START", "SWITCH"])
def test_a_new_version_that_works_after_a_power_cut_stays(ready, phase, execs):
    box = cut_and_booted(ready, phase, answers=())
    (ready.data / "flows/made-since.json").write_text("{}")
    (ready.operator_files / "flow/since.md").write_text("note")
    (ready.app / ".env").write_text("SINCE=1\n")
    before = stored(ready)
    assert run("recover", box) == 0, box.output.getvalue()
    [name] = backups(ready)
    assert str(ready.backups / name) in box.output.getvalue()
    assert execs[-1][1][-1] == "finish-upgrade" and upgrade.read_journal(ready).phase == upgrade.HEALTHY
    assert not any(call.startswith(("sudo", "systemctl --user stop")) for call in box.calls)
    assert run("finish-upgrade", box) == 0, box.output.getvalue()
    assert service.installed_version(ready) == State.load(ready).version == NEW
    assert {**stored(ready), "config": 0} == {**before, "config": 0} and (ready.config / "owner_token").exists()
    assert (ready.app / ".env").read_text() == "SINCE=1\n"
    assert backups(ready) == [name] and leftovers(ready) == []
    assert not ready.journal.exists() and not ready.previous.exists()


@pytest.mark.parametrize("unit, live, answer", [("same", True, None), ("older", True, "n"), ("older", True, "y"),
                                                ("older", False, None)])
def test_finishing_after_a_power_cut_asks_before_it_stops_live_work(ready, teamai, unit, live, answer):
    box = cut_and_booted(ready, "START", answers=[answer] if answer else [])
    if unit == "older":
        ready.unit.write_text(service.unit_text(ready).replace("TimeoutStopSec=20\n", ""))
    if live:
        teamai.answers["/api/workflows"] = LIVE
    assert run("recover", box) == (answer == "n")
    assert ("Leaflets" in box.output.getvalue()) == bool(answer)
    assert upgrade.read_journal(ready).phase == (upgrade.START if answer == "n" else upgrade.HEALTHY)


def test_going_back_says_first_what_goes_where_and_enter_means_no(ready):
    run_cut_at_start(ready)
    before = stored(ready)
    box = Box(ready, answers=[""], running=False)
    assert run("recover", box) == 1
    shown = box.output.getvalue()
    asked = shown[:shown.index(f"Go back to TeamAI {OLD}? [y/N]")]
    assert "It is not running" in asked and "Nothing was changed" in shown
    assert not any(call.startswith(("sudo", "systemctl --user st")) for call in box.calls)
    assert stored(ready) == before and upgrade.read_journal(ready).phase == upgrade.START
    box = Box(ready, running=False)
    assert run("recover", box) == 0
    places = {str(place) for name in PLACES for place in getattr(ready, name).parent.glob(".*.teamai-*/replaced")}
    assert len(places) == 4 and all(place in asked for place in places)
    [settings] = ready.backups.glob("*.settings")
    assert str(settings) in asked


@pytest.mark.parametrize("phase", ["START", "SWITCH"])
@pytest.mark.parametrize("running", [True, False])
def test_work_done_since_a_power_cut_is_kept(ready, teamai, running, phase):
    """Whether the new version answers now says nothing about its use."""
    box = cut_and_booted(ready, phase, running=running)
    if running:
        teamai.sandbox = None
    (ready.data / "flows/made-since.json").write_text("{}")
    (ready.operator_files / "flow/since.md").write_text("note")
    (ready.app / ".env").write_text("SINCE=1\n")
    (ready.app / "config/models.yaml").write_text("models: [{id: since}]\n")
    (ready.app / ".claude/agents/teamai").mkdir(parents=True)
    (ready.app / ".claude/agents/teamai/since.md").write_text("agent")
    assert run("recover", box) == 0, box.output.getvalue()
    shown = box.output.getvalue()
    assert service.installed_version(ready) == OLD and not (ready.data / "flows/made-since.json").exists()
    [data] = ready.data.parent.glob(".data.teamai-*/replaced")
    [notes] = ready.operator_files.parent.glob(".operator.teamai-*/replaced")
    assert (data / "flows/made-since.json").exists() and str(data) in shown
    assert (notes / "flow/since.md").exists() and str(notes) in shown

    assert not ready.next.exists()
    [settings] = ready.backups.glob("*.settings")
    assert str(settings) in shown and stat.S_IMODE(settings.stat().st_mode) == 0o700
    assert (settings / ".env").read_text() == "SINCE=1\n"
    assert stat.S_IMODE((settings / ".env").stat().st_mode) == 0o600
    assert "since" in (settings / "config/models.yaml").read_text()
    assert (settings / ".claude/agents/teamai/since.md").exists()


def test_work_done_when_going_back_was_cut_off_is_kept_aside_too(ready):
    """The old program was back, the data not yet, and the computer started it."""
    run_cut_at_start(ready)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(upgrade, "_put_folder_back", lambda *a: (_ for _ in ()).throw(PowerCut()))
        with pytest.raises(PowerCut):
            run("recover", Box(ready, running=False))
    assert upgrade.read_journal(ready).phase == upgrade.BACK
    box = boot(ready)
    (ready.data / "flows/made-since.json").write_text("{}")
    assert box.versions == [OLD] and run("recover", box) == 0
    [aside] = ready.data.parent.glob(".data.teamai-*/replaced")
    assert (aside / "flows/made-since.json").exists() and str(aside) in box.output.getvalue()


@pytest.mark.parametrize("starts", [True, False])
def test_recover_after_everything_was_put_back(ready, starts):
    """The power went before what was replaced was deleted. Whether the old version was used since is not
    known, nor whether the new one was before."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(upgrade, "_clean", lambda *a: (_ for _ in ()).throw(PowerCut()))
        with pytest.raises(PowerCut):
            run_upgrade(ready, Box(ready, broken=(NEW,)))
    journal = upgrade.read_journal(ready)
    assert (journal.phase, journal.keep) == (upgrade.RESTORED, False)
    (ready.data / "flows/made-since.json").write_text("{}")
    box = Box(ready, running=False, broken=() if starts else (OLD,))
    assert run("recover", box) == 0
    shown = box.output.getvalue()
    assert (ready.data / "flows/made-since.json").exists()
    kept = leftovers(ready)
    assert len(kept) == 4 and all(name in shown for name in kept)
    assert "as it was before the upgrade" not in shown
    assert starts or str(Path(journal.backup)) in shown


def test_recover_asks_only_for_what_it_may_run(ready):
    run_cut_at_start(ready)
    box = Box(ready, running=False)
    assert run("recover", box) == 0
    shown = box.output.getvalue()
    assert "sudo mv" in shown and "sudo du" not in shown and "--create" not in shown


def run_cut_at_start(paths):
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(service, "start", lambda *a, **k: (_ for _ in ()).throw(PowerCut()))
        with pytest.raises(PowerCut):
            run_upgrade(paths, Box(paths))


def test_recover_asks_before_it_stops_live_work(ready, teamai):
    run_cut_at_start(ready)
    upgrade._write(ready, upgrade.read_journal(ready), upgrade.BACK)
    teamai.answers["/api/workflows"] = LIVE
    box = Box(ready, answers=["y", ""])
    assert run("recover", box) == 1
    assert "Leaflets" in box.output.getvalue() and service.installed_version(ready) == NEW
    assert not any(call.startswith(("sudo", "systemctl --user st")) for call in box.calls)


def test_a_no_in_recover_changes_nothing(ready):
    run_cut_at_start(ready)
    before = stored(ready)
    box = Box(ready, answers=["n"], running=False)
    assert run("recover", box) == 1
    assert box.calls == [] and stored(ready) == before and ready.journal.exists()


def test_a_backup_that_is_not_complete_is_never_put_back(ready):
    run_cut_at_start(ready)
    [name] = backups(ready)
    (ready.backups / name).rename(ready.backups / f"{name}.partial")
    before = stored(ready)
    box = Box(ready, running=False)
    assert run("recover", box) == 1
    assert box.calls == [] and stored(ready) == before and ready.journal.exists()


def test_recover_when_the_record_is_in_the_folder_being_put_back(ready):
    before = stored(ready)
    box = Box(ready, broken=(NEW,))
    real = os.rename

    def rename(source, target):
        real(source, target)
        if str(source) == str(ready.config):
            raise PowerCut
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "rename", rename)
        with pytest.raises(PowerCut):
            run_upgrade(ready, box)
    assert not ready.config.exists()
    assert run("recover", Box(ready, running=False)) == 0
    assert_old(ready, before)


def test_recover_with_nothing_to_do(ready):
    box = Box(ready)
    assert run("recover", box) == 0 and box.calls == []


@pytest.mark.parametrize("text", ["", "{}", '{"phase": "fly"}', '{"from": 1}'])
def test_a_journal_that_makes_no_sense_changes_nothing(ready, text):
    ready.journal.write_text(text)
    box = Box(ready)
    assert run("recover", box) == 1
    assert box.calls == [] and ready.journal.exists() and str(ready.journal) in box.output.getvalue()


@pytest.mark.parametrize("command", ["install", "setup", "uninstall"])
def test_an_interrupted_upgrade_comes_first(ready, command):
    run_cut_at_start(ready)
    box = Box(ready, running=False)
    assert run(command, box) == 1
    assert box.calls == [] and cli.COMMAND in box.output.getvalue()


# --- after the switch, in the new version ---

def healthy(paths, box=None, **recorded):
    """Up to where the new version's Python takes over."""
    state = State.load(paths)
    for key, value in recorded.items():
        setattr(state, key, value)
    state.save()
    box = box or Box(paths)
    run_upgrade(paths, box)
    return box


@pytest.fixture
def setups(monkeypatch):
    """The runs of the Operator's setup; `error` makes one fail."""
    class Setups(list):
        error = None
    ran = Setups()

    def operator_setup(sys, paths, state):
        ran.append(list(state.agents))
        state.setup_pending = True
        state.save()
        if ran.error:
            raise ran.error
        state.setup_pending = False
        state.save()
    monkeypatch.setattr(subscription, "operator_setup", operator_setup)
    return ran


@pytest.mark.parametrize("new, recorded, expected", [
    ({}, {"agents": ["claude", "codex"]}, 0),
    ({"setup": "setup 2\n"}, {"agents": ["claude"]}, 1),
    ({"codex": "0.170.0"}, {"agents": ["codex"]}, 1),
    ({"codex": "0.170.0"}, {"agents": ["claude"]}, 0),
    ({}, {"agents": ["claude"], "setup_pending": True}, 1),
    ({"setup": "setup 2\n"}, {"agents": []}, 0),
    ({"setup": "setup 2\n"}, {"agents": ["claude"], "skipped": ["subscription"], "setup_pending": True}, 0),
])
def test_the_operator_is_set_up_again_only_when_needed(ready, setups, new, recorded, expected):
    release(ready.next, NEW, **new)
    box = healthy(ready, **recorded)
    assert setups == []
    assert run("finish-upgrade", box) == 0
    assert len(setups) == expected


@pytest.mark.parametrize("python, recorded, expected", [
    ("3.11", {}, 1), ("", {}, 1), (None, {}, 0), ("3.11", {"skipped": ["subscription"]}, 1), ("3.11", {"agents": []}, 0)])
def test_the_operator_is_set_up_again_for_another_python(ready, setups, python, recorded, expected):
    """The computer got a new one since: None is the one it has. With one sign-in of two the Operator works."""
    python = subscription.python_version() if python is None else python
    box = healthy(ready, **{"agents": ["claude"], "operator_python": python, **recorded})
    assert run("finish-upgrade", box) == 0
    assert len(setups) == expected


def test_a_failed_repair_marks_the_subscription_once(ready, setups):
    setups.error = StepFailed("no network")
    box = healthy(ready, agents=["claude"], operator_python="3.11", skipped=["subscription"])
    assert run("finish-upgrade", box) == 0
    assert State.load(ready).skipped == ["subscription"]


@pytest.mark.parametrize("theirs, copied, agents, expected", [
    ("binary 2", "binary 1", ["claude"], 1),
    ("binary 1", "binary 1", ["claude"], 0),
    ("binary 1", None, ["claude"], 1),  # a record from before it was kept
    ("binary 2", "binary 1", ["codex"], 0),
    (None, "binary 1", ["claude"], 0),  # the person removed theirs: the Operator's copy stays
])
def test_the_operator_gets_a_changed_claude(ready, setups, theirs, copied, agents, expected):
    if theirs:
        real = Path.home() / "versions/claude"
        real.parent.mkdir()
        real.write_text(theirs)
        real.chmod(0o755)
        (Path.home() / ".local/bin").mkdir(parents=True)
        (Path.home() / ".local/bin/claude").symlink_to(real)
    box = healthy(ready, agents=agents, claude_copied=hashlib.sha256(copied.encode()).hexdigest() if copied else "")
    assert run("finish-upgrade", box) == 0
    assert len(setups) == expected


@pytest.mark.parametrize("error", [StepFailed("no network"), cli.Declined("sudo bash x")])
def test_an_operator_setup_that_fails_keeps_the_new_version(ready, setups, error):
    release(ready.next, NEW, setup="setup 2\n")
    setups.error = error
    box = healthy(ready, agents=["claude"])
    assert run("finish-upgrade", box) == 0
    state = State.load(ready)
    assert service.installed_version(ready) == state.version == NEW and state.skipped == ["subscription"]
    assert not ready.journal.exists() and "teamai setup" in box.output.getvalue()


def test_finishing_that_is_cut_off_runs_again(ready, setups):
    release(ready.next, NEW, setup="setup 2\n")
    setups.error = PowerCut()
    box = healthy(ready, agents=["claude"])
    with pytest.raises(PowerCut):
        run("finish-upgrade", box)
    setups.error = None
    assert run("recover", box) == 0 and run("finish-upgrade", box) == 0
    assert len(setups) == 2 and not ready.journal.exists() and State.load(ready).version == NEW


def test_a_changed_unit_and_command_are_put_in_place(ready, monkeypatch):
    box = healthy(ready)
    ready.unit.write_text(service.unit_text(ready).replace("TimeoutStopSec=20\n", ""))
    ready.command.write_text("older command")
    calls = len(box.calls)
    assert run("finish-upgrade", box) == 0
    assert ready.unit.read_text() == service.unit_text(ready)
    assert box.calls[-1].startswith("sudo install") and "systemctl --user restart teamai" in box.calls[calls:]


def test_a_step_that_is_refused_does_not_stop_the_rest(ready):
    box = healthy(ready, Box(ready, answers=["y", "n"]))
    ready.command.write_text("older command")
    assert run("finish-upgrade", box) == 0
    assert not ready.journal.exists() and State.load(ready).version == NEW
    assert cli.COMMAND in box.output.getvalue()


def test_an_install_that_was_not_finished_goes_on(ready, monkeypatch):
    box = healthy(ready, finished=False)
    assert run("finish-upgrade", box) == 0
    assert State.load(ready).finished and f"TeamAI {NEW} is installed" in box.output.getvalue()


def test_finish_upgrade_without_one(ready):
    assert run("finish-upgrade", Box(ready)) == 1
    run_cut_at_start(ready)
    assert run("finish-upgrade", Box(ready, running=False)) == 1 and ready.journal.exists()


# --- `install`, run from app.next ---

def test_install_from_app_next_upgrades(ready, monkeypatch, tmp_path):
    (tmp_path / "link").symlink_to(ready.root)
    monkeypatch.setattr(cli, "PROGRAM", tmp_path / "link/app.next")
    assert run("install", Box(ready)) == 0
    assert service.installed_version(ready) == NEW and ready.previous.exists()


def test_install_from_app_next_over_the_same_version(ready, monkeypatch, execs):
    monkeypatch.setattr(cli, "PROGRAM", ready.next)
    release(ready.next, OLD)
    box = Box(ready)
    assert run("install", box) == 0
    assert "already" in box.output.getvalue() and box.calls == [] and execs == []


def test_install_from_app_next_without_an_app(ready, monkeypatch, execs):
    monkeypatch.setattr(cli, "PROGRAM", ready.next)
    shutil.rmtree(ready.app)
    box = Box(ready, running=False)
    assert run("install", box) == 1
    assert f"no TeamAI in {ready.app}" in box.output.getvalue() and cli.COMMAND in box.output.getvalue()
    assert box.calls == [] and execs == []


def test_a_version_that_never_ran_is_replaced(ready, monkeypatch, execs):
    monkeypatch.setattr(cli, "PROGRAM", ready.next)
    state = State.load(ready)
    state.version, state.finished = "", False
    state.save()
    box = Box(ready, answers=[], running=False)
    assert run("install", box) == 0, box.output.getvalue()
    assert execs[0][1][-1] == "install" and "never" in box.output.getvalue()
    assert service.installed_version(ready) == NEW and (ready.app / ".env").exists()
    assert box.versions == [] and backups(ready) == []
    assert not ready.previous.exists() and not ready.journal.exists()


def test_replacing_that_is_cut_off_is_finished(tmp_path, teamai, moments):
    pattern = build(tmp_path / "pattern", teamai.token)
    state = State.load(pattern)
    state.version = ""
    state.save()
    number, seen = 0, False
    while True:
        shutil.copytree(tmp_path / "pattern", tmp_path / str(number), symlinks=True)
        paths = made_paths(tmp_path / str(number))
        box = Box(paths, running=False, cut=number)
        if not cut_off(moments, box, lambda: run_upgrade(paths, box)):
            break
        if paths.journal.exists():
            seen = True
            assert run("recover", Box(paths, running=False)) == 0
            assert service.installed_version(paths) == NEW and not paths.journal.exists()
            assert not paths.previous.exists() and (paths.app / ".env").exists()
        number += 1
    assert seen


# --- the running program's own files move ---

def test_the_pinned_codex_is_found_in_the_real_file():
    assert upgrade.pinned_codex(BACKEND.parent) == subscription.CODEX_VERSION


def test_the_new_program_takes_over_with_the_lock(tmp_path):
    """The real os.execv: descriptor 9 stays, and the program runs from the new `app`."""
    home, app = tmp_path / "home", tmp_path / "opt/app"
    python = app / "backend/.venv/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text('#!/bin/sh\necho "$PWD $*"\nflock -n 9 && echo same lock\n'
                      'flock -n "$HOME" true || echo held\n')
    python.chmod(0o755)
    code = ("import sys\nfrom pathlib import Path\nfrom app.installer import upgrade\n"
            "from app.installer.state import Paths\nfrom app.installer.system import hold_lock\n"
            "from tests.installer.fakes import made_paths\n"
            "hold_lock(Path.home())\nupgrade.hand_over(made_paths(Path(sys.argv[1])), 'finish-upgrade')\n")
    done = subprocess.run([sys.executable, "-c", code, str(tmp_path)], cwd=BACKEND, text=True, capture_output=True,
                          env={**os.environ, "HOME": str(home)}, timeout=30)
    assert done.stdout == f"{app}/backend -m app.installer finish-upgrade\nsame lock\nheld\n", done.stderr


LATE = """\
import os, sys
import app.installer.cli
from pathlib import Path
from app.installer import service, upgrade
assert not [m for m in ("yaml", "httpx") if m in sys.modules], "loaded by the import"
from app.installer.state import State
from app.installer.system import StepFailed
sys.path.append(sys.argv[1])
from tests.installer import test_upgrade as t
top, base, ending = Path(sys.argv[2]), sys.argv[3], sys.argv[4]
service.BASE, service.POLL_S, service.SYSTEM_ROOT = base, 0.01, top / "system"
paths = t.made_paths(top)
assert Path(upgrade.__file__).is_relative_to(paths.next), upgrade.__file__
late, switched = [], []
def heard(event, args):
    if event == "import" and switched:
        late.append(args[0])
sys.addaudithook(heard)
switch = upgrade._switch
def watched(paths):
    switched.append(True)
    switch(paths)
upgrade._switch = watched
def handed(file, argv):
    print("handed over")
os.execv = handed
box = t.Box(paths, broken=(t.NEW,) if ending == "back" else ())
try:
    upgrade.upgrade(app.installer.cli.Ctx(box, paths, State.load(paths)), t.NEW)
except StepFailed as error:
    print(str(error).splitlines()[0])
assert switched
print("late:", late)
"""


@pytest.mark.parametrize("ending, said", [("on", "handed over"), ("back", f"TeamAI {OLD} runs again")])
def test_upgrade_imports_nothing_late(ready, teamai, ending, said):
    """The program runs from app.next, as for real, and its files move under it."""
    copied = ready.next / "backend/app"
    shutil.copytree(BACKEND / "app/installer", copied / "installer", dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("__init__.py", "hostprep.py"):
        shutil.copy(BACKEND / "app" / name, copied / name)
    done = subprocess.run([sys.executable, "-c", LATE, str(BACKEND), str(ready.root.parent), service.BASE, ending],
                          cwd=ready.next / "backend", text=True, capture_output=True, timeout=60,
                          env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})
    assert done.returncode == 0, done.stderr
    assert said in done.stdout and done.stdout.endswith("late: []\n"), done.stdout


def test_upgrade_does_not_import_what_belongs_to_the_new_program():
    done = subprocess.run(
        [sys.executable, "-c", "import sys, app.installer.upgrade\n"
         "print([m for m in ('yaml', 'httpx', 'app.installer.merge', 'app.installer.subscription', "
         "'app.installer.vpn') if m in sys.modules])"], cwd=BACKEND, capture_output=True, text=True, timeout=30)
    assert done.stdout == "[]\n", done.stderr


