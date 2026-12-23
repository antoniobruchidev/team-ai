"""The commands and the order of the steps. The steps are mostly made-up ones; one test runs the real."""
import pytest

from app.installer import cli, service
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

def test_status_when_all_is_well(paths, teamai, locks):
    installed(paths)
    (paths.config / "owner_token").write_text(teamai.token)
    env_set(paths.app / ".env", {"HARNESS_PUBLIC_URL": "https://box.example.ts.net"})
    system = ServiceSystem(running=True)
    assert cli.main(["status"], system, paths) == 0
    shown = system.output.getvalue()
    assert "0.4.0" in shown and "https://box.example.ts.net" in shown and "Running: yes" in shown
    assert teamai.token not in shown and locks == [] and system.calls == []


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
