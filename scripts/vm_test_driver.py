#!/usr/bin/env python3
"""What scripts/vm-test.sh does in the machine: it uses the installer as a person would, through a real
terminal, and then checks the machine. Standard library only.

To add a scenario, write a function that takes a Machine and name it in SCENARIOS.

In a run's folder: <name>.terminal.txt (all that a terminal showed), questions.txt (each question with
what led to it, and the answer), checks.txt, and facts.txt (what the checks looked at)."""
import argparse
import codecs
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
from dataclasses import dataclass, field
from pathlib import Path

ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
# What the end of the output looks like while a program waits for an answer.
QUESTION = re.compile(r"(\[y/N\]|\[Y/n\]|Choose \[\d+\]:|[Pp]assword[^\n]*:|\(yes/no[^\n]*\)\?|"
                      r"press Enter[^\n]*[.:]|\?|:) ?$")
SURE = re.compile(r"(\[y/N\]|\[Y/n\]|Choose \[\d+\]:|\[sudo[^\n]*[Pp]assword[^\n]*:) ?$")
SETTLE_S = 5.0  # a line that only may be a question is one when nothing follows it for this long
SIGN_IN = "http://127.0.0.1:7440/"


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


@dataclass
class Finished:
    code: int
    text: str  # without escape sequences
    asked: list[Asked] = field(default_factory=list)


def use_terminal(command: list[str], answers: list[Answer], raw_log: Path | None = None, *,
                 silence_s: float = 1800, limit_s: float = 7200) -> Finished:
    """Runs a command in a terminal of its own and answers by the text of each question. The first
    pattern that matches counts. A question without an answer ends the command and raises Unexpected."""
    pid, terminal = pty.fork()
    if pid == 0:
        try:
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
                answer = next((a for a in answers if re.search(a.question, new)), None)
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
            _end(pid)
        os.close(terminal)


def _end(pid: int) -> None:
    """Hangs up, as a closed terminal does, and kills a program that takes no notice."""
    os.kill(pid, signal.SIGHUP)
    end = time.monotonic() + SETTLE_S
    while time.monotonic() < end:
        if os.waitpid(pid, os.WNOHANG)[0]:
            return
        time.sleep(0.05)
    os.kill(pid, signal.SIGKILL)
    os.waitpid(pid, 0)


def _code(pid: int) -> int:
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])


def _plain(text: str) -> str:
    """As a person sees it: without colours, and with only the last state of a progress bar."""
    text = ESCAPES.sub("", text).replace("\r\n", "\n")
    return "\n".join(line.rstrip("\r").rsplit("\r", 1)[-1] for line in text.split("\n"))


class Machine:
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

    def terminal(self, name: str, command: str, answers: list[Answer]) -> Finished:
        """The command as tester types it: in a login shell, on a terminal. It fails when any part of a pipe
        does: `curl | bash` would end well without a download."""
        self.note(f"$ {command}")
        password = Answer(r"\[sudo[^\n]*[Pp]assword[^\n]*: ?$", self.password, secret=True, limit=5)
        try:
            finished = use_terminal([*self._ssh, "-tt", "tester@127.0.0.1", f"exec bash -lic {shlex.quote(f'set -o pipefail; {command}')}"],
                                    [password, *answers], self.run / f"{name}.terminal.txt")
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


def run_again(m: Machine) -> None:
    again = m.terminal("3-again", m.command, [])
    m.check("the same command again asks nothing, and finds TeamAI installed",
            again.code == 0 and not again.asked and "is already installed" in again.text,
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


def look_at_files(m: Machine) -> None:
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
    m.check("owners and modes", not wrong, "; ".join(wrong))
    foreign = m.root("find /opt/teamai ! -user tester -print -quit; "
                     "find /opt/teamai ! -type l \\( -perm /002 -o -perm /020 ! -group tester \\) -print -quit")
    m.check("the program is tester's, and only tester can write it", not foreign, foreign)
    secrets_open = m.root(f"find {home}/.config/harness -type f -perm /077")
    m.check("every token file is closed", not secrets_open, secrets_open)
    m.fact("owners and modes", m.root(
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
        code = m.root(f"curl -s -o /dev/null -w '%{{http_code}}' {shlex.quote(link[0])}", check=False)
        m.check("the sign-in link signs in", code in ("200", "302", "303", "307"), f"status {code}")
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


SCENARIOS = {"install": install}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("scenario", choices=SCENARIOS)
    parser.add_argument("--check", action="store_true", help="only say whether there is such a scenario")
    parser.add_argument("--image")
    parser.add_argument("--run", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--url")
    given = parser.parse_args()
    if given.check:
        return 0
    machine = Machine(given.image, given.run, given.port, given.url)
    try:
        SCENARIOS[given.scenario](machine)
    except (Unexpected, RuntimeError, subprocess.TimeoutExpired) as problem:
        machine.check("the scenario runs to its end", False, str(problem))
    except KeyboardInterrupt:
        machine.note("Stopped.")
        return 130
    machine.note(f"{machine.failed} failed" if machine.failed else "all good")
    return 1 if machine.failed else 0


if __name__ == "__main__":
    sys.exit(main())