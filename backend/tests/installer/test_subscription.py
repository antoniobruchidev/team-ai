"""Connecting Claude Code and Codex. Commands are made up, and downloads come from the test itself."""
import base64
import hashlib
import io
import os
import platform
import pwd
import re
import shlex
import stat
import tarfile
import urllib.error
from email.message import Message
from pathlib import Path

import pytest

from app.installer import cli, service, subscription
from app.installer.cli import SETUP, STEPS, Ctx
from app.installer.state import State, env_get, env_set
from app.installer.system import Declined, Result, StepFailed, System
from app.operator.agents.codex_config import overrides, supported

from .fakes import FakeSystem, ServiceSystem

REPO = Path(__file__).resolve().parents[3]
ME = pwd.getpwuid(os.getuid()).pw_name
AS_OPERATOR = "sudo -u harness-operator -H /var/lib/harness-operator/.local/bin"
LOOK = "sudo -n -u harness-operator -H /var/lib/harness-operator/.local/bin"
READABLE = f"sudo sudo -u {ME} -g harness-operator sh -c"
CLAUDE_LOGIN = "/var/lib/harness-operator/.claude/.credentials.json"
CODEX_LOGIN = "/var/lib/harness-operator/.codex/auth.json"
MAIL = "person@example.com"
OPERATOR_SETTINGS = {
    "HARNESS_OPERATOR_OS_USER": "harness-operator",
    "HARNESS_OPERATOR_PYTHON": "/var/lib/harness-operator/mcp-venv/bin/python",
    "HARNESS_OPERATOR_REPOS": "/var/lib/harness/repos"}
DEFAULT = "HARNESS_DEFAULT_OPERATOR_AGENT"
REAL_OPEN = subscription._open  # conftest.py replaces it in every test


@pytest.fixture(autouse=True)
def _no_operator_yet(tmp_path_factory, monkeypatch):
    system = tmp_path_factory.mktemp("system")
    (system / "etc").mkdir()
    (system / "etc/passwd").write_text("root:x:0:0::/root:/bin/sh\n")
    (system / "etc/group").write_text("root:x:0:\n")
    monkeypatch.setattr(service, "SYSTEM_ROOT", system)


class Computer(ServiceSystem):
    """Where the Operator's user signs in when asked to, if `signs_in`. `versions` are the tools it has,
    `open_logins` the sign-in files that the person can read."""

    def __init__(self, answers, results=None, *, signs_in=True, signed=(), open_logins=(), closes=True):
        super().__init__(answers, results, running=True)
        self.signs_in, self.signed, self.closes = signs_in, set(signed), closes
        self.versions: dict[str, str] = {}
        self.open_logins = list(open_logins)
        self.program_was_there = None

    def run(self, argv, **kwargs) -> Result:
        done = super().run(argv, **kwargs)
        command = self.calls[-1] if self.calls else ""
        if done != Result(0, "", ""):
            return done
        if "setup-operator-user.sh" in command:
            if "--codex" in argv:
                self.program_was_there = os.access(argv[argv.index("--codex") + 1], os.X_OK)
                self.versions["codex"] = "codex-cli 0.169.1\n"
            if "--no-claude" not in argv:
                self.versions["claude"] = "2.1.0 (Claude Code)\n"
        elif command.startswith(READABLE):
            return Result(0, "".join(f"{file}\n" for file in self.open_logins) + "checked\n", "")
        elif " chmod 600 " in command and self.closes:
            self.open_logins = []
        elif command.endswith("--version"):
            agent = argv[-2].rsplit("/", 1)[1]
            return Result(0, self.versions[agent], "") if agent in self.versions else Result(1, "", "unknown user")
        elif command.endswith(("claude auth login", "codex login --device-auth")):
            if self.signs_in:
                self.signed.add("claude" if "auth login" in command else "codex")
        elif command.endswith("claude auth status"):
            inside = "true" if "claude" in self.signed else "false"
            return Result(int(inside == "false"), f'{{"loggedIn": {inside}, "email": "{MAIL}"}}\n', "")
        elif command.endswith("codex login status"):
            return Result(0 if "codex" in self.signed else 1, "", f"Logged in as {MAIL}\n")
        return done


@pytest.fixture
def claude(tmp_path):
    file = tmp_path / "home/.local/bin/claude"
    file.parent.mkdir(parents=True)
    file.touch(0o755)
    file.chmod(0o755)
    return file


@pytest.fixture
def codex(monkeypatch):
    """Codex's download, with a small archive. `opened` holds the addresses."""
    return serve(monkeypatch, archive())


@pytest.fixture
def connect(paths, teamai):
    """Runs the step, on a TeamAI that runs, and returns its state."""
    paths.config.mkdir(parents=True, exist_ok=True)
    (paths.config / "owner_token").write_text(teamai.token)

    def go(system, **recorded) -> State:
        state = State.load(paths)
        for key, value in {"version": "0.4.0", **recorded}.items():
            setattr(state, key, value)
        state.save()
        if not paths.unit.exists():
            paths.unit.write_text(service.unit_text(paths))
        subscription.run(Ctx(system, paths, state))
        state.save()  # as the installer does after a step
        return state
    return go


def archive(name: str | None = None, *, extra: str | None = None, mode: int = 0o755) -> bytes:
    name = name or f"package/vendor/{platform.machine()}-unknown-linux-musl/bin/codex"
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        for entry in (name, extra):
            if entry:
                info = tarfile.TarInfo(entry)
                info.size, info.mode = 4, mode
                tar.addfile(info, io.BytesIO(b"code"))
    return data.getvalue()


def integrity_of(data: bytes) -> str:
    return "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()


class Response(io.BytesIO):
    def __init__(self, data: bytes, size: int | None = None):
        super().__init__(data)
        self.headers = Message()
        self.headers["Content-Length"] = str(len(data) if size is None else size)


def serve(monkeypatch, data: bytes, integrity: str | None = None) -> list[str]:
    opened: list[str] = []

    def answer(address):
        opened.append(address)
        return Response(data)
    monkeypatch.setattr(subscription, "_open", answer)
    monkeypatch.setattr(subscription, "CODEX", {
        arch: (address, integrity or integrity_of(data)) for arch, (address, _) in subscription.CODEX.items()})
    return opened


def setup_call(system) -> str:
    return next(call for call in system.calls if "setup-operator-user.sh" in call)


# --- the fixed values ---

def test_teamai_supports_the_codex_that_the_installer_downloads():
    assert set(subscription.CODEX) == {"x86_64", "aarch64"}
    for address, integrity in subscription.CODEX.values():
        version = re.fullmatch(r"https://registry\.npmjs\.org/@openai/codex/-/codex-(.+)-linux-(x64|arm64)\.tgz",
                               address)[1]
        assert supported(version) and version == subscription.CODEX_VERSION
        assert len(base64.b64decode(integrity.removeprefix("sha512-"), validate=True)) == 64


def test_the_names_are_those_of_the_setup_script():
    script = (REPO / "scripts/setup-operator-user.sh").read_text()
    for line in (f"OP_USER={subscription.USER}", f"OP_HOME={subscription.HOME}", f"REPOS={subscription.REPOS}",
                 f"OP_FILES={subscription.FILES}"):
        assert f"\n{line}\n" in script


def test_setup_offers_the_step():
    assert "subscription" in SETUP and [step.name for step in STEPS].count("subscription") == 1


# --- downloading Codex ---

@pytest.mark.parametrize("arch", ["x86_64", "aarch64", "arm64"])
def test_codex_is_unpacked_in_the_layout_the_setup_script_takes(monkeypatch, tmp_path, arch):
    triple = {"x86_64": "x86_64"}.get(arch, "aarch64") + "-unknown-linux-musl"
    opened = serve(monkeypatch, archive(f"package/vendor/{triple}/bin/codex"))
    system = FakeSystem()
    program = subscription.fetch_codex(system, tmp_path, arch)
    assert program.parts[-3:] == (triple, "bin", "codex")
    assert program.read_text() == "code" and os.access(program, os.X_OK)
    assert opened[0].endswith("x64.tgz" if arch == "x86_64" else "arm64.tgz")
    assert not (tmp_path / "codex.tgz").exists()
    assert "420 MB" in system.output.getvalue()


def left_in(folder: Path) -> list[str]:
    return [p.name for p in folder.iterdir() if p.name not in ("home", "opt")]


def test_a_wrong_checksum_leaves_no_file(monkeypatch, tmp_path):
    serve(monkeypatch, archive(), integrity_of(b"another"))
    monkeypatch.setattr(tarfile, "open", lambda *a, **k: pytest.fail("it was unpacked"))
    with pytest.raises(StepFailed, match="checksum"):
        subscription.fetch_codex(FakeSystem(), tmp_path, "x86_64")
    assert left_in(tmp_path) == []


def test_a_download_cut_short_leaves_no_file(monkeypatch, tmp_path):
    monkeypatch.setattr(subscription, "_open", lambda address: Response(b"half", 8))
    with pytest.raises(StepFailed, match="stopped before its end"):
        subscription.fetch_codex(FakeSystem(), tmp_path, "x86_64")
    assert left_in(tmp_path) == []


def test_no_network_is_said_with_the_address(monkeypatch, tmp_path):
    def fail(address):
        raise urllib.error.URLError("no route")
    monkeypatch.setattr(subscription, "_open", fail)
    with pytest.raises(StepFailed, match="registry.npmjs.org.*no route"):
        subscription.fetch_codex(FakeSystem(), tmp_path, "x86_64")


@pytest.mark.parametrize("early_python", [False, True])
@pytest.mark.parametrize("name", ["../x", "package/../../x"])
def test_an_archive_that_reaches_outside_is_refused(monkeypatch, tmp_path, early_python, name):
    if early_python:
        monkeypatch.delattr(tarfile, "data_filter")
    folder = tmp_path / "in"
    folder.mkdir()
    serve(monkeypatch, archive(extra=name))
    with pytest.raises(StepFailed, match="unpacked"):
        subscription.fetch_codex(FakeSystem(), folder, "x86_64")
    assert list(folder.iterdir()) == [] and left_in(tmp_path) == ["in"]


@pytest.mark.filterwarnings("ignore::DeprecationWarning")  # from the newer Python that runs the test
def test_an_early_python_unpacks_a_good_archive(monkeypatch, tmp_path):
    monkeypatch.delattr(tarfile, "data_filter")
    serve(monkeypatch, archive())
    assert os.access(subscription.fetch_codex(FakeSystem(), tmp_path, platform.machine()), os.X_OK)


def test_an_archive_without_the_program_is_refused(monkeypatch, tmp_path):
    serve(monkeypatch, archive("package/README.md"))
    with pytest.raises(StepFailed, match="does not hold the program"):
        subscription.fetch_codex(FakeSystem(), tmp_path, "x86_64")
    assert left_in(tmp_path) == []


def test_ctrl_c_leaves_no_download(monkeypatch, tmp_path):
    class Stopped(Response):
        def read(self, *args):
            raise KeyboardInterrupt
    monkeypatch.setattr(subscription, "_open", lambda address: Stopped(b""))
    with pytest.raises(KeyboardInterrupt):
        subscription.fetch_codex(FakeSystem(), tmp_path, "x86_64")
    assert left_in(tmp_path) == []


def test_progress_is_shown(monkeypatch, tmp_path):
    monkeypatch.setattr(subscription, "_PROGRESS", 2 << 20)
    monkeypatch.setattr(subscription, "_open", lambda address: Response(b"\0" * (5 << 20)))
    system = FakeSystem()
    subscription._download(system, "https://host.example/x", tmp_path / "x")
    assert system.output.getvalue().split("\n")[:2] == ["  2 of 5 MB", "  4 of 5 MB"]


def test_only_https_is_followed():
    follow = subscription._HttpsOnly()
    request = subscription.urllib.request.Request("https://host.example/x")
    with pytest.raises(urllib.error.URLError):
        follow.redirect_request(request, None, 302, "Found", Message(), "http://host.example/x")
    moved = follow.redirect_request(request, None, 302, "Found", Message(), "https://other.example/x")
    assert moved.full_url == "https://other.example/x"


@pytest.fixture
def openers(monkeypatch):
    """Every opener that is asked to open something; none of them does."""
    used = []

    def record(self, request, *args, **kwargs):
        used.append((self, request))
        return Response(b"")
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", record)
    return used


def test_the_real_download_refuses_http(openers):
    with pytest.raises(urllib.error.URLError, match="not https"):
        REAL_OPEN("http://host.example/x")
    assert openers == []


def test_the_real_download_refuses_a_redirect_to_http(openers):
    REAL_OPEN("https://host.example/x")
    [(opener, request)] = openers
    request.timeout = 60

    def redirect(address):
        headers = Message()
        headers["Location"] = address
        return opener.error("http", request, io.BytesIO(), 302, "Found", headers)

    with pytest.raises(urllib.error.URLError, match="not https"):
        redirect("http://host.example/y")
    assert len(openers) == 1
    redirect("https://other.example/y")
    assert openers[1][1].full_url == "https://other.example/y"


def test_an_unknown_processor(tmp_path):
    with pytest.raises(StepFailed, match="riscv64"):
        subscription.fetch_codex(FakeSystem(), tmp_path, "riscv64")


# --- Codex ---

def test_codex_alone(paths, connect, codex):
    system = Computer(["codex", *["y"] * 4])  # look-ups, the setup, the sign-in, the check of its file
    state = connect(system)
    call = setup_call(system)
    assert call.startswith(f"sudo bash {paths.app}/scripts/setup-operator-user.sh --owner {ME} --repo {paths.app} "
                           "--from-installer --no-claude --codex /")
    assert "--owner-reads-home" not in call
    assert system.program_was_there and not (paths.root / "download").exists()
    settings = paths.app / ".env"
    assert {key: env_get(settings, key) for key in OPERATOR_SETTINGS} == OPERATOR_SETTINGS
    assert env_get(settings, "HARNESS_OPERATOR_DIR") == str(paths.operator_files)
    assert env_get(settings, DEFAULT) == "codex"
    shown = system.output.getvalue()
    assert "super-operator does not: it needs Claude Code" in shown
    assert "May the super-operator" not in shown
    assert f"{AS_OPERATOR}/codex login --device-auth" in system.calls
    assert state.agents == ["codex"] and state.skipped == [] and not state.restart_needed
    assert "HARNESS_CODEX_SANDBOX_OK" not in settings.read_text()


def test_the_order(connect, codex, claude):
    system = Computer(["both", "", *["y"] * 5])
    connect(system)
    wanted = ["setup-operator-user.sh", "claude auth login", "codex login --device-auth", READABLE,
              "codex sandbox", "systemctl --user stop teamai", "systemctl --user start teamai"]
    places = [next(i for i, call in enumerate(system.calls) if part in call) for part in wanted]
    assert places == sorted(places)


def test_commands_of_the_operator_run_where_it_can_be(connect, codex, claude):
    system = Computer(["both", "", *["y"] * 5])
    connect(system)
    folders = [folder for call, folder in zip(system.calls, system.folders) if call.startswith("sudo")]
    assert folders and set(folders) == {"/"}


def test_codex_is_not_downloaded_again(paths, codex):
    system = Computer(["y", "y"])
    system.versions["codex"] = "codex-cli 0.169.1\n"
    subscription.operator_setup(system, paths, State(paths.config / "x", agents=["codex"]))
    assert codex == [] and "--codex" not in setup_call(system)


def test_another_version_is_replaced(paths, codex):
    system = Computer(["y", "y"])
    system.versions["codex"] = "codex-cli 0.168.0\n"
    subscription.operator_setup(system, paths, State(paths.config / "x", agents=["claude", "codex"],
                                                     owner_reads_home=True))
    assert len(codex) == 1
    assert "--owner-reads-home --codex /" in setup_call(system) and "--no-claude" not in setup_call(system)


@pytest.mark.parametrize("answers, code, error", [
    (["y", "y"], 1, StepFailed), (["y", "n"], 0, Declined), (["y", "y"], 130, KeyboardInterrupt)])
def test_the_download_goes_away_whatever_stops_the_setup(paths, codex, answers, code, error):
    class Stops(Computer):
        def attach(self, argv, *, cwd=None):
            if super().attach(argv, cwd=cwd) == 130:
                raise KeyboardInterrupt
            return code
    system = Stops(answers, {"sudo bash": Result(code, "", "")})
    with pytest.raises(error):
        subscription.operator_setup(system, paths, State(paths.config / "x", agents=["codex"]))
    assert codex and not (paths.root / "download").exists()


def test_the_sandbox_is_tested_with_the_permissions_of_monitor_mode(paths, connect, codex):
    system = Computer(["codex", *["y"] * 4])
    connect(system)
    call = next(call for call in system.calls if "codex sandbox" in call)
    monitor = " ".join(overrides("monitor", paths.app, Path("p"), Path("b"), Path(subscription.FILES),
                                 Path(subscription.FILES), True))
    asked = call.removeprefix(f"{LOOK}/codex sandbox ").removesuffix(" -- /usr/bin/true")
    assert asked in monitor and asked.count("-c ") == 3 and asked.endswith("deny\"}")


def test_a_broken_sandbox_is_told_and_recorded(paths, connect, codex):
    system = Computer(["codex", *["y"] * 4], {f"{LOOK}/codex sandbox": Result(1, "", "x\nbwrap: no permissions\n")})
    state = connect(system)
    shown = system.output.getvalue()
    assert "bwrap: no permissions" in shown and "not safe" in shown and "docs/guide/operator.md" in shown
    assert state.skipped == ["codex-sandbox"]
    assert "HARNESS_CODEX_SANDBOX_OK" not in (paths.app / ".env").read_text()
    assert subscription.done(Ctx(system, paths, state))
    state = connect(Computer(["codex", "y", "y", "y"], signed=["codex"]), skipped=["codex-sandbox"])
    assert state.skipped == []  # it works now


# --- Claude ---

@pytest.mark.parametrize("answer, reads", [("", True), ("n", False)])
def test_claude_asks_whether_its_conversations_may_be_read(paths, connect, claude, answer, reads):
    env_set(paths.app / ".env", {DEFAULT: "codex"})
    system = Computer(["claude", answer, *["y"] * 4])
    state = connect(system)
    shown = system.output.getvalue()
    assert "May the super-operator read the Operators' conversations, so it can supervise them?" in shown
    assert ("--owner-reads-home" in setup_call(system)) == reads
    assert "--no-claude" not in setup_call(system) and "--codex" not in setup_call(system)
    assert state.owner_reads_home == reads and state.agents == ["claude"]
    assert env_get(paths.app / ".env", DEFAULT) is None
    assert f"{AS_OPERATOR}/claude auth login" in system.calls and not any("sandbox" in c for c in system.calls)


def test_a_missing_claude_code_is_installed_after_a_yes(paths, connect, monkeypatch, tmp_path):
    opened = serve(monkeypatch, b"#!/bin/bash\n")
    file = tmp_path / "home/.local/bin/claude"
    ran = []

    class Installs(Computer):
        def attach(self, argv, *, cwd=None):
            if argv[0] == "bash":
                ran.append((Path(argv[1]).read_bytes(), stat.S_IMODE(Path(argv[1]).parent.stat().st_mode)))
                file.parent.mkdir(parents=True)
                file.touch(0o755)
                file.chmod(0o755)
            return super().attach(argv, cwd=cwd)

    system = Installs(["claude", "y", "", *["y"] * 4])
    connect(system)
    assert opened == ["https://claude.ai/install.sh"] and opened[0] in system.output.getvalue()
    assert ran == [(b"#!/bin/bash\n", 0o700)]
    assert not (paths.root / "download").exists()


@pytest.mark.parametrize("answer", ["", "y"])
def test_without_claude_code_the_step_stops(paths, connect, monkeypatch, answer):
    opened = serve(monkeypatch, b"#!/bin/bash\n")
    system = Computer(["claude", answer])
    with pytest.raises(StepFailed):
        connect(system)
    assert "https://claude.ai/install.sh" in system.output.getvalue()
    assert bool(opened) == (answer == "y") and not any("setup-operator" in c for c in system.calls)
    assert State.load(paths).agents == []


# --- the look-ups as the Operator's user ---

QUESTION = "sudo -n -u harness-operator"


def test_one_question_before_the_first_look_up_covers_them_all(connect, codex, claude):
    shown_at_first = []

    class Watched(Computer):
        def run(self, argv, **kwargs):
            if argv[:2] == ["sudo", "-n"] and not shown_at_first:
                shown_at_first.append(self.output.getvalue())
            return super().run(argv, **kwargs)

    system = Watched(["both", "", *["y"] * 5])
    system.versions["codex"] = "codex-cli 0.168.0\n"
    connect(system, agents=["codex"])
    looked = {call for call in system.calls if call.startswith("sudo -n")}
    assert len(looked) == 4 and any("codex sandbox" in call for call in looked)
    approved = {" ".join(command) for command in subscription.LOOK_UPS}
    assert looked <= approved
    shown = shown_at_first[0]
    for command in subscription.LOOK_UPS:
        assert shlex.join(command) in shown
    assert "not as root" in shown and shown.endswith("[y/N] ")
    assert system.output.getvalue().count(shlex.join(subscription.LOOK_UPS[0])) == 1


@pytest.mark.parametrize("answer", ["", "n"])
def test_without_a_yes_nothing_is_looked_up(paths, connect, claude, answer):
    connect(Computer(["claude", "", *["y"] * 4]))
    system = Computer([answer], signed=["claude"])
    with pytest.raises(Declined):
        subscription.done(Ctx(system, paths, State.load(paths)))
    assert system.calls == []


@pytest.mark.parametrize("command, resume", [("install", "| bash"), ("setup", "teamai setup")])
def test_a_no_stops_the_command_and_says_how_to_go_on(paths, connect, claude, monkeypatch, command, resume):
    connect(Computer(["claude", "", *["y"] * 4]))
    monkeypatch.setattr(cli, "hold_lock", lambda home: None)
    monkeypatch.setattr(cli, "STEPS", [step for step in STEPS if step.name == "subscription"])
    system = Computer([""] if command == "install" else ["subscription", "claude", "", "y", ""])
    assert cli.main([command], system, paths) == 1
    assert not any(call.startswith("sudo -n") for call in system.calls)
    end = system.output.getvalue().splitlines()[-2:]
    assert end[0] == "To continue, run the same command again:" and end[1].endswith(resume)


@pytest.mark.parametrize("missing", ["agents", "settings", "check"])
def test_a_step_known_to_be_unfinished_needs_no_look_up(paths, connect, claude, missing):
    state = connect(Computer(["claude", "", *["y"] * 4]))
    if missing == "agents":
        state.agents = []
    elif missing == "settings":
        env_set(paths.app / ".env", {"HARNESS_OPERATOR_REPOS": None})
    else:
        state.skipped = ["login-check"]
    system = Computer([], signed=["claude"])
    assert not subscription.done(Ctx(system, paths, state))
    assert system.calls == [] and system.output.getvalue() == ""


@pytest.mark.parametrize("command", ["status", "open"])
def test_status_and_open_look_nothing_up(paths, connect, claude, command):
    connect(Computer(["claude", "", *["y"] * 4]))
    system = Computer([], signed=["claude"])
    cli.main([command], system, paths)
    assert QUESTION not in system.output.getvalue() + " ".join(system.calls)


# --- signing in ---

@pytest.mark.parametrize("out, code, expected", [
    ('{"loggedIn": true}', 0, True), ('{"loggedIn": false}', 1, False), ('{"loggedIn": "no"}', 0, False),
    ("", 1, False), ("[]", 0, False), ("nonsense", 0, False)])
def test_claudes_status(out, code, expected):
    system = FakeSystem(["y"], {f"{LOOK}/claude auth status": Result(code, out, "")})
    assert subscription.signed_in(system, "claude") is expected


@pytest.mark.parametrize("code", [0, 1])
def test_codexs_status(code):
    system = FakeSystem(["y"], {f"{LOOK}/codex login status": Result(code, "", "")})
    assert subscription.signed_in(system, "codex") is (code == 0)


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_the_account_never_reaches_the_log(tmp_path, monkeypatch, agent):
    """With the real System and a stand-in for sudo, whose failure would be logged with its output."""
    stand_in = tmp_path / "bin/sudo"
    stand_in.parent.mkdir()
    stand_in.write_text(f"#!/bin/sh\necho {MAIL}\necho {MAIL} >&2\nexit 1\n")
    stand_in.chmod(0o755)
    monkeypatch.setenv("PATH", str(stand_in.parent))
    system = System(tmp_path / "log", stdin=io.StringIO("y\n"), stdout=io.StringIO())
    assert not subscription.signed_in(system, agent)
    assert "exit 1" in system.log.read_text()
    assert MAIL not in system.log.read_text() + system.stdout.getvalue()


def test_the_account_is_not_shown_in_the_whole_step(connect, claude, codex):
    system = Computer(["both", "", *["y"] * 5])
    connect(system)
    assert MAIL not in system.output.getvalue() + system.log.read_text()
    status = [call for call in system.calls if call.endswith("status")]
    assert status and set(status) <= set(system.private)


def test_not_signed_in_offers_again_then_goes_on(paths, connect, claude):
    system = Computer(["claude", "", "y", "y", "y", "again", "y", "continue"], signs_in=False)
    state = connect(system)
    assert system.calls.count(f"{AS_OPERATOR}/claude auth login") == 2
    assert state.skipped == ["subscription"] and state.agents == ["claude"]
    assert not any(call.startswith(READABLE) for call in system.calls)  # there is no sign-in to protect
    assert system.calls[-1] == "systemctl --user start teamai"


def test_a_refused_sign_in_command_offers_again(connect, claude):
    system = Computer(["claude", "", "y", "y", "n", ""])
    assert connect(system).skipped == ["subscription"]


def test_a_later_sign_in_clears_the_mark(connect, claude):
    system = Computer(["claude", "", *["y"] * 4])
    system.versions["claude"] = "2"
    assert connect(system, agents=["claude"], skipped=["subscription", "voice"]).skipped == ["voice"]


def test_a_sign_in_that_exists_is_kept(connect, claude):
    system = Computer(["claude", "", "y", "y", "y"], signed=["claude"])
    connect(system)
    assert not any("auth login" in call for call in system.calls)


# --- the sign-in files ---

def test_a_readable_sign_in_is_closed_as_the_operator(connect, claude):
    system = Computer(["claude", "", *["y"] * 6], open_logins=[CLAUDE_LOGIN])
    assert connect(system).skipped == []
    assert f"sudo -u harness-operator -H chmod 600 {CLAUDE_LOGIN}" in system.calls
    checks = [call for call in system.calls if call.startswith(READABLE)]
    assert len(checks) == 2 and checks[0].endswith(CLAUDE_LOGIN)


def test_a_sign_in_that_stays_readable_stops_the_step(paths, connect, claude):
    system = Computer(["claude", "", *["y"] * 6], open_logins=[CLAUDE_LOGIN], closes=False)
    with pytest.raises(StepFailed, match="could not be closed"):
        connect(system)
    assert not subscription.done(Ctx(system, paths, State.load(paths)))


def test_a_stopped_check_is_asked_for_again_also_when_a_sign_in_is_missing(paths, connect, claude, codex):
    system = Computer(["both", "", "y", "y", "y", "n", "continue", *["y"] * 3], open_logins=[CLAUDE_LOGIN], closes=False)
    with pytest.raises(StepFailed, match="could not be closed"):
        connect(system)
    state = State.load(paths)
    assert state.skipped == ["login-check"] and not subscription.done(Ctx(system, paths, state))


def test_a_check_that_did_not_run_is_not_taken_for_closed(paths, connect, claude):
    system = Computer(["claude", "", *["y"] * 4], {READABLE: Result(1, "", "sudo: no")})
    with pytest.raises(StepFailed, match="could not be checked"):
        connect(system)
    assert not subscription.done(Ctx(system, paths, State.load(paths)))


def test_the_check_finds_a_readable_file(tmp_path):
    """The script itself, without sudo."""
    (tmp_path / "open").touch(0o600)
    (tmp_path / "closed").touch(0)
    (tmp_path / "closed").chmod(0)
    system = System(tmp_path / "log", stdin=io.StringIO(), stdout=io.StringIO())
    names = [str(tmp_path / name) for name in ("open", "closed", "missing")]
    result = system.run(["sh", "-c", subscription._READABLE, "sh", *names])
    assert result.out == f"{tmp_path}/open\nchecked\n"


# --- later, again, resuming ---

@pytest.mark.parametrize("answer", ["", "later"])
def test_later_changes_nothing_but_the_record(paths, answer):
    state, before = State.load(paths), (paths.app / ".env.example").read_text()
    system = FakeSystem([answer])
    subscription.run(Ctx(system, paths, state))
    assert system.calls == [] and not (paths.app / ".env").exists()
    assert state == State(state.path, skipped=["subscription"])
    assert (paths.app / ".env.example").read_text() == before
    assert "cannot start" in system.output.getvalue()
    assert subscription.done(Ctx(system, paths, state))


def test_later_leaves_a_connected_one_as_it_is(paths, connect, claude):
    connect(Computer(["claude", "", *["y"] * 4]))
    state = connect(Computer(["later"], signed=["claude"]))
    assert state.agents == ["claude"] and state.skipped == []


def test_later_after_an_unfinished_try_is_remembered(connect):
    state = connect(Computer(["later"]), agents=["claude"])
    assert state.agents == ["claude"] and state.skipped == ["subscription"]


def test_adding_the_other_one_keeps_the_first(paths, connect, claude, codex):
    connect(Computer(["codex", *["y"] * 4]))
    assert env_get(paths.app / ".env", DEFAULT) == "codex"
    system = Computer(["claude", "", *["y"] * 4], signed=["codex"])
    system.versions["codex"] = "codex-cli 0.169.1\n"
    state = connect(system)
    assert state.agents == ["claude", "codex"]
    assert "--no-claude" not in setup_call(system) and len(codex) == 1
    assert env_get(paths.app / ".env", DEFAULT) is None
    assert "systemctl --user start teamai" in system.calls


def test_one_that_was_recorded_but_never_set_up_does_not_come_back(connect, claude):
    system = Computer(["claude", "", *["y"] * 4])
    assert connect(system, agents=["codex"]).agents == ["claude"]


def test_a_look_up_that_timed_out_does_not_drop_the_first_one(connect, claude, codex):
    system = Computer(["codex", *["y"] * 4], {f"{LOOK}/claude --version": Result(124, "", "Stopped")},
                      signed=["claude"])
    assert connect(system, agents=["claude"]).agents == ["claude", "codex"]


# --- the answer about reading ---

def stopped(connect, paths, system, error=Declined) -> State:
    """The record after a step that stopped, saved as the installer does."""
    with pytest.raises(error):
        connect(system)
    return State.load(paths)


def test_a_yes_for_claude_does_not_open_the_home_for_codex_alone(paths, connect, claude, codex):
    assert stopped(connect, paths, Computer(["claude", "", "n"])).owner_reads_home
    system = Computer(["codex", *["y"] * 4])
    state = connect(system)
    assert state.agents == ["codex"] and not state.owner_reads_home
    program = f"{paths.root}/download/codex/package/vendor/{platform.machine()}-unknown-linux-musl/bin/codex"
    assert setup_call(system) == (f"sudo bash {paths.app}/scripts/setup-operator-user.sh --owner {ME} "
                                  f"--repo {paths.app} --from-installer --no-claude --codex {program}")


@pytest.mark.parametrize("answer, code, error", [("n", 0, Declined), ("y", 1, StepFailed)])
def test_a_changed_answer_that_was_not_applied_is_applied_by_the_next_run(paths, connect, claude, answer, code, error):
    connect(Computer(["claude", "", *["y"] * 4]))
    state = stopped(connect, paths, Computer(["claude", "n", answer], {"sudo bash": Result(code, "", "")},
                                             signed=["claude"]), error)
    assert not state.owner_reads_home and state.setup_pending
    system = Computer([], signed=["claude"])
    assert not subscription.done(Ctx(system, paths, state)) and system.calls == []
    system = Computer(["claude", "n", *["y"] * 3], signed=["claude"])
    state = connect(system)
    assert "--owner-reads-home" not in setup_call(system) and not state.setup_pending
    assert subscription.done(Ctx(system, paths, state))


def test_an_answer_is_not_recorded_without_the_mark(paths, connect, claude, codex):
    """The step stops between the answer and the setup: at the question about the look-ups."""
    connect(Computer(["both", "", *["y"] * 5]))
    state = State.load(paths)
    with pytest.raises(Declined):
        subscription.run(Ctx(Computer(["claude", "n", "n"]), paths, state))
    assert state.owner_reads_home or state.setup_pending


def test_later_does_not_hide_a_setup_that_was_not_applied(paths, connect, claude):
    connect(Computer(["claude", "", *["y"] * 4]))
    stopped(connect, paths, Computer(["claude", "n", "n"]))
    system = Computer(["later"])
    state = connect(system)
    assert "do not apply yet" in system.output.getvalue()
    assert not subscription.done(Ctx(system, paths, state))


@pytest.mark.parametrize("answer, pending", [("y", False), ("n", True)])
def test_the_setup_alone_keeps_the_mark_too(paths, answer, pending):
    state = State.load(paths)
    state.agents = ["claude"]
    try:
        subscription.operator_setup(Computer([answer]), paths, state)
    except Declined:
        pass
    assert State.load(paths).setup_pending is state.setup_pending is pending


def test_a_second_time_asks_nothing_and_restarts_nothing(paths, connect, claude):
    system = Computer(["claude", "", *["y"] * 4])
    state = connect(system)
    calls, shown = len(system.calls), system.output.getvalue()
    assert subscription.done(Ctx(system, paths, state)) and system.output.getvalue() == shown
    assert system.calls[calls:] == [f"{LOOK}/claude auth status"]
    again = Computer(["claude", "", "y", "y", "y"], signed=["claude"])
    connect(again)
    assert not any(call.startswith("systemctl") for call in again.calls)


@pytest.mark.parametrize("change", ["signed out", "no settings", "never connected"])
def test_not_done(paths, connect, claude, change):
    system = Computer(["claude", "", *["y"] * 4])
    state = connect(system)
    if change == "signed out":
        system.signed.clear()
    elif change == "no settings":
        env_set(paths.app / ".env", {"HARNESS_OPERATOR_REPOS": None})
    else:
        state.agents = []
    assert not subscription.done(Ctx(system, paths, state))


def test_ctrl_c_at_the_sign_in_leaves_the_restart_and_the_check_for_the_next_run(paths, connect, claude):
    class Stopped(Computer):
        def attach(self, argv, *, cwd=None):
            if argv[-1] == "login":
                raise KeyboardInterrupt
            return super().attach(argv, cwd=cwd)
    system = Stopped(["claude", "", "y", "y", "y"])
    with pytest.raises(KeyboardInterrupt):
        connect(system)
    state = State.load(paths)
    assert state.restart_needed and "login-check" in state.skipped
    system.signed.add("claude")  # it was, just before
    assert not subscription.done(Ctx(system, paths, state))
    later = Computer(["later"])
    state = connect(later, **{"skipped": state.skipped})
    assert subscription.done(Ctx(later, paths, state))  # an answer is not asked for again
    assert "login-check" in state.skipped  # and what is open stays known


@pytest.mark.parametrize("answer, agents, kept", [
    ("y", ["claude"], True), ("n", ["claude"], False), ("y", ["codex"], False)])
def test_the_setup_records_which_claude_it_copied(paths, claude, answer, agents, kept):
    claude.write_text("the program")
    system = Computer([answer, answer])
    system.versions["codex"] = f"codex-cli {subscription.CODEX_VERSION}\n"
    state = State.load(paths)
    state.agents, state.claude_copied = agents, "before"
    try:
        subscription.operator_setup(system, paths, state)
    except Declined:
        pass
    expected = hashlib.sha256(b"the program").hexdigest() if kept else "before"
    assert State.load(paths).claude_copied == expected


def test_without_a_claude_of_the_persons_the_record_stays(paths):
    state = State.load(paths)
    state.agents, state.claude_copied = ["claude"], "before"
    subscription.operator_setup(Computer(["y"]), paths, state)
    assert State.load(paths).claude_copied == "before"


# --- a system upgrade that brought another Python ---

SCRIPT = "setup-operator-user.sh"


@pytest.fixture
def upgraded(paths, connect, claude, monkeypatch):
    """A finished install, whose computer then got Python 3.99. Returns the command, run in it."""
    monkeypatch.setattr(cli, "hold_lock", lambda home: None)
    monkeypatch.setattr(cli, "STEPS", [step for step in STEPS if step.name == "subscription"])
    connect(Computer(["claude", "", *["y"] * 4]), finished=True)
    monkeypatch.setattr(subscription, "python_version", lambda: "3.99")

    def run(command, answers, results=None, **recorded):
        state = State.load(paths)
        for key, value in recorded.items():
            setattr(state, key, value)
        state.save()
        system = Computer(answers, results, signed=["claude"])
        return cli.main([command], system, paths), system
    return run


def test_the_setup_records_the_python(paths, connect, claude):
    connect(Computer(["claude", "", *["y"] * 4]))
    major, minor, _ = platform.python_version_tuple()
    assert State.load(paths).operator_python == f"{major}.{minor}"


def test_a_setup_that_was_refused_records_no_python(paths, claude):
    state = State.load(paths)
    state.agents = ["claude"]
    with pytest.raises(Declined):
        subscription.operator_setup(Computer([""]), paths, state)
    assert State.load(paths).operator_python == ""


@pytest.mark.parametrize("known", ["3.11", ""])  # "": a record from before it was kept
def test_the_same_command_sets_the_operator_up_again_after_a_system_upgrade(paths, upgraded, known):
    code, system = upgraded("install", ["y", "y"], operator_python=known)
    shown = system.output.getvalue()
    assert code == 0, shown
    assert SCRIPT in setup_call(system) and "--owner-reads-home" in setup_call(system)  # as it was
    assert f"    {setup_call(system)}\nRun it? [y/N]" in shown and "Python" in shown
    assert "Which one do you want" not in shown and not any("auth login" in call for call in system.calls)
    assert State.load(paths).operator_python == "3.99"
    code, system = upgraded("install", ["y"])
    assert code == 0 and not any(SCRIPT in call for call in system.calls)
    assert "is already installed" in system.output.getvalue()


def test_setup_does_that_too_before_its_menu(paths, upgraded):
    code, system = upgraded("setup", ["y", ""], operator_python="3.11")
    assert code == 0 and SCRIPT in setup_call(system)
    assert State.load(paths).operator_python == "3.99"
    code, system = upgraded("setup", [""])
    assert code == 0 and system.calls == []


@pytest.mark.parametrize("answer, code", [("", 0), ("y", 1)])
def test_a_repair_that_is_refused_or_fails_is_not_taken_for_done(paths, upgraded, answer, code):
    fails = {"sudo bash": Result(code, "", "")}
    done, system = upgraded("install", [answer], fails, operator_python="3.11")
    assert done == 1 and "already installed" not in system.output.getvalue()
    assert cli.COMMAND in system.output.getvalue()
    done, system = upgraded("setup", [answer, ""], fails)  # the rest of the menu can still be used
    assert done == 0 and "teamai setup" in system.output.getvalue()
    assert State.load(paths).operator_python == "3.11"
    done, system = upgraded("install", ["y", "y"])
    assert done == 0 and State.load(paths).operator_python == "3.99"
    assert "Which one do you want" not in system.output.getvalue()


def test_an_operator_with_one_of_two_sign_ins_is_repaired_too(paths, upgraded):
    code, system = upgraded("install", ["y"], operator_python="3.11", skipped=["subscription"])
    assert code == 0 and SCRIPT in setup_call(system)
    assert State.load(paths).skipped == ["subscription"]


def test_a_repair_that_an_upgrade_could_not_do_leaves_no_mark_once_it_is_done(paths, upgraded):
    code, system = upgraded("setup", ["y", ""], operator_python="3.11", skipped=["subscription"], setup_pending=True)
    assert code == 0 and SCRIPT in setup_call(system)
    assert State.load(paths).skipped == [] and "(skipped)" not in system.output.getvalue()


@pytest.mark.parametrize("recorded", [{"agents": []}, {"operator_python": "", "setup_pending": True},
                                      {"operator_python": "3.99"}])
def test_nothing_is_repaired_that_was_not_there(paths, upgraded, recorded):
    """An Operator that was never set up, or not to its end, gets the question which one to connect."""
    state = State.load(paths)
    for key, value in recorded.items():
        setattr(state, key, value)
    system = Computer([])
    subscription.repair(Ctx(system, paths, state))
    assert system.calls == [] and system.output.getvalue() == ""


# --- a home folder that is open to others ---

CANNOT = "cannot read the files in your home folder"


def set_up(paths, answers, results=None) -> Computer:
    state = State.load(paths)
    state.agents = ["claude"]
    system = Computer(answers, results)
    try:
        subscription.operator_setup(system, paths, state)
    except Declined:
        pass
    return system


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A chmod by the installer is real here, in the test's own folder."""
    folder = tmp_path / "home"
    run = Computer.run

    def with_chmod(self, argv, **kwargs):
        done = run(self, argv, **kwargs)
        if argv[0] == "chmod" and done.code == 0:
            assert argv[-1] == str(folder)
            return System.run(self, argv)
        return done
    monkeypatch.setattr(Computer, "run", with_chmod)
    return folder


def mode_of(folder) -> int:
    return stat.S_IMODE(folder.stat().st_mode)


@pytest.mark.parametrize("mode", [0o700, 0o750, 0o770])
def test_a_closed_home_is_not_talked_about(paths, home, mode):
    home.chmod(mode)
    shown = set_up(paths, ["y"]).output.getvalue()
    assert CANNOT in shown and "chmod" not in shown and mode_of(home) == mode


@pytest.mark.parametrize("mode", [0o755, 0o751, 0o754, 0o777])
def test_an_open_home_is_told_and_can_be_closed_before_the_question(paths, home, mode):
    home.chmod(mode)
    system = set_up(paths, ["y", "y"])
    shown = system.output.getvalue()
    assert mode_of(home) == mode & 0o770
    assert shown.index("is open to") < shown.index(f"    chmod o-rwx -- {home}\nRun it? [y/N]") < shown.index(CANNOT)
    assert system.calls[0] == f"chmod o-rwx -- {home}" and SCRIPT in system.calls[1]


@pytest.mark.parametrize("answer, results", [("", {}), ("n", {}), ("y", {"chmod": Result(1, "", "not permitted")})])
def test_a_home_that_stays_open_is_not_called_closed(paths, home, answer, results):
    home.chmod(0o755)
    system = set_up(paths, [answer, "y"], results)
    shown = system.output.getvalue()
    assert mode_of(home) == 0o755 and "cannot read" not in shown
    assert "stays open" in shown and SCRIPT in system.calls[-1]
    assert ("not permitted" in shown) == bool(results)


# --- a no to the look-ups, once all is installed ---

def test_enter_at_the_look_ups_of_a_finished_install_is_already_installed(paths, connect, claude, monkeypatch):
    connect(Computer(["claude", "", *["y"] * 4]), finished=True)
    monkeypatch.setattr(cli, "hold_lock", lambda home: None)
    monkeypatch.setattr(cli, "STEPS", [step for step in STEPS if step.name == "subscription"])
    system = Computer([""])
    assert cli.main(["install"], system, paths) == 0
    shown = system.output.getvalue()
    assert system.calls == [] and "TeamAI 0.4.0 is already installed" in shown
    assert "Not checked" in shown and cli.COMMAND not in shown and "Stopped" not in shown
