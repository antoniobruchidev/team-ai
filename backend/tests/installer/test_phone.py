"""The terminal password, pairing a phone, the browser and the summary. TeamAI is a made-up one."""
import io
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import segno

from app.installer import cli, phone
from app.installer.cli import Ctx
from app.installer.state import RECORD, State, env_get, env_set
from app.installer.system import Result, StepFailed

from .fakes import ServiceSystem

ADDRESS = "https://box.example.ts.net"
SECRET, CODE = "f" * 64, "one-time-code"
PAIR = f"{ADDRESS}/login?token={SECRET}&pair={CODE}"
LINK = "http://127.0.0.1:7440/login?token=owner-token-1"
BLOCKS = "█▀▄"


class Computer(ServiceSystem):
    """`opened` holds, for each file given to the browser, what it said and the modes of it and its folder."""

    def __init__(self, answers=None, results=None, running=True):
        super().__init__(answers, results, running=running)
        self.opened = []

    def run(self, argv, **kwargs):
        done = super().run(argv, **kwargs)
        if argv[0] == "xdg-open":
            file = Path(argv[1])
            modes = (made.stat().st_mode & 0o777 for made in (file, file.parent))
            self.opened.append((file, file.read_text(), *modes))
        if argv[1:4] == ["-m", "app.tokens", "url"] and done == Result(0, "", ""):
            assert argv[4:6] == ["--base", "http://127.0.0.1:7440"]  # where the service listens
            return Result(0, LINK + "".join(f"&workflow={name}" for name in argv[7:]) + "\n", "")
        return done


@pytest.fixture
def ctx(paths, teamai):
    paths.config.mkdir(parents=True, exist_ok=True)
    (paths.config / "owner_token").write_text(teamai.token)
    paths.unit.write_text(cli.service.unit_text(paths))
    env_set(paths.app / ".env", {"HARNESS_PUBLIC_URL": ADDRESS})

    def make(system, **recorded):
        state = State.load(paths)
        for key, value in {"version": "0.4.0", "phone": "yes", **recorded}.items():
            setattr(state, key, value)
        state.save()
        return Ctx(system, paths, state)
    return make


def shown(c):
    return c.sys.output.getvalue()


def handoff(c):
    return env_get(c.paths.app / ".env", "HARNESS_SHELL_HANDOFF")


# --- the password ---

def script(c):
    return f"bash {c.paths.app}/scripts/shell-password.sh"


def test_a_password(ctx):
    c = ctx(Computer(["y"]))
    assert not phone.password_done(c)
    phone.password(c)
    assert c.sys.calls == [script(c)] and handoff(c) == "1"
    assert State.load(c.paths).restart_needed and State.load(c.paths).skipped == []
    (c.paths.config / "shell_password").write_text("hash")
    assert phone.password_done(c)


def test_a_refused_password_asks_again(ctx):
    c = ctx(Computer(["y", "again"]))
    codes = [1, 0]
    seen = []

    def attach(argv, **kwargs):
        seen.append(handoff(c))
        return codes.pop(0)
    c.sys.attach = attach
    phone.password(c)
    assert codes == [] and seen == [None, None] and handoff(c) == "1"


@pytest.mark.parametrize("answers", [[""], ["y", "stop"]])
def test_no_password(ctx, answers):
    c = ctx(Computer(answers))
    c.sys.results = {script(c): Result(1, "", "")}
    phone.password(c)
    assert handoff(c) is None and State.load(c.paths).skipped == ["password"] and phone.password_done(c)
    assert not State.load(c.paths).restart_needed


def test_declining_a_change_keeps_the_password(ctx):
    c = ctx(Computer([""]))
    env_set(c.paths.app / ".env", {"HARNESS_SHELL_HANDOFF": "1"})
    (c.paths.config / "shell_password").write_text("hash")
    phone.password(c)
    assert handoff(c) == "1" and State.load(c.paths).skipped == []


# --- pairing ---

def device(name, status="allowed"):
    return {"id": name, "status": status, "name": "Paired phone"}


@pytest.fixture
def devices(teamai):
    """What GET /api/devices says, one after the other; the last one stays."""
    answers = [[device("old", "denied")]]
    teamai.answers["/api/devices"] = lambda body: answers.pop(0) if len(answers) > 1 else answers[0]
    teamai.answers["/api/devices/pair-code"] = {"code": CODE, "url": PAIR, "loopback": False}
    teamai.answers["/api/devices/new/rename"] = device("new")
    return answers


def asked(teamai, path):
    return [body for method, at, _, body in teamai.requests if (method, at) == ("POST", path)]


def test_pairing_waits_for_a_device_that_was_not_allowed_before(ctx, teamai, devices):
    before = [device("old"), device("asleep", "pending")]
    devices[:] = [before, before, before, [*before, device("new")]]
    c = ctx(Computer(["y", "Anna's phone"]))
    phone.pair(c)
    assert asked(teamai, "/api/devices/pair-code") == [{"base": ADDRESS, "typed": True}]
    assert asked(teamai, "/api/devices/new/rename") == [{"name": "Anna's phone"}]
    assert PAIR in shown(c) and "https://antoniobruchi.dev" in shown(c) and "contact Antonio" in shown(c)
    log = c.sys.log.read_text()
    assert not any(secret in log for secret in (SECRET, CODE, *BLOCKS))
    assert State.load(c.paths).skipped == [] and phone.pairing_done(c)
    assert "not allowed in" not in shown(c)  # the one that waited already is not news


def test_the_phone_that_came_too_late_is_paired_by_the_new_code(ctx, teamai, devices, monkeypatch):
    monkeypatch.setattr(phone, "CODE_S", 0.05)
    codes = []
    answer = teamai.answers["/api/devices/pair-code"]
    teamai.answers["/api/devices/pair-code"] = lambda body: codes.append(1) or answer

    def listed(body):  # late for the first code; the second one allows the same id
        return [device("new", "allowed" if len(codes) > 1 else "pending")] if codes else []
    teamai.answers["/api/devices"] = listed
    c = ctx(Computer(["y", "new", ""]))
    phone.pair(c)
    assert asked(teamai, "/api/devices/new/rename") == [{"name": "My phone"}] and len(codes) == 2
    assert shown(c).count("not allowed in") == 1


def test_a_short_silence_does_not_end_the_waiting(ctx, teamai, devices):
    devices += [None, None, [device("new")]]
    c = ctx(Computer(["y", ""]))
    phone.pair(c)
    assert asked(teamai, "/api/devices/new/rename") == [{"name": "My phone"}]


def test_a_long_silence_ends_the_waiting(ctx, teamai, devices, monkeypatch):
    monkeypatch.setattr(phone, "SILENCE_S", 0.03)
    devices += [None]
    c = ctx(Computer(["y"]))
    phone.pair(c)
    assert State.load(c.paths).skipped == ["pairing"] and "was not paired" in shown(c)


def test_the_suggested_name(ctx, teamai, devices):
    devices += [[device("new")]]
    phone.pair(ctx(Computer(["y", ""])))
    assert asked(teamai, "/api/devices/new/rename") == [{"name": "My phone"}]


@pytest.mark.parametrize("columns, drawn", [(200, True), (40, False), (0, False)])
def test_the_qr_code_needs_a_wide_terminal(ctx, devices, monkeypatch, columns, drawn):
    monkeypatch.setattr(phone, "_columns", lambda sys: columns)
    devices += [[device("new")]]
    c = ctx(Computer(["y", ""]))
    phone.pair(c)
    assert ("█" in shown(c)) == drawn and PAIR in shown(c) and "█" not in c.sys.log.read_text()
    if drawn:
        expected = io.StringIO()
        segno.make(PAIR, error="l", micro=False).terminal(expected, compact=True)
        assert re.findall(r"\x1b\[97;40m(.*?)\x1b\[0m", shown(c)) == expected.getvalue().splitlines()


def test_a_code_that_expired(ctx, teamai, devices, monkeypatch):
    monkeypatch.setattr(phone, "CODE_S", 0.03)
    c = ctx(Computer(["y", "new", "stop"]))
    phone.pair(c)
    assert len(asked(teamai, "/api/devices/pair-code")) == 2 and "10 minutes" in shown(c)
    assert State.load(c.paths).skipped == ["pairing"] and phone.pairing_done(c)


def test_ctrl_c_ends_the_waiting_only(ctx, teamai, devices, monkeypatch):
    def stop(seconds):
        raise KeyboardInterrupt
    monkeypatch.setattr(phone.time, "sleep", stop)
    c = ctx(Computer(["y", "stop"]))
    phone.pair(c)
    assert State.load(c.paths).skipped == ["pairing"]


def test_a_device_that_is_not_allowed(ctx, teamai, devices):
    old = device("old", "denied")
    waiting = [old, device("new", "pending")]
    devices += [waiting, waiting, [old, device("new")]]
    c = ctx(Computer(["y", ""]))
    phone.pair(c)
    assert shown(c).count("Settings") == 1 and "Allow" in shown(c)
    assert asked(teamai, "/api/devices/new/rename") == [{"name": "My phone"}]


def test_declining_to_pair(ctx, teamai, devices):
    devices[:] = [[]]
    c = ctx(Computer([""]))
    assert not phone.pairing_done(c)
    phone.pair(c)
    assert asked(teamai, "/api/devices/pair-code") == [] and State.load(c.paths).skipped == ["pairing"]
    assert phone.pairing_done(c)


def test_pairing_waits_for_the_restart(ctx, teamai, devices):
    c = ctx(Computer([]), restart_needed=True)
    phone.pair(c)
    assert asked(teamai, "/api/devices/pair-code") == [] and "restart" in shown(c)
    assert State.load(c.paths).skipped == ["pairing"]


def test_pairing_without_an_address(ctx, teamai, devices):
    c = ctx(Computer([]))
    env_set(c.paths.app / ".env", {"HARNESS_PUBLIC_URL": None})
    phone.pair(c)
    assert teamai.requests == [] and "TeamAI on your phone" in shown(c)


def test_teamai_that_stops_answering_does_not_stop_the_install(ctx, teamai, devices):
    teamai.answers["/api/devices/pair-code"] = None
    c = ctx(Computer(["y"]))
    phone.pair(c)
    assert State.load(c.paths).skipped == ["pairing"] and "teamai setup" in shown(c)


# --- the browser ---

@pytest.mark.parametrize("variable", ["DISPLAY", "WAYLAND_DISPLAY"])
def test_the_browser_gets_a_private_file(ctx, monkeypatch, variable, tmp_path):
    monkeypatch.setenv(variable, ":0")
    c = ctx(Computer([""]))
    phone.open_signed_in(c)
    (file, text, mode, folder_mode), = c.sys.opened
    assert (mode, folder_mode) == (0o600, 0o700)
    assert "waiting" in shown(c).lower()
    assert LINK in text and "no-referrer" in text and 'http-equiv="refresh"' in text
    assert file.parent.parent == tmp_path / "home" and not file.parent.name.startswith(".")
    assert not file.parent.exists()
    assert not any("owner-token-1" in call for call in c.sys.calls)
    assert LINK not in shown(c) and "owner-token-1" not in c.sys.log.read_text()


@pytest.mark.parametrize("recorded, tunnel", [({}, False), ({"skipped": ["phone"]}, True), ({"serve_port": None}, True)])
def test_without_a_desktop_the_link_is_shown(ctx, recorded, tunnel):
    served = {"TCP": {"443": {"HTTPS": True}},
              "Web": {f"{urlsplit(ADDRESS).netloc}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:7440"}}}}}
    c = ctx(Computer(results={"tailscale serve status": Result(0, json.dumps(served), "")}),
            **{"serve_port": 443, **recorded})
    phone.open_signed_in(c)
    assert ("ssh -L 7440:127.0.0.1:7440" in shown(c)) == tunnel and (ADDRESS in shown(c)) != tunnel
    assert c.sys.opened == [] and LINK in shown(c) and "owner-token-1" not in c.sys.log.read_text()


@pytest.mark.parametrize("answers, results", [(["n"], {}), ([], {"xdg-open": Result(3, "", "")})])
def test_a_browser_that_did_not_open(ctx, monkeypatch, answers, results):
    monkeypatch.setenv("DISPLAY", ":0")
    c = ctx(Computer(answers, results))
    phone.open_signed_in(c)
    assert LINK in shown(c) and "owner-token-1" not in c.sys.log.read_text()


def test_ctrl_c_deletes_the_file(ctx, monkeypatch, tmp_path):
    monkeypatch.setenv("DISPLAY", ":0")
    c = ctx(Computer())

    def stop(argv, timeout):
        raise KeyboardInterrupt
    c.sys.launch = stop
    with pytest.raises(KeyboardInterrupt):
        phone.open_signed_in(c)
    assert not list((tmp_path / "home").glob("teamai-sign-in-*"))


def test_a_file_that_a_closed_terminal_left_is_deleted(ctx, monkeypatch, tmp_path):
    monkeypatch.setenv("DISPLAY", ":0")
    left = tmp_path / "home/teamai-sign-in-abc"
    left.mkdir()
    (left / "open.html").write_text("x")
    phone.open_signed_in(ctx(Computer([""])))
    assert not left.exists()


# --- the summary ---

def test_the_summary_when_all_works(ctx, devices):
    c = ctx(Computer(), agents=["claude"], voice="local")
    env_set(c.paths.app / ".env", {"HARNESS_SHELL_HANDOFF": "1"})
    (c.paths.config / "shell_password").write_text("hash")
    assert not phone.finish_done(c)
    phone.finish(c)
    text = shown(c)
    for part in (ADDRESS, str(c.paths.data), cli.COMMAND, "teamai uninstall", "Restart the computer once",
                 "super-operator", "Claude Code"):
        assert part in text
    assert "Not set up" not in text and LINK in text
    assert "with voice, the terminal password, a paired phone" in text


@pytest.mark.parametrize("sandbox, said, unsaid", [
    ({"available": True, "network": False, "reason": None, "network_reason": "pasta failed"},
     ["code nodes that use the network", "libraries", "pasta failed"], ["so code nodes will not run"]),
    ({"available": False, "network": False, "reason": "no bwrap", "network_reason": "no bwrap"},
     ["code nodes will not run", "no bwrap"], ["use the network"]),
    ({"available": True, "network": True, "reason": None, "network_reason": None}, [], ["sandbox", "code nodes"])])
def test_the_summary_says_what_of_the_sandbox_does_not_work(ctx, teamai, sandbox, said, unsaid):
    """The third was repaired after the person went on without it."""
    teamai.sandbox = sandbox
    c = ctx(Computer(), skipped=["sandbox"], phone="no")
    phone.finish(c)
    left = shown(c).split("Not set up", 1)[1]
    assert all(part in left for part in said) and not any(part in left for part in unsaid)
    assert State.load(c.paths).skipped == (["sandbox"] if said else [])


@pytest.mark.parametrize("slugs, opens", [(["mine", "example-loop"], True), (["mine"], False)])
def test_the_install_ends_at_the_example(ctx, teamai, slugs, opens):
    teamai.answers["/api/workflows"] = [{"slug": slug, "name": slug, "run": None, "operator": False} for slug in slugs]
    c = ctx(Computer(), phone="no")
    phone.finish(c)
    assert (f"{LINK}&workflow=example-loop\n" in shown(c)) == opens and LINK in shown(c)


@pytest.mark.parametrize("needed", [True, False])
def test_the_summary_says_that_a_restart_was_put_off(ctx, needed):
    c = ctx(Computer(), phone="no", restart_needed=needed)
    phone.finish(c)
    assert ("still runs with its old settings" in shown(c)) == needed


def test_the_summary_names_what_was_skipped(ctx, teamai):
    teamai.sandbox.update(available=False, reason="no bwrap")
    c = ctx(Computer(), agents=["codex"],
            skipped=["subscription", "voice", "password", "pairing", "sandbox", "codex-sandbox"])
    phone.finish(c)
    left = shown(c).split("Not set up", 1)[1]
    for part in ("Operator", "voice", "password", "phone", "code nodes will not run", "Codex", "teamai setup"):
        assert part in left
    assert "super-operator" not in shown(c)


@pytest.mark.parametrize("recorded", [{"phone": "no"}, {"skipped": ["phone"]}])
def test_the_summary_without_a_phone(ctx, recorded):
    c = ctx(Computer(), **recorded)
    phone.finish(c)
    assert "TeamAI on a phone" in shown(c).split("Not set up", 1)[1]


@pytest.mark.parametrize("failure", [KeyboardInterrupt(), StepFailed("no link")])
def test_the_install_is_finished_before_the_browser_opens(ctx, paths, phone_steps, monkeypatch, failure):
    recorded = []

    def stop(c, workflow):
        recorded.append(State.load(paths).finished)
        raise failure
    monkeypatch.setattr(phone, "open_signed_in", stop)
    c = ctx(Computer([]), phone="no")
    assert cli.main(["install"], c.sys, paths) == 0
    assert recorded == [True] and "run the same command again:\n" not in shown(c).split("Restart the computer")[1]
    assert "teamai open" in shown(c)


def test_no_success_is_claimed_when_teamai_does_not_run(ctx):
    c = ctx(Computer(running=False))
    with pytest.raises(StepFailed):
        phone.finish(c)
    assert "installed" not in shown(c)


# --- the record ---

def test_a_later_success_clears_what_was_skipped(ctx, teamai, devices):
    devices += [[device("new")]]
    c = ctx(Computer(["y", "y", ""]), skipped=["password", "pairing", "sandbox"])
    phone.password(c)
    assert State.load(c.paths).skipped == ["pairing", "sandbox"]
    c.state.restart_needed = False
    phone.pair(c)
    assert State.load(c.paths).skipped == ["sandbox"]


def test_the_restart_is_recorded_before_the_setting_is_written(ctx, monkeypatch):
    c, recorded = ctx(Computer(["y"])), []
    monkeypatch.setattr(phone, "env_set", lambda *_: recorded.append(State.load(c.paths).restart_needed))
    phone.password(c)
    assert recorded == [True]


# --- in the installer ---

@pytest.fixture
def phone_steps(monkeypatch):
    names = ("voice", "password", "pairing", "finish")
    monkeypatch.setattr(cli, "STEPS", [step for step in cli.STEPS if step.name in names])
    monkeypatch.setattr(cli, "hold_lock", lambda home: None)


def test_one_restart_after_the_password_and_before_pairing(ctx, paths, teamai, devices, phone_steps, monkeypatch):
    c = ctx(Computer(["", "y", "", ""]))  # no voice, a password, no pairing
    devices[:] = [[]]
    assert cli.main(["install"], c.sys, paths) == 0
    commands = [call for call in c.sys.calls if "systemctl" in call or "password" in call]
    assert commands[0] == script(c) and commands[1] == "systemctl --user stop teamai"
    assert sum(" stop " in call for call in commands) == 1 and not State.load(paths).restart_needed
    (paths.config / "shell_password").write_text("hash")
    again = Computer([])
    assert cli.main(["install"], again, paths) == 0 and again.calls == []


def test_a_paired_phone_that_was_removed_is_not_asked_for_again(ctx, paths, teamai, devices, phone_steps):
    devices[:] = [[], [device("new")]]
    c = ctx(Computer(["", "", "y", ""]))  # no voice, no password, a phone
    devices.insert(0, [])
    assert cli.main(["install"], c.sys, paths) == 0
    assert asked(teamai, "/api/devices/new/rename")
    devices[:] = [[]]
    again = Computer([])
    assert cli.main(["install"], again, paths) == 0 and again.calls == []
    assert "Pair a phone now?" not in again.output.getvalue()


def test_a_step_that_was_interrupted_runs_again(ctx, paths, teamai, devices, phone_steps, monkeypatch):
    devices[:] = [[]]
    c = ctx(Computer(["", "y"]))

    def stop(argv, **kwargs):
        raise KeyboardInterrupt
    c.sys.attach = stop
    assert cli.main(["install"], c.sys, paths) == 130
    again = Computer(["", ""])  # no password, no pairing
    assert cli.main(["install"], again, paths) == 0
    assert "Set the terminal password now?" in again.output.getvalue()
    assert "talk to the Operator by voice?" not in again.output.getvalue()


def test_a_restart_that_was_put_off_skips_pairing(ctx, paths, teamai, devices, phone_steps):
    teamai.answers["/api/workflows"] = [{"name": "Night run", "run": "x", "operator": None}]
    c = ctx(Computer(["", "y", "n"]))
    assert cli.main(["install"], c.sys, paths) == 0
    assert not any(" stop " in call for call in c.sys.calls)
    assert State.load(paths).skipped == ["voice", "pairing"] and State.load(paths).finished


def test_without_phone_access_the_phone_steps_are_left_out(ctx, paths, teamai, devices, phone_steps):
    c = ctx(Computer([]), skipped=["phone"])
    assert cli.main(["install"], c.sys, paths) == 0
    assert shown(c).count("left out") == 1 and State.load(paths).finished
    again = Computer([])
    assert cli.main(["install"], again, paths) == 0
    assert again.calls == [] and again.output.getvalue().count("left out") == 1  # with how to do them
    assert "is already installed" in again.output.getvalue()
    assert teamai.requests and asked(teamai, "/api/devices/pair-code") == []


@pytest.mark.parametrize("name", ["voice", "password", "pairing"])
def test_setup_restarts_for_the_part_that_needs_it(ctx, paths, teamai, devices, name, phone_steps, monkeypatch):
    c = ctx(Computer([name, "", ""]), finished=True, restart_needed=name == "pairing")
    if name != "pairing":
        def change(ctx):
            ctx.state.restart_needed = True
        monkeypatch.setattr(cli, "STEPS", [cli.Step(name, lambda ctx: False, change, needs_phone=True)])
    assert cli.main(["setup"], c.sys, paths) == 0
    assert sum(" stop " in call for call in c.sys.calls) == 1 and not State.load(paths).restart_needed


def test_the_steps_and_what_setup_offers():
    names = [step.name for step in cli.STEPS]
    assert names[names.index("phone"):] == ["phone", "voice", "password", "pairing", "finish"]
    assert all(step.needs_phone for step in cli.STEPS if step.name in ("voice", "password", "pairing"))
    assert not cli.STEPS[-1].needs_phone and {"voice", "password", "pairing"} <= set(cli.SETUP)


def test_open_uses_the_same_function(ctx, paths, monkeypatch):
    monkeypatch.setenv("DISPLAY", ":0")
    c = ctx(Computer([""]))
    assert (paths.config / RECORD).exists()
    assert cli.main(["open"], c.sys, paths) == 0
    assert len(c.sys.opened) == 1 and LINK not in shown(c)
