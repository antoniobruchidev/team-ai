#!/usr/bin/env python3
"""What scripts/vm-test.sh does in the machine: it uses the installer as a person would, through a real
terminal, and then checks the machine. Standard library only.

To add a scenario, write a function that takes a Machine and name it in SCENARIOS. Several can follow each
other on one machine, so a scenario installs TeamAI itself only when it is not there.

In a run's folder: <name>.terminal.txt (all that a terminal showed), questions.txt (each question with
what led to it, and the answer), checks.txt, and facts.txt (what the checks looked at)."""
import argparse
import codecs
import hashlib
import json
import os
import pty
import re
import select
import shlex
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
# What the end of the output looks like while a program waits for an answer.
QUESTION = re.compile(r"(\[y/N\]|\[Y/n\]|Choose \[\d+\]:|[Pp]assword[^\n]*:|\(yes/no[^\n]*\)\?|"
                      r"press Enter[^\n]*[.:]|\?|:) ?$")
SURE = re.compile(r"(\[y/N\]|\[Y/n\]|Choose \[\d+\]:|\[sudo[^\n]*[Pp]assword[^\n]*:) ?$")
SETTLE_S = 5.0  # a line that only may be a question is one when nothing follows it for this long
SIGN_IN = "http://127.0.0.1:7440/"
HOME = "/home/tester"
OPERATOR = "harness-operator"
WORK = "/var/lib/harness/operator"  # where it keeps its notes; the files are shared with the person
OLD, NEWER, BROKEN = "0.4.0", "0.4.1", "0.4.2"  # as scripts/vm-test.sh makes them
GONE = -999  # the code of a program whose computer lost its power


class Unexpected(Exception):
    """The terminal did something that the scenario has no answer to."""

    def __init__(self, problem: str, asked: list["Asked"]):
        super().__init__(problem)
        self.asked = asked  # and answered, before it


@dataclass(frozen=True)
class Answer:
    question: str  # a pattern, searched in what was shown since the last answer
    reply: str
    secret: bool = False
    limit: int = 20  # asked more often than this, the answer is not being accepted


@dataclass
class Asked:
    text: str  # what was shown since the answer before, with the question at the end
    reply: str


@dataclass(frozen=True)
class Stop:
    """What happens to a program at work, once."""
    when: Callable[[str], bool]  # from what was shown since the last answer
    act: Callable[[Callable[[bytes], object]], int | None]  # it can type; GONE when nothing is left to wait for


@dataclass
class Finished:
    code: int
    text: str  # without escape sequences
    asked: list[Asked] = field(default_factory=list)


def use_terminal(command: list[str], answers: list[Answer], raw_log: Path | None = None, *,
                 stop: Stop | None = None, silence_s: float = 1800, limit_s: float = 7200) -> Finished:
    """Runs a command in a terminal of its own and answers by the text of each question. The first
    pattern that matches counts. A question without an answer ends the command and raises Unexpected."""
    pid, terminal = pty.fork()
    if pid == 0:
        try:
            signal.signal(signal.SIGHUP, signal.SIG_DFL)  # ignored under nohup, and that is inherited
            os.execvp(command[0], command)
        finally:
            os._exit(127)
    decode = codecs.getincrementaldecoder("utf-8")("replace").decode
    shown, start, asked, used = "", 0, [], {}
    began = heard = time.monotonic()
    log = raw_log.open("wb") if raw_log else None
    ended = False
    try:
        while True:
            ready, _, _ = select.select([terminal], [], [], 0.2)
            now = time.monotonic()
            if stop and stop.when(shown[start:]):
                act, stop = stop.act, None
                if act(lambda keys: os.write(terminal, keys)) == GONE:
                    return Finished(GONE, _plain(shown), asked)
            if ready:
                try:
                    data = os.read(terminal, 65536)
                except OSError:  # Linux says so when the other side has closed
                    data = b""
                if not data:
                    ended = True
                    return Finished(_code(pid), _plain(shown), asked)
                if log:
                    log.write(data)
                    log.flush()
                shown, heard = shown + decode(data), now
                continue
            new = _plain(shown[start:])
            if SURE.search(new) or (QUESTION.search(new) and now - heard > SETTLE_S):
                # One that may be given only so often makes room for the next that fits.
                fitting = [a for a in answers if re.search(a.question, new)]
                answer = next((a for a in fitting if used.get(a, 0) < a.limit), fitting[0] if fitting else None)
                if answer is None:
                    if SURE.search(new) or now - heard > 60:  # a program may print "...:" and then work
                        raise Unexpected(f"no answer to this question:\n{new}", asked)
                    continue
                used[answer] = used.get(answer, 0) + 1
                if used[answer] > answer.limit:
                    raise Unexpected(f"asked {used[answer]} times:\n{new}", asked)
                asked.append(Asked(new.strip(), "(the password)" if answer.secret else answer.reply or "(Enter)"))
                start, heard = len(shown), now
                os.write(terminal, answer.reply.encode() + b"\r")
            elif now - heard > silence_s or now - began > limit_s:
                raise Unexpected(f"no end after {now - began:.0f} s. The last lines:\n{new[-2000:]}", asked)
    finally:
        if log:
            log.close()
        if not ended:
            _end(pid, terminal)
        os.close(terminal)


def _end(pid: int, terminal: int) -> None:
    """Hangs up, as a closed terminal does, and kills a program that takes no notice. Reads on meanwhile: on a Mac a
    program cannot end while its terminal holds something that nobody has read."""
    for number, seconds in ((signal.SIGHUP, SETTLE_S), (signal.SIGKILL, 60.0)):
        os.kill(pid, number)
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if os.waitpid(pid, os.WNOHANG)[0]:
                return
            if select.select([terminal], [], [], 0.05)[0]:
                try:
                    if os.read(terminal, 65536):
                        continue
                except OSError:  # the other side has closed
                    pass
                time.sleep(0.05)


def _code(pid: int) -> int:
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])


def _plain(text: str) -> str:
    """As a person sees it: without colours, and with only the last state of a progress bar."""
    text = ESCAPES.sub("", text).replace("\r\n", "\n")
    return "\n".join(line.rstrip("\r").rsplit("\r", 1)[-1] for line in text.split("\n"))


class Machine:
    put_aside: frozenset[str] = frozenset()  # by an upgrade that was undone before: an uninstall names and keeps it
    backups: frozenset[str] = frozenset()  # made by upgrades before: each one, with what is in it

    def __init__(self, image: str, run: Path, port: int, url: str):
        self.image, self.run, self.url = image, run, url
        options = (run / "ssh_options").read_text().splitlines()
        self._ssh = ["ssh", "-F", "none", *options, "-p", str(port)]
        self.password = (run / "password").read_text().strip()
        self.failed = 0
        self.command = f"curl -fsSL {url} | bash"

    # --- in the machine ---

    def root(self, script: str, *, check: bool = True, timeout: float = 120) -> str:
        """For looking, without using up tester's sudo. The script goes on standard input."""
        done = subprocess.run([*self._ssh, "-o", "BatchMode=yes", "root@127.0.0.1", "bash -s"], input=script,
                              capture_output=True, text=True, timeout=timeout)
        if check and done.returncode:
            raise RuntimeError(f"exit {done.returncode} from:\n{script}\n{done.stdout}{done.stderr}")
        return done.stdout.strip()

    def terminal(self, name: str, command: str, answers: list[Answer], stop: Stop | None = None,
                 user: str = "tester", silence_s: float = 1800) -> Finished:
        """The command as tester types it: in a login shell, on a terminal. It fails when any part of a pipe
        does: `curl | bash` would end well without a download."""
        self.note(f"$ {command}")
        password = Answer(r"\[sudo[^\n]*[Pp]assword[^\n]*: ?$", self.password, secret=True, limit=5)
        try:
            finished = use_terminal([*self._ssh, "-tt", f"{user}@127.0.0.1", f"exec bash -lic {shlex.quote(f'set -o pipefail; {command}')}"],
                                    [password, *answers], self.run / f"{name}.terminal.txt", stop=stop,
                                    silence_s=silence_s)
        except Unexpected as problem:
            self._keep_questions(name, command, "stopped by the test", problem.asked)
            raise
        self._keep_questions(name, command, f"ended with {finished.code}", finished.asked)
        return finished

    def _keep_questions(self, name: str, command: str, end: str, asked: list[Asked]) -> None:
        with (self.run / "questions.txt").open("a") as file:
            file.write(f"##### {name}: {command}\n##### {end}, {len(asked)} questions answered\n\n")
            for number, one in enumerate(asked, 1):
                file.write(f"--- {name} {number}\n{one.text}\n>>> {one.reply}\n\n")

    def reboot(self, probe: str) -> str:
        """Restarts the machine and returns what the shell text `probe` prints in it, run by the system at
        boot. It comes over the serial line, so that nobody has logged in by then."""
        serial = self.run / "serial.log"
        before = serial.stat().st_size
        self.root(f"""cat >/root/probe.sh <<'PROBE'
{probe}
PROBE
cat >/etc/systemd/system/vm-test-probe.service <<'UNIT'
[Unit]
After=multi-user.target
[Service]
ExecStart=/bin/bash -c 'text="$(bash /root/probe.sh 2>&1)"; printf "\\nPROBE<%%s>PROBE\\n" "$text" >/dev/ttyS0'
[Install]
WantedBy=default.target graphical.target
UNIT
systemctl enable -q vm-test-probe
systemd-run -q --on-active=1 systemctl reboot""")
        end = time.monotonic() + 420
        while time.monotonic() < end:
            time.sleep(2)
            with serial.open("rb") as file:
                file.seek(before)
                found = re.search(r"PROBE<(.*?)>PROBE", file.read().decode(errors="replace"), re.DOTALL)
            if found:
                return found[1].replace("\r", "").strip()
        raise RuntimeError("the machine did not say anything within 7 minutes of its restart")

    # --- its power, its network and the site ---

    def wait_until_up(self) -> None:
        for _ in range(120):
            try:
                self.root("systemctl is-system-running --wait >/dev/null; true", timeout=60)
                return
            except (RuntimeError, subprocess.TimeoutExpired):
                time.sleep(2)
        raise RuntimeError("the machine does not answer after its start")

    def _wait_until_off(self) -> None:
        end = time.monotonic() + 180
        while not (self.run / "off").exists():
            if time.monotonic() > end:
                raise RuntimeError("the machine did not stop")
            time.sleep(0.05)

    def cut_power(self) -> int:
        """Kills it: what it had not written to its disk is lost."""
        (self.run / "cut").touch()
        self._wait_until_off()
        return GONE

    def switch_on(self) -> None:
        (self.run / "on").touch()
        while (self.run / "off").exists():
            time.sleep(0.05)
        self.wait_until_up()

    def _switch_off(self) -> None:
        self.root("systemd-run -q --on-active=1 systemctl poweroff")
        self._wait_until_off()

    def _disk(self, action: str, name: str) -> None:
        subprocess.run(["qemu-img", "snapshot", action, name, str(self.run / "disk.qcow2")], check=True)

    def remember(self, name: str) -> None:
        """So that go_back can bring the machine back to how it is now."""
        self._switch_off()
        subprocess.run(["qemu-img", "snapshot", "-d", name, str(self.run / "disk.qcow2")], capture_output=True)
        self._disk("-c", name)  # two of one name can be there, and going back takes the older
        self.switch_on()

    def go_back(self, name: str) -> None:
        self.note(f"... back to: {name}")
        self.cut_power()
        self._disk("-a", name)
        self.switch_on()
        self.root(f"[ ! -e /opt/teamai/app ] || for i in $(seq 40); do curl -fs -m 3 {SIGN_IN}healthz && break; sleep 2; done")

    def when(self, condition: str, act: Callable[[Callable[[bytes], object]], int | None], *, hold: bool = False) -> Stop:
        """For a program in the terminal: as soon as the condition, in Python with the names of WATCH, is true in
        the machine. With `hold`, the installer and what it started stand still from then on."""
        watcher = subprocess.Popen([*self._ssh, "-o", "BatchMode=yes", "root@127.0.0.1", "python3 -"], text=True,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        watcher.stdin.write((LOOK + WATCH).replace("CONDITION", condition).replace("HOLD", str(hold)))
        watcher.stdin.close()

        def seen(_: str) -> bool:
            if watcher.poll() is None:
                return False
            said = watcher.stdout.read()
            if watcher.returncode or "seen" not in said:
                raise RuntimeError(f"waiting for {condition} failed: {said}")
            self.fact(f"when {condition}", said)
            return True
        return Stop(seen, act)

    def cut_power_when(self, condition: str) -> Stop:
        return self.when(condition, lambda _: self.cut_power(), hold=True)

    def network(self, on: bool) -> None:
        """Without it, everything but this driver's own connection goes nowhere."""
        self.root("nft delete table inet vm_test_cable" if on else """nft -f - <<'RULES'
table inet vm_test_cable {
  chain out {
    type filter hook output priority -10; policy drop;
    oifname "lo" accept
    ip daddr 10.0.2.2 tcp sport 22 accept
  }
}
RULES""")

    def publish(self, version: str) -> None:
        """The same command installs this version from now on."""
        self.root(f"cp /srv/release/served/v{version}/teamai.sh /srv/release/served/teamai.sh")

    def published(self) -> str:
        return self.root("sed -n 's/^VERSION=\"\\(.*\\)\"/\\1/p' /srv/release/served/teamai.sh")

    def api(self, method: str, path: str, body: dict | None = None):
        """TeamAI's answer to its owner."""
        data = f"-d {shlex.quote(json.dumps(body))}" if body is not None else ""
        shown = self.root(f'curl -sS --fail-with-body -m 60 -X {method} -H "Content-Type: application/json" {data} '
                          f'-H "Authorization: Bearer $(cat {HOME}/.config/harness/owner_token)" {SIGN_IN}api/{path}')
        return json.loads(shown) if shown else None

    # --- the results ---

    def note(self, text: str) -> None:
        print(text, flush=True)

    def fact(self, title: str, text: str) -> str:
        with (self.run / "facts.txt").open("a") as file:
            file.write(f"##### {title}\n{text}\n\n")
        return text

    def check(self, what: str, good: bool, detail: str = "") -> bool:
        self.failed += not good
        line = f"{'ok  ' if good else 'FAIL'}  {what}" + (f": {detail}" if detail else "")
        self.note(line)
        with (self.run / "checks.txt").open("a") as file:
            file.write(line + "\n")
        return good


# Runs in the machine. The names are for the conditions.
LOOK = """\
import json, os, time
from pathlib import Path

ROOT = Path("/opt/teamai")
DATA = Path("/home/tester/.local/share/teamai")
BACKUPS = Path("/home/tester/.local/share/teamai-backups")

def processes():
    for folder in Path("/proc").glob("[0-9]*"):
        try:
            yield int(folder.name), (folder / "cmdline").read_bytes().replace(b"\\0", b" ").decode(errors="replace")
        except OSError:
            pass

def running(text):
    return any(text in line and "vm-test" not in line for _, line in processes())

def phase():
    try:
        return json.loads((ROOT / "upgrade.json").read_text())["phase"]
    except (OSError, ValueError, KeyError):
        return ""

def listed(file, name):
    return any(line.startswith(name + ":") for line in open("/etc/" + file))

def names_in(*pattern):
    # How many there are, in the first folder that fits.
    try:
        return len(os.listdir(next(iter(Path("/").glob("/".join(pattern).lstrip("/"))))))
    except (OSError, StopIteration):
        return 0
"""
WATCH = """
end = time.monotonic() + 1800
while not (CONDITION):
    if time.monotonic() > end:
        raise SystemExit("it never came")
    time.sleep(0.0005)
if HOLD:
    for session in Path("/sys/fs/cgroup/user.slice").glob("user-*.slice/session-*.scope"):
        if session.parent.name != "user-0.slice":
            (session / "cgroup.freeze").write_text("1")
            for _ in range(5000):
                if "frozen 1" in (session / "cgroup.events").read_text():
                    break
                time.sleep(0.001)
    os.sync()  # so that this state is the one that the machine finds again, and not one from seconds before
print("seen, with the phase", phase() or "(none)", "and in /opt/teamai", *sorted(os.listdir(ROOT)) if ROOT.exists() else "")
"""


def is_so(m: Machine, condition: str, when: str) -> bool:
    """Whether the state that a power cut was meant to leave is there after the start. If it is not, the rest
    would test something else."""
    shown = m.root(f"python3 - <<'PY'\n{LOOK}\nprint(bool({condition}))\nPY", check=False)
    return m.check(f"the machine is in the state that the cut was meant to leave, {when}", shown == "True", "" if shown == "True"
                   else f"{condition}: {shown}")


# --- scenarios ---

FETCH = """\
import asyncio, sys
sys.path.insert(0, "/opt/teamai/app/backend")
from app.config import get_settings
from app.sandbox.core import Limits
from app.sandbox.systemd import SystemdSandbox

CODE = "import urllib.request as u; print('status', u.urlopen('https://pypi.org/simple/pip/', timeout=30).status)"

async def main():
    sandbox = await SystemdSandbox.start(get_settings())
    run = await sandbox.spawn([sys.executable, "-c", CODE], python=sys.executable, limits=Limits(), network=True,
                              mounts=[], timeout_s=60)
    out, err = await run.proc.communicate()
    print(((err or b"") + out).decode())

asyncio.run(main())
"""

CAPS = """\
import asyncio, os, shutil, sys
sys.path.insert(0, "/opt/teamai/app/backend")
from app.config import get_settings
from app.sandbox.core import Limits
from app.sandbox.systemd import SystemdSandbox

def tool(n):
    return shutil.which(n) or next((p for p in ("/usr/sbin/" + n, "/sbin/" + n) if os.path.exists(p)), n)

LINES = [
    "import subprocess",
    "caps = open('/proc/self/status').read().split('CapEff:')[1].split()[0]",
    "print('CapEff', caps)",
    "pairs = [('flush', [NFT, 'flush', 'ruleset']), ('unshare', [UNS, '-Ur', NFT, 'flush', 'ruleset'])]",
    "for tag, cmd in pairs:",
    "    try:",
    "        r = subprocess.run(cmd, capture_output=True, timeout=10)",
    "        print(tag, 'ok' if r.returncode == 0 else 'fail')",
    "    except Exception:",
    "        print(tag, 'error')",
]
CODE = "NFT = %r" % tool("nft") + chr(10) + "UNS = %r" % tool("unshare") + chr(10) + chr(10).join(LINES)

async def main():
    sandbox = await SystemdSandbox.start(get_settings())
    run = await sandbox.spawn([sys.executable, "-I", "-c", CODE], python=sys.executable, limits=Limits(),
                              network=True, mounts=[], timeout_s=60)
    out, err = await run.proc.communicate()
    print(((err or b"") + out).decode())

asyncio.run(main())
"""

YES_TO_SUDO = [Answer(r"Run them\? \[y/N\] ?$", "y"), Answer(r"Run it\? \[y/N\] ?$", "y")]
PLAIN = [*YES_TO_SUDO,
         Answer(r"Which one do you want to connect\?[\s\S]*Choose \[\d+\]: ?$", "later", limit=1),
         Answer(r"Will you use TeamAI from a phone\? \[y/N\] ?$", "n", limit=1),
         # Only to see what comes after it: a sandbox that does not work fails the checks.
         Answer(r"Go on without it\? \[y/N\] ?$", "y", limit=1)]


# Claude Code's place is taken by this, because a real sign-in needs an account.
STAND_IN = """\
#!/bin/bash
case "$1 $2" in
  "--version ") echo "9.9.9 (stand-in for Claude Code)" ;;
  "auth login") umask 077; mkdir -p ~/.claude; echo '{"stand-in": "sign-in-of-the-stand-in"}' >~/.claude/.credentials.json; echo "Signed in." ;;
  "auth status") if [ -f ~/.claude/.credentials.json ]; then echo '{"loggedIn": true}'; else echo '{"loggedIn": false}'; exit 1; fi ;;
  "stay "*) while :; do sleep 1; done ;;
  *) echo "the stand-in does not know: $*" >&2; exit 1 ;;
esac
"""
ALLOW = Answer(r"Allow these commands\? \[y/N\] ?$", "y")
WITH_CLAUDE = [*YES_TO_SUDO, ALLOW,
               Answer(r"Which one do you want to connect\?[\s\S]*Choose \[\d+\]: ?$", "claude", limit=1),
               Answer(r"May the super-operator read[^\n]*\[Y/n\] ?$", "", limit=1),
               Answer(r"Will you use TeamAI from a phone\? \[y/N\] ?$", "n", limit=1)]
GO_BACK = Answer(r"Go back to TeamAI [\d.]+\? \[y/N\] ?$", "y", limit=1)
UPGRADE = [Answer(r"Upgrade it to [\d.]+\? \[y/N\] ?$", "y", limit=1), GO_BACK, *YES_TO_SUDO, ALLOW]
KEEP = [Answer(r"Remove TeamAI from this computer\? \[y/N\] ?$", "y", limit=1),
        Answer(r"type delete\. To keep it, press Enter: ?$", "", limit=1), ALLOW]
FINISH = [Answer(r"Finish the uninstall\? \[y/N\] ?$", "y", limit=1), *KEEP]
DELETE = [KEEP[0], Answer(KEEP[1].question, "delete", limit=1), ALLOW]


def install(m: Machine) -> None:
    """The command on a clean machine, with no subscription and no phone; a restart; the command again."""
    began = time.monotonic()
    done = m.terminal("1-install", m.command, PLAIN)
    m.check("the install ends well", done.code == 0, f"exit {done.code}, {time.monotonic() - began:.0f} s")
    if done.code:
        m.note(done.text[-3000:])
        return  # there is nothing to look at
    m.fact("sudo commands shown", "\n".join(line for one in done.asked for line in one.text.split("\n")
                                              if line.lstrip().startswith("sudo ")))
    look_at_teamai(m)
    look_at_capabilities(m)
    look_at_files(m)
    look_at_apparmor(m)
    look_for_secrets(m, done.text)
    m.check("the install ends at the example, on this computer's own address", bool(re.search(
        r"http://127\.0\.0\.1:7440/login\?token=\S+&workflow=example-loop\s", done.text)))

    look_at_restart(m, m.reboot(BOOT_PROBE))
    time.sleep(5)
    sandbox_works(m, "after the restart")
    run_again(m)


BOOT_PROBE = f"""for i in $(seq 150); do
  answer="$(curl -fsS -m 3 {SIGN_IN}healthz 2>&1)" && break
  sleep 2
done
echo "healthz: $answer"
echo "up: $(cut -d' ' -f1 /proc/uptime) s"
sessions="$(loginctl list-sessions --no-legend 2>&1)" || {{ echo "logged in: not known, $sessions"; exit; }}
echo "logged in: $(grep -v manager <<<"$sessions" | grep -c .)" """


def look_at_restart(m: Machine, booted: str) -> None:
    m.fact("after the restart, before anybody logs in", booted)
    m.check("after a restart, /healthz answers with nobody logged in",
            'healthz: {"ok":true}' in booted and "logged in: 0" in booted, booted.replace("\n", ", "))


def run_again(m: Machine, name: str = "3-again", operator: bool = False) -> None:
    """With an Operator it asks for one thing: to look whether that is signed in."""
    again = m.terminal(name, m.command, [ALLOW] if operator else [])
    other = [one for one in again.asked if not (operator and "These commands only read" in one.text)
             and one.reply != "(the password)"]
    m.check("the same command again asks nothing, and finds TeamAI installed",
            again.code == 0 and not other and "is already installed" in again.text,
            f"exit {again.code}, {len(again.asked)} questions")
    m.fact("the same command again", again.text)
    healthy(m, "after the same command again")


def look_at_teamai(m: Machine) -> None:
    status = m.terminal("2-status", "teamai status", [])
    m.check("teamai status", status.code == 0 and "Running: yes" in status.text and "Sandbox: works" in status.text,
            " | ".join(status.text.split("\n")))
    healthy(m, "after the install")
    sandbox_works(m, "after the install")
    m.fact("the service", m.root("systemctl --user -M tester@ status teamai --no-pager -n 0 2>&1; "
                                 "ls /var/lib/systemd/linger; ss -ltnp", check=False))


def healthy(m: Machine, when: str) -> None:
    health = m.root(f"curl -sS -m 5 {SIGN_IN}healthz 2>&1", check=False)
    m.check(f"/healthz {when}", health == '{"ok":true}', health)


def sandbox_works(m: Machine, when: str) -> None:
    text = m.fact(f"GET /api/sandbox {when}", m.root(
        f'curl -sS -m 30 -H "Authorization: Bearer $(cat /home/tester/.config/harness/owner_token)" '
        f'{SIGN_IN}api/sandbox 2>&1', check=False))
    try:
        found = json.loads(text)
        good = found["available"] is True and found["network"] is True
    except (ValueError, KeyError, TypeError):
        good = False
    m.check(f"the sandbox works, with its network, {when}", good, text)
    # TeamAI's own look only finds a name in there. This fetches a page, by name, the way a code node does.
    fetched = m.root(f"""cat >/tmp/fetch.py <<'PY'
{FETCH}PY
runuser -u tester -- env -u DBUS_SESSION_BUS_ADDRESS HOME=/home/tester XDG_RUNTIME_DIR=/run/user/1000 \\
  HARNESS_DATA_DIR=/home/tester/.local/share/teamai PATH=/usr/local/bin:/usr/bin:/bin \\
  sh -c 'cd /opt/teamai/app/backend && .venv/bin/python /tmp/fetch.py' 2>&1""", check=False)
    m.fact(f"a fetch from the sandbox {when}", fetched)
    m.check(f"code in the sandbox fetches a web page by its name, {when}", "status 200" in fetched,
            fetched.strip().split("\n")[-1])


def look_at_capabilities(m: Machine) -> None:
    """Code with network must hold no capabilities: with them it could flush the sandbox's own nft block
    or delete a blackhole route. A new user namespace (unshare -Ur) grants caps only over itself."""
    shown = m.root("""cat >/tmp/caps.py <<'PY'
""" + CAPS + """PY
runuser -u tester -- env -u DBUS_SESSION_BUS_ADDRESS HOME=/home/tester XDG_RUNTIME_DIR=/run/user/1000 \\
  HARNESS_DATA_DIR=/home/tester/.local/share/teamai PATH=/usr/local/bin:/usr/bin:/bin \\
  sh -c 'cd /opt/teamai/app/backend && .venv/bin/python /tmp/caps.py' 2>&1""", check=False)
    m.fact("capabilities of a network run", shown)
    m.check("code with network holds no capabilities and cannot flush the block",
            "CapEff 0000000000000000" in shown and "flush ok" not in shown and "unshare ok" not in shown,
            " | ".join(shown.split("\n")[-4:]))


def look_at_files(m: Machine, when: str = "after the install") -> None:
    home = "/home/tester"
    wanted = {  # path: owner and mode
        "/opt/teamai": "tester:root 755", "/opt/teamai/app": "tester:tester 755",
        "/opt/teamai/app/.env": "tester:tester 600", f"{home}/.config/harness": "tester:tester 700",
        f"{home}/.config/harness/owner_token": "tester:tester 600", f"{home}/.local/share/teamai": "tester:tester 700",
        f"{home}/.local/state/teamai": "tester:tester 700", f"{home}/.local/state/teamai/install.log": "tester:tester 600",
        "/usr/local/bin/teamai": "root:root 755"}
    shown = m.root(f"stat -c '%n %U:%G %a' {' '.join(wanted)} 2>&1", check=False)
    found = dict(line.split(" ", 1) for line in shown.split("\n") if " " in line)
    wrong = [f"{path} is {found.get(path, 'missing')}, not {mode}" for path, mode in wanted.items()
             if found.get(path) != mode]
    m.check(f"owners and modes {when}", not wrong, "; ".join(wrong))
    foreign = m.root("find /opt/teamai ! -user tester -print -quit; "
                     "find /opt/teamai ! -type l \\( -perm /002 -o -perm /020 ! -group tester \\) -print -quit")
    m.check(f"the program is tester's, and only tester can write it, {when}", not foreign, foreign)
    secrets_open = m.root(f"find {home}/.config/harness -type f -perm /077")
    m.check(f"every token file is closed {when}", not secrets_open, secrets_open)
    m.fact(f"owners and modes {when}", m.root(
        f"stat -c '%A %U:%G %n' {home} {home}/.config {home}/.local {home}/.local/share /opt/teamai /opt/teamai/app "
        f"/opt/teamai/app/workflows /opt/teamai/app/backend/.venv {home}/.config/systemd/user/teamai.service; "
        f"find {home}/.config/harness {home}/.local/share/teamai {home}/.local/state/teamai -printf '%M %u:%g %p\\n'",
        check=False))
    m.fact("disk", m.root("df -h /; du -sh /opt/teamai"))


def look_at_apparmor(m: Machine) -> None:
    files = m.root("grep -lE '^[^#]*/usr/bin/(bwrap|pasta|passt)' /etc/apparmor.d/* 2>/dev/null", check=False).split()
    loaded = m.root("cat /sys/kernel/security/apparmor/profiles 2>/dev/null | grep -E 'bwrap|pasta|passt'", check=False)
    names = sorted(Path(file).name for file in files)
    m.fact("AppArmor", f"files that name bwrap, pasta or passt: {' '.join(names)}\nloaded:\n{loaded}\n"
                       + m.root("ls /etc/apparmor.d; sysctl kernel.apparmor_restrict_unprivileged_userns 2>&1", check=False))
    ours = "teamai-bwrap" in names
    others = [name for name in names if "bwrap" in name and name != "teamai-bwrap"]
    files_good = {"ubuntu-24.04": ours and not others, "ubuntu-26.04": not ours and bool(others)}.get(m.image, not ours)
    # What the kernel has, by the name of the profile. Debian does not need one for bwrap, but passt brings its own.
    wanted = {"ubuntu-24.04": {"teamai-bwrap", "teamai-pasta"}, "ubuntu-26.04": {"bwrap", "pasta"}}.get(m.image, {"passt"})
    in_kernel = {line.rsplit(" (", 1)[0] for line in loaded.splitlines()}
    m.check("AppArmor profiles for bwrap and pasta", files_good and wanted <= in_kernel,
            f"files: {' '.join(names) or 'none'}; loaded: {', '.join(loaded.splitlines()) or 'none'}")


def look_for_secrets(m: Machine, shown: str) -> None:
    """In the log and the journal. Someone uses the sign-in link first, because that is a request too."""
    link = re.search(r"https?://(?:localhost|127\.0\.0\.1):7440/\S+", shown)
    m.check("the install ends with a sign-in link", bool(link))
    if link:
        code = m.root(f"curl -s -o /dev/null -w '%{{http_code}} %{{redirect_url}}' {shlex.quote(link[0])}", check=False)
        m.check("the sign-in link signs in", code.split(" ")[0] in ("200", "302", "303", "307"), f"status {code}")
        m.fact("where the sign-in link leads", code)
    # One file at a time, with a line end after each: most have none of their own.
    values = set(m.root("find /home/tester/.config/harness -type f ! -name '*.json' -exec cat {} \\; -exec echo \\;",
                        check=False).split())
    of_files = sum(len(value) >= 16 for value in values)
    m.check("the token files hold tokens to look for", of_files > 0, f"{of_files} values")
    if link:
        values |= {link[0], *re.findall(r"=([^&\s]+)", link[0])}
    values = {value for value in values if len(value) >= 16} | {m.password}
    log = m.root("cat /home/tester/.local/state/teamai/install.log", check=False)
    journal = m.root("journalctl --no-pager -o cat; journalctl --no-pager -o verbose _UID=1000", timeout=300)
    (m.run / "install.log").write_text(log + "\n")
    (m.run / "teamai.journal.txt").write_text(m.root("journalctl --no-pager _SYSTEMD_USER_UNIT=teamai.service") + "\n")
    for name, text in (("install.log", log), ("the journal", journal)):
        leaked = sum(value in text for value in values)
        named = re.findall(r"(?:token|pair|unlock|code)=(?!\*\*\*)[\w-]{8,}", text)
        m.check(f"no secret in {name}", len(text) > 500 and not leaked and not named,
                f"{len(text)} characters, looked for {len(values)} values, found {leaked}, and {len(named)} that look like one")


# --- with an Operator, and things of the person ---

def give_stand_in(m: Machine) -> None:
    m.root(f"""install -d -o tester -g tester {HOME}/.local {HOME}/.local/bin
cat >{HOME}/.local/bin/claude <<'SCRIPT'
{STAND_IN}SCRIPT
chown tester: {HOME}/.local/bin/claude; chmod 755 {HOME}/.local/bin/claude""")


def be_installed(m: Machine) -> None:
    """With the Operator, and with something of the person in every place that has to outlive an upgrade."""
    if "yes" not in m.root("[ ! -e /opt/teamai/app ] || echo yes"):
        give_stand_in(m)
        done = m.terminal("0-install", m.command, WITH_CLAUDE)
        if not m.check("TeamAI is installed, with a stand-in for Claude", done.code == 0, f"exit {done.code}"):
            raise RuntimeError(done.text[-3000:])
        no_manual_steps(m, done.text, "in the install")
        (m.run / "setup-command").write_text(setup_command(done.text))
    if "yes" not in m.root(f"[ ! -e {HOME}/.config/seeded ] || echo yes"):
        make_belongings(m)
    m.publish(installed_version(m))  # the same command goes on with this version, until a scenario says otherwise


def setup_command(text: str) -> str:
    found = re.search(r"sudo bash \S*setup-operator-user\.sh[^\n]*", text)
    return found[0].strip() if found else ""


def no_manual_steps(m: Machine, text: str, when: str) -> None:
    """Those that setup-operator-user.sh prints for a person who runs it by hand."""
    shown = re.findall(r"Add to \S*\.env|[Rr]estart the backend|(?:[Ll]og|[Ss]ign) the operator in", text)
    m.check(f"no steps are shown that the installer does itself, {when}", not shown, "; ".join(shown))


RUNS = {"version": 1, "name": "Has a history", "slug": "has-a-history", "nodes": [
    {"id": "goal", "type": "goal", "position": {"x": 0, "y": 0}, "config": {"objective": "x", "criteria": [], "context": ""}},
    {"id": "words", "type": "text", "position": {"x": 0, "y": 200}, "config": {"text": "words of the person"}},
    {"id": "code", "type": "python_code", "position": {"x": 300, "y": 200},
     "config": {"inputs": ["words"], "outputs": ["value"], "code": "value = inputs['words'].upper()"}},
    {"id": "operator", "type": "operator", "position": {"x": 0, "y": 400}, "config": {"inputs": [], "outputs": []}}],
    "edges": [{"id": "e1", "source": "words", "source_port": "text", "target": "code", "target_port": "words",
               "kind": "data", "back": False}]}


def make_history(m: Machine) -> None:
    """A run of a workflow, to its end."""
    m.api("POST", "workflows/import", RUNS)
    run = m.api("POST", "workflows/has-a-history/runs", {})
    end = time.monotonic() + 90
    while (found := m.api("GET", f"runs/{run['id']}"))["run"]["status"] in ("pending", "queued", "running"):
        if time.monotonic() > end:
            break
        time.sleep(1)
    m.fact("the run", json.dumps(found, indent=1))
    m.check("a run was made, with its result", found["run"]["status"] == "completed"
            and "WORDS OF THE PERSON" in json.dumps(found), found["run"]["status"])


def make_belongings(m: Machine) -> None:
    make_history(m)
    m.api("POST", "workflows", {"name": "Made by the person"})
    m.api("PUT", "settings/models/models/anthropic/claude-sonnet-5-5",
          {"input_per_m": 7.77, "output_per_m": 10, "file": "shared"})
    m.api("PUT", "settings/models/models/anthropic/own-model",
          {"input_per_m": 1, "output_per_m": 1, "file": "local", "create": True})
    m.api("PUT", "settings/models/providers/openai/key", {"key": "stored-key-of-the-person"})
    m.api("PUT", "destinations/own", {"url": "https://example.com/hook", "secret": "secret-of-the-person"})
    m.root(f"""set -e; cd /
cat >/srv/seed.sh <<'SCRIPT'
set -e
cd {HOME}
mkdir -p .local/share/harness/tickets .local/share/teamai/own
echo 'a ticket' >.local/share/harness/tickets/own.txt
head -c 300M /dev/urandom >.local/share/teamai/own/large
echo "HARNESS_VOICE_EXPECT_LANGUAGE='fr'" >>/opt/teamai/app/.env
SCRIPT
runuser -u tester bash /srv/seed.sh
cat >/srv/seed-operator.sh <<'SCRIPT'
set -e
cd /var/lib/harness/repos
git init -q demo
cd demo
echo 'text' >file; echo '#!/bin/sh' >run; chmod 755 run; echo 'closed' >closed; chmod 600 closed
ln -s /etc/hostname outside; ln file linked; mkdir -p deep/deeper; echo x >'deep/deeper/name with spaces'
git add . && git commit -qm 'by the Operator'
mkdir -p ~/.claude/projects/-opt-teamai-app
echo '{{"a conversation": 1}}' >~/.claude/projects/-opt-teamai-app/one.jsonl
SCRIPT
runuser -u {OPERATOR} -- env HOME=/var/lib/{OPERATOR} bash /srv/seed-operator.sh
install -d -o tester -g {OPERATOR} -m 2770 /var/lib/harness/operator/own
runuser -u {OPERATOR} -- bash -c 'umask 007; echo "a note of the Operator" >/var/lib/harness/operator/own/notes.md'
runuser -u tester -- bash -c 'umask 027; echo "from the person" >/var/lib/harness/operator/own/person.md'
touch {HOME}/.config/seeded; sync""")


def belongings(m: Machine) -> dict[str, str]:
    """What must stay as it is, by name: the person's files by their contents, and what TeamAI says of the rest."""
    lines = m.root(f"""cd {HOME} && find .local/share/teamai .config/harness .local/share/harness/tickets -type f \
  ! -name 'runs.sqlite*' ! -name .teamai-installer.json ! -path '*/settings-archive*' ! -path '*/operator-archive*' \
  ! -path '*/sandbox/*' -exec sha256sum {{}} +
cd /opt/teamai/app && sha256sum .env config/local-models.yaml""").split("\n")
    found = {name: digest for digest, name in (line.split("  ", 1) for line in lines)}
    found["workflows"] = " ".join(sorted(flow["slug"] for flow in m.api("GET", "workflows")))
    found["prices"] = json.dumps([model["input_per_m"] for model in m.api("GET", "settings/models")["models"]
                                  if model["id"] in ("claude-sonnet-5-5", "own-model")])
    found["destinations"] = json.dumps(m.api("GET", "destinations"))
    found["history"] = " ".join(f"{run['id']} {run['status']} {_digest(m.api('GET', 'runs/' + run['id']))}"
                                for run in m.api("GET", "runs?limit=200"))
    return found


def _digest(thing) -> str:
    return hashlib.sha256(json.dumps(thing, sort_keys=True).encode()).hexdigest()


def compare(m: Machine, what: str, before: dict[str, str], after: dict[str, str]) -> None:
    changed = [f"{name}: {'gone' if name not in after else 'new' if name not in before else 'changed'}"
               for name in sorted({*before, *after}) if before.get(name) != after.get(name)]
    wanted = {"workflows": "made-by-the-person", "prices": "7.77", "history": " completed "}
    empty = [name for name, text in wanted.items() if text not in before[name]]
    m.check(what, not changed and not empty, f"{len(before)} things compared" + "".join(f"; {one}" for one in changed + empty))


def operator_files(m: Machine) -> dict[str, str]:
    """Its repos, conversations and work folders: kind, mode without setgid, owners, the target of a link, contents."""
    shown = m.root(f"""for top in /var/lib/harness/repos /var/lib/{OPERATOR}/.claude/projects {WORK}; do
  find $top -mindepth 1 -printf '%p\\t%y %m %u:%g %l\\n'; echo ---; find $top -type f -exec sha256sum {{}} +; echo ---
done""", timeout=300)
    parts = (shown + "\n").split("---\n")
    digests = {name: digest for digest, name in (line.split("  ", 1) for line in "".join(parts[1::2]).splitlines()
                                                 if "  " in line)}
    found = {}
    for line in "".join(parts[:-1:2]).splitlines():
        name, tab, about = line.partition("\t")
        if not tab:  # the rest of a name with a line end in it
            continue
        kind, mode, rest = about.split(" ", 2)
        found[name] = f"{kind} {int(mode, 8) & 0o777:o} {rest} {digests.get(name, '')}"
    return found


def installed_version(m: Machine) -> str:
    return m.root("sed -n 's/^version = \"\\(.*\\)\"/\\1/p' /opt/teamai/app/backend/pyproject.toml", check=False)


def in_place(m: Machine, version: str, when: str) -> None:
    found = installed_version(m)
    left = m.root("ls -A /opt/teamai | grep -vx -e app || true")
    m.check(f"TeamAI {version} is in /opt/teamai/app, and nothing of an upgrade is left, {when}",
            found == version and not left, f"{found}; beside it: {left or 'nothing'}")
    healthy(m, when)
    look_at_files(m, when)


ASKED_BEFORE = r"Which one do you want to connect|super-operator read|from a phone|Run them\?"


def upgrade_fails(m: Machine) -> None:
    """To a release that changes what is stored and then does not start."""
    be_installed(m)
    m.publish(BROKEN)
    before, files = belongings(m), operator_files(m)
    done = m.terminal("upgrade-fails", m.command, UPGRADE)
    m.fact("the upgrade that fails", done.text)
    m.check("the upgrade says that it did not work, why, and that the old version runs", done.code == 1
            and f"The upgrade to TeamAI {BROKEN} did not work" in done.text and "this release does not start" in done.text
            and f"TeamAI {OLD} runs again" in done.text, f"exit {done.code}")
    end = done.text[done.text.rfind(f"TeamAI {OLD} runs again"):]
    m.check("it names the log and says to wait for a newer release, and not to run the same command again",
            "install.log" in end and "wait for a newer release" in end and "run the same command again" not in end, end.strip())
    in_place(m, OLD, "after the upgrade that failed")
    compare(m, "everything is as before the upgrade that failed", before, belongings(m))
    compare_operator(m, "after the upgrade that failed", files)
    sandbox_works(m, "after the upgrade that failed")
    declined = m.terminal("upgrade-declined", m.command, [Answer(UPGRADE[0].question, "n")])
    m.check("a no to the upgrade leaves the old version", declined.code == 0 and "stays as it is" in declined.text)
    m.publish(OLD)


def compare_operator(m: Machine, when: str, before: dict[str, str], wanted: int = 10, *, archived: bool = False) -> None:
    """From an archive, the files in the work folders come back as the person's, open to the Operator's group: those
    folders are the person's, and what was the Operator's there belongs to a user that is gone."""
    after = {name: about for name, about in operator_files(m).items() if "since-" not in name}
    if archived:
        before = {name: about.replace(f" {OPERATOR}:", " tester:", 1) if name.startswith(f"{WORK}/") else about
                  for name, about in before.items()}
    changed = [f"{name}: {before.get(name)} -> {after.get(name)}" for name in sorted({*before, *after})
               if before.get(name) != after.get(name)]
    m.check(f"the Operator's repos, conversations, notes and memory are the same {when}", not changed and len(before) >= wanted,
            "; ".join([f"{len(before)} compared", *changed[:5]]))


def upgrade(m: Machine) -> None:
    be_installed(m)
    m.publish(NEWER)
    before, files = belongings(m), operator_files(m)
    unit = m.root(f"cat {HOME}/.config/systemd/user/teamai.service /usr/local/bin/teamai")
    done = m.terminal("upgrade", m.command, UPGRADE)
    m.fact("the upgrade", done.text)
    m.check("the upgrade ends well", done.code == 0 and f"upgraded from {OLD} to {NEWER}" in done.text, f"exit {done.code}")
    again = [one.text.split("\n")[-1] for one in done.asked if re.search(ASKED_BEFORE, one.text)]
    m.check("the upgrade asks nothing that was answered before", not again, "; ".join(again) or
            " | ".join(one.text.split("\n")[-1][-60:] for one in done.asked))
    in_place(m, NEWER, "after the upgrade")
    no_manual_steps(m, done.text, "in the upgrade")
    had = (m.run / "setup-command")
    if had.exists():
        same = setup_command(done.text)
        m.check("the Operator's setup runs with the same choices as in the install", bool(same)
                and set(same.split()) == set(had.read_text().split()), same)
    m.check("the program of the old version is gone", not m.root("ls -d /opt/teamai/app.previous 2>/dev/null", check=False))
    m.check("the service and the command are the same", unit == m.root(
        f"cat {HOME}/.config/systemd/user/teamai.service /usr/local/bin/teamai"))
    compare(m, "data, tokens and settings are the same after the upgrade", before, belongings(m))
    compare_operator(m, "after the upgrade", files)
    models = {model["id"]: model["input_per_m"] for model in m.api("GET", "settings/models")["models"]}
    m.check("the new release's model and price are there, beside the person's",
            models.get("new-in-this-release") == 1 and models.get("claude-opus-5-5") == 4.44, str(models)[:300])
    m.check("the Operator's user is set up again, because the script changed",
            "scratch: the setup script of the newer release" in done.text)
    backups = m.root(f"stat -c '%a %U %n' {HOME}/.local/share/teamai-backups {HOME}/.local/share/teamai-backups/*")
    m.check("the backup is there, for tester only", backups.count("700 tester") >= 2, backups.replace("\n", "; "))
    sandbox_works(m, "after the upgrade")
    run_again(m, "upgrade-again", operator=True)


def resume(m: Machine) -> None:
    """The network goes in the middle of the download: once the person stops it, once it fails by itself."""
    give_stand_in(m)
    working = "running('-m pip install --isolated')"

    def cable_out(type_: Callable[[bytes], object] | None) -> None:
        time.sleep(1)
        m.network(False)
        if type_:
            time.sleep(10)
            type_(b"\x03")

    for name, act in (("resume-1-stopped", cable_out), ("resume-2-failed", lambda _: cable_out(None))):
        done = m.terminal(name, m.command, WITH_CLAUDE, stop=m.when(working, act))
        m.network(True)
        end = done.text.strip()[-600:]
        m.check(f"without a network the install stops and says how to go on ({name})", done.code not in (0, GONE)
                and "run the same command again" in end and ("Stopped." if name.endswith("stopped") else "internet connection") in end,
                f"exit {done.code}: {end.splitlines()[-3:]}")
        time.sleep(1)
        left = m.root("pgrep -u tester -af 'pip|app.installer|teamai.sh|venv' || true")
        m.check(f"nothing goes on in the background ({name})", not left, left)
    done = m.terminal("resume-3-ends", m.command, WITH_CLAUDE)
    m.check("the same command then ends well", done.code == 0, f"exit {done.code}, {len(done.asked)} questions")
    if done.code:
        raise RuntimeError(done.text[-3000:])
    m.check("the packages are not asked for again", not any("Run them?" in one.text for one in done.asked))
    in_place(m, OLD, "after the stops")
    look_at_teamai(m)
    look_at_files(m)


# --- uninstalling ---

def work_as_operator(m: Machine) -> None:
    """A process of the Operator, started as TeamAI does it, and a crontab where there is cron."""
    m.root(f"""cat >/etc/systemd/system/vm-test-live.service <<'UNIT'
[Service]
User=tester
ExecStart=/usr/bin/sudo -n -H -u {OPERATOR} /var/lib/{OPERATOR}/.local/bin/claude stay
UNIT
systemctl daemon-reload; systemctl start vm-test-live
if command -v crontab >/dev/null; then echo '* * * * * sleep 50' | crontab -u {OPERATOR} -; fi; sleep 2""")
    live = m.root(f"pgrep -u {OPERATOR} -a; ls /var/spool/cron/crontabs 2>/dev/null", check=False)
    m.check("before the uninstall, the Operator is at work", "claude stay" in live, live.replace("\n", "; "))


def everything_named_teamai(m: Machine) -> str:
    return m.root("""find / -xdev \\( -path /proc -o -path /sys -o -path /srv/release -o -path /tmp -o -path /root -o -path '/usr/share/perl*' -o -path /usr/src \\) -prune \\
  -o \\( -iname '*teamai*' -o -iname '*harness*' \\) -print -prune 2>/dev/null | sort""", check=False)


KEPT = {f"{HOME}/{name}" for name in (".local/share/teamai", ".config/harness", ".local/share/harness", ".local/state/teamai")}
BACKUPS = f"{HOME}/.local/share/teamai-backups"  # there once an upgrade made one


def backups(m: Machine) -> frozenset[str]:
    """The name of each backup, and a sum over the names and sizes of all that is in it."""
    return frozenset(filter(None, m.root(f"""cd {BACKUPS} 2>/dev/null && find . -mindepth 1 -maxdepth 1 | sort | while IFS= read -r one; do
  echo "$one $(find "$one" -printf '%p %y %s\\n' | sort | sha256sum | cut -c1-16)"; done""", check=False).split("\n")))


def look_if_clean(m: Machine, when: str, kept: set[str], may: frozenset[str] | set[str] = frozenset({BACKUPS})) -> None:
    left = {name for name in everything_named_teamai(m).split("\n") if name}
    kept = kept | m.put_aside if kept else kept
    m.check(f"only what the uninstaller names is left {when}", left <= kept | may, "; ".join(sorted(left)) or "nothing")
    m.check(f"what it promised is kept {when}", kept <= left, "missing: " + ("; ".join(sorted(kept - left)) or "nothing"))
    if kept:
        gone = m.backups - backups(m)
        m.check(f"every backup is kept as it was {when}", not gone,
                "missing or changed: " + "; ".join(sorted(gone)) if gone else f"{len(m.backups)} there before")
    m.fact(f"left {when}", "\n".join(sorted(left)))
    shown = m.root(f"""grep -h {OPERATOR} /etc/passwd /etc/group /etc/shadow /etc/gshadow /etc/subuid /etc/subgid
ls /etc/sudoers.d /var/spool/cron/crontabs 2>/dev/null | grep -i harness
grep -i teamai /sys/kernel/security/apparmor/profiles
ps -eo user:20,args | grep -E '/opt/teamai|^{OPERATOR}' | grep -v grep
ss -ltnH 'sport = :7440'
systemctl --user -M tester@ list-units --all --no-legend --plain 'teamai*' | grep -v '^teamai[a-z-]*[.]slice '
find / -xdev \\( -nouser -o -nogroup \\) -not -path '/proc/*' -not -path '/var/lib/harness*.kept-*' -print 2>/dev/null | head""", check=False)
    m.check(f"no user, group, rule, profile, process, service or ownerless file is left {when}", not shown, shown)


def uninstall(m: Machine) -> None:
    """Keeping the data; then the same command again, over it."""
    be_installed(m)
    look_what_has_to_stay(m)
    before, files = belongings(m), operator_files(m)
    work_as_operator(m)
    fail_in_sandbox(m)
    done = m.terminal("uninstall", "teamai uninstall", KEEP)
    m.fact("the uninstall", done.text)
    m.check("the uninstall ends well", done.code == 0 and "TeamAI is removed. Your data is still here" in done.text,
            f"exit {done.code}: {done.text.strip()[-300:] if done.code else ''}")
    look_if_clean(m, "after the uninstall", KEPT)
    look_at_archive(m)
    be_back(m, before, files, "after the uninstall")


def fail_in_sandbox(m: Machine) -> None:
    """A run of the sandbox that failed, which systemd keeps loaded: under the name that the sandbox gives them."""
    m.root("""runuser -u tester -- env -u DBUS_SESSION_BUS_ADDRESS XDG_RUNTIME_DIR=/run/user/1000 \\
  systemd-run --user --quiet --unit teamai-sbx-vm-test.service false; sleep 1""", check=False)
    shown = m.root("systemctl --user -M tester@ list-units --all --no-legend --plain 'teamai-sbx*'", check=False)
    m.check("before the uninstall, a failed run of the sandbox is loaded", "failed" in shown, shown)


def look_at_archive(m: Machine) -> None:
    folder = f"{HOME}/.local/share/teamai/operator-archive"
    modes = m.root(f"stat -c '%a %U:%G %n' {folder} {folder}/*", check=False)
    inside = m.root(f"for file in {folder}/*.tar; do tar -tvf $file; done | grep -v repos/large", check=False)
    m.fact("the archive of the Operator's files", f"{modes}\n{inside}")
    m.check("the archive is tester's alone, with the repos and conversations and without the sign-in",
            f"700 tester:tester {folder}" in modes and "600 tester:tester" in modes and "repos/demo/run" in inside
            and "one.jsonl" in inside and "credentials" not in inside, modes.replace("\n", "; "))


def be_back(m: Machine, before: dict[str, str], files: dict[str, str], when: str, *, archived: bool = True) -> None:
    """The same command over the kept data, and the Operator connected again. Not `archived`: its user was never
    removed, so its files are still its own."""
    done = m.terminal("reinstall", m.command, WITH_CLAUDE)
    m.fact("the install over the kept data", done.text)
    m.check(f"the install over the kept data ends well, {when}", done.code == 0, f"exit {done.code}")
    if done.code:
        raise RuntimeError(done.text[-3000:])
    in_place(m, m.published(), f"with the kept data, {when}")
    no_manual_steps(m, done.text, f"in the install over the kept data, {when}")
    compare(m, f"data, tokens and settings are back, {when}", before, belongings(m))
    compare_operator(m, f"with the new user, {when}", files, archived=archived)
    look_at_work_folders(m, "tester" if archived else OPERATOR)
    sandbox_works(m, f"with the kept data, {when}")


def look_at_work_folders(m: Machine, owner: str = "tester") -> None:
    folder = f"{WORK}/own"
    shown = m.root(f"stat -c '%a %U:%G %n' /var/lib/harness/operator {folder} {folder}/*; cat {folder}/*", check=False)
    tried = m.root(f"""runuser -u {OPERATOR} -- bash -c 'echo more >>{folder}/notes.md; echo new >{folder}/new && rm {folder}/new' && echo writes
runuser -u tester -- cat {folder}/notes.md >/dev/null && echo reads
runuser -u {OPERATOR} -- cat {HOME}/.config/harness/owner_token 2>/dev/null && echo OPEN
runuser -u tester -- cat /var/lib/{OPERATOR}/.claude/.credentials.json 2>/dev/null && echo OPEN""", check=False)
    m.fact("the Operator's work folders", f"{shown}\n{tried}")
    m.check("the work folders are back: the Operator writes its notes and the person reads them",
            "a note of the Operator" in shown and "from the person" in shown and tried == "writes\nreads",
            f"{shown}; {tried}".replace("\n", "; "))
    m.check("they have the owners and modes that both need", all(f"{line}\n" in f"{shown}\n" for line in (
        f"2770 tester:{OPERATOR} {folder}", f"660 {owner}:{OPERATOR} {folder}/notes.md",
        f"640 tester:{OPERATOR} {folder}/person.md")), shown.replace("\n", "; "))


def uninstall_all(m: Machine) -> None:
    """With the word `delete`."""
    be_installed(m)
    work_as_operator(m)
    done = m.terminal("uninstall-all", "teamai uninstall", DELETE)
    m.fact("the uninstall of everything", done.text)
    m.check("the uninstall of everything ends well", done.code == 0 and "TeamAI and its data are removed." in done.text,
            f"exit {done.code}: {done.text.strip()[-300:]}")
    look_if_clean(m, "after deleting everything", set(), set())
    m.root(f"rm -f {HOME}/.config/seeded")


def close_in_sign_in(m: Machine, answers: list[Answer]) -> None:
    """The person closes the terminal while Codex waits for its code to be used."""
    done = m.terminal("operator-closed", m.command, answers, stop=m.when(
        "running('codex login --device-auth') and not time.sleep(8)", lambda _: GONE))
    m.fact("the install whose terminal was closed", done.text)
    m.check("the terminal is closed while Codex waits for the sign-in", done.code == GONE, f"exit {done.code}")
    time.sleep(10)
    left = m.root("pgrep -af 'codex login|app[.]installer|teamai[.]sh' || true")
    lock = m.root(f"runuser -u tester -- flock -n {HOME} echo free || echo taken")
    m.check("nothing of it runs on, and the next installer can start", not left and lock == "free", f"{lock}; {left or 'nothing runs'}")


def install_both(m: Machine) -> None:
    give_stand_in(m)
    both = [Answer(r"codex login --device-auth\nRun it\? \[y/N\] ?$", "n", limit=1),  # it needs an account
            Answer(r"What now\?[\s\S]*Choose \[\d+\]: ?$", "continue", limit=1),
            Answer(WITH_CLAUDE[3].question, "both", limit=1), *WITH_CLAUDE]
    close_in_sign_in(m, [Answer(both[0].question, "y", limit=1), *both[1:]])
    done = m.terminal("operator-install", m.command, both)
    m.fact("the install with Claude and Codex", done.text)
    m.check("the install with Claude and Codex ends well", done.code == 0, f"exit {done.code}")
    m.check("Codex's own sandbox works for the Operator", "Testing the sandbox that Codex" in done.text
            and "sandbox does not work" not in done.text)


def var_tmp(m: Machine) -> None:
    """As on computers where /var/tmp is a file system of its own. Until the next restart."""
    m.root("mount -t tmpfs -o size=1500M,mode=1777 tmpfs /var/tmp")
    devices = m.root("stat -c %d /var/tmp /var/lib").split()
    m.check("/var/tmp is on another file system than the Operator's home", len(set(devices)) == 2, " ".join(devices))


CODEX = f"/var/lib/{OPERATOR}/.local/lib/codex"
# A program of the Operator that puts a link to a private folder of root in the place of what it is given.
SWAPS = """\
import os, sys, time
from pathlib import Path
which, target = sys.argv[1:]
os.chdir(Path.home() / ".local/lib")
old = {one.stat().st_ino for one in Path(".").iterdir()}
print("ready", flush=True)
until = time.monotonic() + 120
while time.monotonic() < until:
    for name in os.listdir("."):
        try:
            if name.startswith(which) and not name.endswith(".away") and os.lstat(name).st_ino not in old:
                os.rename(name, f"{name}.away")
                os.symlink(target, name)
                print("swapped", name, flush=True)
                sys.exit()
        except FileNotFoundError:
            pass
"""


# Swaps lib and a link in one step, as often as it can, until the file /srv/stop is there. It leaves lib as it was.
SWAPS_LIB = """\
import ctypes, os
from pathlib import Path
os.chdir(Path.home() / ".local")
os.path.lexists("link") or os.symlink("/srv/victim", "link")
exchange, swaps = ctypes.CDLL(None).renameat2, 0
while not os.path.exists("/srv/stop") or os.path.islink("lib"):
    for _ in range(101):
        swaps += not exchange(-100, b"lib", -100, b"link", 2)
os.unlink("link")
print("swaps", swaps)
"""
# The setup's own lines that put Codex there, or the whole of it, many times with a small program in Codex's place. The third
# way has the mistake that the lines had: to ask bash where it is. It shows that the swaps do come at the wrong moment here.
RACE = f"""\
way=$1 times=$2 script=/opt/teamai/app/scripts/setup-operator-user.sh
cd /; rm -rf /srv/victim /srv/stop; mkdir -p /srv/victim/codex; echo precious >/srv/victim/codex/file
export OP_USER={OPERATOR} OP_HOME=/var/lib/{OPERATOR} CODEX_SRC="$(ls -d /srv/small/*/bin/codex)"
{{ sed -n '/^as_operator() /,/^# 1[.] /p; /^resolve_codex_vendor() /,/^}}/p' $script
  echo 'set -euo pipefail'; sed -n '/^# 3c[.] /,/^# 4[.] /p' $script; }} >/srv/lines.sh
[ $way != mistake ] || sed -i 's|readlink /proc/self/cwd|pwd -P|; s/!= "$OP_USER"/= nobody-at-all/' /srv/lines.sh
[ $way != whole ] ||
  echo "bash $script --owner tester --repo /opt/teamai/app --from-installer --owner-reads-home --codex $CODEX_SRC" >/srv/lines.sh
look() {{ find /srv/victim -printf '%p %m %u %i %T@\\n' | sort; }}
before="$(look)" ended=0
runuser -u {OPERATOR} -- env HOME=/var/lib/{OPERATOR} python3 /srv/swaps-lib.py >/srv/swaps.out 2>&1 &
until [ -L /var/lib/{OPERATOR}/.local/link ]; do sleep 0.1; done
for run in $(seq $times); do
  if bash /srv/lines.sh >/srv/lines.out 2>&1; then ended=$((ended + 1)); fi
  if grep -q 'leads to' /srv/lines.out; then refused=$((refused + 1)); fi
  [ "$(look)" = "$before" ] || break
done
touch /srv/stop; wait
echo "bash $BASH_VERSION; $(cat /srv/swaps.out); runs $run, ended well $ended, refused ${{refused:-0}}"
if [ "$(look)" = "$before" ]; then echo untouched; else echo changed; look; tail -3 /srv/lines.out; fi
"""


def swap_lib(m: Machine) -> None:
    """While the setup puts Codex into the Operator's lib folder, that is a link to a folder with a codex now and then."""
    m.root(f"cat >/srv/swaps-lib.py <<'PY'\n{SWAPS_LIB}PY\ncat >/srv/race.sh <<'SH'\n{RACE}SH\n"
           "bin=/srv/small/$(uname -m)-unknown-linux-musl/bin; mkdir -p $bin; echo '#!/bin/sh' >$bin/codex; chmod 755 $bin/codex")
    for way, times, what in (("mistake", 3000, "with the old check, root is led there: the swaps come at the right moment"),
                             ("lines", 1000, "a link in place of lib leads root nowhere"),
                             ("whole", 15, "a link in place of lib leads the whole setup nowhere")):
        shown = m.fact(f"swapping lib, {way}", m.root(f"bash /srv/race.sh {way} {times} 2>&1", check=False, timeout=1200))
        m.check(what, shown.split("\n")[1:2] == ["changed" if way == "mistake" else "untouched"], shown.replace("\n", "; ")[:400])
    m.root("rm -rf /srv/victim /srv/stop /srv/small /srv/lines.* /srv/swaps-lib.py /srv/race.sh")


def look_at_codex(m: Machine) -> None:
    """The copy of Codex is root's, also when the Operator changes names around it while it is made."""
    def look(when: str) -> None:
        wrong = m.root(f"find {CODEX} \\( -not -user root -o -not -group root -o -perm /022 -not -type l \\) | head -5; "
                       f"stat -c %a:%F {CODEX}")
        runs = m.root(f"runuser -u {OPERATOR} -- /var/lib/{OPERATOR}/.local/bin/codex --version", check=False)
        left = m.root(f"ls -Ad /var/lib/{OPERATOR}/.local/lib/.teamai* /var/tmp/teamai* 2>/dev/null", check=False)
        m.check(f"Codex is root's alone, runs for the Operator, and nothing else of its copy is left {when}",
                wrong == "755:directory" and "codex" in runs and not left, f"{wrong}; {runs}; {left}".replace("\n", "; "))

    look("after the setup")
    m.root(f"mkdir -p /srv/again; cp -a {CODEX} /srv/again/$(uname -m)-unknown-linux-musl; install -d -m 700 /srv/private")
    m.root(f"cat >/srv/swaps.py <<'PY'\n{SWAPS}PY")
    setup = ("/opt/teamai/app/scripts/setup-operator-user.sh --owner tester --repo /opt/teamai/app --from-installer "
             "--owner-reads-home --codex /srv/again/*/bin/codex 2>&1; echo exit $?")
    for which in ("codex", ".teamai-codex."):
        shown = m.root(f"""rm -f /srv/swaps.out; cd /; runuser -u {OPERATOR} -- env HOME=/var/lib/{OPERATOR} \\
  python3 /srv/swaps.py {which} /srv/private >/srv/swaps.out 2>&1 &
until grep -q ready /srv/swaps.out; do sleep 0.1; done
{setup}
sleep 1; cat /srv/swaps.out; stat -c 'private %a %U' /srv/private; ls -A /srv/private; pkill -f /srv/swaps.py""", check=False, timeout=600)
        m.fact(f"the setup while the Operator changes {which}", shown)
        m.check(f"a link that the Operator puts in the place of {which} during the setup leads root nowhere",
                "swapped" in shown and shown.endswith("private 700 root")
                and ("exit 0" in shown or "was changed meanwhile" in shown), shown.replace("\n", "; ")[-400:])
        m.root(f"rm -rf {CODEX} {CODEX}.away /var/lib/{OPERATOR}/.local/lib/.teamai-codex.*")
    swap_lib(m)
    shown = m.root(setup, timeout=600)
    m.check("the setup after that ends well", shown.endswith("exit 0"), shown[-300:])
    look("after the setups with a busy Operator")
    m.root("rm -rf /srv/again /srv/private /srv/swaps.*")


def operator(m: Machine) -> None:
    """With the real Codex beside the stand-in, a crontab, and files of the kinds that an AI may leave."""
    m.root("command -v crontab || (apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y cron) >/dev/null 2>&1",
           timeout=600)
    if installed_version(m):
        raise RuntimeError("this scenario needs a machine without TeamAI: it installs it with the real Codex")
    install_both(m)
    be_installed(m)
    look_at_operator(m)
    look_at_codex(m)
    m.root(f"""cat >/srv/odd.sh <<'SCRIPT'
set -e
cd /var/lib/harness/repos/demo
mkfifo pipe; touch -- $'new\\nline' '-rf'; cp /bin/true with-setuid; chmod 4755 with-setuid
mkdir closed-folder; echo x >closed-folder/file; chmod 000 closed-folder/file closed-folder
ln -s {HOME}/.config/harness/owner_token /var/lib/harness/operator/own/leads-out
SCRIPT
runuser -u {OPERATOR} -- bash /srv/odd.sh || exit 1
install -o {OPERATOR} -g {OPERATOR} -m 600 /etc/hostname {HOME}/.local/share/teamai/own/of-the-operator""")
    before = belongings(m)
    work_as_operator(m)
    m.check("before the uninstall, there is a crontab", OPERATOR in m.root("ls /var/spool/cron/crontabs", check=False))
    done = m.terminal("uninstall", "teamai uninstall", KEEP)
    m.fact("the uninstall", done.text)
    m.check("the uninstall with a live Operator and a crontab ends well", done.code == 0, f"exit {done.code}: {done.text[-300:]}")
    look_if_clean(m, "after the uninstall", KEPT)
    look_at_archive(m)
    owner = m.root(f"stat -c %U:%G {HOME}/.local/share/teamai/own/of-the-operator")
    m.check("a file of the Operator among the person's data is the person's now", owner == "tester:tester", owner)
    again = m.terminal("reinstall", m.command, WITH_CLAUDE)
    m.fact("the install over the kept data", again.text)
    m.check("the install over the kept data ends well", again.code == 0, f"exit {again.code}")
    compare(m, "data, tokens and settings are back", before, belongings(m))
    look_at_work_folders(m)
    look_at_operator(m)
    shown = m.root("cd /var/lib/harness/repos/demo && find . -path ./.git -prune -o -printf '%y %m %u:%g %p %l\\n'; "
                   f"runuser -u {OPERATOR} -- git -C /var/lib/harness/repos/demo log --oneline; ls -la /var/lib/harness/operator/own")
    m.fact("the repo with odd files, put back", shown)
    m.check("the repo is back, without what could give rights or lead out of the work folders",
            "f 755 harness-operator:harness-operator ./run" in shown and "f 600 harness-operator:harness-operator ./closed" in shown
            and " 000 harness-operator:harness-operator ./closed-folder" not in shown and "./closed-folder/file" in shown
            and "./-rf" in shown and "with-setuid" in shown
            and "by the Operator" in shown and " 4755 " not in shown and "leads-out" not in shown and "\np " not in shown,
            shown.replace("\n", "; "))


def look_at_operator(m: Machine) -> None:
    shown = m.root(f"""stat -c '%a %U:%G %n' /etc/sudoers.d/{OPERATOR} /var/lib/{OPERATOR} /var/lib/harness/repos /var/lib/harness/operator \\
  /var/lib/{OPERATOR}/.claude/.credentials.json
id {OPERATOR}; id tester""", check=False)
    m.check("the Operator's user, rule and folders are as the setup makes them", all(line in shown for line in (
        f"440 root:root /etc/sudoers.d/{OPERATOR}", f"750 {OPERATOR}:{OPERATOR} /var/lib/{OPERATOR}",
        f"2750 {OPERATOR}:{OPERATOR} /var/lib/harness/repos", f"2750 tester:{OPERATOR} /var/lib/harness/operator",
        f"600 {OPERATOR}:{OPERATOR} /var/lib/{OPERATOR}/.claude/.credentials.json")), shown.replace("\n", "; "))


# --- power cuts ---

def made_since(place: str) -> list[str]:
    return [f"since-{place}-{thing}" for thing in ("workflow", "note", "ticket", "setting")]


def make_since(m: Machine, names: list[str]) -> None:
    """After a power cut, by a person who works on: a workflow, a note of the Operator, a ticket and a setting."""
    workflow, note, ticket, setting = names
    m.api("POST", "workflows", {"name": workflow})
    m.api("PUT", f"settings/models/models/anthropic/{setting}",
          {"input_per_m": 2, "output_per_m": 2, "file": "local", "create": True})
    m.root(f"""runuser -u {OPERATOR} -- bash -c 'umask 007; echo {note} >{WORK}/own/{note}.md'
runuser -u tester -- bash -c 'echo {ticket} >{HOME}/.local/share/harness/tickets/{ticket}.txt'; sync""")


IN_USE = f"{HOME}/.local/share/teamai/workflows {HOME}/.local/share/harness/tickets /opt/teamai/app/config {WORK}"


def look_at_since(m: Machine, names: list[str], text: str, when: str, in_use: str = IN_USE) -> None:
    """Each is in use, or in a place that the text names."""
    places = " ".join(shlex.quote(place) for place in re.findall(r"(?:is|are) kept in (/\S+?)\.(?=\s|$)", text))
    found = {}
    for name in names:
        if m.root(f"grep -rlF {name} {in_use} 2>/dev/null | head -1", check=False):
            found[name] = "in use"
        elif places and (file := m.root(f"grep -rlF {name} {places} 2>/dev/null | head -1", check=False)):
            found[name] = file
    m.check(f"what was made since is in use, or where the text says, {when}", len(found) == len(names),
            "; ".join(f"{name}: {found.get(name, 'NOT FOUND')}" for name in names))


def without_since(found: dict[str, str]) -> dict[str, str]:
    """Without what make_since made. A setting is in a file with others, which `prices` compares."""
    found = {name: about for name, about in found.items() if "since-" not in name and name != "config/local-models.yaml"}
    found["workflows"] = " ".join(name for name in found["workflows"].split() if not name.startswith("since-"))
    return found


# Where the power goes, and in which state the machine is then. The disk has it: is_so looks after the start.
UPGRADE_CUTS = {
    "clone": "(ROOT / 'app.next/.git').exists() and not (ROOT / 'app.next/backend/.venv').exists() and not phase()",
    "backup": "phase() == 'backup'",
    "copy": "phase() == 'backup' and any(5 * 10**7 < file.stat().st_size < 3 * 10**8 for file in BACKUPS.glob('*.partial/data/own/large'))",
    "switch": "phase() == 'switch'",
    "renames": "phase() == 'switch'",
    "start": "phase() == 'start'",
    "broken": "phase() == 'start'",
    "healthy": "phase() == 'healthy'",
    "back": "phase() == 'back'",
}


def cut_upgrade(m: Machine) -> None:
    """The power goes at each phase of an upgrade, in the download before it, and while a failed one is put back."""
    be_installed(m)
    before, files = belongings(m), operator_files(m)
    m.remember("installed")
    for place, condition in UPGRADE_CUTS.items():
        when = f"after a power cut at {place}"
        m.go_back("installed")
        m.publish(BROKEN if place == "back" else NEWER)
        cut = m.terminal(f"cut-{place}", m.command, UPGRADE, stop=m.cut_power_when(condition))
        if not m.check(f"the power goes during the upgrade, at {place}", cut.code == GONE, f"exit {cut.code}"):
            continue
        m.switch_on()
        if not is_so(m, condition, when):
            continue
        if place == "renames":  # the moment between the two is too short to hit, so its state is made by hand
            m.root("systemctl --user -M tester@ stop teamai; cd /opt/teamai && [ ! -e app.previous ] && mv app app.previous && sync")
            m.cut_power()
            m.switch_on()
            is_so(m, "(ROOT / 'app.previous').exists() and not (ROOT / 'app').exists()", f"{when}, between the two")
        time.sleep(15)
        m.fact(f"what is there {when}", m.root("cat /opt/teamai/upgrade.json; ls -A /opt/teamai; "
                                               f"curl -sS -m 5 {SIGN_IN}healthz", check=False))
        go_on_after(m, place, when, before, files)


def go_on_after(m: Machine, place: str, when: str, before: dict[str, str], files: dict[str, str]) -> None:
    names = made_since(place)
    made = '"ok":true' in m.root(f"curl -sS -m 5 {SIGN_IN}healthz", check=False)
    if made:
        make_since(m, names)
    else:
        m.note(f"      (TeamAI did not run {when}, so nothing was made)")
    if place == "broken":  # it ran, was used, and then stopped working
        m.check(f"TeamAI ran before it is broken by hand, {when}", made)
        m.root("systemctl --user -M tester@ stop teamai; echo 'raise RuntimeError(\"broken by hand\")' "
               ">>/opt/teamai/app/backend/app/main.py")
    if place != "clone":  # there the upgrade had not begun
        refused = m.terminal(f"cut-{place}-uninstall", "teamai uninstall", KEEP)
        m.check(f"`teamai uninstall` first asks to put the upgrade right, {when}", refused.code != 0 and not refused.asked
                and "teamai.sh | bash" in refused.text, refused.text.strip()[-300:])
    answers = [Answer(UPGRADE[0].question, "n", limit=1), *UPGRADE[1:]] if place == "back" else UPGRADE
    done = m.terminal(f"cut-{place}-again", m.command, answers)
    m.fact(f"the same command {when}", done.text)
    m.check(f"the same command ends well {when}", done.code == 0, f"exit {done.code}: {done.text.strip()[-300:]}")
    asked = "\n".join(one.text for one in done.asked)
    if place in ("start", "healthy"):
        m.check(f"the upgrade that works is finished, and nothing goes back, {when}",
                not re.search(r"Upgrade it to|Go back to", asked) and "Going back" not in done.text, asked[-300:])
    if place in ("broken", "back"):
        question = next((one.text for one in done.asked if "Go back to TeamAI" in one.text), "")
        m.check(f"going back is a question, which first says what goes where, {when}",
                "set aside, not deleted" in question and " goes to " in question, question[-800:])
    in_place(m, OLD if place == "back" else NEWER, when)
    after = belongings(m)
    if made:
        look_at_since(m, names, done.text, when)
        before, after = without_since(before), without_since(after)
    compare(m, f"data, tokens and settings are the same {when}", before, after)
    compare_operator(m, when, files)
    if place == "start":
        gone = m.terminal("cut-start-uninstall-2", "teamai uninstall", KEEP)
        m.check(f"the uninstall then ends well {when}", gone.code == 0, f"exit {gone.code}: {gone.text.strip()[-300:]}")
        look_if_clean(m, f"after that uninstall, {when}", KEPT | {BACKUPS})


def make_large(m: Machine) -> None:
    """So much in the Operator's repos that copying and deleting it takes a while."""
    be_installed(m)
    m.root(f"""runuser -u {OPERATOR} -- bash -c 'cd /var/lib/harness/repos && mkdir -p large && head -c 700M /dev/urandom >large/file &&
for folder in $(seq 300); do mkdir large/$folder; (cd large/$folder && touch $(seq 200)); done'; sync""", timeout=600)


def cut_uninstall(m: Machine) -> None:
    """The power goes while the Operator's files are copied, and while the program is deleted. Each time both
    ways go on: `teamai uninstall`, and the same command as for the install."""
    make_large(m)
    look_what_has_to_stay(m)
    before, files = belongings(m), operator_files(m)
    packages = "'opt/teamai/{}/backend/.venv/lib/python3*/site-packages'"
    whole = int(m.root(f"python3 - <<'PY'\n{LOOK}\nprint(names_in({packages.format('app')}))\nPY"))
    m.remember("large")
    for place, condition, ways in (
            ("copy", "any(file.stat().st_size > 10**8 for file in DATA.glob('operator-archive/*.partial'))",
             ("uninstall", "install")),
            ("program", f"not (ROOT / 'app').exists() and 0 < names_in({packages.format('app.previous')}) < {whole * 2 // 3}",
             ("uninstall", "install", "by-hand"))):
        for way in ways:
            when = f"after a power cut in the {place}, going on with {way}"
            m.go_back("large")
            cut = m.terminal(f"cut-{place}-{way}", "teamai uninstall", KEEP, stop=m.cut_power_when(condition))
            if not m.check(f"the power goes during the uninstall, in the {place} ({way})", cut.code == GONE, f"exit {cut.code}"):
                continue
            m.switch_on()
            m.fact(f"what is there {when}", m.root(f"ls -A /opt/teamai /opt/teamai/*; ls -l /usr/local/bin/teamai "
                                                  f"{HOME}/.local/share/teamai/operator-archive; id {OPERATOR}", check=False))
            if not is_so(m, condition, when):
                continue
            if way == "uninstall":
                finish_uninstall(m, f"cut-{place}", when)
                look_at_archive(m)
            elif way == "by-hand":
                finish_by_hand(m, f"cut-{place}", cut.text, when)
            be_back(m, before, files, when, archived=(place, way) != ("copy", "install"))
            if way == "install":
                gone = m.terminal(f"cut-{place}-last", "teamai uninstall", KEEP)
                m.check(f"an uninstall later ends well {when}", gone.code == 0, f"exit {gone.code}: {gone.text.strip()[-300:]}")
                look_if_clean(m, f"at the end, {when}", KEPT)


def look_what_has_to_stay(m: Machine) -> None:
    m.put_aside = frozenset(name for name in everything_named_teamai(m).split("\n")
                            if re.search(r"/\.(teamai|harness|tickets)\.teamai-20\d{6}-", name))
    m.backups = backups(m)
    m.fact("put aside by an upgrade that was undone", "\n".join(sorted(m.put_aside)))
    m.fact("the backups before the uninstall", "\n".join(sorted(m.backups)))


def finish_uninstall(m: Machine, name: str, when: str) -> None:
    done = m.terminal(f"{name}-finish", "teamai uninstall", FINISH)
    m.fact(f"finishing the uninstall {when}", done.text)
    m.check(f"`teamai uninstall` finishes it {when}", done.code == 0, f"exit {done.code}: {done.text.strip()[-300:]}")
    look_if_clean(m, when, KEPT)


def finish_by_hand(m: Machine, name: str, shown: str, when: str) -> None:
    command = re.search(r"If that command is gone, with:\n\s*(sudo rm [^\n]+)", shown)
    if m.check(f"the command to finish by hand was shown {when}", bool(command), shown[-300:]):
        done = m.terminal(f"{name}-by-hand", command[1], [])
        m.check(f"it ends well {when}", done.code == 0, f"exit {done.code}: {command[1]}")
        look_if_clean(m, when, KEPT)


# --- what an uninstall that was cut off leaves of the Operator (the table in the installer's task 12) ---

# Both files each, so that userdel and groupdel are done. A line in the second one can still come back with the power:
# they had written it, but it was not on the disk yet.
USER_GONE = f"not listed('passwd', '{OPERATOR}') and not listed('shadow', '{OPERATOR}')"
GROUP_AND_HOME_GONE = (f"{USER_GONE} and not listed('group', '{OPERATOR}') and not listed('gshadow', '{OPERATOR}') "
                       f"and not Path('/var/lib/{OPERATOR}').exists()")
FOLDERS_WHOLE = f"Path('/var/lib/{OPERATOR}').exists() and names_in('var/lib/harness/repos/large') == 301"
FOLDERS_PARTIAL = "0 < names_in('var/lib/harness/repos/large') < 290"  # as make_large makes them
MENU_END = Answer(r"What do you want to set up\?[\s\S]*Choose \[\d+\]: ?$", "nothing", limit=2)
SETUP = [Answer(r"What do you want to set up\?[\s\S]*Choose \[\d+\]: ?$", "subscription", limit=1), *WITH_CLAUDE]


def leftovers(m: Machine) -> None:
    make_large(m)
    look_what_has_to_stay(m)
    before, files = belongings(m), operator_files(m)
    number = m.root(f"id -u {OPERATOR}")
    m.remember("large")
    for row, condition in (("4", f"{USER_GONE} and {FOLDERS_WHOLE}"), ("6", f"{GROUP_AND_HOME_GONE} and {FOLDERS_PARTIAL}")):
        for way in ("uninstall", "install"):
            when = f"in row {row}, going on with {way}"
            m.go_back("large")
            cut = m.terminal(f"row-{row}-{way}", "teamai uninstall", KEEP, stop=m.cut_power_when(condition))
            if not m.check(f"the power goes for row {row} ({way})", cut.code == GONE, f"exit {cut.code}"):
                continue
            m.switch_on()
            m.fact(f"what is there {when}", m.root(
                f"grep {OPERATOR} /etc/passwd /etc/group; ls -A /var/lib/{OPERATOR} /var/lib/harness; "
                "find /var/lib/harness | wc -l", check=False))
            if not is_so(m, condition, when):
                continue
            if way == "uninstall":
                finish_uninstall(m, f"row-{row}", when)
                be_back(m, before, files, when)
                continue
            be_back(m, before, files, when)
            look_at_kept(m, number, when)
            gone = m.terminal(f"row-{row}-last", "teamai uninstall", KEEP)
            m.fact(f"an uninstall with kept folders {when}", gone.text)
            command = re.search(r"delete them with: (sudo rm [^\n]+)", gone.text)
            if m.check(f"the uninstall then shows how to delete the kept folders {when}", gone.code == 0 and bool(command),
                       f"exit {gone.code}: {gone.text.strip()[-300:]}"):
                m.terminal(f"row-{row}-delete", command[1], [])
            look_if_clean(m, f"after the command that was shown, {when}", KEPT)

    for way in ("setup", "uninstall"):
        when = f"in row 12, going on with {way}"
        m.go_back("large")
        cut = m.terminal(f"row-12-{way}-cut", "teamai uninstall", KEEP, stop=m.cut_power_when(f"{USER_GONE} and {FOLDERS_WHOLE}"))
        if not m.check(f"the power goes for row 12 ({way})", cut.code == GONE, f"exit {cut.code}"):
            continue
        m.switch_on()
        if not is_so(m, f"{USER_GONE} and {FOLDERS_WHOLE}", when):
            continue
        later = [Answer(WITH_CLAUDE[3].question, "later", limit=1), *WITH_CLAUDE]
        done = m.terminal(f"row-12-{way}-later", m.command, later)
        m.check(f"the install with `later` ends well {when}", done.code == 0, f"exit {done.code}: {done.text.strip()[-300:]}")
        if way == "setup":
            done = m.terminal("row-12-setup", "teamai setup", [*SETUP, MENU_END])
            m.check(f"the setup ends well {when}", done.code == 0, f"exit {done.code}: {done.text.strip()[-300:]}")
            compare_operator(m, when, files, archived=True)
        else:
            uninstall_aside(m, "row-12-uninstall", when)
        look_at_kept(m, number, when)

    when = "in row 16"
    m.go_back("large")
    m.root(f"pkill -KILL -u {OPERATOR}; userdel {OPERATOR}")
    done = m.terminal("row-16-setup", "teamai setup", [*SETUP, MENU_END])
    m.check(f"the setup stops and names the group {when}", done.code == 1 and f"sudo groupdel {OPERATOR}" in done.text
            and "Nothing was changed" in done.text, done.text.strip()[-400:])
    m.root("mount -t tmpfs none /var/lib/harness/repos/demo/deep")
    done = m.terminal("row-16-mount", "teamai uninstall", KEEP)
    m.check(f"the uninstall stops at a mount among the files {when}", done.code == 1 and "mounted at" in done.text
            and "Nothing was changed" in done.text, done.text.strip()[-300:])
    m.root("umount /var/lib/harness/repos/demo/deep")
    healthy(m, f"after the uninstall that stopped, {when}")
    uninstall_aside(m, "row-16-uninstall", when)
    look_at_kept(m, number, when)


def uninstall_aside(m: Machine, name: str, when: str) -> None:
    done = m.terminal(name, "teamai uninstall", KEEP)
    m.fact(f"the uninstall {when}", done.text)
    m.check(f"the uninstall moves the folders aside and says that they are the only current copy {when}",
            done.code == 0 and "The Operator's current files are in" in done.text and "deleting them is final" in done.text,
            f"exit {done.code}: {done.text.strip()[-300:]}")
    look_if_clean(m, when, KEPT | set(kept_folders(m)))


def kept_folders(m: Machine) -> list[str]:
    return m.root("ls -d /var/lib/harness*.kept-* 2>/dev/null", check=False).split()


def look_at_kept(m: Machine, number: str, when: str) -> None:
    """Closed to a user with the number that the files still have."""
    folders = kept_folders(m)
    modes = m.root(f"stat -c '%a %U:%G' {' '.join(folders)} | sort -u") if folders else ""
    user = m.root(f"getent passwd {number} | cut -d: -f1; true") or "probe"
    if user == "probe":
        m.root(f"useradd -M -u {number} probe")
    tried = m.root("\n".join(f"runuser -u {user} -- ls {folder}/* {folder} 2>&1 || true" for folder in folders))
    inside = m.root("\n".join(f"find {folder} -mindepth 1 -maxdepth 3 -printf '%m %u:%g %p\\n' | head -20" for folder in folders))
    m.fact(f"the kept folders {when}", f"{modes}\n{tried}\n{inside}")
    m.check(f"the kept folders are root's alone, and the user with the old number ({user}) cannot enter {when}",
            bool(folders) and modes == "700 root:root" and tried.count("Permission denied") >= len(folders),
            f"{' '.join(folders) or 'none'}: {modes}")
    m.root("userdel probe 2>/dev/null; true")


# --- stopping apt, an account without sudo, limits, voice ---

def stop_apt(m: Machine) -> None:
    """Ctrl-C while apt works, which runs through sudo in a terminal of its own."""
    give_stand_in(m)
    m.remember("clean")
    for place, condition in (("update", "running('/usr/lib/apt/methods/http')"), ("packages", "running('dpkg --status-fd')")):
        when = f"after Ctrl-C in apt ({place})"
        m.go_back("clean")
        done = m.terminal(f"apt-{place}", m.command, WITH_CLAUDE, stop=m.when(condition, lambda type_: type_(b"\x03") and None))
        m.fact(f"the stop {when}", done.text)
        m.check(f"the install stops and says how to go on {when}", done.code not in (0, GONE)
                and "run the same command again" in done.text[-400:], f"exit {done.code}: {done.text.strip()[-300:]}")
        time.sleep(5)
        m.fact(f"apt and dpkg {when}", m.root("pgrep -a 'apt|dpkg'; dpkg --audit; dpkg -l | grep -v ^ii | tail -n +6", check=False))
        done = m.terminal(f"apt-{place}-again", m.command, WITH_CLAUDE)
        m.check(f"the same command ends well {when}", done.code == 0, f"exit {done.code}: {done.text.strip()[-400:]}")
        healthy(m, when)


def no_sudo(m: Machine) -> None:
    m.root(f"""useradd -m -s /bin/bash guest; echo 'guest:{m.password}' | chpasswd
install -d -o guest -g guest -m 700 /home/guest/.ssh
install -o guest -g guest -m 600 {HOME}/.ssh/authorized_keys /home/guest/.ssh/; cp {HOME}/.gitconfig /home/guest/""")

    def nothing_changed(name: str, wanted: str) -> None:
        m.terminal(f"{name}-first-login", "true", [], user="guest")  # what a login leaves is not the installer's
        m.root("touch /root/mark; sleep 1.1")
        done = m.terminal(name, m.command, [], user="guest")
        m.fact(name, done.text)
        m.check(f"the install stops and shows what to do ({name})", done.code == 1 and wanted in done.text,
                done.text.strip()[-400:])
        changed = changed_since_mark(m)
        m.check(f"nothing was changed ({name})", not changed, changed.replace("\n", "; "))

    ubuntu = m.image.startswith("ubuntu")  # where root has no password
    nothing_changed("no-sudo-rule", "\n  sudo usermod -aG sudo guest" if ubuntu else "su - -c 'usermod -aG sudo guest'")
    m.root("mv $(readlink -f /usr/bin/sudo) /root/sudo-put-away")
    nothing_changed("no-sudo-at-all", "su - -c 'apt-get install -y sudo && usermod -aG sudo guest'")
    m.root("install -o root -g root -m 4755 /root/sudo-put-away /usr/bin/sudo")
    m.root("usermod -aG sudo guest; loginctl terminate-user guest; sleep 3")
    done = m.terminal("sudo-then-given", m.command, [Answer(r"Run them\? \[y/N\] ?$", "n")], user="guest")
    m.check("after the command that was shown, the install goes on", "Run them?" in done.text, done.text.strip()[-300:])


LIMITED = """\
import asyncio, sys
sys.path.insert(0, "/opt/teamai/app/backend")
from app.config import get_settings
from app.sandbox.core import Limits
from app.sandbox.systemd import SystemdSandbox

MEMORY = "x = bytearray(100 << 20); print('held 100 MB', flush=True); y = bytearray(400 << 20); print('held 500 MB')"
CPU = '''
import os, time
began = time.monotonic()
children = []
for _ in range(4):
    child = os.fork()
    if not child:
        while time.monotonic() - began < 8: pass
        os._exit(0)
    children.append(child)
for child in children: os.waitpid(child, 0)
used = os.times()
print('processors used: %.2f' % ((used.children_user + used.children_system) / (time.monotonic() - began)))
'''

async def main():
    sandbox = await SystemdSandbox.start(get_settings())
    for code, limits in ((MEMORY, Limits(memory_mb=256)), (CPU, Limits(cpus=0.5)), (CPU, Limits(cpus=2))):
        run = await sandbox.spawn([sys.executable, "-c", code], python=sys.executable, limits=limits, network=False,
                                  mounts=[], timeout_s=60)
        out, err = await run.proc.communicate()
        print(run.proc.returncode, out.decode().strip().replace("\\n", " "), await run.outcome())

asyncio.run(main())
"""


def limits(m: Machine) -> None:
    """Whether the limits of the sandbox hold, and whether a login session from before the install sees that its
    account may set them."""
    session = subprocess.Popen([*m._ssh, "-o", "BatchMode=yes", "tester@127.0.0.1", "bash -s"], text=True,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    look = ("cat /sys/fs/cgroup/user.slice/user-$UID.slice/user@$UID.service/cgroup.controllers; "
            "systemd-run --user --scope -q -p CPUQuota=50% -p MemoryMax=64M bash -c "
            "'cat /sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup)/{cpu,memory}.max'; echo")
    session.stdin.write(f"echo BEFORE; {look}\n")
    session.stdin.flush()
    time.sleep(5)
    be_installed(m)
    session.stdin.write(f"echo AFTER; {look}\n")
    session.stdin.close()
    said = m.fact("a login session from before the install", session.stdout.read())
    after = said.partition("AFTER")[2]
    m.check("a session that was open during the install can set processor and memory limits",
            "cpu" in after.split("\n")[1] and "50000 100000" in after and str(64 << 20) in after, " | ".join(said.split("\n")))
    shown = m.root(f"""cat >/tmp/limited.py <<'PY'
{LIMITED}PY
runuser -u tester -- env -u DBUS_SESSION_BUS_ADDRESS HOME={HOME} XDG_RUNTIME_DIR=/run/user/1000 \\
  HARNESS_DATA_DIR={HOME}/.local/share/teamai PATH=/usr/local/bin:/usr/bin:/bin \\
  sh -c 'cd /opt/teamai/app/backend && .venv/bin/python /tmp/limited.py' 2>&1""", check=False)
    m.fact("the sandbox's limits", shown)
    used = [float(number) for number in re.findall(r"processors used: ([\d.]+)", shown)]
    m.check("the sandbox's memory limit holds", "held 100 MB" in shown and "held 500 MB" not in shown, shown.replace("\n", " | "))
    m.check("the sandbox's processor limits hold", len(used) == 2 and 0.3 < used[0] < 0.7 and 1.5 < used[1] < 2.3, str(used))


def voice(m: Machine) -> None:
    """On the processor, with what transcribe suggests there. The first try is stopped in the model's download."""
    be_installed(m)
    answers = [
        Answer(r"What do you want to set up\?[\s\S]*Choose \[\d+\]: ?$", "voice", limit=1),
        Answer(r"talk to the Operator by voice\? \[y/N\] ?$", "y", limit=1),
        Answer(r"Which transcribe service[\s\S]*Choose \[\d+\]: ?$", "install", limit=1),
        Answer(r"Install it\? \[y/N\] ?$", "y", limit=1), Answer(r"Download and run it\? \[y/N\] ?$", "y", limit=1),
        # transcribe's own questions, with what it suggests.
        Answer(r"(Device \(cpu|Preferred language|Model|Compute type)[^\n]*\]: ?$", "", limit=4), MENU_END]
    began = 0.0

    def some_of_it(shown: str) -> bool:
        nonlocal began
        began = began or ("Downloading Systran" in shown and time.monotonic())
        return bool(began) and time.monotonic() - began > 8  # a fast line has it all in half a minute

    done = m.terminal("voice-stopped", "teamai setup", answers, stop=Stop(some_of_it, lambda type_: type_(b"\x03") and None))
    m.fact("voice, stopped in the download", done.text)
    m.check("Ctrl-C in the model's download stops it and says how to go on", done.code not in (0, GONE)
            and "run the same command again" in done.text[-400:], f"exit {done.code}: {done.text.strip()[-300:]}")
    time.sleep(3)
    left = m.root("pgrep -u tester -af 'transcribe|app[.]installer' || true")
    m.check("nothing goes on in the background after it", not left, left)
    m.fact("what the stopped download left", m.root(f"du -ah {HOME}/.cache/huggingface | sort -h | tail -5", check=False))
    healthy(m, "after the stopped download")
    done = m.terminal("voice", "teamai setup", answers, silence_s=6000)  # it shows nothing on a slow line
    m.fact("setting voice up", done.text)
    warned = done.text.find("half an hour")
    m.check("before the download it says that this can take long, and that Ctrl-C is safe", 0 <= warned
            and "Ctrl-C is safe" in done.text[warned:] and "3 GB" in done.text and warned < done.text.find("Voice works"))
    m.check("the voice step ends well", done.code == 0 and "Voice works: the test recording became text" in done.text,
            f"exit {done.code}: {done.text.strip()[-400:]}")
    settings = m.root(f"cat {HOME}/.config/transcribe/config.json; grep HARNESS_VOICE /opt/teamai/app/.env | sed 's/TOKEN=.*/TOKEN=.../'",
                      check=False)
    m.check("transcribe took `small` on the processor, and TeamAI waits longer for it",
            'faster-whisper-small"' in settings and '"cpu"' in settings and "HARNESS_VOICE_TIMEOUT_S='250'" in settings, settings.replace("\n", " "))
    began = time.monotonic()
    said = m.root(f"""curl -sS -m 300 -H "Authorization: Bearer $(cat {HOME}/.config/harness/owner_token)" \\
  -F "audio=@/opt/teamai/app/backend/app/installer/assets/voice-test.ogg;type=audio/ogg" {SIGN_IN}api/voice/transcribe""", timeout=320)
    m.fact("the clip through TeamAI", said)
    heard = [word for word in ("weather", "bicycle", "kitchen", "tomato", "shopping", "backup") if word in said.lower()]
    m.check("a clip sent to TeamAI, as the phone does, comes back as text", len(heard) >= 5,
            f"{time.monotonic() - began:.0f} s, heard {' '.join(heard)}")
    booted = m.reboot("for i in $(seq 100); do curl -fsS -m 3 http://127.0.0.1:7390/healthz && break; sleep 3; done")
    m.check("the voice service answers after a restart, with nobody logged in", '"ok"' in booted, booted[-200:])


# --- a computer that is not as the installer left or expects it ---

CLOSE_HOME = r"chmod o-rwx -- \S+\nRun it\? \[y/N\] ?$"
CANNOT_READ = "so that it cannot read the files in your home folder"


def home_755(m: Machine) -> None:
    """A home folder as an older system made it, open to all users: first with Enter, then with a yes."""
    give_stand_in(m)
    m.root(f"chmod 755 {HOME}; echo 'dear reader' >{HOME}/letter; chown tester: {HOME}/letter; chmod 644 {HOME}/letter")

    def look(name: str, command: str, answers: list[Answer], reply: str, mode: str, reads: str) -> None:
        when = f"after {reply or 'Enter'}"
        done = m.terminal(name, command, [Answer(CLOSE_HOME, reply, limit=1), *answers])
        m.fact(name, done.text)
        m.check(f"it ends well {when}", done.code == 0, f"exit {done.code}: {done.text.strip()[-300:] if done.code else ''}")
        asked = [one.text for one in done.asked if re.search(CLOSE_HOME, one.text)]
        m.check(f"it said that the home folder is open to the Operator, and asked once, {when}", len(asked) == 1
                and f"Your home folder, {HOME}, is open to all users" in asked[0], f"asked {len(asked)} times")
        shown = m.root(f"stat -c %a {HOME}; runuser -u {OPERATOR} -- cat {HOME}/letter 2>/dev/null || echo closed", check=False)
        m.check(f"the home folder is {mode} {when}, and the Operator finds it {'open' if reads != 'closed' else 'closed'}",
                shown == f"{mode}\n{reads}", shown.replace("\n", ", "))
        claims, stays = CANNOT_READ in done.text, "Your home folder stays open, so the Operator can read" in done.text
        m.check(f"what it says of the home folder is true {when}", (claims, stays) == (reads == "closed", reads != "closed"),
                f"says that it cannot read: {claims}, that it can: {stays}")
        healthy(m, when)

    look("home-enter", m.command, WITH_CLAUDE, "", "755", "dear reader")
    look("home-yes", "teamai setup", [*SETUP, MENU_END], "y", "750", "closed")
    run_again(m, "home-again", operator=True)


UNITS = f"{HOME}/.config/systemd/user"
# Works also before D-Bus is installed, which Debian 12 does not have.
USER_SYSTEMCTL = "runuser -u tester -- env XDG_RUNTIME_DIR=/run/user/1000 systemctl --user"
THEIRS = """\
[Service]
ExecStart=/usr/bin/sleep infinity
[Install]
WantedBy=default.target
"""


def give_unit(m: Machine, verb: str) -> str:
    """A service of the person's own, also named teamai. Returns its process."""
    m.root(f"""install -d -o tester -g tester {HOME}/.config {HOME}/.config/systemd {UNITS}
cat >{UNITS}/teamai.service <<'UNIT'
{THEIRS}UNIT
chown tester: {UNITS}/teamai.service
{USER_SYSTEMCTL} daemon-reload; {USER_SYSTEMCTL} {verb} teamai""")
    return unit_process(m)


def unit_process(m: Machine) -> str:
    return m.root(f"{USER_SYSTEMCTL} show teamai -p ActiveState,MainPID | sort; "
                  f"sha256sum {UNITS}/teamai.service 2>&1", check=False)


def changed_since_mark(m: Machine) -> str:
    """-cnewer also sees a file whose date was set back, or that only changed its owner or mode."""
    return m.root("find / -xdev \\( -newer /root/mark -o -cnewer /root/mark \\) -not -path '/var/log/*' -not -path '/proc/*' "
                  "-not -path '/run*' -not -path '/sys/*' -not -path '/var/lib/systemd/*' -not -path '/var/cache/*' "
                  "-not -path /tmp -not -path '/tmp/systemd-private*' 2>/dev/null", check=False)


def is_refused(m: Machine, name: str, *places: str) -> str:
    """At one file, which can have several names."""
    m.root("touch /root/mark; sleep 1.1")
    done = m.terminal(name, m.command, [])
    m.fact(name, done.text)
    m.check(f"the install stops, asks nothing and names the file ({name})", done.code == 1 and not done.asked
            and any(f"\n  {place}\n" in done.text for place in places) and "Nothing was changed" in done.text, f"exit {done.code}: {done.text.strip()[-500:]}")
    changed = changed_since_mark(m)
    m.check(f"nothing was changed ({name})", not changed, changed.replace("\n", "; "))
    return done.text


def foreign_unit(m: Machine) -> None:
    m.terminal("first-login", "true", [])  # what a login leaves is not the installer's
    m.root("loginctl enable-linger tester; sleep 3")  # the person's service runs without a login
    before = give_unit(m, "start")
    is_refused(m, "unit-at-home", f"{UNITS}/teamai.service")
    m.check("the person's service runs on", before.startswith("ActiveState=active\n") and unit_process(m) == before, unit_process(m))
    m.root(f"{USER_SYSTEMCTL} stop teamai; mv {UNITS}/teamai.service /etc/systemd/user/; {USER_SYSTEMCTL} daemon-reload")
    is_refused(m, "unit-for-all", "/etc/systemd/user/teamai.service", "/etc/xdg/systemd/user/teamai.service")  # a link on Debian
    m.root(f"""rm /etc/systemd/user/teamai.service
runuser -u tester -- sh -c 'mkdir -p {UNITS}/teamai.service.d && printf "[Service]\\nEnvironment=OWN=1\\n" >{UNITS}/teamai.service.d/own.conf'""")
    said = is_refused(m, "drop-in", f"{UNITS}/teamai.service.d/own.conf")
    m.check("the drop-in is not called another program's, and it says how to keep it",
            "another program" not in said and "To keep it, move it to another folder" in said, said.strip()[-500:])

    # As it says: away, install, back.
    m.root(f"mv {UNITS}/teamai.service.d /root/away")
    be_installed(m)
    m.root(f"mv /root/away {UNITS}/teamai.service.d; {USER_SYSTEMCTL} daemon-reload; {USER_SYSTEMCTL} restart teamai; "
           f"for i in $(seq 60); do curl -fs -m 3 {SIGN_IN}healthz && break; sleep 2; done")
    used = m.root(f"{USER_SYSTEMCTL} show teamai -p Environment", check=False)
    m.check("with the drop-in back in its place, TeamAI uses it", "OWN=1" in used, used)
    run_again(m, "drop-in-back", operator=True)

    # Then the person's service in the place of ours.
    look_what_has_to_stay(m)
    before = give_unit(m, "restart")
    is_refused(m, "unit-in-place-of-ours", f"{UNITS}/teamai.service")
    done = m.terminal("unit-uninstall", "teamai uninstall", KEEP)
    m.fact("the uninstall beside the person's service", done.text)
    end = done.text[done.text.rfind("TeamAI is removed."):]
    m.check("the uninstall finishes, and says that it left the person's file", done.code == 0
            and f"did not write {UNITS}/teamai.service" in end, f"exit {done.code}: {done.text.strip()[-500:]}")
    m.check("the person's service was neither stopped nor changed", before.startswith("ActiveState=active\n") and unit_process(m) == before,
            unit_process(m))
    m.root(f"{USER_SYSTEMCTL} disable --now teamai; rm -r {UNITS}/teamai.service {UNITS}/teamai.service.d; "
           f"{USER_SYSTEMCTL} daemon-reload")
    look_if_clean(m, "after that uninstall", KEPT)


RECORD = f"{HOME}/.config/harness/.teamai-installer.json"
MCP = f"/var/lib/{OPERATOR}/mcp-venv"


def mcp_answers(m: Machine) -> bool:
    """The Operator's tools, started as its agent does, by the Operator's user: whether they are listed."""
    shown = m.root(f"""cat >/tmp/ask.sh <<'SH'
cd /
{{ echo '{{"jsonrpc":"2.0","id":1,"method":"initialize","params":{{"protocolVersion":"2025-06-18","capabilities":{{}},"clientInfo":{{"name":"x","version":"1"}}}}}}'
  echo '{{"jsonrpc":"2.0","id":2,"method":"tools/list"}}'; sleep 5; }} |
  HARNESS_API=http://127.0.0.1:7440 HARNESS_OPERATOR_TOKEN=x HARNESS_SLUG=example-loop PYTHONPATH=/opt/teamai/app/backend \\
  timeout 20 {MCP}/bin/python -P -m app.operator.mcp_server 2>&1 | cut -c1-3000
{MCP}/bin/python -c 'import httpx, websockets; print("both libraries")' 2>&1
SH
runuser -u {OPERATOR} -- env HOME=/var/lib/{OPERATOR} bash /tmp/ask.sh""", check=False)
    m.fact("the Operator's tools", shown)
    return '"tools"' in shown and '"inputSchema"' in shown and "both libraries" in shown


def python_of(m: Machine) -> tuple[str, str]:
    """The computer's, and the one on record for the Operator."""
    return (m.root("/usr/bin/python3 -c 'import sys; print(\"%d.%d\" % sys.version_info[:2])'"),
            m.root(f"python3 -c 'import json; print(json.load(open(\"{RECORD}\")).get(\"operator_python\"))'", check=False))


def make_old(m: Machine, *environments: str) -> None:
    """As after a system upgrade: the libraries are in the folder of a Python that is not there any more."""
    m.root("".join(f"mv {one}/lib/python3.* {one}/lib/python3.0\n" for one in environments)
           + f"sed -i 's/\"operator_python\": \"[^\"]*\"/\"operator_python\": \"3.0\"/' {RECORD}")


def look_at_repair(m: Machine, done: Finished, when: str, before: dict[str, str], files: dict[str, str]) -> None:
    m.fact(f"the repair {when}", done.text)
    now, recorded = python_of(m)
    m.check(f"it says that the computer has another Python, {when}", f"This computer now has Python {now}" in done.text, now)
    setups = [one.reply for one in done.asked if "setup-operator-user.sh" in one.text]
    m.check(f"the Operator's setup was shown and allowed, {when}", setups[-1:] == ["y"], str(setups))
    m.check(f"it ends well {when}", done.code == 0, f"exit {done.code}: {done.text.strip()[-300:]}")
    m.check(f"the Operator's tools answer {when}", mcp_answers(m))
    m.check(f"the record has the Python of now {when}", now == recorded, f"{now}, on record {recorded}")
    compare(m, f"data, tokens and settings are the same {when}", before, belongings(m))
    compare_operator(m, when, files)
    look_at_work_folders(m, OPERATOR)


def old_python(m: Machine) -> None:
    """Made by hand, on every system: the Operator's environment, and then TeamAI's own too, no longer find their libraries."""
    be_installed(m)
    m.check("the Operator's tools answer after the install", mcp_answers(m))
    before, files = belongings(m), operator_files(m)

    make_old(m, MCP)
    m.check("with another Python the Operator's tools are gone", not mcp_answers(m))
    refuse = [Answer(r"setup-operator-user\.sh[^\n]*\nRun it\? \[y/N\] ?$", "", limit=1), MENU_END]
    done = m.terminal("old-python-no", "teamai setup", refuse)
    m.check("after a no, `teamai setup` says what is left to do and goes on to its menu", done.code == 0
            and "The Operator may start without its tools" in done.text and "What do you want to set up?" in done.text
            and not mcp_answers(m), f"exit {done.code}: {done.text.strip()[-300:]}")
    done = m.terminal("old-python-setup", "teamai setup", [*YES_TO_SUDO, ALLOW, MENU_END])
    look_at_repair(m, done, "from `teamai setup`", before, files)

    files = operator_files(m)  # the look at the work folders has added a line to the notes
    make_old(m, MCP, "/opt/teamai/app/backend/.venv")
    done = m.terminal("old-python-install", m.command, [*YES_TO_SUDO, ALLOW])
    look_at_repair(m, done, "from the install command", before, files)
    m.check("TeamAI's own environment was made again too", "its Python environment no longer works" in done.text)
    sandbox_works(m, "after the repair")
    run_again(m, "old-python-again", operator=True)


def system_upgrade(m: Machine) -> None:
    """Debian 12 really becomes 13, with TeamAI on it."""
    if m.image != "debian-12":
        raise RuntimeError("this scenario upgrades Debian 12")
    be_installed(m)
    m.check("the Operator's tools answer after the install", mcp_answers(m))  # and TeamAI makes a token for the question
    before, files, was = belongings(m), operator_files(m), python_of(m)
    m.root("""cd /etc/apt && grep -rl bookworm . | xargs sed -i 's/bookworm/trixie/g'
apt-get update >/root/upgrade.txt 2>&1 || exit 1
DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a APT_LISTCHANGES_FRONTEND=none apt-get -y -o Dpkg::Options::=--force-confdef \
  -o Dpkg::Options::=--force-confold full-upgrade >>/root/upgrade.txt 2>&1 || { tail -30 /root/upgrade.txt; exit 1; }""", timeout=5400)
    (m.run / "system-upgrade.txt").write_text(m.root("cat /root/upgrade.txt"))
    m.root("systemd-run -q --on-active=1 systemctl reboot")
    time.sleep(20)
    m.wait_until_up()
    now = m.root("cat /etc/debian_version; uname -r")
    m.check("the computer is a Debian 13 with another Python", now.startswith("13") and python_of(m)[0] != was[0],
            f"{now}, Python {was[0]} before, {python_of(m)[0]} now".replace("\n", ", "))
    m.check("the Operator's tools are gone with it", not mcp_answers(m))
    m.fact("TeamAI after the system upgrade, before the command", m.root(
        f"curl -sS -m 5 {SIGN_IN}healthz 2>&1; {USER_SYSTEMCTL} status teamai --no-pager 2>&1 | tail -15", check=False))
    done = m.terminal("system-upgrade", m.command, [*YES_TO_SUDO, ALLOW])
    m.fact("the same command after the system upgrade", done.text)
    healthy(m, "after the same command")
    look_at_repair(m, done, "after the system upgrade", before, files)
    in_place(m, OLD, "after the system upgrade")
    sandbox_works(m, "after the system upgrade")
    look_at_restart(m, m.reboot(BOOT_PROBE))
    run_again(m, "system-upgrade-again", operator=True)


def tear(m: Machine, size: int) -> None:
    m.root(f"truncate -s {size} {UNITS}/teamai.service; {USER_SYSTEMCTL} daemon-reload; sync")
    left = m.root(f"stat -c %s {UNITS}/teamai.service")
    m.check(f"our unit is torn to {size} bytes", left == str(size), left)


def torn_unit(m: Machine) -> None:
    """A real cut when the unit has just been written. This release writes it in one step, so what an earlier build could
    leave is made by hand."""
    give_stand_in(m)
    unit = f"{UNITS}/teamai.service"
    there = f"Path('{unit}').exists()"
    cut = m.terminal("torn-cut", m.command, WITH_CLAUDE, stop=m.cut_power_when(there))
    m.check("the power goes when the unit is there", cut.code == GONE, f"exit {cut.code}")
    m.switch_on()
    is_so(m, there, "after the cut")
    text = m.root(f"cat {unit}", check=False)
    m.check("the unit is whole after a cut", text.startswith("[Unit]") and text.endswith("WantedBy=default.target"), text[-200:])

    def goes_on(name: str, answers: list[Answer], when: str) -> None:
        done = m.terminal(name, m.command, answers)
        m.fact(f"the same command {when}", done.text)
        m.check(f"the same command goes on and ends well {when}", done.code == 0 and "did not set up" not in done.text,
                f"exit {done.code}: {done.text.strip()[-400:]}")
        m.check(f"the unit is whole again {when}", m.root(f"cat {unit}") == text)
        in_place(m, OLD, when)

    tear(m, 0)
    goes_on("torn-empty", WITH_CLAUDE, "with an empty unit, in the first install")
    m.publish(OLD)
    be_installed(m)
    tear(m, 150)
    goes_on("torn-half", [ALLOW], "with half a unit, while TeamAI runs")
    tear(m, 0)
    m.cut_power()
    m.switch_on()
    look_what_has_to_stay(m)
    done = m.terminal("torn-uninstall", "teamai uninstall", KEEP)
    m.fact("the uninstall with an empty unit", done.text)
    m.check("the uninstall ends well with an empty unit", done.code == 0, f"exit {done.code}: {done.text.strip()[-300:]}")
    look_if_clean(m, "after that uninstall", KEPT)


SCENARIOS = {"install": install, "resume": resume, "upgrade-fails": upgrade_fails, "upgrade": upgrade,
             "uninstall": uninstall, "uninstall-all": uninstall_all, "var-tmp": var_tmp, "operator": operator, "cut-upgrade": cut_upgrade,
             "cut-uninstall": cut_uninstall, "leftovers": leftovers, "stop-apt": stop_apt, "no-sudo": no_sudo,
             "limits": limits, "voice": voice, "home-755": home_755, "foreign-unit": foreign_unit, "old-python": old_python,
             "system-upgrade": system_upgrade, "torn-unit": torn_unit}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("scenario", choices=SCENARIOS, nargs="+")
    parser.add_argument("--check", action="store_true", help="only say whether there are such scenarios")
    parser.add_argument("--image")
    parser.add_argument("--run", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--url")
    given = parser.parse_args()
    if given.check:
        return 0
    machine = Machine(given.image, given.run, given.port, given.url)
    try:
        for name in given.scenario:
            machine.note(f"=== {name}")
            SCENARIOS[name](machine)
    except (Unexpected, RuntimeError, subprocess.TimeoutExpired) as problem:
        machine.check("the scenario runs to its end", False, str(problem))
    except KeyboardInterrupt:
        machine.note("Stopped.")
        return 130
    machine.note(f"{machine.failed} failed" if machine.failed else "all good")
    return 1 if machine.failed else 0


if __name__ == "__main__":
    sys.exit(main())