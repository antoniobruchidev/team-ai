"""The installer's only way to the computer and to the person: commands, sudo consent, questions, the
log and the one-at-a-time lock.

Standard library only: an upgrade runs this while the Python environment's files move."""
import fcntl
import os
import shlex
import signal
import subprocess
import sys
import termios
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import BinaryIO, TextIO

LOCK_FD = 9  # the descriptor scripts/install.sh locks the home folder on
NOT_STARTED, TIMED_OUT, INTERRUPTED = 127, 124, 128 + signal.SIGINT
STILL_S = 30.0  # then a command that shows nothing itself is named, later less often
SUDO_TIMEOUT = 600  # a captured sudo command may wait for a password first


class Declined(Exception):
    """The person said no to a sudo command."""


PASSWORD = ("If macOS asks for a password now or later, it is the one you log in to this Mac with. Nothing shows while you "
            "type it: type it and press Enter." if sys.platform == "darwin" else "")


class StepFailed(Exception):
    """str() is the sentence shown to the person."""


class SaysWhatNext(StepFailed):
    """Its sentence also says what to do now, which is not the same command again."""


@dataclass(frozen=True)
class Result:
    code: int
    out: str
    err: str


class System:
    def __init__(self, log: Path, *, stdin: TextIO | None = None, stdout: TextIO | None = None):
        self.log = log
        self.stdin = stdin or sys.stdin
        self.stdout = stdout or sys.stdout
        self.log_may_fail = False  # for work that a full disk must not leave half done
        self.put_off = False  # the person said no to a restart of TeamAI in this run
        self._told_password = not PASSWORD
        self._hidden: set[str] = set()
        self._approved: set[tuple[str, ...]] = set()

    # --- commands ---

    def run(self, argv: list[str], *, input: str | None = None, timeout: float | None = 60,
            env: dict[str, str] | None = None, cwd: str | None = None, private: bool = False,
            read_from: BinaryIO | None = None, write_to: BinaryIO | None = None) -> Result:
        """Runs a command and captures what it prints. Without `input` or an open file to `read_from` it
        reads nothing. What a private one prints stays out of the log, also when it fails. With `write_to`
        its output goes to that open file, and only its errors are captured."""
        stdin = {"stdin": read_from or subprocess.DEVNULL} if input is None else {"input": input}
        try:
            done = subprocess.run(argv, **stdin, stdout=write_to or subprocess.PIPE, stderr=subprocess.PIPE,
                                  encoding="utf-8", errors="replace", timeout=timeout, env=_environment(env), cwd=cwd)
            result = Result(_code(done.returncode), done.stdout or "", done.stderr)
        except subprocess.TimeoutExpired:
            result = Result(TIMED_OUT, "", f"Stopped after {timeout:g} seconds.")
        except OSError as error:
            result = Result(NOT_STARTED, "", str(error))
        self._log_command(argv, Result(result.code, "", "") if private else result)
        return result

    def attach(self, argv: list[str], *, cwd: str | None = None, env: dict[str, str] | None = None) -> int:
        """Runs a command that talks to the person itself: it gets the terminal."""
        self.stdout.flush()
        try:
            code, error = _code(subprocess.run(argv, env=_environment(env), cwd=cwd).returncode), ""
        except OSError as failure:
            code, error = NOT_STARTED, str(failure)
        self._log_command(argv, Result(code, "", error))
        _stop_if_interrupted(code)
        return code

    def launch(self, argv: list[str], timeout: float) -> int | None:
        """Starts a program of the desktop, in the person's own language and without the terminal, so that
        Ctrl-C and closing the terminal leave it open. Returns its code, or None when it still runs after
        `timeout` seconds."""
        try:
            started = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, start_new_session=True)
            result = Result(_code(started.wait(timeout)), "", "")
        except subprocess.TimeoutExpired:
            return None
        except OSError as error:
            result = Result(NOT_STARTED, "", str(error))
        self._log_command(argv, result)
        return result.code

    def sudo(self, why: str, argv: list[str], *, attach: bool = False, input: str | None = None,
             cwd: str | None = None) -> Result:
        """Shows why and the whole command, and runs it only after a yes."""
        if attach and input is not None:
            raise ValueError("An attached command reads the terminal, so it takes no input.")
        command = ["sudo", *argv]
        self.say(why)
        self._tell_password()
        self.say(f"    {shlex.join(command)}")
        if not self.yes("Run it?", default=False):
            raise Declined(self.mask(shlex.join(command)))
        if attach:
            return Result(self.attach(command, cwd=cwd), "", "")
        with self._named_when_slow(command):
            result = self.run(command, input=input, timeout=SUDO_TIMEOUT, cwd=cwd)
        _stop_if_interrupted(result.code)
        return result

    def approve(self, why: str, commands: list[list[str]]) -> None:
        """Shows why and every one of the commands, and asks once for all. The yes holds for these exact
        commands as long as this program runs: run_approved then runs them without a question."""
        if all(tuple(command) in self._approved for command in commands):
            return
        self.say(why)
        self._tell_password()
        for command in commands:
            self.say(f"    {shlex.join(command)}")
        if not self.yes("Allow these commands?", default=False):
            raise Declined(self.mask("; ".join(shlex.join(command) for command in commands)))
        self._approved.update(tuple(command) for command in commands)

    def _tell_password(self) -> None:
        """Once. sudo itself says only "Password:", and asks again after some minutes."""
        if not self._told_password:
            self._told_password = True
            self.say(PASSWORD)

    def run_approved(self, argv: list[str], *, timeout: float | None = SUDO_TIMEOUT, cwd: str | None = None,
                     private: bool = False, read_from: BinaryIO | None = None,
                     write_to: BinaryIO | None = None) -> Result:
        if tuple(argv) not in self._approved:
            raise RuntimeError(f"This command was not approved: {self.mask(shlex.join(argv))}")
        files = {key: file for key, file in (("read_from", read_from), ("write_to", write_to)) if file}
        with self._named_when_slow(argv):
            result = self.run(argv, timeout=timeout, cwd=cwd, private=private, **files)
        _stop_if_interrupted(result.code)
        return result

    @contextmanager
    def _named_when_slow(self, argv: list[str]) -> Iterator[None]:
        ended = threading.Event()
        what = " ".join(self.mask(shlex.join(argv)).split())
        what = what if len(what) <= 100 else f"{what[:100]}..."

        def watch() -> None:
            pause = STILL_S
            while not ended.wait(pause):
                with suppress(OSError, ValueError):  # the terminal has gone
                    self.show(f"\nStill waiting for: {what}\nCtrl-C stops it.")
                pause *= 2
        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            yield
        finally:
            ended.set()
            watcher.join()

    # --- the person ---

    def say(self, text: str) -> None:
        self._show(f"{text}\n")
        self._write_log(text)

    def show(self, text: str) -> None:
        """For the terminal only: the log gets nothing, not even masked."""
        self._show(f"{text}\n")

    def yes(self, question: str, default: bool = True) -> bool:
        while True:
            answer = self._answer(f"{question} {'[Y/n]' if default else '[y/N]'} ").strip().lower()
            if not answer:
                return default
            if answer in ("y", "yes", "n", "no"):
                return answer[0] == "y"
            self._show("Please answer y or n.\n")

    def choose(self, question: str, options: list[tuple[str, str]], default: str) -> str:
        """`options` are (key, label). The person types a number or a key; the key is returned."""
        keys = [key for key, _ in options]
        numbers = {str(number): key for number, key in enumerate(keys, 1)}
        lines = "".join(f"  {number}) {label}\n" for number, (_, label) in enumerate(options, 1))
        self._show(f"{question}\n{lines}")
        while True:
            answer = self._answer(f"Choose [{keys.index(default) + 1}]: ").strip()
            if not answer:
                return default
            if answer in numbers:
                return numbers[answer]
            if answer in keys:
                return answer
            self._show(f"Please type a number from 1 to {len(keys)}.\n")

    def ask(self, question: str, *, secret: bool = False) -> str:
        """A secret is returned as typed, is not shown, and is hidden from the log from now on."""
        if not secret:
            return self._answer(f"{question} ").strip()
        with self._without_echo():
            answer = self._answer(f"{question} ")
        self.hide(answer)
        return answer

    def hide(self, value: str) -> None:
        """Also without the spaces and newline around it: a caller may trim it, and output is trimmed."""
        self._hidden.update(form for form in (value, value.strip()) if form)

    def _show(self, text: str) -> None:
        self.stdout.write(text)
        self.stdout.flush()

    def _answer(self, prompt: str) -> str:
        self._show(prompt)
        line = self.stdin.readline()
        if not line:
            raise StepFailed("There is no more input to answer the question with, so the installer stopped.")
        return line.removesuffix("\n")

    @contextmanager
    def _without_echo(self):
        if not self.stdin.isatty():
            yield
            return
        fd = self.stdin.fileno()
        before = termios.tcgetattr(fd)
        quiet = termios.tcgetattr(fd)
        quiet[3] &= ~termios.ECHO  # the local modes
        termios.tcsetattr(fd, termios.TCSADRAIN, quiet)
        try:
            yield
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, before)
            self._show("\n")  # the Enter was not echoed either

    # --- the log ---

    def mask(self, text: str) -> str:
        # Also as shlex quotes it, which is how a command is shown.
        forms = self._hidden | {value.replace("'", """'"'"'""") for value in self._hidden}
        for form in sorted(forms, key=len, reverse=True):
            text = text.replace(form, "***")
        return text

    def _log_command(self, argv: list[str], result: Result) -> None:
        entry = f"$ {shlex.join(argv)}\nexit {result.code}"
        if result.code:
            entry += "".join(f"\n{text.rstrip()}" for text in (result.out, result.err) if text.strip())
        self._write_log(entry)

    def _write_log(self, text: str) -> None:
        entry = f"{datetime.now().astimezone().isoformat(timespec='seconds')} {self.mask(text)}\n"
        try:
            self.log.parent.mkdir(parents=True, exist_ok=True)
            self.log.parent.chmod(0o700)
            fd = os.open(self.log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with open(fd, "w", encoding="utf-8", errors="replace") as log:
                os.fchmod(fd, 0o600)
                log.write(entry)
        except OSError as error:
            if self.log_may_fail:
                return
            raise StepFailed(f"The log {self.log} cannot be written: {error.strerror}.") from error


def _environment(extra: dict[str, str] | None) -> dict[str, str]:
    """So that output which is parsed is in English."""
    return {**os.environ, **(extra or {}), "LC_ALL": "en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8"}


def _stop_if_interrupted(code: int) -> None:
    """sudo gives its command a terminal of its own, so Ctrl-C may reach only the child."""
    if code == INTERRUPTED:
        raise KeyboardInterrupt


def _code(returncode: int) -> int:
    """A command ended by a signal gets the number a shell would give it."""
    return returncode if returncode >= 0 else 128 - returncode


# --- one installer at a time ---

def hold_lock(home: Path) -> None:
    """Locks the home folder until this process ends, also across os.execv. Child commands do not get
    the descriptor: subprocess closes it."""
    try:
        if _is_open_on(LOCK_FD, home):  # inherited: locking it again succeeds
            _lock(LOCK_FD)
            return
        fd = os.open(home, os.O_RDONLY)
        _lock(fd)
        # It survives os.execv only on LOCK_FD, where the next program looks for it. Kept open on
        # another number it would make that program see a second installer, so there it closes.
        if fd == LOCK_FD:
            os.set_inheritable(fd, True)
        elif not _is_open(LOCK_FD):
            os.dup2(fd, LOCK_FD)
            os.close(fd)
    except BlockingIOError:
        raise StepFailed("The installer is already running in another terminal.") from None
    except OSError as error:
        raise StepFailed("The installer could not make sure that it runs only once, so it stopped: "
                         f"{error}.") from error


def _lock(fd: int) -> None:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _is_open(fd: int) -> bool:
    try:
        os.fstat(fd)
    except OSError:
        return False
    return True


def _is_open_on(fd: int, path: Path) -> bool:
    return _is_open(fd) and os.path.samestat(os.fstat(fd), os.stat(path))
