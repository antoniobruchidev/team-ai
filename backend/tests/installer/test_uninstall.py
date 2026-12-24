"""Uninstalling and coming back, with real folders under tmp_path. The commands that read and copy files
run for real there, without their sudo; those that delete, and what belongs to the system, are made up."""
import io
import itertools
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from app.installer import cli, phone, service, subscription, uninstall, upgrade
from app.installer.cli import Ctx
from app.installer.state import State, env_get
from app.installer.system import Result, StepFailed, System

from .fakes import ServiceSystem, made_paths
from .test_upgrade import LIVE, PowerCut, moments, release  # noqa: F401 (a fixture)

BACKEND = Path(__file__).resolve().parents[2]
USER = "harness-operator"
AS_OPERATOR = f"sudo -u {USER} -H "
REAL = {"cp", "git", "tar", "du", "sh", "chmod"}
UNPACK = str(BACKEND / "app/installer/unpack.py")
SERVED = {"TCP": {"443": {"HTTPS": True}},
          "Web": {"box.example.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:7440"}}}}}
ALL = ("y", "", "y")  # remove it, keep the data, allow the commands


class Computer(ServiceSystem):
    """One with the Operator's user. `cut` counts down to a power cut, with `late` only from the end of
    the Operator's user on. Each file that rm deletes counts too."""

    def __init__(self, paths, answers=ALL, results=None, running=True, cut=None, served=SERVED, late=False):
        super().__init__(list(answers), {"tailscale serve status": Result(0, json.dumps(served), ""),
                                         "sudo userdel": Result(0, "", ""), **(results or {})}, paths.log, running)
        self.paths, self.top, self.cut = paths, paths.root.parent, cut
        self.late = late
        self.processes = True  # the Operator's user has some
        self.as_root: list[list[str]] = []  # what ran through sudo
        self.disks: list[Path] = []

    def moment(self) -> None:
        if self.cut is not None and not (self.late and USER in etc(self.paths, "passwd").read_text()):
            self.cut -= 1
            if self.cut < 0:
                raise PowerCut

    def inside(self, argv) -> None:
        assert all(word.startswith(str(self.top)) for word in argv if word.startswith("/")), argv

    def run(self, argv, **kwargs) -> Result:
        self.moment()
        if argv[0] == "sudo":
            self.as_root.append(argv)
        result = super().run(argv, **kwargs)
        if result == Result(0, "", ""):
            result = self.act(argv, kwargs)
        self.moment()
        return result

    def act(self, argv, kwargs) -> Result:
        plain = argv
        while plain[0] == "sudo":
            plain = plain[1:]
            while plain[0].startswith("-"):
                plain = plain[2:] if plain[0] in ("-u", "-g") else plain[1:]
        name, etc = plain[0], self.top / "system/etc"
        if name == "/usr/bin/python3":
            assert plain[1:3] == ["-I", UNPACK] and argv[:2] in (["sudo", "-u"], ["sudo", "sudo"])
            self.inside(plain[3:])
            return System.run(self, [sys.executable, *plain[1:]], **kwargs)
        if name == "find":
            self.inside([word for word in plain if word not in ("/", "!")])
            if argv[:4] == ["sudo", "-u", USER, "-H"]:
                return System.run(self, plain, **kwargs)
            if plain[-1] == "-delete":
                self.empty(Path(plain[1]), {Path(plain[i + 1]) for i, word in enumerate(plain) if word == "-path"})
            return Result(0, "", "")
        if name == "du" and argv[0] == "sudo" and argv[1] == "du":
            assert all(".kept-" in word for word in argv[5:]), argv
            return System.run(self, plain, **kwargs)
        if name in REAL:
            assert argv[0] != "sudo" or " ".join(argv).startswith((AS_OPERATOR, "sudo sudo -u ")), argv
            self.inside([word for word in plain[1:] if word != plain[2]] if name == "sh" else plain)
            return System.run(self, plain, **kwargs)
        if name == "pkill":
            had, self.processes = self.processes, False
            return Result(0 if had else 1, "", "")
        if name == "userdel":
            assert not self.processes
            (etc / "passwd").write_text("root:x:0:0::/root:/bin/sh\n")
        elif name == "groupdel":
            assert USER not in (etc / "passwd").read_text()
            (etc / "group").write_text("root:x:0:\n")
        elif name == "mkdir":
            assert argv[:5] == ["sudo", "mkdir", "-m", "700", "--"]
            self.inside(plain)
            for word in plain[4:]:
                Path(word).mkdir(0o700)
        elif name == "mv":
            assert argv[:4] == ["sudo", "mv", "-T", "--"] and len(argv) == 6
            self.inside(plain)
            source, target = map(Path, plain[3:])
            assert not os.path.lexists(target) and not source.is_symlink()
            assert not any(disk.is_relative_to(source) for disk in self.disks)
            mode = source.stat().st_mode
            source.chmod(0o700)  # root may move what is closed
            os.rename(source, target)
            target.chmod(stat.S_IMODE(mode))
        elif name in ("rm", "rmdir"):
            assert argv[0] == "sudo"
            self.inside(plain)
            for word in plain[1:]:
                path = Path(word)
                if not word.startswith("/") or not os.path.lexists(path):
                    continue
                if name == "rmdir":
                    path.rmdir()
                elif path.is_dir() and not path.is_symlink():
                    assert "-rf" in plain and not any(disk.is_relative_to(path) for disk in self.disks)
                    self.remove(path)
                else:
                    path.unlink()
        return Result(0, "", "")

    def remove(self, folder: Path) -> None:
        """As root, so also what is closed."""
        folder.chmod(0o700)
        for path in sorted(folder.iterdir()):
            if path.is_dir() and not path.is_symlink():
                self.remove(path)
            else:
                path.unlink()
                self.moment()
        folder.rmdir()

    def empty(self, folder: Path, stays: set[Path]) -> None:
        for path in folder.glob("lost+found"):
            path.chmod(0o700)
        for path in sorted(folder.rglob("*"), reverse=True):
            if path not in stays and not any(path.is_relative_to(other) for other in self.disks if other != folder):
                path.rmdir() if path.is_dir() and not path.is_symlink() else path.unlink()

    @property
    def shown(self) -> str:
        return self.output.getvalue()


def ran(box, *starts) -> list[str]:
    return [call for call in box.calls if call.startswith(starts)]


@pytest.fixture
def paths(tmp_path):
    made = made_paths(tmp_path)
    return replace(made, operator_files=tmp_path / "system/var/lib/harness/operator",
                   log=tmp_path / "home/state/teamai/install.log")


@pytest.fixture(autouse=True)
def _here(monkeypatch):
    monkeypatch.setattr(cli, "hold_lock", lambda home: None)
    monkeypatch.setattr(os, "fsync", lambda file: None)
    monkeypatch.setattr(uninstall, "POLL_S", 0.001)
    monkeypatch.chdir(BACKEND)
    seconds = itertools.count(100000)  # so that no test waits for the next second to name an archive
    monkeypatch.setattr(uninstall.time, "strftime", lambda form: f"20260102-{next(seconds)}")
    names = ("data folder and settings",)
    monkeypatch.setattr(cli, "STEPS", [step for step in cli.STEPS if step.name in names])


def write(file: Path, text: str, mode: int = 0o600) -> Path:
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)
    file.chmod(mode)
    return file


MODELS = "models:\n  - {id: a, provider: p, input_per_m: 1}\n  - {id: b, provider: p, input_per_m: 1}\n"


@pytest.fixture
def ready(paths, teamai, system_root, tmp_path):
    """An installed TeamAI with things in it, and all that the installer adds."""
    release(paths.app, "0.4.0", models=MODELS)
    commit(paths.app)
    write(paths.app / ".env", "OPENAI_API_KEY='sk-mine'\nHARNESS_PUBLIC_URL='https://box.example.ts.net'\n")
    write(paths.app / "config/local-models.yaml", "models: [{id: own}]\n")
    write(paths.app / "config/models.yaml", MODELS.replace("id: a, provider: p, input_per_m: 1",
                                                           "id: a, provider: p, input_per_m: 9"))
    write(paths.app / ".claude/agents/teamai/helper.md", "agent")
    write(paths.data / "runs.db", "runs")
    write(paths.tickets / "one.md", "ticket")
    write(paths.config / "owner_token", teamai.token)
    write(paths.log, "from the install\n")
    write(paths.unit, service.unit_text(paths))
    write(paths.command, service.command_text(paths))
    operator_parts(system_root)
    write(system_root / "etc/apparmor.d/teamai-bwrap", "ours")
    write(system_root / "etc/systemd/system/user@.service.d/teamai-delegate.conf", service.DELEGATION)
    write(system_root / "var/lib/systemd/linger" / service.account(), "")
    state = State.load(paths)
    state.version, state.finished, state.phone, state.agents = "0.4.0", True, "yes", ["claude", "codex"]
    state.serve_port, state.added_profiles, state.added_delegation = 443, ["teamai-bwrap"], True
    state.save()
    return paths


def commit(app: Path) -> None:
    for argv in (["init", "-q"], ["add", "config"], ["commit", "-qm", "x"]):
        subprocess.run(["git", "-C", app, "-c", "user.name=x", "-c", "user.email=x@example.com", *argv], check=True)


def operator_parts(system: Path) -> None:
    write(system / "etc/passwd", f"root:x:0:0::/root:/bin/sh\n{USER}:x:990:990::/var/lib/{USER}:/bin/bash\n", 0o644)
    write(system / "etc/group", f"root:x:0:\n{USER}:x:{os.getgid()}:{service.account()}\n", 0o644)
    write(system / "etc/sudoers.d/harness-operator", "rule")
    harness, home = system / "var/lib/harness", system / "var/lib/harness-operator"
    write(harness / "repos/tool/main.py", "code")
    write(harness / "repos/tool/auth.json", "a file of the project")
    write(harness / "repos/tool/.codex/deep/er/auth.json", "ordinary")
    write(harness / "repos/tool/.codex/auth.json", "LOGIN")
    write(harness / "repos/tool/.claude/x/.credentials.json", "LOGIN")
    write(harness / "repos/tool/.credentials.json", "ordinary too")
    (harness / "repos/tool/etc").symlink_to("/etc")
    (harness / "repos/tool/up").symlink_to("../../../../..")
    write(harness / "repos/tool/--checkpoint-action=exec=sh\n", "odd name")
    write(harness / "operator/flow/memory/MEMORY.md", "notes", 0o640)
    write(harness / "operator/flow/private.json", "of the person, closed", 0o600)
    (harness / "operator/flow/memory").chmod(0o2770)
    write(home / ".claude/projects/-opt/one.jsonl", "talk")
    write(home / ".claude/projects/.credentials.json", "LOGIN")
    write(home / ".claude/.credentials.json", "LOGIN")
    write(home / ".codex/sessions/2026/two.jsonl", "codex talk")
    write(home / ".codex/sessions/auth.json", "ordinary")
    write(home / ".codex/auth.json", "LOGIN")


def lib(paths, name="") -> Path:
    return paths.root.parent / "system/var/lib" / name


def etc(paths, name) -> Path:
    return paths.root.parent / "system/etc" / name


def run(box, command="uninstall") -> int:
    return cli.main([command], box, box.paths)


def archives(paths, pattern="*.tar") -> list[Path]:
    return sorted((paths.data / "operator-archive").glob(pattern))


def contents(archive: Path) -> dict[str, str | None]:
    with tarfile.open(archive) as tar:
        return {m.name: tar.extractfile(m).read().decode() if m.isreg() else None for m in tar}


def tree(folder: Path, modes=True) -> dict:
    """Everything in a folder, itself included. Not the log, which every run writes."""
    return {str(path.relative_to(folder)): (path.lstat().st_mode if modes else None, os.readlink(path)
            if path.is_symlink() else path.read_bytes() if path.is_file() else None)
            for path in [folder, *folder.rglob("*")] if path.name not in ("state", "teamai", "install.log")}


def everything(top: Path) -> dict:
    return {name: tree(top / name) for name in ("home", "opt", "system") if (top / name).exists()}


def assert_removed(paths):
    for gone in (paths.root, paths.command, paths.unit, lib(paths, "harness"), lib(paths, USER),
                 etc(paths, "sudoers.d/harness-operator"), etc(paths, "apparmor.d/teamai-bwrap"),
                 etc(paths, "systemd/system/user@.service.d/teamai-delegate.conf")):
        assert not os.path.lexists(gone), gone
    assert USER not in etc(paths, "passwd").read_text() + etc(paths, "group").read_text()


# --- a unit that the person put in place of ours ---

@pytest.mark.parametrize("answers", [ALL, ["y", "delete", "y"]])
def test_a_unit_of_the_person_stays_and_the_uninstall_finishes(ready, teamai, answers):
    teamai.answers["/api/workflows"] = [{"slug": "a", "name": "Leaflets", "run": "running", "operator": True}]
    theirs = "[Service]\nWorkingDirectory=/home/someone/team-ai/backend\nExecStart=/bin/true\n"
    ready.unit.write_text(theirs)
    box = Computer(ready, answers)
    assert run(box) == 0
    assert ready.unit.read_text() == theirs and not ready.root.exists() and not ready.command.exists()
    assert not [call for call in box.calls if call.startswith("systemctl --user") and
                call.split()[2] in ("stop", "disable")]
    removes = box.shown[box.shown.index("This removes:"):box.shown.index("This stays")]
    assert str(ready.unit) not in removes and "Leaflets" not in box.shown
    end = box.shown[box.shown.index("TeamAI", box.shown.index("Removing the program")):]
    assert str(ready.unit) in end and "did not write" in end


# --- the questions ---

def test_the_list_comes_first_and_no_changes_nothing(ready, tmp_path):
    before = everything(tmp_path)
    for answers in (["n"], [""]):
        box = Computer(ready, answers)
        assert run(box) == 0
        assert everything(tmp_path) == before
        assert box.calls == ["tailscale serve status --json"]
    for named in (ready.unit, ready.root, ready.command, USER, lib(ready, "harness"), "teamai-bwrap", "443",
                  ready.data, ready.config, ready.tickets, "Tailscale", "Claude Code", "Codex", "transcribe", "uv",
                  "disable-linger"):
        assert str(named) in box.shown, named


def test_a_no_to_the_sudo_commands_changes_nothing(ready, tmp_path):
    before = everything(tmp_path)
    box = Computer(ready, ["y", "", "n"])
    assert run(box) == 1
    assert everything(tmp_path) == before and box.active == "active"
    assert ran(box, "sudo", "systemctl") == []


def test_every_sudo_command_was_shown_before_the_first_ran(ready):
    box = Computer(ready)
    assert run(box) == 0, box.shown
    assert box.shown.count("Allow these commands?") == 1
    question = box.shown.index("Allow these commands?")
    assert len(box.as_root) > 10
    for argv in box.as_root:
        assert f"    {shlex.join(argv)}\n" in box.shown[:question]


def test_live_work_is_named_and_enter_means_no(ready, teamai, tmp_path):
    teamai.answers["/api/workflows"] = LIVE
    box = Computer(ready, ["y", "", ""])
    assert run(box) == 1
    assert "Leaflets" in box.shown and "Posters" in box.shown and "Quiet" not in box.shown
    assert ran(box, "sudo", "systemctl") == [] and "Nothing was changed" in box.shown


def test_a_teamai_that_is_stopped(ready):
    box = Computer(ready, running=False)
    assert run(box) == 0, box.shown
    assert_removed(ready)


def test_an_interrupted_upgrade_comes_first(ready):
    write(ready.journal, "{}")
    box = Computer(ready)
    assert run(box) == 1 and box.calls == []


# --- what goes and what stays ---

def test_everything_the_installer_made_goes_and_the_data_stays(ready):
    kept = {name: tree(getattr(ready, name)) for name in ("data", "tickets")}
    box = Computer(ready)
    assert run(box) == 0, box.shown
    assert_removed(ready)
    assert tree(ready.tickets) == kept["tickets"] and (ready.data / "runs.db").read_text() == "runs"
    assert (ready.config / "owner_token").exists()
    assert ran(box, "sudo tailscale") == ["sudo tailscale serve --https=443 off"]
    assert not any("tailscale" in call and "reset" in call for call in box.calls)  # it would close others' too
    assert ran(box, "sudo apparmor_parser") == [f"sudo apparmor_parser -R {etc(ready, 'apparmor.d/teamai-bwrap')}"]
    assert ran(box, "sudo loginctl") == []
    state = State.load(ready)  # the marker by which an install knows the data
    # and what waits for the next Operator
    assert state.path.exists() and state == State(state.path, to_restore=[archives(ready)[0].name])
    end = box.shown[box.shown.index("Allow these commands?"):]
    for place in (ready.data, ready.config, ready.log):
        assert str(place) in end  # where secrets remain
    assert service.COMMAND in end


def test_failed_runs_of_the_sandbox_do_not_stay_loaded(ready):
    """systemd keeps a unit that failed until somebody says that they have seen it."""
    box = Computer(ready)
    assert run(box) == 0
    calls = ran(box, "systemctl")
    assert calls.index("systemctl --user reset-failed teamai*") > calls.index("systemctl --user disable --now teamai")


def test_the_order(ready):
    box = Computer(ready)
    assert run(box) == 0
    wanted = ["systemctl --user disable --now teamai", "sudo pkill", f"{AS_OPERATOR}tar", "sudo find",
              "sudo rm -f -- " + str(etc(ready, "sudoers.d/harness-operator")), "sudo userdel", "sudo groupdel",
              "sudo rm -rf", f"sudo rm -f -- {ready.command}", f"sudo rmdir -- {ready.root}"]
    places = [next(i for i, call in enumerate(box.calls) if call.startswith(start)) for start in wanted]
    assert places == sorted(places)
    assert places[-1] == len(box.calls) - 1
    assert box.folders[places[2]] == "/"  # the Operator cannot enter the person's folders


def test_what_the_operators_group_owns_in_the_kept_folders_becomes_the_persons(ready):
    aside = ready.data.parent / ".data.teamai-20260101-000000-0.3.0"
    aside.mkdir()
    box = Computer(ready)
    run(box)
    [find] = ran(box, "sudo find")
    for place in (ready.data, ready.config, ready.tickets, aside):
        assert f" {place} " in find
    assert find.endswith(f"( -user {USER} -o -group {USER} ) -execdir chown -h -- {os.getuid()}:{os.getgid()} {{}} +")


def test_a_link_in_the_kept_folders_gives_the_person_nothing_from_elsewhere(ready, tmp_path):
    """Should something of the Operator still run: it changes its folder for a link between the look and the
    chown, for which there is a stand-in. That writes down which files it would have changed."""
    box = Computer(ready)
    run(box)
    [find] = [call for call in box.as_root if call[1] == "find"]
    folder, elsewhere, shims = ready.data / "work", tmp_path / "elsewhere", tmp_path / "shims"
    for place in (folder, elsewhere, shims):
        place.mkdir()
    for place in (folder, elsewhere):
        (place / "file").write_text("")
    (shims / "chown").write_text(f"""#!/bin/bash
[[ "$*" != */file* ]] || [ -L "{folder}" ] || {{ mv -T "{folder}" "{folder}.away" && ln -s "{elsewhere}" "{folder}"; }}
shift 3
for name; do readlink -f "$name" >>"{tmp_path}/changed"; done
""")
    (shims / "chown").chmod(0o755)
    mine = [str(os.getuid()) if word == USER else word for word in find[1:]]  # there is no such user here
    subprocess.run([*mine[:mine.index("-group") - 1], *mine[mine.index("-group") + 2:]],
                   env={"PATH": f"{shims}:/usr/bin:/bin"}, cwd="/", timeout=30)
    changed = (tmp_path / "changed").read_text().splitlines()
    assert f"{ready.data}/work.away/file" in changed, changed
    assert not [name for name in changed if str(elsewhere) in name]


@pytest.mark.parametrize("values, stays", [
    ({"added_profiles": []}, "apparmor.d/teamai-bwrap"),
    ({"added_profiles": ["../passwd", "usr.bin.pasta"]}, "apparmor.d/usr.bin.pasta"),
    ({"added_delegation": False}, "systemd/system/user@.service.d/teamai-delegate.conf")])
def test_only_what_the_record_and_the_installer_know_is_taken_back(ready, values, stays):
    record(ready, **values)
    box = Computer(ready)
    assert run(box) == 0
    assert etc(ready, stays).exists() and etc(ready, "passwd").exists()


def record(paths, **values):
    state = State.load(paths)
    for key, value in values.items():
        setattr(state, key, value)
    state.save()


def test_an_operators_user_that_the_installer_did_not_make_stays(ready):
    record(ready, agents=[], setup_pending=False)
    before = tree(lib(ready))
    box = Computer(ready)
    assert run(box) == 0, box.shown
    assert tree(lib(ready)) == before and USER in etc(ready, "passwd").read_text()
    assert ran(box, "sudo userdel", "sudo pkill", "sudo -u") == [] and etc(ready, "sudoers.d/harness-operator").exists()
    assert f"The user {USER} was not made by this installer" in box.shown


def test_a_setup_that_stopped_half_way_is_taken_back_too(ready):
    record(ready, agents=["claude"], setup_pending=True)
    shutil.rmtree(lib(ready, "harness"))
    shutil.rmtree(lib(ready, f"{USER}/.claude"))
    box = Computer(ready)
    assert run(box) == 0, box.shown
    assert_removed(ready)


def test_an_operators_user_that_was_never_made(ready):
    record(ready, agents=[], setup_pending=False)
    for name in ("harness", USER):
        shutil.rmtree(lib(ready, name))
    write(etc(ready, "passwd"), "root:x:0:0::/root:/bin/sh\n")
    box = Computer(ready)
    assert run(box) == 0, box.shown
    assert not ready.root.exists() and USER not in box.shown and archives(ready) == []


# --- the serve entry ---

OTHERS = {"TCP": {"443": {"HTTPS": True}}, "Web": {"box.example.ts.net:443": {"Handlers": {
    "/": {"Proxy": "http://127.0.0.1:7440"}, "/photos": {"Proxy": "http://127.0.0.1:9000"}}}}}


@pytest.mark.parametrize("served", [{}, OTHERS])
def test_a_serve_entry_that_is_not_ours_stays(ready, served):
    box = Computer(ready, served=served)
    assert run(box) == 0
    assert ran(box, "sudo tailscale") == [] and not ready.root.exists()


@pytest.mark.parametrize("results", [
    {"tailscale serve status": Result(1, "", "is tailscaled running?")},
    {"sudo tailscale": Result(1, "", "unknown command off")}])
def test_a_serve_entry_that_cannot_be_removed_is_left_to_the_person(ready, results):
    box = Computer(ready, results=results)
    assert run(box) == 0
    assert_removed(ready)
    end = box.shown[box.shown.index("Allow these commands?"):]
    assert "sudo tailscale serve --https=443 off" in end


# --- the Operator's files ---

def test_the_archive(ready):
    box = Computer(ready)
    assert run(box) == 0, box.shown
    [archive] = archives(ready)
    held = contents(archive)
    for name, text in {"repos/tool/main.py": "code", "operator/flow/memory/MEMORY.md": "notes",
                       "operator/flow/private.json": "of the person, closed",
                       ".claude/projects/-opt/one.jsonl": "talk", ".codex/sessions/2026/two.jsonl": "codex talk",
                       "repos/tool/auth.json": "a file of the project",
                       "repos/tool/.codex/deep/er/auth.json": "ordinary",
                       "repos/tool/.credentials.json": "ordinary too", ".codex/sessions/auth.json": "ordinary"}.items():
        assert held[name] == text
    assert "LOGIN" not in held.values()
    told = box.shown[:box.shown.index("Removing the Operator's user")]
    for name in ("repos/tool/.codex/auth.json", "repos/tool/.claude/x/.credentials.json",
                 ".claude/projects/.credentials.json"):
        assert name in told  # what the copy lacks, before it is deleted
    assert "deep/er/auth.json" not in told
    assert stat.S_IMODE(archive.stat().st_mode) == 0o600 and archive.stat().st_uid == os.getuid()
    assert stat.S_IMODE(archive.parent.stat().st_mode) == stat.S_IMODE(ready.data.stat().st_mode) & 0o700 == 0o700
    with tarfile.open(archive) as tar:
        assert tar.getmember("repos/tool/etc").issym()  # not followed
    assert not any(name.startswith("repos/tool/etc/") for name in held)
    reads = ran(box, AS_OPERATOR)
    assert len(reads) == 4 and not any("tar" in call.split() for call in box.calls if not call.startswith(AS_OPERATOR))


def test_what_going_back_from_an_upgrade_kept_is_in_the_archive_too(ready):
    name = ".operator.teamai-20260101-000000-0.3.0"
    write(lib(ready, f"harness/{name}/replaced/since.md"), "since")
    box = Computer(ready)
    assert run(box) == 0
    with tarfile.open(archives(ready)[0]) as tar:  # it was the person's alone
        assert tar.getmember(f"{name}/replaced/since.md").mode & 0o040
    assert contents(archives(ready)[0])[f"{name}/replaced/since.md"] == "since"


@pytest.mark.parametrize("failing", [f"{AS_OPERATOR}tar", f"{AS_OPERATOR}sh"])
def test_a_failed_archive_stops_before_anything_is_removed(ready, failing):
    before = tree(lib(ready), modes=False)
    box = Computer(ready, results={failing: Result(2, "", "tar: x: Cannot open: Permission denied")})
    assert run(box) == 1
    assert tree(lib(ready), modes=False) == before and ready.app.exists() and ready.command.exists()
    assert ran(box, "sudo rm", "sudo userdel") == [] and archives(ready, "*") == []
    assert "Permission denied" in box.shown and "teamai uninstall" in box.shown
    again = Computer(ready, running=False)
    assert run(again) == 0, again.shown
    assert_removed(ready)


def test_an_archive_that_is_cut_short_is_not_trusted(ready):
    class Short(Computer):
        def run(self, argv, **kwargs):
            result = super().run(argv, **kwargs)
            if kwargs.get("write_to"):
                kwargs["write_to"].truncate(2000)
            return result
    box = Short(ready)
    assert run(box) == 1
    assert ran(box, "sudo rm") == [] and archives(ready, "*") == [] and lib(ready, "harness/repos/tool").exists()


def test_a_folder_behind_a_link_is_not_archived(ready, tmp_path):
    projects = lib(ready, f"{USER}/.claude")
    shutil.rmtree(projects)
    write(tmp_path / "elsewhere/projects/x", "not the Operator's")
    projects.symlink_to(tmp_path / "elsewhere")
    box = Computer(ready)
    assert run(box) == 1
    assert "is a link" in box.shown and ran(box, f"{AS_OPERATOR}tar", "sudo rm") == []


def test_processes_that_do_not_end_stop_it(ready, monkeypatch):
    monkeypatch.setattr(uninstall, "WAIT_S", 0.05)
    box = Computer(ready, results={"sudo pkill": Result(0, "", "x")})
    assert run(box) == 1
    assert ran(box, "sudo userdel", f"{AS_OPERATOR}tar") == []


def test_too_little_space(ready, monkeypatch):
    monkeypatch.setattr(upgrade, "free", lambda folder: 1000)
    box = Computer(ready)
    assert run(box) == 1
    assert "free" in box.shown and "Nothing was changed" in box.shown and box.active == "active"
    assert ran(box, "systemctl", "sudo rm") == []


# --- stopping and going on ---

def test_a_stop_at_any_point_can_be_finished(ready, tmp_path, moments):  # noqa: F811
    """The power goes at every command and rename in turn. Then the same command, or the sentence shown."""
    kept = tmp_path / "kept"
    kept.mkdir()
    for name in ("home", "opt", "system", "teamai"):
        (shutil.copytree if (tmp_path / name).is_dir() else shutil.copy)(
            tmp_path / name, kept / name, **({"symlinks": True} if (tmp_path / name).is_dir() else {}))
    number, by_hand, by_command = 0, 0, 0
    while True:
        for name in ("home", "opt", "system"):
            shutil.rmtree(tmp_path / name, ignore_errors=True)
            shutil.copytree(kept / name, tmp_path / name, symlinks=True)
        shutil.copy2(kept / "teamai", ready.command)
        box = Computer(ready, cut=number)
        moments[:] = [box]
        try:
            assert run(box) == 0, box.shown
            break
        except PowerCut:
            pass
        finally:
            moments.clear()
        if ready.command.exists() and ready.app.exists():
            again = Computer(ready, running=False)
            assert run(again) == 0, again.shown
            assert_removed(ready)
        else:  # everything but the program is gone already
            assert not ready.app.exists()  # so the installer's first stage installs anew
            assert not lib(ready, "harness").exists() and State.load(ready).agents == []
            assert State.load(ready).to_restore == [archive.name for archive in archives(ready)]
            if ready.command.exists():
                by_command += 1
                before = {name: tree(tmp_path / name) for name in ("home", "system")}
                done, _ = type_command(ready, tmp_path, "uninstall", answer="y\n")
                assert done.returncode == 0, done.stdout + done.stderr
                assert {name: tree(tmp_path / name) for name in before} == before
                assert str(archives(ready)[0].parent) in done.stdout and str(ready.data) in done.stdout
                assert_removed(ready)
            elif ready.root.exists():
                by_hand += 1
                assert f"sudo rm -rf -- {ready.root} {ready.command}" in box.shown
        merged = {}
        for archive in archives(ready):
            merged |= contents(archive)
        assert merged["repos/tool/main.py"] == "code" and merged[".claude/projects/-opt/one.jsonl"] == "talk"
        saved = [folder for folder in ready.data.glob("settings-archive*") if (folder / ".env").exists()]
        assert (ready.data / "settings-archive") in saved
        assert archives(ready, "*.partial") == []
        number += 1
    assert number > 30 and by_hand and by_command


# --- the program is gone in part, and the command `teamai` is still there ---

def type_command(paths, tmp_path, *words, answer="", sudo="exec \"$@\""):
    """Runs the real command file with a stand-in for sudo, which writes down what it gets."""
    tools, log = tmp_path / "tools", tmp_path / "sudo.log"
    write(tools / "sudo", f'#!/bin/sh\necho "$*" >>{log}\n{sudo}\n', 0o755)
    log.unlink(missing_ok=True)
    done = subprocess.run(["sh", paths.command, *words], input=answer, capture_output=True, text=True, timeout=30,
                          cwd=tmp_path, env={**os.environ, "PATH": f"{tools}:{os.environ['PATH']}"})
    return done, log.read_text().splitlines() if log.exists() else []


@pytest.fixture
def half(ready, monkeypatch):
    """The power went while the program was deleted."""
    def cut(answers=ALL):
        real = upgrade.delete

        def delete(path):
            if path == ready.previous and path.exists():
                shutil.rmtree(path / "backend")
                (path / "config").chmod(0o500)
                raise PowerCut
            real(path)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(upgrade, "delete", delete)
            box = Computer(ready, answers)
            with pytest.raises(PowerCut):
                run(box)
        return box
    yield cut
    if (closed := ready.previous / "config").exists():  # so that the tests' folder can go
        closed.chmod(0o700)


def test_the_command_finishes_after_a_cut_in_the_program(ready, half, tmp_path):
    box = half()
    assert ready.previous.exists() and "finish it with: teamai uninstall" in box.shown
    done, asked = type_command(ready, tmp_path, "uninstall", answer="y\n")
    assert done.returncode == 0, done.stdout + done.stderr
    assert_removed(ready)
    assert asked == [f"rm -f -- {ready.command}", f"rmdir -- {ready.root}"]
    question = done.stdout.index("[y/N]")
    assert all(f"sudo {command}\n" in done.stdout[:question] for command in asked)
    assert "passwords" not in done.stdout[:question]  # they stay
    end = done.stdout[question:]
    assert "TeamAI is removed" in end and str(ready.data) in end and service.COMMAND in end
    assert "The Operator's files are in the tar files" in end
    assert (ready.data / "runs.db").exists() and (ready.config / "owner_token").exists()


@pytest.mark.parametrize("answer", ["\n", "n\n", ""])
def test_a_no_to_finishing_changes_nothing(ready, half, tmp_path, answer):
    half()
    before = {name: tree(tmp_path / name) for name in ("home", "opt", "system")}
    done, asked = type_command(ready, tmp_path, "uninstall", answer=answer)
    assert done.returncode == 1 and asked == [] and "Nothing was changed" in done.stdout
    assert {name: tree(tmp_path / name) for name in before} == before


def test_other_commands_then_say_what_to_do(ready, half, tmp_path):
    half()
    done, asked = type_command(ready, tmp_path, "status", answer="y\n")
    assert done.returncode == 1 and asked == [] and ready.previous.exists()
    assert "teamai uninstall" in done.stderr and service.COMMAND in done.stderr


def test_finishing_after_delete_takes_the_rest_of_the_data(ready, half, tmp_path):
    half(["y", "delete", "y"])
    assert ready.config.exists() and not ready.data.exists()
    done, _ = type_command(ready, tmp_path, "uninstall", answer="y\n")
    assert done.returncode == 0, done.stdout + done.stderr
    assert_removed(ready)
    assert not ready.config.exists() and not ready.log.parent.exists()
    question = done.stdout.index("[y/N]")
    assert f"{ready.config} {ready.log.parent}" in done.stdout[:question]
    assert f"{ready.config} holds tokens, keys and passwords" in done.stdout[:question]
    assert "another TeamAI" in done.stdout[:question]  # which may use them by then
    assert "TeamAI and its data are removed" in done.stdout[question:]


def test_finishing_that_fails_can_be_repeated(ready, half, tmp_path):
    half()
    done, _ = type_command(ready, tmp_path, "uninstall", answer="y\n", sudo="exit 1")
    assert done.returncode == 1 and "not completely removed" in done.stdout + done.stderr
    done, _ = type_command(ready, tmp_path, "uninstall", answer="y\n")
    assert done.returncode == 0
    assert_removed(ready)


@pytest.mark.parametrize("there", ["app", "upgrade.json"])
def test_a_teamai_that_is_there_again_is_never_finished_off(ready, half, tmp_path, there):
    """It was installed again, or that is being replaced, and what the uninstall wrote is still there."""
    half()
    (ready.app if there == "app" else ready.journal).mkdir()
    before = tree(ready.root)
    done, asked = type_command(ready, tmp_path, "uninstall", answer="y\n")
    assert done.returncode == 1 and asked == [] and tree(ready.root) == before
    script = ready.root / uninstall.REST
    done = subprocess.run(["sh", script, "uninstall"], input="y\n", capture_output=True, text=True)
    assert done.returncode == 1 and tree(ready.root) == before


def test_an_install_forgets_an_uninstall_that_was_cut_off_in_the_program(ready, half):
    half()
    come_back(ready)
    assert (ready.root / uninstall.REST).exists() and ready.previous.exists()
    assert run(Computer(ready, ()), "install") == 0
    assert not (ready.root / uninstall.REST).exists() and ready.app.exists()
    assert not ready.previous.exists()  # half deleted, and nothing else would delete it before the next upgrade


def test_finishing_leaves_other_things_and_says_a_true_command(ready, half, tmp_path):
    write(ready.root / "mine/notes", "mine")
    box = half()
    [line] = [line for line in box.shown.splitlines() if "sudo rm -rf -- " in line and str(ready.previous) in line]
    assert f" {ready.root} " not in f"{line} "
    done, asked = type_command(ready, tmp_path, "uninstall", answer="y\n")
    assert done.returncode == 0, done.stdout + done.stderr
    assert [p.name for p in ready.root.iterdir()] == ["mine"] and not ready.command.exists()
    assert str(ready.root / "mine") in done.stdout and len(asked) == 1


def test_a_removed_user_and_group_are_on_the_disk_before_the_folders_go(ready):
    """userdel and groupdel do not wait for that, and a cut then leaves half of a user."""
    box = Computer(ready)
    assert run(box) == 0
    calls = [call for call in box.calls if call.startswith(("sudo userdel", "sudo groupdel", "sudo rm -rf", "sync"))]
    flush = f"sync -f {etc(ready, '')}".rstrip("/")
    place = calls.index(f"sudo userdel {USER}")
    assert calls[place:place + 5] == [f"sudo userdel {USER}", flush, f"sudo groupdel {USER}", flush, calls[place + 4]]
    assert calls[place + 4].startswith("sudo rm -rf")


def test_a_name_on_record_is_not_used_again(ready, monkeypatch):
    """The archives have the time in their names, which may be the same second, or go back."""
    times = iter(["20260101-000000", "20260101-000000", "20260101-000001", "20260101-000002"])
    record(ready, to_restore=["20260101-000000.tar"])  # its file is gone
    write(ready.data / "operator-archive/20260101-000001.tar.superseded", "earlier")
    monkeypatch.setattr(uninstall.time, "strftime", lambda form: next(times))
    box = Computer(ready)
    assert run(box) == 0, box.shown
    assert [archive.name for archive in archives(ready)] == ["20260101-000002.tar"]
    assert State.load(ready).to_restore == ["20260101-000000.tar", "20260101-000002.tar"]


def test_a_new_archive_leaves_an_earlier_one(ready):
    earlier = write(ready.data / "operator-archive/20260101-000000.tar", "earlier")
    write(ready.data / "settings-archive/.env", "EARLIER=1\n")
    box = Computer(ready)
    assert run(box) == 0, box.shown
    assert earlier.read_text() == "earlier" and len(archives(ready)) == 2
    assert "sk-mine" in (ready.data / "settings-archive/.env").read_text()
    [aside] = ready.data.glob("settings-archive.earlier-*")
    assert (aside / ".env").read_text() == "EARLIER=1\n"


def user_gone(paths) -> None:
    write(etc(paths, "passwd"), "root:x:0:0::/root:/bin/sh\n")


def kept(paths) -> list[Path]:
    """What was moved aside, each in a folder of its own that only root can enter."""
    assert all(stat.S_IMODE(folder.stat().st_mode) == 0o700 for folder in lib(paths).glob("*.kept-*"))
    return sorted(lib(paths).glob("*.kept-*/*"))


def standing(paths) -> dict:
    """The Operator's two folders where they belong, each as it is."""
    return {name: tree(lib(paths, name)) for name in ("harness", USER) if lib(paths, name).exists()}


def allow(paths) -> tuple[str, ...]:
    """The answers of an uninstall. What was moved aside earlier is measured first."""
    return ("y", *ALL) if list(lib(paths).glob("*.kept-*")) else ALL


def moved(paths) -> dict:
    """The same of those that were moved aside, once each."""
    assert len({folder.name for folder in kept(paths)}) == len(kept(paths))
    return {folder.name: tree(folder) for folder in kept(paths)}


def test_folders_of_a_user_that_was_removed_by_hand_are_moved_aside(ready):
    user_gone(ready)
    before = standing(ready)
    box = Computer(ready)
    assert run(box) == 0, box.shown
    assert moved(ready) == before and len(before) == 2 and archives(ready) == []
    assert_removed(ready)
    asked, end = box.shown.split("Allow these commands?")
    for folder in kept(ready):
        assert str(folder.parent) in asked and str(folder.parent) in end
    assert "no copy" in asked and "sign-ins" in end and ran(box, "sudo rm -rf") == []
    assert "sudo rm" not in end.split("TeamAI is removed")[1]


def test_with_delete_they_go(ready):
    user_gone(ready)
    box = Computer(ready, ["y", "delete", "y"])
    assert run(box) == 0, box.shown
    assert_removed(ready)
    assert "without a copy" in box.shown[:box.shown.index("type delete. ")]


def test_a_cut_between_the_user_and_its_folders_is_told_apart(ready):
    first = Computer(ready, results={"sudo rm -rf": Result(1, "", "cut")})
    assert run(first) == 1 and USER not in etc(ready, "passwd").read_text()
    name = State.load(ready).archived
    assert (ready.data / "operator-archive" / name).exists()
    box = Computer(ready, running=False)
    assert run(box) == 0, box.shown
    assert_removed(ready)
    assert len(archives(ready)) == 1 and kept(ready) == []
    assert str(ready.data / "operator-archive" / name) in box.shown.split("Remove TeamAI")[0]


def test_an_archive_on_record_that_is_gone_does_not_count(ready):
    assert run(Computer(ready, results={"sudo rm -rf": Result(1, "", "cut")})) == 1
    archives(ready)[0].unlink()
    before = standing(ready)
    assert run(Computer(ready, running=False)) == 0
    assert moved(ready) == before


def test_an_earlier_copy_does_not_count_once_the_user_was_there_again(ready):
    """Two uninstalls with the same user, the second one with `delete` and cut; and then one without."""
    assert run(Computer(ready, results={"sudo userdel": Result(8, "", "busy")})) == 1
    write(lib(ready, "harness/repos/tool/main.py"), "newer")
    assert run(Computer(ready, ["y", "delete", "y"], running=False,
                        results={"sudo rm -rf": Result(1, "", "cut")})) == 1
    before = standing(ready)
    assert run(Computer(ready, running=False)) == 0
    assert moved(ready) == before


@pytest.fixture
def aside(ready):
    """A TeamAI in use, with folders that were moved aside earlier."""
    write(lib(ready, f"{USER}.kept-20260101-000000/{USER}/.claude/.credentials.json"), "LOGIN" * 1000)
    write(lib(ready, "harness.kept-20260101-000000/harness/repos/x"), "x")
    for folder in lib(ready).glob("*.kept-*"):
        folder.chmod(0o700)
    write(lib(ready, "harness.kept-mine/x"), "mine").parent.chmod(0o700)
    write(lib(ready, "other.kept-20260101-000000/x"), "of another program").parent.chmod(0o700)
    return [lib(ready, f"{name}.kept-20260101-000000") for name in (USER, "harness")]


def test_folders_moved_aside_earlier_stay_and_are_named_as_secrets(ready, aside):
    box = Computer(ready, ["y", *ALL])
    assert run(box) == 0, box.shown
    listed, end = box.shown.split("Remove TeamAI")[0], box.shown.split("TeamAI is removed")[1]
    for folder in aside:
        assert folder.exists() and str(folder) in end
        [line] = [line for line in listed.splitlines() if line.startswith(f"  {folder} (")]
        assert re.search(r"\(\d+\.\d KB\)", line)
    uses, own = listed.split("Folders of the Operator that were moved aside")
    assert "A later install uses" in uses and "kept-2026" not in uses[uses.index("A later install uses"):]
    assert "Nothing uses them" in own and "sign-ins" in own
    # This run made a copy of the current files, so these may go.
    assert "The Operator's files are in the tar files" in end and "sign-ins" in end and "sudo rm -rf" in end
    assert "kept-mine" not in box.shown


def test_their_size_is_not_needed(ready, aside):
    box = Computer(ready, ["n", *ALL])
    assert run(box) == 0, box.shown
    assert ran(box, "sudo du") == [] and all(str(folder) in box.shown for folder in aside)


def test_with_delete_the_folders_moved_aside_go_too(ready, aside):
    box = Computer(ready, ["y", "y", "delete", "y"])
    assert run(box) == 0, box.shown
    assert_removed(ready)
    assert sorted(p.name for p in lib(ready).glob("*.kept-*")) == ["harness.kept-mine", "other.kept-20260101-000000"]
    question = box.shown.rindex("Allow these commands?")
    assert f"sudo rm -rf --one-file-system -- {aside[0]} {aside[1]}" in box.shown[:question]


def test_a_link_with_such_a_name_is_left(ready, tmp_path):
    write(tmp_path / "elsewhere/x", "x")
    lib(ready, "harness.kept-20260101-000000").symlink_to(tmp_path / "elsewhere")
    box = Computer(ready, ["y", "delete", "y"])
    assert run(box) == 0, box.shown
    assert (tmp_path / "elsewhere/x").exists() and "kept-2026" not in box.shown


@pytest.mark.parametrize("disk", ["harness", "harness/repos", USER])
def test_a_disk_that_cannot_be_moved_aside_stops_it(ready, tmp_path, monkeypatch, disk):
    user_gone(ready)
    place = lib(ready, disk)
    monkeypatch.setattr(uninstall, "_mounts", lambda: [Path("/"), place])
    before = everything(tmp_path)
    box = Computer(ready, ["y", ""])
    assert run(box) == 1
    assert everything(tmp_path) == before and ran(box, "sudo", "systemctl") == []
    assert str(place) in box.shown.split("type delete. ")[1] and "Nothing was changed" in box.shown
    box = Computer(ready, ["y", "delete", "y"])
    box.disks = [place]
    assert run(box) == 0, box.shown
    assert kept(ready) == [] and list(place.iterdir()) == []


def test_empty_folders_without_the_operators_home_are_not_measured(ready):
    shutil.rmtree(lib(ready, USER))
    shutil.rmtree(lib(ready, "harness"))
    lib(ready, "harness").mkdir()
    box = Computer(ready)
    assert run(box) == 0, box.shown
    assert ran(box, f"{AS_OPERATOR}du", f"{AS_OPERATOR}tar") == []
    assert_removed(ready)


@pytest.mark.parametrize("disk", ["harness", "harness/repos", USER])
def test_a_disk_of_its_own_is_emptied_and_stays(ready, monkeypatch, disk):
    place = lib(ready, disk)
    write(place / "on-the-disk", "x")
    write(place / "lost+found/part", "only root reads it").parent.chmod(0)
    monkeypatch.setattr(uninstall, "_mounts", lambda: [Path("/"), place])
    box = Computer(ready)
    box.disks = [place]
    assert run(box) == 0, box.shown
    assert place.is_dir() and list(place.iterdir()) == []
    assert disk == USER or not lib(ready, USER).exists()
    assert not lib(ready, "harness/operator").exists() and str(place) in box.shown.split("Allow these commands?")[1]
    assert not ready.root.exists() and State.load(ready).agents == []


def test_something_mounted_among_the_files_stops_it(ready, tmp_path, monkeypatch):
    place = lib(ready, "harness/repos/tool/photos")
    monkeypatch.setattr(uninstall, "_mounts", lambda: [Path("/"), place])
    before = everything(tmp_path)
    box = Computer(ready)
    assert run(box) == 1
    assert everything(tmp_path) == before and str(place) in box.shown and ran(box, "sudo", "systemctl") == []


def test_mounts_are_read_with_their_odd_names(tmp_path, monkeypatch):
    table = write(tmp_path / "mountinfo", "22 1 8:1 / / rw - ext4 /dev/a rw\n"
                  "23 22 8:2 / /var/lib/with\\040space rw - ext4 /dev/b rw\n")
    monkeypatch.setattr(uninstall, "MOUNTS", table)
    assert uninstall._mounts() == [Path("/"), Path("/var/lib/with space")]


def test_deleting_by_hand_is_not_advised_before_the_settings_are_saved(ready):
    ready.command.unlink()  # so `teamai uninstall` cannot be what it says
    box = Computer(ready, results={"systemctl --user disable": Result(1, "", "no bus")})
    assert run(box) == 1
    assert "sudo rm -rf -- " + str(ready.root) not in box.shown and service.COMMAND in box.shown


@pytest.mark.parametrize("url, revoked", [("http://127.0.0.1:7390", True), ("http://localhost:7390", True),
                                          ("https://other.example", False)])
def test_a_token_that_the_record_does_not_know_is_revoked_too(more, url, revoked):
    """As after an uninstall that kept the data and a new install."""
    paths, program = more
    record(paths, voice="")
    (paths.app / ".env").write_text(f"HARNESS_VOICE_SERVICE_URL='{url}'\nHARNESS_VOICE_SERVICE_TOKEN='t'\n")
    box = Computer(paths, ["y", "delete", "y"])
    assert run(box) == 0
    assert (f"{program} token revoke teamai" in box.calls) == revoked


@pytest.mark.parametrize("url, voice_is", [("http://127.0.0.1:7390", "local"), ("https://other.example", "remote")])
def test_a_new_install_records_the_voice_that_the_kept_settings_have(ready, url, voice_is):
    from app.installer import voice
    record(ready, voice="")
    (ready.app / ".env").write_text(f"HARNESS_VOICE_SERVICE_URL='{url}'\nHARNESS_VOICE_SERVICE_TOKEN='t'\n")
    ctx = Ctx(Computer(ready, ()), ready, State.load(ready))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(voice, "_health", lambda address: ({}, ""))
        assert voice.done(ctx)
    assert ctx.state.voice == voice_is


def test_reading_an_archive_does_not_keep_its_entries(tmp_path):
    make(tmp_path / "a.tar", *[(f"repos/r/{n}", {}, "") for n in range(300)])
    with tarfile.open(tmp_path / "a.tar") as tar:
        assert sum(1 for _ in uninstall.entries(tar)) == 300 and len(tar.members) <= 1


def test_a_failure_once_the_command_is_gone_says_how_to_finish(ready):
    box = Computer(ready, results={f"sudo rmdir -- {ready.root}": Result(1, "", "busy")})
    assert run(box) == 1
    end = box.shown[box.shown.index("busy"):]
    assert f"sudo rm -rf -- {ready.root} {ready.command}" in end and "teamai uninstall" not in end


def test_other_things_in_the_program_folder_stay(ready):
    write(ready.root / "mine/notes", "mine")
    box = Computer(ready)
    assert run(box) == 0, box.shown
    assert [p.name for p in ready.root.iterdir()] == ["mine"] and not ready.command.exists()
    assert ran(box, "sudo rmdir") == [] and str(ready.root / "mine") in box.shown


def test_a_command_that_is_not_ours_stays(ready):
    ready.command.write_text("#!/bin/sh\necho another program\n")
    box = Computer(ready)
    assert run(box) == 0
    assert ready.command.exists() and not ready.root.exists()


# --- paths that are not what they should be ---

@pytest.mark.parametrize("place", ["root", "harness", "home of the operator"])
def test_a_link_where_a_folder_should_be_stops_it(ready, tmp_path, place):
    path = {"root": ready.root, "harness": lib(ready, "harness"), "home of the operator": lib(ready, USER)}[place]
    path.rename(tmp_path / "moved")
    path.symlink_to(tmp_path / "moved")
    before = tree(tmp_path / "moved")
    box = Computer(ready)
    assert run(box) == 1
    assert str(path) in box.shown and tree(tmp_path / "moved") == before
    assert ran(box, "sudo", "systemctl") == []


@pytest.mark.parametrize("bad", ["home", ".", "/", "relative/teamai"])
def test_the_home_folder_and_what_holds_it_are_never_deleted(ready, tmp_path, bad):
    bad = {"home": tmp_path / "home", ".": tmp_path}.get(bad, Path(bad))
    assert uninstall.problem_with(bad)
    assert not uninstall.problem_with(ready.data)


# --- deleting the data ---

@pytest.fixture
def more(ready):
    """Backups and what going back from upgrades left."""
    write(ready.backups / "20260101-000000-0.3.0/data/runs.db", "old")
    write(ready.backups / "20260101-000000-0.3.0/kept", "x")
    write(ready.backups / "20260102-000000-0.3.1.partial/x", "x")
    write(ready.backups / "20260101-000000-0.3.0.settings/.env", "OLD=1\n")
    write(ready.data.parent / ".data.teamai-20260101-000000-0.3.0/replaced/x", "x")
    write(ready.config.parent / ".harness.teamai-20260101-000000-0.3.0/replaced/x", "x")
    write(ready.data / "settings-archive.restored-20260101-000000/.env", "OLD=1\n")
    record(ready, voice="local")
    program = write(Path.home() / ".local/bin/transcribe", "", 0o755)
    return ready, program


def left(paths) -> set[str]:
    """The files in the person's home."""
    return {str(p.relative_to(paths.data.parent)) for p in paths.data.parent.rglob("*") if p.is_file()}


@pytest.mark.parametrize("typed", ["yes", "", "Delete", "delete it", "y"])
def test_only_the_word_delete_deletes(more, typed):
    paths, _ = more
    before = left(paths) - {"teamai.service"}
    box = Computer(paths, ["y", typed, "y"])
    assert run(box) == 0, box.shown
    assert before <= left(paths)
    assert not any("transcribe" in call for call in box.calls)
    assert "settings-archive" in box.shown[box.shown.index("Allow these commands?"):]


def test_delete(more):
    paths, program = more
    write(paths.backups / "mine/notes", "not the installer's")
    write(Path.home() / "other/file", "mine")
    box = Computer(paths, ["y", "delete", "y"])
    assert run(box) == 0, box.shown
    assert_removed(paths)
    assert left(paths) == {"backups/mine/notes", "other/file", ".local/bin/transcribe"}
    assert f"{program} token revoke teamai" in box.calls
    question = box.shown.index("type delete. ")
    for place in (paths.data, paths.config, paths.tickets, paths.log, "settings-archive",
                  *paths.backups.glob("2026*"), ".data.teamai-20260101-000000-0.3.0",
                  ".harness.teamai-20260101-000000-0.3.0", "20260101-000000-0.3.0.settings"):
        [*_, line] = [line for line in box.shown[:question].splitlines() if str(place) in line]
        assert re.search(r"\d(\.\d)? (GB|MB|KB)", line), line
    assert ran(box, f"{AS_OPERATOR}tar", "sudo find") == []  # nothing is copied to be deleted


def test_delete_says_that_the_operators_files_go_without_a_copy(more):
    paths, _ = more
    box = Computer(paths, ["y", "", "n"])
    run(box)
    asked = box.shown[:box.shown.index("type delete. ")]
    assert "repos" in asked and "without a copy" in asked


def test_delete_leaves_a_link_and_names_it(ready, tmp_path):
    ready.data.rename(tmp_path / "disk")
    ready.data.symlink_to(tmp_path / "disk")
    box = Computer(ready, ["y", "delete", "y"])
    assert run(box) == 0, box.shown
    assert (tmp_path / "disk/runs.db").exists() and ready.data.is_symlink() and str(ready.data) in box.shown


def test_a_token_that_cannot_be_revoked_is_named(more):
    paths, program = more
    box = Computer(paths, ["y", "delete", "y"], results={f"{program} token revoke": Result(1, "", "no")})
    assert run(box) == 0
    assert "transcribe token revoke teamai" in box.shown


# --- coming back ---

@pytest.fixture
def gone(ready):
    """After an uninstall that kept the data."""
    box = Computer(ready)
    assert run(box) == 0, box.shown
    return ready


def come_back(paths, models=MODELS):
    """What the installer's first stage does."""
    release(paths.app, "0.5.0", models=models)
    commit(paths.app)


def test_an_install_puts_the_settings_back(gone):
    come_back(gone, models=MODELS.replace("id: b, provider: p, input_per_m: 1", "id: b, provider: p, input_per_m: 2")
              + "  - {id: new, provider: p}\n")
    box = Computer(gone, answers=())
    assert run(box, "install") == 0, box.shown
    assert env_get(gone.app / ".env", "OPENAI_API_KEY") == "sk-mine"
    assert stat.S_IMODE((gone.app / ".env").stat().st_mode) == 0o600
    assert (gone.app / "config/local-models.yaml").read_text() == "models: [{id: own}]\n"
    assert (gone.app / ".claude/agents/teamai/helper.md").read_text() == "agent"
    models = yaml.safe_load((gone.app / "config/models.yaml").read_text())["models"]
    assert {m["id"]: m.get("input_per_m") for m in models} == {"a": 9, "b": 2, "new": None}
    assert not (gone.data / "settings-archive").exists()
    assert len(list(gone.data.glob("settings-archive.restored-*"))) == 1
    write(gone.app / ".env", "LATER=1\n")
    assert run(Computer(gone, answers=()), "install") == 0
    assert (gone.app / ".env").read_text() == "LATER=1\n"


def test_putting_the_settings_back_that_stops_half_way_is_repeated(gone):
    come_back(gone)
    box = Computer(gone, answers=(), results={f"cp -a -T -- {gone.data}/settings-archive/.env": Result(1, "", "full")})
    assert run(box, "install") == 1 and (gone.data / "settings-archive").exists()
    assert run(Computer(gone, answers=()), "install") == 0
    assert "sk-mine" in (gone.app / ".env").read_text()


def test_settings_in_use_are_not_replaced_by_the_archive(ready):
    """An uninstall that was cut off after it saved them, and then an install."""
    write(ready.data / "settings-archive/.env", "OLD=1\n")
    assert run(Computer(ready, answers=()), "install") == 0
    assert "sk-mine" in (ready.app / ".env").read_text() and not (ready.data / "settings-archive").exists()


def test_shipped_settings_that_git_cannot_tell_do_not_stop_an_uninstall(ready):
    shutil.rmtree(ready.app / ".git")
    box = Computer(ready)
    assert run(box) == 0, box.shown
    come_back(ready, models=MODELS + "  - {id: new, provider: p}\n")
    assert run(Computer(ready, answers=()), "install") == 0
    models = yaml.safe_load((ready.app / "config/models.yaml").read_text())["models"]
    assert {m["id"]: m.get("input_per_m") for m in models} == {"a": 9, "b": 1, "new": None}


def new_operator(paths) -> None:
    """As setup-operator-user.sh leaves it."""
    lib(paths, "harness/repos").mkdir(parents=True)
    lib(paths, "harness/operator").mkdir()
    for name in ("harness/repos", "harness/operator"):
        lib(paths, name).chmod(0o2750)
    lib(paths, USER).mkdir(mode=0o700)


def restore(paths, box) -> None:
    uninstall.restore_operator(Ctx(box, paths, State.load(paths)))


def test_the_operator_gets_its_files_back(gone):
    new_operator(gone)
    box = Computer(gone, ["y"])
    restore(gone, box)
    assert lib(gone, "harness/repos/tool/main.py").read_text() == "code"
    assert lib(gone, "harness/operator/flow/memory/MEMORY.md").read_text() == "notes"
    assert lib(gone, f"{USER}/.claude/projects/-opt/one.jsonl").read_text() == "talk"
    assert lib(gone, f"{USER}/.codex/sessions/2026/two.jsonl").read_text() == "codex talk"
    memory = lib(gone, "harness/operator/flow/memory")
    assert stat.S_IMODE(memory.stat().st_mode) == 0o2770
    assert (memory / "MEMORY.md").stat().st_mode & 0o060 == 0o060  # the Operator can go on writing it
    assert "sign in" in box.shown and archives(gone) == [] and len(archives(gone, "*.tar.restored")) == 1
    # As the Operator, and in the folder that is the person's as the person with the Operator's group.
    assert [call.split(" /usr/bin/python3 ")[0] for call in box.calls] == [
        *[f"sudo -u {USER} -H"] * 3, f"sudo sudo -u {service.account()} -g {USER}"]
    assert not list(lib(gone).rglob(".teamai-restore-*"))
    restore(gone, Computer(gone, []))  # nothing is left to do


def test_what_is_there_already_stays_whole_and_the_rest_is_named(gone):
    new_operator(gone)
    write(lib(gone, "harness/repos/tool/main.py"), "newer")
    write(lib(gone, f"{USER}/.claude/projects/-opt/two.jsonl"), "newer talk")
    write(lib(gone, f"{USER}/.codex/sessions/2026/three.jsonl"), "newer talk")
    box = Computer(gone, ["y"])
    restore(gone, box)
    assert [p.name for p in lib(gone, "harness/repos/tool").iterdir()] == ["main.py"]
    assert lib(gone, "harness/repos/tool/main.py").read_text() == "newer"
    assert [p.name for p in lib(gone, f"{USER}/.claude/projects/-opt").iterdir()] == ["two.jsonl"]
    assert lib(gone, f"{USER}/.codex/sessions/2026/two.jsonl").exists()  # a session is a file of its own
    assert lib(gone, "harness/operator/flow/memory/MEMORY.md").exists()
    [archive] = archives(gone, "*.tar.restored")
    assert "repos/tool" in box.shown and "projects/-opt" in box.shown and str(archive) in box.shown


def git(repo, *argv) -> str:
    return subprocess.run(["git", "-C", repo, "-c", "user.name=x", "-c", "user.email=x@example.com", *argv],
                          check=True, capture_output=True, text=True).stdout.strip()


def test_a_repo_never_goes_back_to_an_older_commit(ready):
    """Git deletes the file of a branch when it packs it. One from an older copy would win."""
    repo = lib(ready, "harness/repos/tool")
    git(repo, "init", "-qb", "main")
    git(repo, "commit", "-q", "--allow-empty", "-m", "one")
    assert (repo / ".git/refs/heads/main").exists()
    assert run(Computer(ready, results={"sudo rm -f": Result(1, "", "no")})) == 1  # and is not tried again
    git(repo, "commit", "-q", "--allow-empty", "-m", "two")
    git(repo, "pack-refs", "--all")
    (repo / "auth.json").unlink()
    newest = git(repo, "rev-parse", "main")
    assert run(Computer(ready, running=False)) == 0
    [_] = archives(ready)
    assert len(archives(ready, "*.superseded")) == 1
    new_operator(ready)
    restore(ready, Computer(ready, ["y"]))
    assert git(repo, "rev-parse", "main") == newest and not (repo / "auth.json").exists()
    assert not (repo / ".git/refs/heads/main").exists()


def make(archive: Path, *members) -> None:
    """(name, what is different, text)"""
    with tarfile.open(archive, "w") as tar:
        for name, values, text in members:
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(text), 0o644
            for key, value in values.items():
                setattr(info, key, value)
            tar.addfile(info, io.BytesIO(text.encode()))


FOLDER = {"type": tarfile.DIRTYPE, "mode": 0o755}


def test_a_clone_that_shares_files_with_another_repo_is_whole_without_it(ready):
    """`git clone` of a repo on the same disk makes hard links."""
    one = write(lib(ready, "harness/repos/a/objects/1"), "shared")
    (lib(ready, "harness/repos/b")).mkdir()
    os.link(one, lib(ready, "harness/repos/b/1"))
    assert run(Computer(ready)) == 0
    new_operator(ready)
    write(lib(ready, "harness/repos/a/new"), "newer")
    restore(ready, Computer(ready, ["y"]))
    assert lib(ready, "harness/repos/b/1").read_text() == "shared"


def test_a_unit_that_would_lack_a_shared_file_is_not_put_back(gone):
    make(archives(gone)[0], ("repos/a/1", {}, "shared"), ("repos/b/2", {}, "own"),
         ("repos/b/1", {"type": tarfile.LNKTYPE, "linkname": "repos/a/1"}, ""))
    new_operator(gone)
    write(lib(gone, "harness/repos/a/new"), "newer")
    box = Computer(gone, ["y"])
    restore(gone, box)
    assert not lib(gone, "harness/repos/b").exists() and "repos/b" in box.shown


def test_links_among_the_persons_files_stay_inside(gone):
    link = {"type": tarfile.SYMTYPE}
    make(archives(gone)[0], ("operator/flow/a/in", {**link, "linkname": "../b"}, ""),
         ("operator/flow/a/out", {**link, "linkname": "../../x"}, ""),
         ("operator/flow/a/abs", {**link, "linkname": "/etc"}, ""),
         ("operator/flow/a/round", {**link, "linkname": "in/../../x"}, ""),
         ("operator/top", {**link, "linkname": "flow"}, ""), ("repos/r/abs", {**link, "linkname": "/etc"}, ""))
    new_operator(gone)
    restore(gone, Computer(gone, ["y"]))
    assert [p.name for p in lib(gone, "harness/operator/flow/a").iterdir()] == ["in"]
    assert lib(gone, "harness/repos/r/abs").is_symlink()


def test_several_archives_give_the_newest_of_each_whole(gone):
    [newest] = archives(gone)
    make(newest.with_name("20200101-000000.tar"), ("repos/tool/lost.py", {}, "old"),
         ("repos/lost/only.py", {}, "only here"))
    new_operator(gone)
    restore(gone, Computer(gone, ["y", "y"]))
    assert not lib(gone, "harness/repos/tool/lost.py").exists()
    assert lib(gone, "harness/repos/lost/only.py").read_text() == "only here"
    assert archives(gone) == []


def test_no_restored_file_keeps_extra_rights(gone, tmp_path):
    [archive] = archives(gone)
    write(tmp_path / "outside", "not to be linked")
    trees = ("operator/flow", "repos/tool", ".claude/projects/-opt", ".codex/sessions/2026")
    make(archive, *[member for tree in trees for member in [
        (tree, {**FOLDER, "mode": 0o7777}, ""), (f"{tree}/shell", {"mode": 0o4755}, "x"),
        (f"{tree}/group", {"mode": 0o2755}, "x"), (f"{tree}/both", {"mode": 0o6755}, "x"),
        (f"{tree}/pipe", {"type": tarfile.FIFOTYPE}, ""), (f"{tree}/disk", {"type": tarfile.BLKTYPE}, ""),
        (f"{tree}/terminal", {"type": tarfile.CHRTYPE}, ""),
        (f"{tree}/same", {"type": tarfile.LNKTYPE, "linkname": f"{tree}/shell"}, ""),
        (f"{tree}/out", {"type": tarfile.LNKTYPE, "linkname": str(tmp_path / "outside")}, ""),
        (f"{tree}/up", {"type": tarfile.LNKTYPE, "linkname": f"{tree}/../../../../../../outside"}, "")]])
    new_operator(gone)
    box = Computer(gone, ["y"])
    restore(gone, box)
    for tree in trees:
        folder = lib(gone, f"harness/{tree}" if tree[0] != "." else f"{USER}/{tree}")
        assert sorted(p.name for p in folder.iterdir()) == ["both", "group", "same", "shell"]
        for file in folder.iterdir():
            assert stat.S_IMODE(file.stat().st_mode) == 0o755
        assert bool(folder.stat().st_mode & stat.S_ISGID) == tree.startswith("operator")
        assert not folder.stat().st_mode & (stat.S_ISUID | stat.S_ISVTX)
        assert f"{tree}/pipe" in box.shown and f"{tree}/out" in box.shown


@pytest.mark.parametrize("members", [
    [("operator/flow/d", {"type": tarfile.SYMTYPE, "linkname": "{out}"}, ""), ("operator/flow/d/keys", {}, "evil")],
    [("operator/flow/d", {"type": tarfile.SYMTYPE, "linkname": "{out}"}, ""),
     ("operator/flow/d/keys", {"type": tarfile.SYMTYPE, "linkname": "x"}, "")],
    [("operator/flow/keys", {"type": tarfile.SYMTYPE, "linkname": "{out}/keys"}, ""),
     ("operator/flow/keys", {}, "evil")],
    [("repos/r/d", {"type": tarfile.SYMTYPE, "linkname": "{out}"}, ""), ("repos/r/d/keys", {}, "evil")],
    [("repos/r/keys", {"type": tarfile.SYMTYPE, "linkname": "{out}/keys"}, ""), ("repos/r/keys", {}, "evil")],
    [("repos/r", {"type": tarfile.SYMTYPE, "linkname": "{out}"}, ""), ("repos/r/keys", {}, "evil")],
    [("operator/../../../../../out/keys", {}, "evil")], [("operator/../../out/keys", {}, "evil")],
    [("operator/flow", {"type": tarfile.SYMTYPE, "linkname": "{out}"}, ""), ("operator/flow/keys", {}, "evil")]])
def test_an_altered_archive_writes_nothing_outside(gone, tmp_path, members):
    out = tmp_path / "out"
    out.mkdir()
    make(archives(gone)[0], ("operator", FOLDER, ""), *[
        (name, {k: v.format(out=out) if k == "linkname" else v for k, v in values.items()}, text)
        for name, values, text in members])
    new_operator(gone)
    restore(gone, Computer(gone, ["y"]))
    assert list(out.iterdir()) == []


@pytest.mark.parametrize("planted", ["harness/operator/flow", "harness/operator", "harness/repos",
                                     f"{USER}/.claude", f"{USER}/.codex/sessions", f"{USER}/.codex/sessions/2026"])
def test_a_link_at_the_destination_is_not_followed(gone, tmp_path, planted):
    out = tmp_path / "out"
    out.mkdir()
    new_operator(gone)
    link = lib(gone, planted)
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.is_dir():
        link.rmdir()
    link.symlink_to(out)
    restore(gone, Computer(gone, ["y"]))
    assert list(out.iterdir()) == [] and link.is_symlink()


def test_a_restore_that_was_cut_off_leaves_nothing_behind(gone):
    new_operator(gone)
    left = write(lib(gone, "harness/repos/.teamai-restore-abc/tool/main.py"), "half")
    restore(gone, Computer(gone, ["y"]))
    assert not left.parent.parent.exists() and lib(gone, "harness/repos/tool/main.py").read_text() == "code"


@pytest.mark.parametrize("answers, results", [
    ([""], {}), (["y"], {f"{AS_OPERATOR}/usr/bin/python3": Result(1, "", "no space")})])
def test_files_that_are_not_given_back_stay_for_the_next_time(gone, answers, results):
    new_operator(gone)
    box = Computer(gone, answers, results=results)
    restore(gone, box)  # the Operator works without them
    assert len(archives(gone)) == 1 and str(archives(gone)[0].parent) in box.shown
    restore(gone, Computer(gone, ["y"]))
    assert archives(gone) == [] and lib(gone, "harness/repos/tool/main.py").exists()


def test_an_archive_that_cannot_be_read_does_not_stop_the_setup(gone):
    archives(gone)[0].write_bytes(b"not an archive" * 100)
    new_operator(gone)
    box = Computer(gone, [])
    restore(gone, box)
    assert len(archives(gone)) == 1 and "cannot be read" in box.shown


@pytest.mark.parametrize("reads", [True, False])
def test_conversations_are_opened_only_with_the_new_yes(gone, reads):
    new_operator(gone)
    record(gone, owner_reads_home=reads)
    box = Computer(gone, ["y"])
    restore(gone, box)
    opened = ran(box, f"{AS_OPERATOR}chmod")
    assert opened == ([f"{AS_OPERATOR}chmod -R g+rX -- {lib(gone, USER)}/.claude/projects"] if reads else [])


def test_the_operators_setup_gives_them_back(gone, monkeypatch):
    come_back(gone)
    monkeypatch.setattr(subscription, "_run_setup", lambda sys, script: new_operator(gone))
    state = State.load(gone)
    state.agents = ["claude"]
    subscription.operator_setup(Computer(gone, ["y"]), gone, state)
    assert lib(gone, "harness/repos/tool/main.py").exists() and not state.setup_pending


# --- while the program deletes itself ---

LATE = """\
import os, sys
from pathlib import Path
import app.installer.cli
from app.installer import cli, service, uninstall, upgrade
assert "yaml" not in sys.modules
before = set(sys.modules)
sys.path.append(sys.argv[1])
from tests.installer import test_uninstall as t
for name in set(sys.modules) - before:
    del sys.modules[name]  # what only the tests loaded hides no late import
top = Path(sys.argv[2])
service.BASE, service.POLL_S, service.SYSTEM_ROOT = "http://127.0.0.1:1", 0.01, top / "system"
paths = t.dataclass_paths(top)
assert Path(uninstall.__file__).is_relative_to(paths.app), uninstall.__file__
late, moved = [], []
sys.addaudithook(lambda event, args: late.append(args[0]) if event == "import" and moved else None)
real = os.rename
def rename(source, target):
    real(source, target)
    if str(source) == str(paths.app):
        moved.append(True)
os.rename = rename
cli.hold_lock = lambda home: None
box = t.Computer(paths, running=False)
code = cli.main(["uninstall"], box, paths)
assert moved, box.shown
print("late:", code, late)
"""


def dataclass_paths(top: Path):
    return replace(made_paths(top), operator_files=top / "system/var/lib/harness/operator",
                   log=top / "home/state/teamai/install.log")


def test_nothing_is_loaded_once_the_program_goes(ready, tmp_path):
    copied = ready.app / "backend/app"
    shutil.copytree(BACKEND / "app/installer", copied / "installer", dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("__init__.py", "hostprep.py"):
        shutil.copy(BACKEND / "app" / name, copied / name)
    done = subprocess.run([sys.executable, "-c", LATE, str(BACKEND), str(tmp_path)], cwd=ready.app / "backend",
                          text=True, capture_output=True, timeout=60,
                          env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})
    assert done.stdout.endswith("late: 0 []\n"), done.stdout + done.stderr
    assert not ready.root.exists()


def test_a_page_that_a_closed_terminal_left_goes_too(ready):
    page = write(Path.home() / f"{phone._FOLDER}x/open.html", "a link that signs in")
    assert run(Computer(ready)) == 0
    assert not page.parent.exists()


def test_a_teamai_set_up_by_hand_is_refused(ready, tmp_path):
    (ready.config / ".teamai-installer.json").unlink()
    box = Computer(ready)
    assert run(box) == 1 and box.calls == [] and "by hand" in box.shown


def test_step_failed_is_what_an_unusable_folder_gives(ready, monkeypatch):
    monkeypatch.setattr(uninstall.os, "getuid", lambda: 12345)
    with pytest.raises(StepFailed, match="not yours"):
        uninstall.uninstall(Ctx(Computer(ready), ready, State.load(ready)))


def test_tailscale_gets_a_minute_and_not_longer(ready):
    box, given = Computer(ready), []
    run_it = box.run_approved
    box.run_approved = lambda argv, **options: given.append((argv, options)) or run_it(argv, **options)
    assert run(box) == 0
    assert [options.get("timeout") for argv, options in given if "serve" in argv] == [60]
