"""The commands and the order of the steps. The steps are mostly made-up ones; one test runs the real."""
import json

import pytest

from app.installer import cli, service, vpn
from app.installer.cli import Step
from app.installer.state import RECORD, State, env_set
from app.installer.system import Declined, Result, StepFailed

from .fakes import FakeSystem, ServiceSystem

CURL = "curl -fsSL https://antoniobruchi.dev/install/teamai.sh | bash"


@pytest.fixture(autouse=True)
def locks(monkeypatch):
    taken = []
    monkeypatch.setattr(cli, "hold_lock", taken.append)
    return taken


@pytest.fixture
def steps(monkeypatch):
    """Sets STEPS from (name, done, what it raises, needs_phone) and returns the names that ran."""
    ran = []

    def use(*specs):
        def make(name, done=False, error=None, needs_phone=False):
            def run(ctx):
                ran.append(name)
                if error:
                    raise error
            return Step(name, lambda ctx: done, run, needs_phone)
        monkeypatch.setattr(cli, "STEPS", [make(*spec) for spec in specs])
        return ran
    return use


def installed(paths, **values) -> State:
    state = State.load(paths)
    for key, value in {"version": "0.4.0", "finished": True, **values}.items():
        setattr(state, key, value)
    state.save()
    return state


# --- install ---

def test_steps_run_in_order_and_done_ones_are_skipped(paths, steps, locks, tmp_path):
    ran = steps(("one",), ("two", True), ("three",))
    system = FakeSystem()
    assert cli.main(["install"], system, paths) == 0
    assert ran == ["one", "three"] and "Already done: two." in system.output.getvalue()
    assert State.load(paths).finished
    assert locks == [tmp_path / "home"]


@pytest.mark.parametrize("error", [Declined("sudo x"), StepFailed("It broke."), OSError(28, "No space left")])
def test_a_step_that_stops_says_how_to_go_on(paths, steps, error):
    ran = steps(("one", False, error), ("two",))
    system = FakeSystem()
    assert cli.main(["install"], system, paths) == 1
    assert ran == ["one"] and CURL in system.output.getvalue()
    assert not State.load(paths).finished


def test_ctrl_c_says_how_to_go_on(paths, steps):
    steps(("one", False, KeyboardInterrupt()))
    system = FakeSystem()
    assert cli.main(["install"], system, paths) == 130
    assert CURL in system.output.getvalue()


def test_what_a_step_recorded_is_saved_even_when_it_stops(paths, monkeypatch):
    def run(ctx):
        ctx.state.skipped.append("voice")
        raise StepFailed("no")
    monkeypatch.setattr(cli, "STEPS", [Step("one", lambda ctx: False, run)])
    cli.main(["install"], FakeSystem(), paths)
    assert State.load(paths).skipped == ["voice"]


def test_a_finished_install_points_to_setup(paths, steps):
    installed(paths)
    ran = steps(("one", True))
    system = FakeSystem()
    assert cli.main(["install"], system, paths) == 0
    assert ran == [] and "TeamAI 0.4.0 is already installed" in system.output.getvalue()
    assert "teamai setup" in system.output.getvalue()


@pytest.mark.parametrize("answer, phone, expected", [
    ("", "no", ["one", "four"]), ("y", "yes", ["one", "two", "three", "four"])])
def test_the_phone_question_is_asked_once_before_the_first_phone_step(paths, steps, answer, phone, expected):
    ran = steps(("one",), ("two", False, None, True), ("three", False, None, True), ("four",))
    system = FakeSystem([answer])
    assert cli.main(["install"], system, paths) == 0
    assert ran == expected and State.load(paths).phone == phone
    assert system.output.getvalue().count("Will you use TeamAI from a phone?") == 1
    assert cli.main(["install"], FakeSystem([]), paths) == 0  # it is remembered


@pytest.mark.parametrize("command", ["install", "setup", "open", "status", "uninstall"])
def test_a_teamai_set_up_by_hand_is_left_alone(paths, steps, command):
    ran = steps(("one",))
    paths.config.mkdir(parents=True)
    (paths.config / "owner_token").write_text("theirs")
    system = FakeSystem()
    assert cli.main([command], system, paths) == 1
    assert ran == [] and system.calls == []
    assert [p.name for p in paths.config.iterdir()] == ["owner_token"]


def test_a_second_run_names_what_waits_for_the_phone(paths, steps):
    """Voice was declined, or set up: it is not named."""
    ran = steps(("files", True), ("phone", True, None, True), ("voice", True, None, True), ("password", False, None, True),
                ("pairing", False, None, True))
    installed(paths, phone="yes", skipped=["phone"])
    system = FakeSystem()
    assert cli.main(["install"], system, paths) == 0
    shown = system.output.getvalue()
    [told] = [line for line in shown.splitlines() if "left out" in line]
    assert cli.SETUP["password"] in told and cli.SETUP["pairing"] in told and cli.SETUP["voice"] not in told
    assert "`teamai setup`" in told and cli.SETUP["phone"] in told
    assert ran == [] and "is already installed" in shown


def test_a_first_run_says_it_too(paths, steps):
    steps(("phone", True, None, True), ("voice", False, None, True), ("last",))
    installed(paths, finished=False, phone="yes", skipped=["phone"])
    system = FakeSystem()
    assert cli.main(["install"], system, paths) == 0
    assert system.output.getvalue().count("left out") == 1 and "`teamai setup`" in system.output.getvalue()


# --- restarts that would end live work ---

def test_one_no_holds_for_the_whole_run(paths, running, monkeypatch):
    asks = lambda ctx: service.restart_if_needed(ctx.sys, ctx.paths, ctx.state)  # noqa: E731
    pairing = Step("pairing", lambda ctx: False, lambda ctx: None, True)
    monkeypatch.setattr(cli, "STEPS", [*cli.STEPS, Step("other", lambda ctx: False, asks, True), pairing])
    installed(paths, phone="yes", restart_needed=True)
    system = ServiceSystem(["n"], running=True)
    assert cli.main(["install"], system, paths) == 0
    assert system.output.getvalue().count("[y/N]") == 1 and restarts(system) == []
    assert system.output.getvalue().count("teamai setup") >= 1 and State.load(paths).restart_needed


def test_setup_asks_once_for_each_choice_and_not_again_at_the_end(paths, running, monkeypatch):
    def change(ctx):
        ctx.state.restart_needed = True
    monkeypatch.setattr(cli, "STEPS", [Step(name, lambda ctx: False, change, True) for name in ("voice", "password")])
    installed(paths, restart_needed=True)
    system = ServiceSystem(["voice", "n", "password", "n", ""], running=True)
    assert cli.main(["setup"], system, paths) == 0
    assert system.output.getvalue().count("Stop them now?") == 2 and restarts(system) == []


def test_setup_leaves_a_unit_of_the_person_running(paths, running):
    installed(paths, restart_needed=True)
    paths.unit.write_text("[Service]\nExecStart=/bin/true\n")
    system = ServiceSystem([""], running=True)
    assert cli.main(["setup"], system, paths) in (0, 1)
    assert restarts(system) == []



LIVE = [{"slug": "a", "name": "Leaflets", "run": None, "operator": True}]


@pytest.fixture
def running(paths, teamai, monkeypatch):
    """A finished install that runs, with an Operator at work."""
    monkeypatch.setattr(cli, "STEPS", [step for step in cli.STEPS if step.name == "TeamAI running"])
    installed(paths)
    (paths.config / "owner_token").write_text(teamai.token)
    paths.unit.write_text(service.unit_text(paths))
    teamai.answers["/api/workflows"] = LIVE
    return teamai


def restarts(system) -> list[str]:
    return [call for call in system.calls if call.split()[2] in ("stop", "start", "restart")]


@pytest.mark.parametrize("answer, restarted", [("", False), ("y", True)])
def test_a_bus_that_was_just_started_restarts_teamai_only_after_a_yes(paths, running, monkeypatch, answer, restarted):
    monkeypatch.setenv(cli.BUS_STARTED, "yes")
    system = ServiceSystem([answer], running=True)
    assert cli.main(["install"], system, paths) == 0
    shown = system.output.getvalue()
    assert "Leaflets" in shown and shown.index("Leaflets") < shown.index("Stop them now? [y/N]")
    assert bool(restarts(system)) is restarted and State.load(paths).restart_needed is not restarted
    assert restarted or "teamai setup" in shown


def test_without_live_work_it_restarts_without_a_question(paths, running, monkeypatch):
    running.answers["/api/workflows"] = []
    monkeypatch.setenv(cli.BUS_STARTED, "yes")
    system = ServiceSystem([], running=True)
    assert cli.main(["install"], system, paths) == 0
    assert restarts(system) == ["systemctl --user stop teamai", "systemctl --user start teamai"]
    again = ServiceSystem([], running=True)
    assert cli.main(["install"], again, paths) == 0 and again.calls == []  # it is for one run


def test_a_restart_after_the_bus_that_fails_says_why_and_what_to_do(paths, running, monkeypatch):
    running.answers["/api/workflows"] = []
    monkeypatch.setenv(cli.BUS_STARTED, "yes")
    system = ServiceSystem([], {"systemctl --user start": Result(1, "", "no room")}, running=True)
    assert cli.main(["install"], system, paths) == 1
    assert "could not be started: no room" in system.output.getvalue() and CURL in system.output.getvalue()
    assert State.load(paths).restart_needed  # so the next run does it


@pytest.mark.parametrize("answer, restarted", [("", False), ("y", True)])
def test_a_restart_for_a_broken_sandbox_asks_too(paths, running, answer, restarted):
    running.sandbox.update(available=False, reason="no bwrap")
    system = ServiceSystem([answer, "y"], running=True)
    assert cli.main(["install"], system, paths) == 0
    assert bool(restarts(system)) is restarted and "Leaflets" in system.output.getvalue()
    # A sandbox that only the restart can bring back is not asked about before it.
    assert ("Go on without it?" in system.output.getvalue()) is restarted


def test_the_whole_install(paths, teamai, system_root):
    """With the real steps. TeamAI may start only once the record says that it is the installer's."""
    paths.config.mkdir(parents=True)
    (paths.config / "owner_token").write_text(teamai.token)  # kept, as after an uninstall
    State(paths.config / RECORD).save()
    record_at_start = []

    class Computer(ServiceSystem):
        def run(self, argv, **kwargs):
            if argv[-1] == "teamai" and argv[2] in ("start", "restart"):
                record_at_start.append(State.load(paths).version)
            if "app.tokens" in argv:
                return Result(0, "http://127.0.0.1:7440/login?token=x\n", "")
            if argv[:2] == ["sudo", "install"]:
                paths.command.write_text(service.command_text(paths))
            return super().run(argv, **kwargs)

    system = Computer([*["y"] * 3, "later", ""])  # the last: no phone
    assert cli.main(["install"], system, paths) == 0, system.output.getvalue()
    assert record_at_start == [""]
    state = State.load(paths)
    assert state.version == "0.4.0" and state.finished and state.skipped == ["subscription"]
    assert teamai.token not in system.output.getvalue()
    assert system.output.getvalue().count("TeamAI 0.4.0 is installed") == 1
    assert system.output.getvalue().rstrip().endswith("teamai open")

    # The computer itself is still as it was (nothing ran), so only that step is not done.
    again = Computer(["y"] * 2, running=True)
    assert cli.main(["install"], again, paths) == 0
    assert again.calls == ["sudo bash -s", system.calls[1]]


def test_the_record_is_saved_before_teamai_first_starts(paths, system_root):
    """It never becomes healthy here: the version is not recorded, but the install is known as ours."""
    found = []

    class Computer(ServiceSystem):
        def run(self, argv, **kwargs):
            if argv[0] == "systemctl":
                found.append((paths.config / RECORD).exists())
            return super().run(argv, **kwargs)

    assert not paths.config.exists()
    assert cli.main(["install"], Computer(["y"] * 3), paths) == 1
    assert found and all(found)
    assert State.load(paths).version == "" and not State.load(paths).finished


def test_a_refused_sandbox_question_comes_back(paths, teamai, system_root, monkeypatch):
    monkeypatch.setattr(cli, "STEPS", [step for step in cli.STEPS if step.name == "TeamAI running"])
    State.load(paths).save()
    (paths.config / "owner_token").write_text(teamai.token)
    teamai.sandbox = {"available": False, "network": False, "reason": "no bwrap", "network_reason": "no bwrap"}
    assert cli.main(["install"], ServiceSystem(["n"]), paths) == 1
    assert cli.main(["install"], ServiceSystem(["y"], running=True), paths) == 0
    assert State.load(paths).skipped == ["sandbox"]
    again = ServiceSystem([], running=True)
    assert cli.main(["install"], again, paths) == 0 and again.calls == []


def test_a_recorded_install_whose_port_another_teamai_holds_is_not_done(paths, teamai, monkeypatch):
    monkeypatch.setattr(cli, "STEPS", [step for step in cli.STEPS if step.name == "TeamAI running"])
    installed(paths)
    (paths.config / "owner_token").write_text(teamai.token)
    paths.unit.write_text(service.unit_text(paths))
    system = ServiceSystem()
    system.listeners = [77]
    assert cli.main(["install"], system, paths) == 1
    assert "Port 7440" in system.output.getvalue() and teamai.requests == []


def test_settings_that_a_stopped_step_left_unread_are_read_by_the_next_run(paths, teamai, monkeypatch):
    monkeypatch.setattr(cli, "STEPS", [step for step in cli.STEPS if step.name == "TeamAI running"])
    installed(paths, restart_needed=True)
    (paths.config / "owner_token").write_text(teamai.token)
    paths.unit.write_text(service.unit_text(paths))
    system = ServiceSystem(running=True)
    assert cli.main(["install"], system, paths) == 0
    assert "systemctl --user stop teamai" in system.calls and system.calls[-1] == "systemctl --user start teamai"
    assert not State.load(paths).restart_needed
    again = ServiceSystem(running=True)
    assert cli.main(["install"], again, paths) == 0 and again.calls == []


# --- setup ---

def test_setup_offers_the_parts_by_name_and_runs_the_chosen_one(paths, steps):
    installed(paths, phone="no", skipped=["voice"])
    ran = steps(("files", True), ("subscription", True), ("phone", False, None, True), ("voice",), ("password",))
    system = FakeSystem(["phone", "1", ""])
    assert cli.main(["setup"], system, paths) == 0
    shown = system.output.getvalue()
    for key in ("subscription", "phone", "voice", "password"):
        assert cli.SETUP[key] in shown
    assert "files" not in shown and "skipped" in shown
    assert ran == ["phone", "subscription"] and State.load(paths).phone == "yes"


def test_setup_lists_only_steps_that_exist(paths, steps):
    installed(paths)
    steps(("files", True), ("voice",))
    system = FakeSystem([""])
    assert cli.main(["setup"], system, paths) == 0
    assert cli.SETUP["voice"] in system.output.getvalue()
    assert cli.SETUP["password"] not in system.output.getvalue()


def test_setup_needs_an_install_that_got_teamai_running(paths, steps):
    installed(paths, version="", finished=False)
    steps(("voice",))
    system = FakeSystem()
    assert cli.main(["setup"], system, paths) == 1
    assert CURL in system.output.getvalue()


def test_a_failure_in_setup_points_back_to_setup(paths, steps):
    installed(paths)
    steps(("voice", False, StepFailed("It broke.")))
    system = FakeSystem(["1"])
    assert cli.main(["setup"], system, paths) == 1
    assert "teamai setup" in system.output.getvalue() and CURL not in system.output.getvalue()


def test_a_restart_that_was_put_off_is_done_at_the_end_of_setup(paths, steps, teamai):
    installed(paths, restart_needed=True)
    (paths.config / "owner_token").write_text(teamai.token)
    paths.unit.write_text(service.unit_text(paths))
    steps(("voice",))
    system = ServiceSystem([""], running=True)
    assert cli.main(["setup"], system, paths) == 0
    assert system.calls[-1] == "systemctl --user start teamai" and not State.load(paths).restart_needed


# --- status, open, uninstall ---

ADDRESS = "https://box.example.ts.net"
SERVED = {"TCP": {"443": {"HTTPS": True}},
          "Web": {"box.example.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:7440"}}}}}
ASK_SERVE = "tailscale serve status --json"


def test_status_when_all_is_well(paths, teamai, locks):
    installed(paths, phone="yes", serve_port=443)
    (paths.config / "owner_token").write_text(teamai.token)
    env_set(paths.app / ".env", {"HARNESS_PUBLIC_URL": ADDRESS})
    system = ServiceSystem(running=True, results={ASK_SERVE: Result(0, json.dumps(SERVED), "")})
    assert cli.main(["status"], system, paths) == 0
    shown = system.output.getvalue()
    assert "0.4.0" in shown and ADDRESS in shown and "Running: yes" in shown
    assert teamai.token not in shown and locks == [] and system.calls == system.private == [ASK_SERVE]


@pytest.mark.parametrize("port, answer, shown", [
    (None, SERVED, False),  # an .env from before an uninstall, and no phone since
    (443, {}, False),  # the person turned it off
    (443, {**SERVED, "Web": {"box.example.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:80"}}}}}, False),
    (443, None, True)])  # Tailscale does not tell this account: then the record counts
def test_status_and_open_show_no_address_that_nothing_serves(paths, teamai, port, answer, shown):
    installed(paths, serve_port=port)
    (paths.config / "owner_token").write_text(teamai.token)
    env_set(paths.app / ".env", {"HARNESS_PUBLIC_URL": ADDRESS})
    told = Result(1, "", "Access denied") if answer is None else Result(0, json.dumps(answer), "")
    python = paths.app / "backend/.venv/bin/python"
    results = {ASK_SERVE: told, f"{python} -m app.tokens url": Result(0, "http://127.0.0.1:7440/login?token=x\n", "")}
    for command in ("status", "open"):
        system = ServiceSystem(running=True, results=results)
        assert cli.main([command], system, paths) == 0
        assert (ADDRESS in system.output.getvalue()) is shown, command
        assert command == "open" or shown or "Phone address: not set up" in system.output.getvalue()
        assert not any(call.startswith("sudo") for call in system.calls)  # neither asks for anything


def test_an_address_without_tailscale_is_not_served(paths):
    state = installed(paths, serve_port=443)
    env_set(paths.app / ".env", {"HARNESS_PUBLIC_URL": ADDRESS})
    system = FakeSystem(results={"tailscale": Result(127, "", "No such file")})
    assert vpn.served_address(cli.Ctx(system, paths, state)) == ""


def test_status_when_teamai_is_stopped(paths):
    installed(paths)
    system = FakeSystem()
    assert cli.main(["status"], system, paths) == 1
    shown = system.output.getvalue()
    assert "0.4.0" in shown and "Running: no" in shown and "Phone address: not set up" in shown


def test_status_shows_why_the_sandbox_does_not_work(paths, teamai):
    installed(paths)
    (paths.config / "owner_token").write_text(teamai.token)
    teamai.sandbox.update(network=False, network_reason="pasta failed")
    system = ServiceSystem(running=True)
    assert cli.main(["status"], system, paths) == 0
    assert "pasta failed" in system.output.getvalue()


@pytest.mark.parametrize("command", ["status", "open"])
def test_a_port_that_another_teamai_answers_on(paths, teamai, command):
    """The same person's, so it knows the token; it gets none, and no link to it is made."""
    installed(paths)
    (paths.config / "owner_token").write_text(teamai.token)
    system = ServiceSystem()
    system.listeners = [77]
    assert cli.main([command], system, paths) == 1
    shown = system.output.getvalue()
    assert "ort 7440" in shown and "another program" in shown
    assert teamai.requests == [] and system.calls == []


def test_open_shows_the_link_on_the_terminal_only(paths, teamai, locks):
    installed(paths)
    (paths.config / "owner_token").write_text(teamai.token)
    link = f"http://127.0.0.1:7440/login?token={teamai.token}"
    python = paths.app / "backend/.venv/bin/python"
    system = ServiceSystem(running=True, results={f"{python} -m app.tokens url --base http://127.0.0.1:7440": Result(0, link + "\n", "")})
    assert cli.main(["open"], system, paths) == 0
    assert link in system.output.getvalue()
    assert teamai.token not in system.log.read_text() and locks == []


def test_open_when_teamai_is_stopped(paths):
    installed(paths)
    system = FakeSystem()
    assert cli.main(["open"], system, paths) == 1
    assert not any("tokens" in c for c in system.calls) and "systemctl --user start teamai" in system.output.getvalue()


def test_uninstall_takes_the_lock_and_asks(paths, system_root, locks):
    installed(paths)
    (system_root / "etc/passwd").write_text("root:x:0:0::/root:/bin/sh\n")
    system = FakeSystem([""])
    assert cli.main(["uninstall"], system, paths) == 0
    assert "Nothing was changed" in system.output.getvalue() and system.calls == [] and len(locks) == 1


@pytest.mark.parametrize("argv, code", [([], 2), (["fly"], 2), (["open", "x"], 2), (["--help"], 0)])
def test_the_commands_are_listed(paths, argv, code):
    system = FakeSystem()
    assert cli.main(argv, system, paths) == code
    for name in ("open", "setup", "status", "uninstall"):
        assert f"teamai {name}" in system.output.getvalue()
    assert "recover" not in system.output.getvalue() and "finish-upgrade" not in system.output.getvalue()


def test_another_installer_that_runs_stops_the_command(paths, steps, monkeypatch):
    ran = steps(("one",))

    def busy(home):
        raise StepFailed("The installer is already running in another terminal.")
    monkeypatch.setattr(cli, "hold_lock", busy)
    system = FakeSystem()
    assert cli.main(["install"], system, paths) == 1
    assert ran == [] and "already running" in system.output.getvalue() and not paths.config.exists()


@pytest.mark.parametrize("state", ["not finished", "by hand", "interrupted"])
def test_setup_does_not_name_two_ways_to_go_on(paths, state):
    """`run the same command again: teamai setup` after a sentence that says to run another one."""
    if state != "by hand":
        State.load(paths).save()
    if state == "interrupted":
        paths.journal.parent.mkdir(parents=True, exist_ok=True)
        paths.journal.write_text("{}")
    system = FakeSystem()
    assert cli.main(["setup"], system, paths) == 1
    shown = system.output.getvalue()
    assert "teamai setup" not in shown and (cli.COMMAND in shown) == (state != "by hand")
