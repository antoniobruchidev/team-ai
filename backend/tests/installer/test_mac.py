"""The Mac's part of the installer, on any system: the installer is loaded a second time as if this were a Mac, and
launchd, lsof, netstat and dscl are made up. What only a real Mac can show is in scripts/macos/test-installer.py."""
import importlib
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

MODULES = ["system", "mac", "mac_agent", "state", "pack", "unpack", "service", "subscription", "vpn", "voice", "phone",
           "upgrade", "uninstall", "merge", "cli"]
BACKEND = Path(__file__).resolve().parents[2]
OLD, NEW = "3.13.17-20261101", "3.13.18-20261215"
LABEL = "dev.antoniobruchi.teamai"
RUNNING = "gui/501/{label} = {{\n\tactive count = 1\n\tstate = running\n\n\tprogram = x\n\truns = {runs}\n\tpid = {pid}\n" \
          "\tendpoints = {{\n\t\tstate = active\n\t\tpid = 1\n\t}}\n}}\n"


@pytest.fixture
def m(monkeypatch, tmp_path):
    """The Mac's copy of the installer, in the place of the other until the test ends."""
    kept = {name: module for name, module in sys.modules.items() if name.split(".")[:2] == ["app", "installer"]}
    import app
    ours = getattr(app, "installer", None)
    for name in kept:
        del sys.modules[name]
    platform = sys.platform
    sys.platform = "darwin"
    try:
        loaded = SimpleNamespace(**{name: importlib.import_module(f"app.installer.{name}") for name in MODULES})
    finally:
        sys.platform = platform
    users = {("Users", "harness-operator"), ("Groups", "harness-operator")}
    monkeypatch.setattr(loaded.mac, "has_record", lambda kind, name: (kind, name) in users)
    monkeypatch.setattr(loaded.mac, "group_number", lambda name: 350)
    monkeypatch.setattr(loaded.mac, "mounts", list)
    monkeypatch.setattr(loaded.mac, "sync_volume", lambda folder: None)
    loaded.git = loaded.mac.git
    monkeypatch.setattr(loaded.mac, "git", lambda: "git")
    monkeypatch.setattr(loaded.mac, "POLL_S", 0.01)
    monkeypatch.setattr(loaded.mac, "UNLOAD_S", 0.05)
    monkeypatch.setattr(loaded.mac, "SCRATCH", tmp_path / "scratch")
    monkeypatch.setattr(loaded.mac, "APPLICATIONS", tmp_path / "Applications")
    monkeypatch.setattr(loaded.service, "SYSTEM_ROOT", tmp_path / "system")
    monkeypatch.setattr(loaded.service, "BASE", "http://127.0.0.1:1")
    monkeypatch.setattr(loaded.voice, "PORT", 1)  # nothing listens there: this computer may have a real one

    def no_network(address):
        raise AssertionError(f"a test tried to download {address}")
    monkeypatch.setattr(loaded.subscription, "_open", no_network)
    monkeypatch.setattr(loaded.vpn, "_fetch", no_network)
    (tmp_path / "scratch").mkdir()
    loaded.users = users
    yield loaded
    for name in [name for name in sys.modules if name.split(".")[:2] == ["app", "installer"]]:
        del sys.modules[name]
    sys.modules.update(kept)
    if ours is not None:
        app.installer = ours


class Launchd:
    """With the job, loaded or not, and what listens. `calls` holds what was asked for beyond looking."""

    def __init__(self, m, answers=(), log=None):
        import io
        self.m, self.loaded, self.state, self.pid, self.runs = m, False, "running", 500, 1
        self.disabled, self.listening, self.calls, self.stuck, self.results = False, {}, [], False, {}
        self.netstat_is_silent = False  # as on macOS 27
        self.output = io.StringIO()
        test = self

        class System(m.system.System):
            def run(self, argv, **kwargs):
                return test.answer(argv)

            def attach(self, argv, **kwargs):
                return test.answer(argv).code
        self.sys = System(log or Path(os.environ["HOME"]) / "log/install.log",
                          stdin=io.StringIO("".join(f"{a}\n" for a in answers)), stdout=self.output)

    def answer(self, argv):
        result, command = self.m.system.Result, " ".join(argv)
        for start, found in self.results.items():
            if command.startswith(start):
                self.calls.append(command)
                return found
        if argv[0] == "/usr/sbin/lsof":
            mine = [pid for pid in self.listening.values() if pid]
            return result(0 if mine else 1, "".join(f"{pid}\n" for pid in mine), "")
        if argv[0] == "/bin/ps":
            return result(1, "", "")
        if argv[0] == "/usr/bin/nc":
            assert argv[1:4] == ["-z", "-w", "2"] and argv[4] in ("127.0.0.1", "::1")
            return result(0 if int(argv[5]) in self.listening else 1, "", "")
        if argv[0] == "/usr/sbin/netstat" and self.netstat_is_silent:
            return result(0, "", "")
        if argv[0] == "/usr/sbin/netstat":
            return result(0, "Active Internet connections (including servers)\nProto Recv-Q Send-Q  Local Address  Foreign "
                             "Address  (state)\ntcp4  0  0  127.0.0.1.443  1.2.3.4.5  ESTABLISHED\n"
                          + "".join(f"tcp6       0      0  *.{port}    *.*    LISTEN     \n" for port in self.listening), "")
        if argv[:2] == ["/bin/launchctl", "print"]:
            if not self.loaded:
                return result(113, "", "Could not find service")
            text = RUNNING.format(label=LABEL, runs=self.runs, pid=self.pid)
            if self.state != "running":
                text = text.replace("state = running", f"state = {self.state}").replace(f"\tpid = {self.pid}\n", "", 1)
            return result(0, text, "")
        if argv[:2] == ["/bin/launchctl", "print-disabled"]:
            return result(0, f'\t"{LABEL}" => {"disabled" if self.disabled else "enabled"}\n', "")
        self.calls.append(command)
        if argv[:2] == ["/bin/launchctl", "bootstrap"]:
            self.loaded, self.state = True, "running"
        if argv[:2] == ["/bin/launchctl", "bootout"] and not self.stuck:
            self.loaded = False
        return result(0, "", "")

    @property
    def said(self):
        return self.output.getvalue()


@pytest.fixture
def paths(m, tmp_path):
    from dataclasses import replace
    made = replace(m.state.Paths.default(), root=tmp_path / "opt", app=tmp_path / "opt/app", next=tmp_path / "opt/app.next",
                   previous=tmp_path / "opt/app.previous", command=tmp_path / "local/bin/teamai",
                   operator_files=tmp_path / "operator", journal=tmp_path / "opt/upgrade.json")
    (made.app / "backend").mkdir(parents=True)
    (made.app / "backend/pyproject.toml").write_text('[project]\nname = "x"\nversion = "0.4.0"\n')
    return made


# --- the job ---

@pytest.mark.parametrize("state,runs,expected", [
    ("running", 1, ("active", "running", 500, 0)), ("running", 3, ("active", "running", 500, 2)),
    ("spawn scheduled", 0, ("active", "spawn scheduled", 0, 0)),
    ("spawn scheduled", 1, ("failed", "spawn scheduled", 0, 0)), ("not running", 2, ("failed", "not running", 0, 1))])
def test_the_job_in_systemds_words(m, state, runs, expected):
    launchd = Launchd(m)
    launchd.loaded, launchd.state, launchd.runs = True, state, runs
    assert m.mac.job(launchd.sys) == expected


def test_a_job_that_is_not_loaded(m):
    assert m.mac.job(Launchd(m).sys) == ("inactive", "dead", 0, 0)


def test_loading_restarting_and_unloading(m, tmp_path):
    launchd, agent = Launchd(m), tmp_path / "x.plist"
    domain = f"gui/{os.getuid()}"
    assert m.mac.load(launchd.sys, agent, restart=False) == ""
    assert launchd.calls == [f"/bin/launchctl bootstrap {domain} {agent}"]
    assert m.mac.load(launchd.sys, agent, restart=False) == "" and len(launchd.calls) == 1  # it runs already
    assert m.mac.load(launchd.sys, agent, restart=True) == ""
    assert launchd.calls[1:] == [f"/bin/launchctl bootout {domain}/{LABEL}", f"/bin/launchctl bootstrap {domain} {agent}"]
    launchd.stuck = True
    assert "did not end in time" in m.mac.unload(launchd.sys)


def test_one_that_was_switched_off_is_switched_on(m, tmp_path):
    launchd = Launchd(m)
    launchd.disabled = True
    m.mac.load(launchd.sys, tmp_path / "x", restart=False)
    assert launchd.calls[0] == f"/bin/launchctl enable gui/{os.getuid()}/{LABEL}"


@pytest.mark.parametrize("loaded,state,off,said", [
    (False, "", False, f"To start it, run: launchctl bootstrap gui/{os.getuid()} "),
    (False, "", True, f"To start it, run: launchctl enable gui/{os.getuid()}/{LABEL} && launchctl bootstrap gui/{os.getuid()} "),
    (True, "spawn scheduled", False, "keeps failing"), (True, "running", False, "still starting, or does not answer")])
def test_what_to_do_when_teamai_does_not_answer(m, paths, loaded, state, off, said):
    """launchd refuses to load a job that it has: "Bootstrap failed: 5"."""
    m.service._write_unit(paths)
    launchd = Launchd(m)
    launchd.loaded, launchd.state, launchd.runs, launchd.disabled = loaded, state, 3, off
    with pytest.raises(m.system.StepFailed) as told:
        m.phone.open_signed_in(m.cli.Ctx(launchd.sys, paths, m.state.State.load(paths)))
    assert said in str(told.value) and ("launchctl bootstrap" in str(told.value)) != loaded
    assert loaded == ("Library/Logs/TeamAI/teamai.log" in str(told.value))
    assert ("launchctl kickstart" in str(told.value)) == (state == "spawn scheduled")


def test_what_to_do_when_the_agent_is_gone(m, paths):
    assert m.service.COMMAND in m.service.not_running(Launchd(m).sys, paths)


@pytest.mark.skipif(os.getuid() == 0, reason="root may write everywhere")
@pytest.mark.parametrize("anothers", [True, False])
def test_a_folder_for_agents_that_the_person_may_not_write_to(m, paths, monkeypatch, anothers):
    paths.unit.parent.mkdir(parents=True)
    paths.unit.parent.chmod(0o500)
    me, name = os.getuid(), m.service.account()
    monkeypatch.setattr(m.service, "account", lambda: name)
    monkeypatch.setattr(m.service.os, "getuid", lambda: me + anothers)
    try:
        with pytest.raises(m.system.SaysWhatNext) as told:
            m.service._write_unit(paths)
    finally:
        paths.unit.parent.chmod(0o700)
    assert (f"sudo chown {m.service.account()} {paths.unit.parent}" if anothers else f"chmod u+rwx {paths.unit.parent}") in str(told.value)
    assert m.service.COMMAND in str(told.value)


def test_the_password_is_explained_once_and_before_the_first_command(m):
    launchd = Launchd(m, answers=["y", "y"])
    launchd.sys.sudo("Why.", ["first"])
    launchd.sys.approve("Why not.", [["sudo", "second"]])
    assert launchd.said.count("the one you log in to this Mac with. Nothing shows while you type") == 1
    assert launchd.said.index("Nothing shows") < launchd.said.index("sudo first")


@pytest.mark.parametrize("apples,homebrews,found", [
    (0, ["git", "git-upload-pack"], "/usr/bin/git"), (69, ["git", "git-upload-pack"], "homebrew"), (69, ["git"], "git"),
    (None, ["git", "git-upload-pack"], "homebrew")])
def test_a_git_that_works(m, monkeypatch, tmp_path, apples, homebrews, found):
    """69: a licence that nobody accepted. None: Apple's tools are not there, and its git would open a dialog."""
    for name in homebrews:
        (tmp_path / name).touch(0o755)

    def run(command, **_):
        assert apples is not None or command[0] != "/usr/bin/git"
        return SimpleNamespace(returncode=(2 if apples is None else 0) if "xcode-select" in command[0] else apples)
    monkeypatch.setattr(m.mac, "HOMEBREW", (str(tmp_path / "none"), str(tmp_path)))
    monkeypatch.setattr(m.mac.subprocess, "run", run)
    assert m.git() == (f"{tmp_path}/git" if found == "homebrew" else found)


def test_the_agent_is_known_as_ours_and_another_is_not(m, paths):
    text = m.service.unit_text(paths)
    agent = plistlib.loads(text.encode())
    assert agent["Label"] == LABEL and agent["RunAtLoad"] and agent["KeepAlive"] == {"SuccessfulExit": False}
    assert agent["EnvironmentVariables"]["HARNESS_DATA_DIR"] == str(paths.data)
    assert f"{Path.home()}/.local/bin" in agent["EnvironmentVariables"]["PATH"].split(":")
    assert m.service._is_our_unit(text, paths)
    # what scripts/install.sh looks for
    assert f"<string>{paths.app}/backend/.venv/bin/python</string>" in text and f"<string>{paths.app}/backend</string>" in text
    for other in ("", "<plist/>", "<plist", plistlib.dumps({"Label": LABEL}).decode(), plistlib.dumps([1]).decode()):
        assert not m.service._is_our_unit(other, paths)


@pytest.mark.parametrize("link", ["home", ".local", ".local/share/teamai"])
def test_a_data_folder_behind_a_link_is_used_by_its_real_path_and_told(m, paths, tmp_path, link):
    real = tmp_path / "disk/real"
    if link == "home":
        shutil.rmtree(tmp_path / "home")
    place = tmp_path / "home" if link == "home" else tmp_path / "home" / link
    place.parent.mkdir(parents=True, exist_ok=True)
    real.mkdir(parents=True)
    place.symlink_to(real)
    m.service.prepare_files.__globals__["_private_folder"](paths.data)
    folder = plistlib.loads(m.service.unit_text(paths).encode())["EnvironmentVariables"]["HARNESS_DATA_DIR"]
    assert folder == os.path.realpath(paths.data) and folder.startswith(os.path.realpath(real))
    launchd = Launchd(m)
    m.mac.tell_links(launchd.sys, paths.data)
    assert f"it really is {folder}" in launchd.said and "accepts no links" in launchd.said


def test_a_link_in_the_place_of_the_environments_is_told(m, paths, tmp_path):
    paths.data.mkdir(parents=True)
    (paths.data / "library-envs").symlink_to(tmp_path)
    launchd = Launchd(m)
    m.mac.tell_links(launchd.sys, paths.data)
    assert "library-envs is a link" in launchd.said


def test_nothing_is_said_without_links(m, paths):
    launchd = Launchd(m)
    m.mac.tell_links(launchd.sys, Path(os.path.realpath(paths.data)))
    assert launchd.said == ""


@pytest.mark.parametrize("last", ["process", "port"])
def test_stopping_waits_for_the_process_and_its_port(m, last):
    """launchd forgets the job a moment before. An upgrade copies the data next, and a restart needs the port."""
    launchd = Launchd(m)
    launchd.loaded, launchd.listening, looks = True, {m.mac.PORT: 500}, []
    normal = launchd.answer

    def answer(argv):
        if not launchd.loaded and argv[0] == ("/bin/ps" if last == "process" else "/usr/sbin/netstat"):
            looks.append(argv)
            if len(looks) == 3:
                launchd.listening = {}
            if argv[0] == "/bin/ps":
                return m.system.Result(*((0, "500\n", "") if len(looks) < 3 else (1, "", "")))
        return normal(argv)
    launchd.answer = answer
    m.mac.UNLOAD_S = 5.0
    assert m.mac.unload(launchd.sys) == "" and len(looks) >= 3 and launchd.listening == {}


def test_a_process_that_does_not_end_is_told(m):
    launchd = Launchd(m)
    launchd.loaded, launchd.results = True, {"/bin/ps": m.system.Result(0, "500\n", "")}
    assert "did not end in time" in m.mac.unload(launchd.sys)


def test_a_port_that_opens_between_the_two_looks_is_not_anothers(m):
    """lsof looked before TeamAI opened its port and netstat after: the installer then stopped TeamAI's first start."""
    launchd = Launchd(m)
    normal = launchd.answer

    def answer(argv):
        found = normal(argv)
        if argv[0] == "/usr/sbin/lsof":
            launchd.listening = {7440: 500}
        return found
    launchd.answer = answer
    assert m.mac.listeners(launchd.sys, 7440) == {500}


@pytest.mark.parametrize("silent", [False, True])
def test_who_listens(m, silent):
    launchd = Launchd(m)
    launchd.netstat_is_silent = silent
    assert m.mac.listeners(launchd.sys, 7440) == set()
    launchd.listening = {7440: None}
    assert m.mac.listeners(launchd.sys, 7440) == {-1}  # another account's
    launchd.listening = {7440: 500}
    assert m.mac.listeners(launchd.sys, 7440) == {500}


@pytest.mark.parametrize("silent", [False, True])
def test_the_ports_for_the_phone_that_are_taken(m, silent):
    launchd = Launchd(m)
    launchd.netstat_is_silent, launchd.listening = silent, {443: None, 22: None}
    assert m.vpn._listening(launchd.sys) == {443}


def test_a_start_that_fails_stops_trying_and_shows_the_log(m, paths, monkeypatch):
    launchd = Launchd(m)
    m.state.State.load(paths).save()
    log = m.mac.service_log()
    log.parent.mkdir(parents=True)
    log.write_text("it says why, at /?token=abc\n")
    answer = launchd.answer

    def crash(argv):
        found = answer(argv)
        if argv[1:2] == ["bootstrap"]:
            launchd.state = "spawn scheduled"
        return found
    launchd.answer = crash
    with pytest.raises(m.system.StepFailed, match="it says why, at /.token=\\*\\*\\*"):
        m.service.start(launchd.sys, paths)
    assert not launchd.loaded and stat.S_IMODE(paths.unit.stat().st_mode) == 0o600


def test_removing_takes_the_agent_its_log_and_the_sandboxs_folders(m, paths, monkeypatch):
    launchd = Launchd(m)
    launchd.loaded = True
    monkeypatch.setattr(m.mac.clear_scratch, "__defaults__", (0.05,))
    paths.unit.parent.mkdir(parents=True)
    paths.unit.write_text(m.service.unit_text(paths))
    m.mac.service_log().parent.mkdir(parents=True)
    for name in ("teamai.log", "teamai.log.1"):
        m.mac.service_log().with_name(name).touch()
    (m.mac.SCRATCH / "teamai-sbx-1/x").mkdir(parents=True)
    (m.mac.SCRATCH / "another").mkdir()
    assert m.service.remove(launchd.sys, paths) == ""
    assert not launchd.loaded and not paths.unit.exists() and not m.mac.service_log().parent.exists()
    assert [p.name for p in m.mac.SCRATCH.iterdir()] == ["another"]


def test_the_name_of_the_sandboxs_folders(m):
    from app.config import Settings
    assert Settings.model_fields["sandbox_unit_prefix"].default == m.service.SCRATCH


# --- its log ---

def test_the_log_stays_small_and_private(m, tmp_path):
    log = tmp_path / "logs/teamai.log"
    source, target = os.pipe()
    with open(target, "wb", buffering=0) as writer:
        for number in range(40):
            writer.write(f"{number:09}\n".encode())
    m.mac_agent.keep_log(source, log, limit=100)
    files = sorted(log.parent.iterdir())
    assert all(file.stat().st_size <= 500 and stat.S_IMODE(file.stat().st_mode) == 0o600 for file in files)
    assert "000000039" in "".join(file.read_text() for file in files)


def test_the_log_turns_over(m, tmp_path):
    log = tmp_path / "logs/teamai.log"
    for number in range(4):
        source, target = os.pipe()
        os.write(target, bytes([65 + number]) * 60)
        os.close(target)
        m.mac_agent.keep_log(source, log, limit=100)
        os.close(source)
    assert log.with_name("teamai.log.1").read_text() == "C" * 60 + "D" * 60 and not log.exists()


# --- its Python ---

@pytest.fixture
def pythons(m, paths, monkeypatch):
    for name in (OLD, NEW):
        (paths.root / "python" / name / "bin").mkdir(parents=True)
    monkeypatch.setattr(m.mac.python, "base_prefix", str(paths.root / "python" / NEW))
    return paths.root / "python"


def test_the_operators_setup_sees_only_the_new_python(m, paths, pythons):
    with m.mac.without_other_pythons(paths.root):
        assert not (pythons / OLD).exists()
    assert [p.name for p in pythons.iterdir()] == [NEW]


def test_the_older_python_comes_back_when_the_person_says_no(m, paths, pythons):
    with pytest.raises(m.system.Declined), m.mac.without_other_pythons(paths.root):
        raise m.system.Declined
    assert sorted(p.name for p in pythons.iterdir()) == [OLD, NEW]


def test_a_new_python_is_a_reason_to_set_the_operator_up_again(m, paths, pythons):
    state = m.state.State(paths.config / "x", agents=["claude"], operator_python=OLD)
    assert m.subscription.needs_repair(state)
    state.operator_python = NEW
    assert not m.subscription.needs_repair(state)


def test_the_operators_setup_gets_the_macs_script_and_that_python(m, paths, pythons, monkeypatch):
    launchd = Launchd(m, answers=["y"])
    state = m.state.State(paths.config / "x", agents=["claude"])
    m.subscription.operator_setup(launchd.sys, paths, state)
    command = launchd.calls[-1]
    assert command.startswith(f"sudo /bin/bash {paths.app}/scripts/setup-operator-user-macos.sh --owner ")
    assert f"--python {pythons / NEW}/bin/python3." in command and state.operator_python == NEW


RUN_AS_OPERATOR = "/private/var/lib/harness/bin/run-as-operator"


def own_programs(commands):
    """The commands that start something of the Operator's own: Claude Code, Codex, or anything in its folders."""
    return [c for c in commands if re.search(r"run-as-operator|/\.local/bin/|\b(claude|codex) (auth|login|sandbox|--version)", c)]


def test_the_operators_programs_start_only_through_the_way_into_its_session(m, paths, pythons, monkeypatch):
    """`sudo -u` would leave them in the person's desktop session, where they can act as the person."""
    launchd = Launchd(m, answers=["both", "", *["y"] * 9])
    claude = Path(os.environ["HOME"]) / ".local/bin/claude"
    claude.parent.mkdir(parents=True, exist_ok=True)
    claude.write_text("x")
    claude.chmod(0o755)
    asked = []
    result, normal = m.system.Result, launchd.answer

    def answer(argv):
        asked.append(" ".join(argv))
        if argv[-2:] == ["auth", "status"]:
            return result(0, '{"loggedIn": %s}' % ("true" if any("auth login" in c for c in asked) else "false"), "")
        if argv[-2:] == ["login", "status"]:
            return result(0 if any("--device-auth" in c for c in asked) else 1, "", "")
        if "checked" in " ".join(argv):
            return result(0, "checked\n", "")
        return normal(argv)
    launchd.answer = answer
    monkeypatch.setattr(m.subscription, "fetch_codex", lambda sys, folder, arch: folder / "codex")
    monkeypatch.setattr(m.service, "restart_if_needed", lambda *a: True)
    m.service.prepare_files(paths) if (paths.app / ".env.example").exists() else (paths.app / ".env").write_text("")
    m.subscription.run(m.cli.Ctx(launchd.sys, paths, m.state.State(paths.config / "x")))
    started = own_programs(asked)
    assert all(re.match(rf"sudo (-n )?{RUN_AS_OPERATOR} (claude|codex) ", c) for c in started), started
    for wanted in ("claude --version", "claude auth status", "claude auth login", "codex --version", "codex login status",
                   "codex login --device-auth", "codex sandbox "):
        if wanted != "claude --version":  # only looked at when Claude was chosen before
            assert any(f"{RUN_AS_OPERATOR} {wanted}" in c for c in started), wanted
    assert "harness-operator/.local/bin" not in launchd.said
    assert "sudo -u harness-operator" not in launchd.said and "address" in launchd.said


def test_no_other_way_is_in_the_installers_code(m):
    """What `sudo -u harness-operator` still starts is macOS's own, or TeamAI's Python with a file of TeamAI's."""
    folder = Path(m.subscription.__file__).parent
    for file in folder.glob("*.py"):
        for call in re.findall(r"as_operator\((.*)", file.read_text()):
            assert not re.search("claude|codex|agent", call) or file.name == "subscription.py", (file, call)
    assert all(command[:3] == ["sudo", "-n", RUN_AS_OPERATOR] for command in m.subscription.LOOK_UPS)
    copy = m.uninstall._mac_copy(["operator", "repos"], ["/private/var/lib/harness-operator/.claude/projects"])
    for command in [*copy.values(), m.subscription.as_operator(m.mac.program("chmod"), "600", "x")]:
        assert command[:4] == ["sudo", "-u", "harness-operator", "-H"]
        assert command[4].startswith(("/usr/bin/", "/bin/", str(m.mac.python_folder()))), command


def test_settings_for_other_copies_of_the_operators_programs_go(m, paths):
    names = ["HARNESS_OPERATOR_CLAUDE", "HARNESS_OPERATOR_CODEX", "HARNESS_OPERATOR_OPENCODE", "HARNESS_OPERATOR_SUDO"]
    paths.data.mkdir(parents=True, mode=0o700)
    (paths.app / "workflows").mkdir(parents=True, exist_ok=True)
    (paths.app / "workflows").chmod(0o700)
    env = paths.app / ".env"
    env.write_text("KEEP=1\n" + "".join(f"{name}=/x\n" for name in names))
    env.chmod(0o600)
    ctx = m.cli.Ctx(Launchd(m).sys, paths, m.state.State(paths.config / "x"))
    step = m.cli.STEPS[0]
    assert not step.done(ctx)
    step.run(ctx)
    assert env.read_text() == "KEEP=1\n" and env.stat().st_mode & 0o777 == 0o600
    assert step.done(ctx) and ctx.state.restart_needed


def test_the_person_is_told_of_macos_own_question_and_what_to_do_after_a_no(m, paths, pythons):
    launchd = Launchd(m, answers=["y"])
    launchd.results = {"sudo /bin/bash": m.system.Result(1, "", "")}
    with pytest.raises(m.system.StepFailed, match="Full Disk Access"):
        m.subscription.operator_setup(launchd.sys, paths, m.state.State(paths.config / "x", agents=["claude"]))
    assert "macOS may" in launchd.said and "administer" in launchd.said


def test_the_person_is_told_what_the_operators_setup_writes_elsewhere_before_it_does(m, paths, pythons):
    launchd = Launchd(m, answers=["n"])
    with pytest.raises(m.system.Declined):
        m.subscription.operator_setup(launchd.sys, paths, m.state.State(paths.config / "x", agents=["claude"]))
    script = (Path(__file__).resolve().parents[3] / "scripts/setup-operator-user-macos.sh").read_text()
    for name in ("CRON_DENY", "AT_DENY", "SSHD_DENY"):
        file = re.search(f"^{name}=/private(.+)$", script, re.MULTILINE)[1]
        assert file in launchd.said, file
    assert not [c for c in launchd.calls if "setup-operator-user" in c]


def test_the_operators_places(m):
    assert m.subscription.HOME == "/private/var/lib/harness-operator"
    assert m.state.Paths.default().operator_files == Path(m.subscription.FILES)
    assert set(m.subscription.CODEX) == {"x86_64", "aarch64"}
    assert all("-darwin-" in address for address, _ in m.subscription.CODEX.values())


# --- the archive ---

def test_the_copy_has_each_hard_link_whole_and_no_sign_in(m, tmp_path):
    top, home = tmp_path / "harness", tmp_path / "op"
    (top / "repos/a/.codex").mkdir(parents=True)
    (top / "repos/a/one").write_text("same")
    os.link(top / "repos/a/one", top / "repos/a/two")
    os.symlink("/etc/passwd", top / "repos/a/link")
    (top / "repos/a/.codex/auth.json").write_text("secret")
    (home / ".claude/projects/x").mkdir(parents=True)
    (home / ".claude/projects/x/.credentials.json").write_text("secret")
    (home / ".claude/projects/x/talk.jsonl").write_text("talk")
    archive = tmp_path / "x.tar"
    with open(archive, "wb") as file:
        subprocess.run([sys.executable, "-I", m.pack.__file__, str(top), "repos", "--", str(home), ".claude/projects"],
                       stdout=file, check=True)
    with tarfile.open(archive) as tar:
        kinds = {member.name: member.type for member in tar}
        assert tar.extractfile("repos/a/two").read() == b"same" and tar.getmember("repos/a/link").issym()
    assert kinds["repos/a/one"] == kinds["repos/a/two"] == tarfile.REGTYPE
    assert "repos/a/.codex/auth.json" not in kinds and ".claude/projects/x/.credentials.json" not in kinds
    assert ".claude/projects/x/talk.jsonl" in kinds
    assert archive.read_bytes()[-1024:] == bytes(1024)


def test_a_copy_that_cannot_be_made_is_an_error(m, tmp_path):
    done = subprocess.run([sys.executable, "-I", m.pack.__file__, str(tmp_path), "gone"], capture_output=True)
    assert done.returncode == 1 and b"gone" in done.stderr


# --- uninstalling ---

def operator(m, paths):
    """With its folders and its rule."""
    root = m.service.SYSTEM_ROOT
    for name in ("harness-operator/.claude/projects/x", "harness/repos/tool", "harness/operator/flow", "harness/codex/bin"):
        (root / "private/var/lib" / name).mkdir(parents=True)
    (root / "private/etc/sudoers.d").mkdir(parents=True)
    (root / "private/etc/sudoers.d/harness-operator").touch()
    paths.data.mkdir(parents=True)
    state = m.state.State.load(paths)
    state.agents, state.version = ["claude"], "0.4.0"
    state.save()
    return state


LATE = """\
import os, sys, subprocess, urllib.request  # as this system has them
from pathlib import Path
from types import SimpleNamespace
top = Path(sys.argv[2])
platform, sys.platform = sys.platform, "darwin"
from app.installer import cli, mac, service, state, system, uninstall
sys.platform = platform
before = set(sys.modules)
sys.path.append(sys.argv[1])
from tests.installer import test_mac as t
for name in set(sys.modules) - before:
    del sys.modules[name]  # what only the tests loaded hides no late import
service.BASE, service.SYSTEM_ROOT, mac.POLL_S, mac.UNLOAD_S = "http://127.0.0.1:1", top / "system", 0.01, 0.05
mac.SCRATCH, mac.APPLICATIONS = top / "scratch", top / "Applications"
mac.has_record, mac.mounts = lambda kind, name: False, list
synced = []
mac._LIBC = SimpleNamespace(sync_volume_np=lambda folder, how: synced.append(folder) and 0 or 0)
paths = state.Paths(**{name: Path(value) for name, value in eval(sys.argv[3]).items()})
late, moved = [], []
sys.addaudithook(lambda event, args: late.append(args[0]) if event == "import" and moved else None)
real = os.rename
def rename(source, target):
    real(source, target)
    if str(source) == str(paths.app):
        moved.append(True)
os.rename = rename
cli.hold_lock = lambda home: None
launchd = t.Launchd(SimpleNamespace(system=system), answers=["y", "delete", "y"], log=paths.log)
code = cli.main(["uninstall"], launchd.sys, paths)
assert moved and synced, launchd.said
print("late:", code, late)
"""


def test_nothing_is_loaded_once_the_program_goes(m, paths, tmp_path):
    """Its own Python goes too, with all that it could still load. Without an Operator, and with `delete`."""
    from dataclasses import asdict
    state = m.state.State.load(paths)
    state.version, state.finished = "0.4.0", True
    state.save()
    paths.data.mkdir(parents=True)
    paths.command.parent.mkdir(parents=True)
    paths.command.write_text(m.service.command_text(paths))
    (paths.config / "owner_token").write_text("x")
    done = subprocess.run([sys.executable, "-c", LATE, str(BACKEND), str(tmp_path),
                           repr({name: str(value) for name, value in asdict(paths).items()})], cwd=BACKEND, text=True,
                          capture_output=True, timeout=60)
    assert done.stdout.endswith("late: 0 []\n"), done.stdout + done.stderr
    assert not paths.app.exists() and not paths.config.exists() and not paths.data.exists() and not paths.log.exists()


def test_the_commands_of_an_uninstall(m, paths):
    ctx = m.cli.Ctx(Launchd(m).sys, paths, operator(m, paths))
    commands = m.uninstall._commands(ctx, m.uninstall._look(ctx))
    assert list(commands) == ["stop", "measure", "prepare", "logins", "archive", "own", "uninstall", "root"]
    assert all(shutil.which(word) != word or word.startswith("/") for command in commands.values() for word in command[1:2])
    # crontab refuses a user who is in cron.deny, also to root: the script removes the table itself.
    assert "timers" not in commands
    assert commands["uninstall"] == ["sudo", "/bin/bash", f"{paths.app}/scripts/setup-operator-user-macos.sh", "--uninstall",
                                     "--delete-work"]
    assert commands["own"][-2:] == ["{}", ";"]
    assert "codex" not in " ".join(commands["archive"]).split()  # root's copy of the program


APPLES_OWN = ["/usr/sbin/cfprefsd", "/System/Library/Frameworks/Security.framework/trustd", "/usr/libexec/lsd"]


@pytest.mark.parametrize("left,ends", [([APPLES_OWN], True), ([["/bin/bash", *APPLES_OWN], APPLES_OWN], True),
                                       ([["/private/var/lib/harness-operator/.local/bin/claude"]], False)])
def test_what_launchd_starts_again_for_the_operators_session_is_not_waited_for(m, paths, monkeypatch, left, ends):
    """Where sudo asks for the password each time, there is always one of them by the next look."""
    ctx = m.cli.Ctx(Launchd(m).sys, paths, operator(m, paths))
    plan = m.uninstall._look(ctx)
    plan.commands = m.uninstall._commands(ctx, plan)
    ctx.sys._approved.update(map(tuple, plan.commands.values()))
    monkeypatch.setattr(m.uninstall, "WAIT_S", 0.05)
    monkeypatch.setattr(m.uninstall, "POLL_S", 0.01)
    shown, now = list(left), []

    def run(argv, **_):
        if argv[0] == "/bin/ps":
            assert argv == ["/bin/ps", "-U", "harness-operator", "-o", "pid="]
            now[:] = shown.pop(0) if len(shown) > 1 else shown[0]
            return m.system.Result(0, "".join(f"  {number}\n" for number in range(len(now))), "")
        return m.system.Result(0, "", "")  # pkill always finds some
    monkeypatch.setattr(ctx.sys, "run", run)
    monkeypatch.setattr(m.mac, "_program_file", lambda pid: now[pid])
    if ends:
        return m.uninstall._end_processes(ctx.sys, plan)
    with pytest.raises(m.system.StepFailed, match="do not end"):
        m.uninstall._end_processes(ctx.sys, plan)


@pytest.mark.parametrize("file,counts", [
    ("/usr/libexec/lsd", False), ("/bin/sleep", True), (None, False), ("", True),
    ("/System/Library/Frameworks/Ruby.framework/Versions/2.6/usr/bin/ruby", True)])
def test_a_program_is_known_by_its_file(m, monkeypatch, file, counts):
    """None: it has ended. Nothing: macOS does not say, so it counts. A Ruby of Apple's runs anybody's code."""
    launchd = Launchd(m)
    monkeypatch.setattr(launchd.sys, "run", lambda argv, **_: m.system.Result(0, " 77\n", ""))
    monkeypatch.setattr(m.mac, "_program_file", lambda pid: file)
    assert bool(m.mac.programs_of(launchd.sys, "x")) == counts


@pytest.mark.skipif(sys.platform != "darwin", reason="asks macOS itself")
def test_a_program_that_calls_itself_apples_is_found_on_a_real_mac(m, tmp_path):
    import getpass
    import time
    started = [subprocess.Popen(argv) for argv in (["/bin/bash", "-c", "exec -a /usr/libexec/not-apples /bin/sleep 41"],
                                                   ["/usr/bin/ruby", "-e", "sleep 43"])]
    try:
        time.sleep(3)
        found = m.mac.programs_of(m.system.System(tmp_path / "log"), getpass.getuser())
        assert "/bin/sleep" in found and any(name.endswith("/ruby") for name in found), found
        assert not any(name.startswith("/usr/libexec/") for name in found), found
    finally:
        for one in started:
            one.kill()
            one.wait()
    assert m.mac._program_file(started[0].pid) is None


def test_going_on_after_a_cut_uses_the_copy_that_was_made(m, paths, tmp_path):
    state = operator(m, paths)
    folder = paths.data / m.uninstall.ARCHIVE
    folder.mkdir()
    archive, top = folder / "20261223-101010.tar", m.service.SYSTEM_ROOT / "private/var/lib"
    with open(archive, "wb") as file:
        subprocess.run([sys.executable, "-I", m.pack.__file__, str(top / "harness"), "operator", "repos", "--",
                        str(top / "harness-operator"), ".claude/projects"], stdout=file, check=True)
    shutil.rmtree(top / "harness-operator")
    state.archived = archive.name
    state.to_restore = [archive.name]
    state.save()
    m.uninstall._sudoers().unlink()  # the script had begun
    ctx = m.cli.Ctx(Launchd(m).sys, paths, state)
    plan = m.uninstall._look(ctx)
    assert plan.copied == archive and not plan.aside
    assert "archive" not in m.uninstall._commands(ctx, plan)
    m.uninstall.give_up(ctx)  # an install goes on instead: the copy is still one to put back
    assert archive.exists() and state.to_restore == [archive.name]


def test_an_operator_that_is_whole_makes_an_older_copy_old(m, paths):
    state = operator(m, paths)
    (paths.data / m.uninstall.ARCHIVE).mkdir()
    (paths.data / m.uninstall.ARCHIVE / "20261223-101010.tar").touch()
    state.archived, state.to_restore = "20261223-101010.tar", ["20261223-101010.tar"]
    m.uninstall.give_up(m.cli.Ctx(Launchd(m).sys, paths, state))
    assert state.to_restore == []


@pytest.mark.parametrize("answer,left", [("n\n", True), ("y\n", False)])
def test_the_script_that_finishes_an_uninstall(m, paths, tmp_path, answer, left):
    plan = m.uninstall._Plan(command=True)
    script = m.uninstall._finish_text(paths, plan, ["Done."])
    assert "sync -f" not in script and "flock -n" not in script and "/usr/bin/perl" in script
    shutil.rmtree(paths.app)
    (paths.root / "python/x").mkdir(parents=True)
    (paths.root / "finish-uninstall").write_text(script)
    sudo = tmp_path / "bin/sudo"
    sudo.parent.mkdir()
    sudo.write_text('#!/bin/sh\nexec "$@"\n')
    sudo.chmod(0o755)
    done = subprocess.run(["/bin/sh", str(paths.root / "finish-uninstall"), "uninstall"], input=answer, text=True,
                          capture_output=True, env={**os.environ, "PATH": f"{sudo.parent}:/usr/bin:/bin"})
    assert paths.root.exists() == left, done
    assert "is not TeamAI's" not in done.stdout and done.returncode == int(left), done


# --- upgrading ---

def test_no_command_of_an_upgrade_needs_gnu(m, tmp_path):
    folder = m.upgrade._Folder("operator_files", tmp_path / "operator", True, tmp_path / "b/20261223-101010-0.4.0")
    commands = folder.commands()
    assert set(commands) == {"measure", "save", "delete", "make", "copy", "aside", "back"}
    assert all(command[1].startswith("/") for command in commands.values())
    assert not {"-T", "--one-file-system", "--summarize"} & {word for command in commands.values() for word in command}


def test_the_setup_script_that_is_compared(m):
    assert (Path(__file__).parents[3] / m.upgrade._SETUP_SCRIPT).name == "setup-operator-user-macos.sh"


def test_copying_into_a_folder_that_is_there(m, tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a/x").touch()
    shown = m.mac.copy_command(tmp_path / "a", tmp_path / "b", share=True)
    assert shown == ["/bin/cp", "-ac", str(tmp_path / "a"), str(tmp_path / "b")]
    (tmp_path / "b").mkdir()
    subprocess.run(m.mac.copy_command(tmp_path / "a", tmp_path / "b"), check=True)
    assert [p.name for p in (tmp_path / "b").iterdir()] == ["x"]


# --- Tailscale ---

def test_the_apps_command_line_needs_no_sudo_and_does_not_open_the_app(m, tmp_path):
    program = tmp_path / "Applications/Tailscale.app/Contents/MacOS/Tailscale"
    program.parent.mkdir(parents=True)
    program.touch()
    assert m.vpn.off_command(443) == ["/usr/bin/env", "TAILSCALE_BE_CLI=1", str(program), "serve", "--https=443", "off"]
    launchd = Launchd(m, answers=["y"])
    m.vpn._change(launchd.sys, "why", ["serve", "--bg"])
    assert launchd.calls == [f"/usr/bin/env TAILSCALE_BE_CLI=1 {program} serve --bg"] and launchd.calls[0] in launchd.said
    with pytest.raises(m.system.Declined):
        m.vpn._change(Launchd(m, answers=[""]).sys, "why", ["serve", "--bg"])


def test_without_the_app_changes_need_sudo(m, monkeypatch):
    monkeypatch.setattr(m.mac, "tailscale", lambda: ["/opt/homebrew/bin/tailscale"])
    assert m.vpn.off_command(443)[:2] == ["sudo", "/opt/homebrew/bin/tailscale"]


def test_a_missing_tailscale_is_named_with_its_page_and_nothing_is_downloaded(m, paths, monkeypatch):
    monkeypatch.setattr(m.mac, "tailscale", lambda: ["tailscale"])
    launchd = Launchd(m, answers=["1", "2"])
    launchd.results = {"tailscale version": m.system.Result(127, "", "")}
    with pytest.raises(m.vpn._GiveUp):
        m.vpn._get_tailscale(launchd.sys, paths)
    assert launchd.said.count("https://tailscale.com/download/mac") == 2
    assert launchd.calls == ["tailscale version"] * 3


# --- the walkthrough ---

def test_no_step_for_what_a_mac_has_not(m):
    assert "sandbox permissions and start at boot" not in [step.name for step in m.cli.STEPS]
    assert m.service.host_ready() and not m.service.starts_at_boot()
    assert "when you log in to this Mac, not before" in m.service.RUNS


def test_voice_offers_no_install(m, paths):
    launchd = Launchd(m, answers=["y", ""])
    ctx = m.cli.Ctx(launchd.sys, paths, m.state.State(paths.config / "x"))
    m.voice.run(ctx)
    assert "Install one on this computer" not in launchd.said and "has not been tried on a Mac" in launchd.said
    assert "phone's own speech recognition" in launchd.said and ctx.state.skipped == ["voice"]


ELSEWHERE = "http://box.example:7390"


UNREACHABLE, ADVICE = "transcribe service unreachable: ConnectError.", "Privacy & Security, Local Network"


def a_voice_service(m, paths, monkeypatch, answers, *, restarts=True, password=False, wait=lambda sys, address: None):
    """On another computer, which the terminal reaches. `answers`: what goes wrong each time TeamAI itself tries. The
    install goes through its steps from voice on."""
    launchd = Launchd(m, answers=["y", "other", ELSEWHERE, "y", "its-token", *["again"] * (len(answers) - 1), "stop"])
    (paths.app / ".env").write_text("")
    ctx, tried, texts = m.cli.Ctx(launchd.sys, paths, m.state.State.load(paths)), [], list(answers)
    ctx.state.phone = "yes"
    monkeypatch.setattr(m.voice, "_health", lambda address: ({"ok": True, "model": "x", "loaded": True}, ""))
    monkeypatch.setattr(m.voice, "_takes", lambda address, token: True)
    monkeypatch.setattr(m.voice, "_wait_loaded", wait)
    monkeypatch.setattr(m.voice, "_transcribe", lambda address, token: (" ".join(m.voice.WORDS), 3.0))

    def restart(sys, paths, state):
        if not state.restart_needed:
            return True
        tried.append("restart")
        state.restart_needed = not restarts
        return restarts

    def through(paths):
        tried.append(m.state.env_get(paths.app / ".env", m.voice.URL))
        return texts.pop(0)

    def set_password(ctx):
        tried.append("password")
        ctx.state.restart_needed = True
    monkeypatch.setattr(m.service, "restart_if_needed", restart)
    monkeypatch.setattr(m.voice, "_through_teamai", through)
    step = m.cli.Step
    monkeypatch.setattr(m.cli, "STEPS", [step("voice", m.voice.done, m.voice.run, needs_phone=True),
                                         *([step("password", lambda c: False, set_password, needs_phone=True)] if password else []),
                                         step("pairing", lambda c: tried.append("pairing") or True, None, needs_phone=True)])
    m.cli._install(ctx)
    return ctx, launchd, tried


def test_voice_elsewhere_is_tested_by_teamai_itself(m, paths, monkeypatch):
    ctx, launchd, tried = a_voice_service(m, paths, monkeypatch, [""])
    assert tried == ["restart", ELSEWHERE, "pairing"] and "Voice works" in launchd.said and ctx.state.skipped == []
    assert ADVICE not in launchd.said


def test_one_restart_is_enough_for_voice_elsewhere_and_a_password(m, paths, monkeypatch):
    _, launchd, tried = a_voice_service(m, paths, monkeypatch, [""], password=True)
    assert tried == ["password", "restart", ELSEWHERE, "pairing"] and launchd.said.count("Voice works") == 1


def test_when_macos_keeps_teamai_out_of_the_network_it_says_where_to_allow_it(m, paths, monkeypatch):
    ctx, launchd, tried = a_voice_service(m, paths, monkeypatch, [UNREACHABLE, ""])
    assert launchd.said.count(ADVICE) == 1 and "Voice works" in launchd.said
    assert tried == ["restart", ELSEWHERE, ELSEWHERE, "pairing"] and ctx.state.skipped == []


@pytest.mark.parametrize("problem", ["transcribe service timed out.", "transcribe service answered 500.",
                                     "TeamAI did not answer.", "no text came back."])
def test_what_is_not_the_network_gets_no_advice_about_it(m, paths, monkeypatch, problem):
    ctx, launchd, _ = a_voice_service(m, paths, monkeypatch, [problem])
    assert problem in launchd.said and ADVICE not in launchd.said and ADVICE not in m.phone._LEFT_OUT[m.voice.BLOCKED]
    assert "Voice works: " not in launchd.said and ctx.state.skipped == [m.voice.BLOCKED]
    ctx.state.skipped = []
    monkeypatch.setattr(m.voice, "_through_teamai", lambda paths: problem)
    m.voice.after_upgrade(ctx)
    assert launchd.said.count(problem) == 2 and ADVICE not in launchd.said and ctx.state.skipped == [m.voice.BLOCKED]


def test_voice_that_teamai_cannot_reach_is_kept_told_and_tested_again(m, paths, monkeypatch):
    ctx, launchd, _ = a_voice_service(m, paths, monkeypatch, [UNREACHABLE])
    assert "Voice works: " not in launchd.said and ctx.state.skipped == [m.voice.BLOCKED]
    assert m.state.env_get(paths.app / ".env", m.voice.URL) == ELSEWHERE and m.voice.BLOCKED in m.phone._LEFT_OUT
    for problem, left in ((UNREACHABLE, [m.voice.BLOCKED]), ("", [])):  # the same command again asks nothing
        again = Launchd(m)
        monkeypatch.setattr(m.voice, "_through_teamai", lambda paths, problem=problem: problem)
        m.cli._install(m.cli.Ctx(again.sys, paths, ctx.state))
        assert ctx.state.skipped == left and (ADVICE in again.said) == bool(problem) and "What now?" not in again.said


def test_a_service_that_still_loads_is_not_tested_when_nobody_waits(m, paths, monkeypatch):
    ctx, launchd, _ = a_voice_service(m, paths, monkeypatch, [UNREACHABLE])
    monkeypatch.setattr(m.voice, "_through_teamai", lambda paths: pytest.fail("it was tested"))
    monkeypatch.setattr(m.voice, "_health", lambda address: ({"ok": True, "model": "x", "loaded": False}, ""))
    before = launchd.said.count(ADVICE)
    m.cli._install(ctx)
    ctx.state.skipped = []
    m.voice.after_upgrade(ctx)
    assert launchd.said.count("still loading its model") == 2 and launchd.said.count(ADVICE) == before
    assert ctx.state.skipped == [m.voice.BLOCKED]  # nobody knows it yet


def test_a_service_that_loads_again_is_waited_for_by_the_one_who_sets_it_up(m, paths, monkeypatch):
    waited = []

    def wait(sys, address):
        waited.append(address)
        if len(waited) > 1:
            raise m.voice._Problem("it is still loading its model.")
    _, launchd, tried = a_voice_service(m, paths, monkeypatch, [""], wait=wait)
    assert waited == [ELSEWHERE, ELSEWHERE] and tried == ["restart", "pairing"]
    assert "still loading its model" in launchd.said and ADVICE not in launchd.said and "Voice works: " not in launchd.said


def test_voice_is_not_called_working_when_teamai_was_not_restarted(m, paths, monkeypatch):
    ctx, launchd, tried = a_voice_service(m, paths, monkeypatch, [""], restarts=False)
    assert tried == ["restart", "pairing"] and "Voice works: " not in launchd.said and ctx.state.skipped == [m.voice.BLOCKED]


def test_an_upgrade_looks_again_whether_teamai_reaches_the_service(m, paths, monkeypatch):
    ctx, launchd, _ = a_voice_service(m, paths, monkeypatch, [""])
    monkeypatch.setattr(m.voice, "_through_teamai", lambda paths: UNREACHABLE)
    m.voice.after_upgrade(ctx)
    assert ctx.state.skipped == [m.voice.BLOCKED] and ADVICE in launchd.said


def test_the_command_gets_its_folder_on_a_new_mac(m, paths):
    launchd = Launchd(m, answers=["y", "y"])
    m.service.install_command(launchd.sys, paths)
    folder = paths.command.parent
    assert launchd.calls == [f"sudo /usr/bin/install -o root -g wheel -m 755 -d {folder}",
                             f"sudo /usr/bin/install -o root -g wheel -m 755 {paths.app}/teamai-command {paths.command}"]


def test_the_linux_copy_is_back_afterwards():
    from app.installer import mac, service
    assert mac.HERE == (sys.platform == "darwin") and (service.mac is mac)
