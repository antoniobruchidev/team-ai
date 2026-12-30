"""System: what it shows, what it asks, what it runs and what reaches its log.

Commands here are harmless local ones (sh, the test's Python); sudo is never run (FakeSystem) and no
question reaches the real terminal: the streams are in memory, or a pseudo-terminal of the test's own."""
import fcntl
import io
import os
import stat
import subprocess
import sys
import termios
import threading
from pathlib import Path

import pytest

from app.installer.system import SUDO_TIMEOUT, Declined, Result, StepFailed, System

from .fakes import FakeSystem

BACKEND = Path(__file__).resolve().parents[2]


def real(tmp_path, answers: str = "") -> System:
    return System(tmp_path / "state" / "install.log", stdin=io.StringIO(answers), stdout=io.StringIO())


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


# --- sudo ---

def test_sudo_shows_the_reason_and_the_whole_command_before_asking():
    system = FakeSystem(["y"])
    system.sudo("The Operator needs its own user.", ["useradd", "--comment", "TeamAI Operator", "op"])
    shown = system.output.getvalue()
    command = "sudo useradd --comment 'TeamAI Operator' op"
    assert shown.index("The Operator needs its own user.") < shown.index(command) < shown.index("[y/N]")
    assert system.calls == ["sudo useradd --comment TeamAI Operator op"]


@pytest.mark.parametrize("answer", ["n", ""])
def test_sudo_runs_nothing_without_a_yes(answer):
    system = FakeSystem([answer])
    with pytest.raises(Declined):
        system.sudo("why", ["rm", "-r", "/x"])
    assert system.calls == []


def test_sudo_returns_the_result_and_does_not_raise_on_failure():
    system = FakeSystem(["y"], {"sudo false": Result(1, "", "no")})
    assert system.sudo("why", ["false"]) == Result(1, "", "no")


def test_sudo_attached_gives_only_the_exit_code():
    system = FakeSystem(["y"], {"sudo x": Result(3, "out", "err")})
    assert system.sudo("why", ["x"], attach=True) == Result(3, "", "")


def test_sudo_cannot_send_input_to_an_attached_command():
    with pytest.raises(ValueError):
        FakeSystem(["y"]).sudo("why", ["x"], attach=True, input="text")


LOOK_UPS = [["sudo", "-n", "x", "a b"], ["sudo", "-n", "y"]]


def test_one_question_shows_and_covers_several_commands():
    system = FakeSystem(["y"])
    system.approve("To look.", LOOK_UPS)
    shown = system.output.getvalue()
    assert shown.index("To look.") < shown.index("sudo -n x 'a b'") < shown.index("sudo -n y") < shown.index("[y/N]")
    assert system.calls == []
    system.approve("To look.", LOOK_UPS)  # it is remembered: there is no other answer to read
    for command in LOOK_UPS:
        assert system.run_approved(command).code == 0
    assert system.calls == ["sudo -n x a b", "sudo -n y"] and system.output.getvalue() == shown


@pytest.mark.parametrize("answer", ["", "n"])
def test_a_no_approves_nothing(answer):
    system = FakeSystem([answer])
    with pytest.raises(Declined):
        system.approve("To look.", LOOK_UPS)
    with pytest.raises(RuntimeError):
        system.run_approved(LOOK_UPS[0])
    assert system.calls == []


def test_only_the_exact_command_is_approved():
    system = FakeSystem(["y"])
    system.approve("To look.", LOOK_UPS)
    for command in (["sudo", "-n", "x"], ["sudo", "-n", "x", "a", "b"], ["sudo", "-n", "y", "z"]):
        with pytest.raises(RuntimeError, match="not approved"):
            system.run_approved(command)
    assert system.calls == []


def test_a_hidden_value_on_a_sudo_command_stays_out_of_the_log_and_the_error():
    system = FakeSystem(["y", "n"])
    system.hide("tok'en one")
    system.sudo("why", ["x", "--key=tok'en one"])
    with pytest.raises(Declined) as declined:
        system.sudo("why", ["x", "--key=tok'en one"])
    assert "tok" not in system.log.read_text() and "tok" not in str(declined.value)


def test_a_typed_secret_is_hidden_without_its_surrounding_spaces_too():
    system = FakeSystem([" pasted-token "])
    system.ask("Token?", secret=True)
    system.say("got pasted-token")
    assert "pasted-token" not in system.log.read_text()


def test_a_secret_read_with_its_newline_is_hidden_after_trimming_too():
    system = FakeSystem()
    system.hide("filed-token\n")
    system.hide(" \n")  # nothing is left of it, and an empty value would mask everything
    system.say("got filed-token here")
    assert "got *** here" in system.log.read_text()


def test_ctrl_c_that_only_reached_a_captured_sudo_command_still_stops():
    with pytest.raises(KeyboardInterrupt):
        FakeSystem(["y"], {"sudo x": Result(130, "", "")}).sudo("why", ["x"], input="text")


# --- questions ---

def test_enter_returns_the_default():
    system = FakeSystem(["", "", ""])
    assert system.yes("Go?") is True
    assert system.yes("Go?", default=False) is False
    assert system.choose("Which?", [("a", "First"), ("b", "Second")], "b") == "b"


def test_a_wrong_answer_asks_again():
    system = FakeSystem(["maybe", "NO", "7", "c", "1", "b"])
    assert system.yes("Go?") is False
    options = [("a", "First"), ("b", "Second")]
    assert system.choose("Which?", options, "b") == "a"
    assert system.choose("Which?", options, "a") == "b"
    assert system.output.getvalue().count("Go?") == 2
    assert "First" in system.output.getvalue()


def test_ask_returns_the_line():
    assert FakeSystem(["  http://host.example  "]).ask("Address?") == "http://host.example"
    assert FakeSystem([" pass word "]).ask("Password?", secret=True) == " pass word "


@pytest.mark.parametrize("question", [
    lambda s: s.yes("Go?"),
    lambda s: s.choose("Which?", [("a", "A")], "a"),
    lambda s: s.ask("What?"),
    lambda s: s.ask("Token?", secret=True),
    lambda s: s.sudo("why", ["x"]),
])
def test_end_of_input_stops_the_step(question):
    system = FakeSystem([])
    with pytest.raises(StepFailed):
        question(system)
    assert system.calls == []


def test_ctrl_c_at_a_question_is_not_swallowed(tmp_path):
    class Interrupted(io.StringIO):
        def readline(self, *args):
            raise KeyboardInterrupt

    system = System(tmp_path / "log", stdin=Interrupted(), stdout=io.StringIO())
    with pytest.raises(KeyboardInterrupt):
        system.yes("Go?")


def test_a_secret_is_not_echoed_by_the_terminal(tmp_path):
    primary, secondary = os.openpty()
    echo_while_reading = []

    class Terminal(io.TextIOWrapper):
        def readline(self, *args):
            echo_while_reading.append(bool(termios.tcgetattr(self.fileno())[3] & termios.ECHO))
            threading.Timer(0.05, os.write, (primary, b"hunter2\n")).start()
            return super().readline(*args)

    try:
        with Terminal(io.FileIO(secondary, "r", closefd=False), encoding="utf-8") as stdin:
            system = System(tmp_path / "log", stdin=stdin, stdout=io.StringIO())
            assert system.ask("Password?", secret=True) == "hunter2"
        assert echo_while_reading == [False]
        assert termios.tcgetattr(secondary)[3] & termios.ECHO
    finally:
        os.close(primary)
        os.close(secondary)


# --- commands ---

def test_a_command_gets_lc_all_and_the_extra_variables(tmp_path):
    result = real(tmp_path).run(["sh", "-c", 'printf "%s %s" "$LC_ALL" "$EXTRA"'],
                                env={"EXTRA": "more", "LC_ALL": "it_IT.UTF-8"})
    assert result == Result(0, "C.UTF-8 more", "")


def test_an_attached_command_gets_lc_all_too(tmp_path):
    assert real(tmp_path).attach(["sh", "-c", 'test "$LC_ALL" = C.UTF-8']) == 0
    assert real(tmp_path).attach(["sh", "-c", "exit 3"]) == 3


def test_a_command_reads_the_input_and_never_the_terminal(tmp_path):
    system = real(tmp_path)
    assert system.run(["cat"], input="text").out == "text"
    assert system.run(["cat"]).out == ""


def test_a_command_that_cannot_be_started(tmp_path):
    system = real(tmp_path)
    assert system.run([str(tmp_path / "no-such-command")]).code == 127
    assert system.attach([str(tmp_path / "no-such-command")]) == 127


def test_a_command_that_takes_too_long_is_killed(tmp_path):
    pid_file = tmp_path / "pid"
    result = real(tmp_path).run(["sh", "-c", f"echo $$ > {pid_file}; exec sleep 30"], timeout=0.5)
    assert result.code == 124
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)


def test_output_that_is_not_utf8_does_not_raise(tmp_path):
    assert real(tmp_path).run(["printf", "\\377"]).code == 0


@pytest.mark.parametrize("script", ["kill -INT $$", "exit 130"])
def test_ctrl_c_that_only_reached_an_attached_command_still_stops(tmp_path, script):
    with pytest.raises(KeyboardInterrupt):
        real(tmp_path).attach(["sh", "-c", script])


# --- the log ---

def test_the_log_holds_commands_codes_and_only_failed_output(tmp_path):
    system = real(tmp_path)
    system.run(["sh", "-c", "echo quiet-$((1+1))"])
    system.run(["sh", "-c", "echo loud-$((1+1)); echo bad-$((1+1)) >&2; exit 5"])
    log = system.log.read_text()
    assert "sh -c" in log and "exit 0" in log and "exit 5" in log
    assert "loud-2" in log and "bad-2" in log and "quiet-2" not in log
    assert log[:2] == "20"  # each entry starts with its time


def test_what_a_private_command_prints_stays_out_of_the_log_when_it_fails(tmp_path):
    system = real(tmp_path)
    result = system.run(["sh", "-c", "echo me@$((1+1)).example | tee /dev/stderr; exit 1"], private=True)
    assert result == Result(1, "me@2.example\n", "me@2.example\n")
    assert "exit 1" in system.log.read_text() and "me@2.example" not in system.log.read_text()


def test_commands_run_in_the_folder_they_are_given(tmp_path):
    system = real(tmp_path)
    assert system.run(["pwd"], cwd="/").out == "/\n"
    assert system.attach(["sh", "-c", 'test "$PWD" = /'], cwd="/") == 0


def test_a_hidden_value_never_reaches_the_log(tmp_path):
    system = real(tmp_path, "typed-secret\n")
    system.hide("")
    system.hide("tok'en one")
    assert system.ask("Token?", secret=True) == "typed-secret"
    system.run(["sh", "-c", 'echo "before-$1-after"; echo "$2" >&2; exit 1', "sh", "tok'en one", "typed-secret"])
    system.say("Open https://host.example/#tok'en one now")
    system.run(["typed-secret"])  # cannot be started: the error names it
    log = system.log.read_text()
    assert "tok" not in log and "typed-secret" not in log
    assert "before-***-after" in log and "https://host.example/#*** now" in log
    assert "https://host.example/#tok'en one now" in system.stdout.getvalue()


def test_a_command_reads_and_writes_open_files_byte_for_byte(tmp_path):
    data = bytes(range(256)) * 1000
    (tmp_path / "in").write_bytes(data)
    system = System(tmp_path / "log")
    with open(tmp_path / "in", "rb") as source, open(tmp_path / "out", "wb") as target:
        done = system.run(["sh", "-c", "cat; echo oops >&2; exit 3"], read_from=source, write_to=target)
    assert done == Result(3, "", "oops\n") and (tmp_path / "out").read_bytes() == data


def test_the_log_is_private_whatever_the_umask(tmp_path):
    folder = tmp_path / "state"
    folder.mkdir()
    folder.chmod(0o755)
    (folder / "install.log").write_text("old\n")
    (folder / "install.log").chmod(0o644)
    old = os.umask(0)
    try:
        real(tmp_path).say("hello")
    finally:
        os.umask(old)
    assert mode(folder) == 0o700 and mode(folder / "install.log") == 0o600
    assert (folder / "install.log").read_text().startswith("old\n")


def test_a_log_that_cannot_be_written_stops_the_step(tmp_path):
    (tmp_path / "state").write_text("a file where the folder goes")
    with pytest.raises(StepFailed, match="install.log"):
        real(tmp_path).say("hello")


# --- one installer at a time ---

def python(code: str, home: Path, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", code, str(home)], cwd=BACKEND, capture_output=True,
                          text=True, timeout=30, **kwargs)


PRELUDE = """
import fcntl, os, subprocess, sys
from pathlib import Path
from app.installer.system import StepFailed, hold_lock
home = Path(sys.argv[1])
def locked():
    fd = os.open(home, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False
"""


def test_hold_lock_locks_the_home_folder_and_no_child_command_inherits_it(tmp_path):
    done = python(PRELUDE + """
hold_lock(home)
assert locked()
targets = subprocess.run(["sh", "-c", "ls -l /proc/$$/fd"], capture_output=True, text=True).stdout
assert str(home) not in targets, targets
""", tmp_path)
    assert done.returncode == 0, done.stderr


def test_hold_lock_keeps_the_lock_across_exec(tmp_path):
    done = python(PRELUDE + """
hold_lock(home)
os.execv(sys.executable, [sys.executable, "-c", '''
import sys
from pathlib import Path
from app.installer.system import hold_lock
hold_lock(Path(sys.argv[1]))
print("held")
''', str(home)])
""", tmp_path)
    assert done.stdout == "held\n", done.stderr


def test_hold_lock_takes_over_the_lock_of_descriptor_9(tmp_path):
    done = python(PRELUDE + """
fd = os.open(home, os.O_RDONLY)
os.dup2(fd, 9)
os.close(fd)
fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
hold_lock(home)
assert locked()
""", tmp_path)
    assert done.returncode == 0, done.stderr


def test_hold_lock_leaves_another_descriptor_9_alone(tmp_path):
    done = python(PRELUDE + """
fd = os.open("/dev/null", os.O_RDONLY)
os.dup2(fd, 9)
hold_lock(home)
assert locked()
assert os.fstat(9).st_rdev == os.stat("/dev/null").st_rdev
""", tmp_path)
    assert done.returncode == 0, done.stderr


def test_hold_lock_says_when_another_installer_runs(tmp_path):
    other = os.open(tmp_path, os.O_RDONLY)
    try:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        done = python(PRELUDE + """
try:
    hold_lock(home)
except StepFailed as error:
    print(error)
""", tmp_path)
    finally:
        os.close(other)
    assert done.stdout == "The installer is already running in another terminal.\n", done.stderr


def test_importing_the_base_modules_needs_only_the_standard_library():
    done = subprocess.run(
        [sys.executable, "-c", "import sys, app.installer.system, app.installer.state\n"
         "print([m for m in ('yaml', 'httpx', 'dotenv', 'pydantic') if m in sys.modules])"],
        cwd=BACKEND, capture_output=True, text=True, timeout=30)
    assert done.stdout == "[]\n", done.stderr


# --- programs of the desktop ---

def test_launch_leaves_a_program_running_and_out_of_the_terminal(tmp_path, monkeypatch):
    monkeypatch.setenv("LC_ALL", "it_IT.UTF-8")
    system = System(tmp_path / "log", stdin=io.StringIO(), stdout=io.StringIO())
    out = tmp_path / "out"
    script = f'echo "$LC_ALL $(ps -o sid= -p $$ | tr -d " ") $$" > {out}; exit 3'
    assert system.launch(["sh", "-c", script], 10) == 3
    language, session, pid = out.read_text().split()
    assert language == "it_IT.UTF-8" and session == pid
    assert system.launch(["/no/such/program"], 1) == 127
    assert system.launch(["sleep", "0.3"], 0.01) is None


def test_show_is_for_the_terminal_only(tmp_path):
    out = io.StringIO()
    system = System(tmp_path / "log", stdin=io.StringIO(), stdout=out)
    system.say("one")
    system.show("two")
    assert out.getvalue() == "one\ntwo\n" and "two" not in (tmp_path / "log").read_text()


def test_an_approved_command_waits_for_a_password(tmp_path, monkeypatch):
    """Whoever goes for a coffee after the yes still finds the question for the password."""
    box, given = System(tmp_path / "log"), []
    monkeypatch.setattr(box, "run", lambda argv, **options: given.append(options["timeout"]) or Result(0, "", ""))
    box._approved.add(("sudo", "x"))
    box.run_approved(["sudo", "x"])
    assert given == [SUDO_TIMEOUT]


def test_a_command_that_takes_long_says_so_and_how_to_stop_it(tmp_path, monkeypatch):
    monkeypatch.setattr("app.installer.system.STILL_S", 0.05)
    out = io.StringIO()
    box = System(tmp_path / "log", stdin=io.StringIO("y\n"), stdout=out)
    box.hide("a-secret")
    slow, quick = ["sh", "-c", "sleep 0.5 # a-secret " + "x" * 300], ["true"]
    box._approved.update(map(tuple, (slow, quick)))
    box.run_approved(slow)
    told = [line for line in out.getvalue().splitlines() if "Still waiting for: " in line]
    assert 1 < len(told) < 5 and "Ctrl-C stops it" in out.getvalue() and "a-secret" not in told[0] and len(told[0]) < 200
    out.truncate(0)
    box.run_approved(quick)
    assert "Still waiting" not in out.getvalue()


def test_nothing_is_said_any_more_after_the_command_ended(tmp_path, monkeypatch):
    import threading
    monkeypatch.setattr("app.installer.system.STILL_S", 0.05)
    box = System(tmp_path / "log", stdout=io.StringIO())
    box._approved.add(("sh", "-c", "sleep 0.1"))
    before = threading.active_count()
    box.run_approved(["sh", "-c", "sleep 0.1"])
    assert threading.active_count() == before
