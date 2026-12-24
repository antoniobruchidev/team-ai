#!/usr/bin/env python3
"""Installs TeamAI for real on a throwaway Mac in CI, through a terminal as a person would, and then looks at the
Mac: refusals, a person who is no administrator, a missing git, an install that is killed twice, running it again, the Operator, a release that does not
start, an upgrade that is killed, an upgrade with another Python, uninstalling with and without the data, starting it by
hand, voice on another computer, a git of Homebrew, and all of it once more where sudo asks for a password.

    python3.13 scripts/macos/test-installer.py FRONTEND.tar.gz

The releases are made here from the checked out commit; the web pages come built. It prints PASS or FAIL for each
check, and all that the terminals showed is in ~/teamai-test. What a CI Mac has and a new one lacks is moved away
first: Homebrew, Python, and for the first install Apple's developer tools. What stays different: sudo asks for
a password only in the last scenario, and nobody sits at the screen."""
import http.server
import json
import os
import re
import shlex
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import vm_test_driver  # noqa: E402
from vm_test_driver import (ALLOW, DELETE, GONE, KEEP, RUNS, STAND_IN, UPGRADE, YES_TO_SUDO, Answer,  # noqa: E402
                            Finished, Stop, Unexpected, use_terminal)

SOURCE, HOME = Path(__file__).resolve().parents[2], Path.home()
WORK, PORT = HOME / "teamai-test", 8443
ROOT, APP = Path("/opt/teamai"), Path("/opt/teamai/app")
OLD, NEWER, BROKEN = "0.4.0", "0.4.1", "0.4.2"
OLD_BUILD = ("20261110", "7a2384641584ab9984221fcb0fc9265df465922af71be71410529e2a9c3f0540",
             "d27d59a722db9f69926eb6d9564071247221f45a04da920ea7f3001c97e32f9b")
LABEL, OPERATOR = "dev.antoniobruchi.teamai", "harness-operator"
SSHD_DENY, PROFILE = "/private/etc/ssh/sshd_config.d/010-teamai-operator.conf", "/private/var/lib/harness/bin/operator.sb"
AGENT = HOME / f"Library/LaunchAgents/{LABEL}.plist"
DATA, CONFIG = HOME / ".local/share/teamai", HOME / ".config/harness"
COMMAND = f"curl -fsSL https://127.0.0.1:{PORT}/teamai.sh | bash"
TOOLS, TOOLS_AWAY = "/Library/Developer/CommandLineTools", "/Library/Developer/away-CommandLineTools"
OPEN_GIT = Answer(r"Open it\? \[y/N\] ?$", "y", limit=1)
failed: list[str] = []
BEGAN = time.monotonic()


def check(what: str, good: bool, found: object = "") -> bool:
    print(f"{'PASS' if good else 'FAIL'}  {what}" + ("" if good else f"\n      found: {str(found)[-3000:]}"), flush=True)
    if not good:
        failed.append(what)
    return good


def note(text: str) -> None:
    print(f"NOTE  {text}", flush=True)


def run(command: str, **options) -> subprocess.CompletedProcess:
    return subprocess.run(["/bin/bash", "-c", command], capture_output=True, text=True, errors="replace",
                          **{"timeout": 180, **options})


def out(command: str) -> str:
    done = run(command)
    return (done.stdout + done.stderr).strip()


# --- the releases ---

def make_releases(frontend: Path) -> None:
    repo, served = WORK / "source", WORK / "served"
    shutil.rmtree(WORK, ignore_errors=True)
    served.mkdir(parents=True)
    sh = lambda command: subprocess.run(["/bin/bash", "-ec", command], check=True, cwd=repo)  # noqa: E731
    subprocess.run(["git", "clone", "-q", f"file://{SOURCE}", str(repo)], check=True)
    sh("git config user.name tester; git config user.email tester@example.com; git tag -l | xargs -n1 git tag -d >/dev/null || true")

    def edit(name: str, pattern: str, new: str) -> None:
        file = repo / name
        text, count = re.subn(pattern, lambda _: new, file.read_text(), count=1, flags=re.MULTILINE)
        assert count == 1, (name, pattern)
        file.write_text(text)

    def commit(version: str) -> None:
        edit("scripts/install.sh", r'^VERSION=".*"$', f'VERSION="{version}"')
        edit("backend/pyproject.toml", r'^version = ".*"$', f'version = "{version}"')
        sh(f"git commit -qam 'scratch: {version}' --allow-empty; git tag -am scratch v{version}")
        folder = served / f"v{version}"
        folder.mkdir()
        shutil.copy(frontend, folder / f"teamai-frontend-{version}.tar.gz")
        sh(f"cd '{folder}' && shasum -a 256 teamai-frontend-{version}.tar.gz >teamai-frontend-{version}.tar.gz.sha256")
        text = (repo / "scripts/install.sh").read_text()
        assert text.count('"$SOURCE/releases/download/') == 2
        (folder / "teamai.sh").write_text(text.replace('"$SOURCE/releases/download/', f'"https://127.0.0.1:{PORT}/'))

    listed, codex = repo / "scripts/macos/codex-checked.txt", re.search(
        r'^CODEX_VERSION = "(.*?)"', (repo / "backend/app/installer/subscription.py").read_text(), re.MULTILINE)[1]
    if not re.search(rf"^{re.escape(codex)} ", listed.read_text(), re.MULTILINE):  # a new one: the Mac Operator run checks it
        listed.write_text(listed.read_text() + f"{codex} 0\n")
    current = (repo / "scripts/install.sh").read_text()
    pins = [re.search(rf'^{name}=".*"$', current, re.MULTILINE)[0]
            for name in ("PYTHON_BUILD", "PYTHON_SUM_ARM", "PYTHON_SUM_INTEL")]
    for pin, value in zip(pins, OLD_BUILD, strict=True):
        edit("scripts/install.sh", f"^{re.escape(pin)}$", f'{pin.split("=")[0]}="{value}"')
    commit(OLD)
    for pin in pins:
        edit("scripts/install.sh", rf'^{pin.split("=")[0]}=".*"$', pin)
    commit(NEWER)
    edit("backend/app/main.py", r"^    settings = app\.state\.settings$",
         "    settings = app.state.settings\n    (settings.data_dir / 'written-by-the-broken-release').write_text('x')\n"
         "    raise RuntimeError('scratch: this release does not start')")
    commit(BROKEN)
    subprocess.run(["git", "clone", "-q", "--bare", str(repo), str(WORK / "team-ai.git")], check=True)
    (HOME / ".gitconfig").write_text(f'[url "file://{WORK}/team-ai.git"]\n\tinsteadOf = '
                                     "https://github.com/antoniobruchidev/team-ai.git\n")
    subprocess.run(["/usr/bin/openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=127.0.0.1",
                    "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", str(WORK / "key.pem"), "-out",
                    str(WORK / "cert.pem")], check=True, capture_output=True)
    (WORK / "all.pem").write_text(Path("/etc/ssl/cert.pem").read_text() + (WORK / "cert.pem").read_text())
    site_has(OLD)

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args):
            super().__init__(*args, directory=str(served))

        def log_message(self, *args):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Quiet)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(WORK / "cert.pem", WORK / "key.pem")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def site_has(version: str) -> None:
    shutil.copy(WORK / f"served/v{version}/teamai.sh", WORK / "served/teamai.sh")


# --- a Mac as new as it can be made ---

def clean_mac() -> None:
    print(out("sw_vers; uname -m; echo; xcode-select -p; du -sh /Library/Developer/CommandLineTools; ls -d /Library/Developer/CommandLineTools /usr/local /opt/* 2>&1; "
              "ls -ld /etc/sudoers.d ~ ~/Library ~/Library/LaunchAgents 2>&1"))
    for place in ("/opt/homebrew", "/Library/Frameworks/Python.framework"):
        if Path(place).exists():
            out(f"sudo mv {place} {Path(place).parent}/away-{Path(place).name}")
    # macOS brings /usr/local, empty, and lets nobody move the folder itself.
    out("sudo mkdir -p /opt/away-local; sudo find /usr/local -mindepth 1 -maxdepth 1 -exec mv {} /opt/away-local/ ';'")
    left = out("ls -A /usr/local; ls /opt/homebrew/bin/git /usr/local/bin/git 2>/dev/null")
    check("Homebrew and all in /usr/local is out of the way", not left, left)
    for name in (".zshrc", ".zprofile", ".zshenv", ".bashrc", ".bash_profile", ".profile"):
        (HOME / name).unlink(missing_ok=True)
    out("rm -rf ~/.local/bin ~/.cargo ~/.pyenv; hash -r")


def take_git_away() -> bool:
    if not Path(TOOLS).exists():
        return check("this Mac has Apple's command line tools, to take away and bring back", False)
    out(f"sudo mv {TOOLS} {TOOLS_AWAY}; sudo mkdir -p /Applications/away; sudo mv /Applications/Xcode*.app /Applications/away/; "
        "sudo xcode-select --reset; sudo rm -f /var/db/xcode_select_link")
    shown = run("xcode-select -p")
    return check("without the tools, xcode-select -p says so and opens no dialog", shown.returncode != 0, shown)


def give_git_back() -> None:
    out(f"sudo mv {TOOLS_AWAY} {TOOLS}; sudo xcode-select --switch {TOOLS}")


# --- the terminal ---

# Nobody is there to see it; then the link is shown.
PLAIN = [*vm_test_driver.PLAIN, Answer(r"Did TeamAI open in your browser\? \[Y/n\] ?$", "n", limit=1)]


def terminal(name: str, command: str, answers: list[Answer], stop: Stop | None = None) -> Finished:
    """What a person sees who types the command in the Terminal app: a login zsh with nothing set beforehand."""
    print(f"----- {round(time.monotonic() - BEGAN)} s, {name}: {command}", flush=True)
    keep = {key: os.environ[key] for key in ("HOME", "USER", "LOGNAME", "TMPDIR") if key in os.environ}
    environment = {**keep, "SHELL": "/bin/zsh", "TERM": "xterm-256color", "LANG": "en_US.UTF-8", "TERM_PROGRAM": "Apple_Terminal",
                   "CURL_CA_BUNDLE": str(WORK / "all.pem")}
    whole = ["/usr/bin/env", "-i", *(f"{key}={value}" for key, value in environment.items()), "/bin/zsh", "-lic",
             f"setopt pipefail; {command}"]
    try:
        done = use_terminal(whole, answers, WORK / f"{name}.terminal.txt", stop=stop, silence_s=240, limit_s=900)
    except Unexpected as problem:
        print("\n".join(f"  {one.text.splitlines()[-1]} >>> {one.reply}" for one in problem.asked))
        check(f"{name}: every question was expected", False, problem)
        return Finished(-1, str(problem), problem.asked)
    print("\n".join(f"  | {line}" for line in done.text.splitlines()[-25:]), flush=True)
    return done


def kill_all(_keys) -> int:
    """Everything that this terminal started, at once and without a word. What was written stays, also what a computer
    that loses its power would forget: that case is not tried here."""
    table = [tuple(map(int, line.split())) for line in out("ps -axo pid=,ppid=").splitlines()]
    mine = {os.getpid()}
    while more := {pid for pid, parent in table if parent in mine} - mine:
        mine |= more
    for pid in sorted(mine - {os.getpid()}):
        run(f"kill -STOP {pid} || sudo kill -STOP {pid}")
    for pid in sorted(mine - {os.getpid()}):
        run(f"kill -KILL {pid} || sudo kill -KILL {pid}")
    return GONE


def killed_at(text: str) -> Stop:
    return Stop(lambda shown: text in shown, kill_all)


# --- looking ---

def api(method: str, path: str, body: object = None) -> dict:
    request = urllib.request.Request(f"http://127.0.0.1:7440/{path}", method=method, headers={
        "Authorization": f"Bearer {(CONFIG / 'owner_token').read_text().strip()}", "Content-Type": "application/json"},
        data=None if body is None else json.dumps(body).encode())
    with urllib.request.urlopen(request, timeout=30) as answer:
        return json.loads(answer.read() or b"null")


def answers() -> bool:
    return out("curl -sS -m 5 http://127.0.0.1:7440/healthz") == '{"ok":true}'


def wait(what, seconds: float = 90) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(1)
    return False


def job() -> dict[str, str]:
    return dict(re.findall(r"^\t([a-z ]+) = (.*)$", out(f"launchctl print gui/{os.getuid()}/{LABEL}"), re.MULTILINE)[::-1])


def mode(path: Path) -> str:
    return oct(path.stat().st_mode & 0o7777) if path.exists() else "not there"


def look(when: str, version: str, operator: bool = False) -> None:
    check(f"TeamAI answers {when}", wait(answers))
    found = job()
    command = out(f"ps -o command= -p {found.get('pid', 0)}")
    check(f"launchd runs it {when}", found.get("state") == "running" and "uvicorn app.main:app" in command, (found, command))
    check(f"it is version {version} {when}", f'version = "{version}"' in (APP / "backend/pyproject.toml").read_text())
    status = terminal(f"status-{len(list(WORK.glob('*.txt')))}", "teamai status", [])
    check(f"`teamai status` agrees {when}", status.code == 0 and f"TeamAI {version}" in status.text and "Sandbox: works" in status.text,
          status.text)
    sandbox = api("GET", "api/sandbox")
    check(f"GET /api/sandbox reports available and network {when}", sandbox["available"] is True and sandbox["network"] is True,
          sandbox)
    check(f".env is closed {when}", mode(APP / ".env") == "0o600", mode(APP / ".env"))
    check(f"the data and the tokens are closed {when}", mode(DATA) == "0o700" and mode(CONFIG / "owner_token") == "0o600",
          (mode(DATA), mode(CONFIG / "owner_token")))
    if operator:
        for program, open_one, closed in (("cat", APP / "backend/pyproject.toml", [APP / ".env", CONFIG / "owner_token"]),
                                          ("ls", APP / "backend/app", [DATA])):
            reads = lambda place: run(f"cd / && sudo -u {OPERATOR} -H /bin/{program} {shlex.quote(str(place))}")  # noqa: E731,B023
            control = reads(open_one)
            if not check(f"the Operator can use {program} on what is open to it {when}", control.returncode == 0 and control.stdout, control):
                continue  # then a refusal below would prove nothing
            for place in closed:
                shown = reads(place)
                check(f"the Operator cannot read {place.name} {when}", shown.returncode != 0 and not shown.stdout
                      and "Permission denied" in shown.stderr, shown)
    python = Path(os.path.realpath(APP / "backend/.venv/bin/python"))
    check(f"it uses its own Python, which only the person can change {when}",
          python.is_relative_to(ROOT / "python") and not out(f"find {ROOT}/python -perm +022 ! -type l | head -3"), python)


def a_code_step(when: str) -> None:
    api("POST", "api/workflows/import", RUNS) if when == "after the install" else None
    made = api("POST", "api/workflows/has-a-history/runs", {})
    status = lambda: api("GET", f"api/runs/{made['id']}")  # noqa: E731
    wait(lambda: status()["run"]["status"] not in ("pending", "queued", "running"))
    found = status()
    check(f"a code step runs in the sandbox {when}",
          found["run"]["status"] == "completed" and "WORDS OF THE PERSON" in json.dumps(found), json.dumps(found))


def runs_as(number: str) -> str:
    """What runs as that user, by its real or its effective number: also when the user is gone."""
    return out(f"ps -axww -o uid=,ruid=,pid=,ppid=,lstart=,command= | awk '$1 == {number} || $2 == {number}'")


def nothing_runs_as(number: str, when: str) -> None:
    for seconds in (0, 45):
        time.sleep(seconds)
        left = runs_as(number)
        check(f"nothing runs as the Operator's removed user {seconds} s after {when}", number.isdigit() and not left, left or number)


HERE_BEFORE: set[str] = set()  # such as a harness.go of the Go that GitHub's Macs have


def leftovers() -> set[str]:
    names = out("sudo find /opt /usr/local /Library /private/var/lib /private/var/db /private/etc /private/tmp /private/var/folders "
                f"/private/var/root /private/var/at {HOME} -xdev \\( -path {HOME}/work -o -path {WORK} -o -path '{HOME}/actions-runner*' "
                "-o -path '/Library/Developer/*' -o -path '/opt/away-*' -o -path '/usr/away-*' \\) -prune -o \\( -iname '*teamai*' -o "
                "-iname '*harness*' \\) -print -prune 2>/dev/null")
    found = {name for name in names.splitlines() if not Path(name).is_relative_to(SOURCE)}
    for kind in ("Users", "Groups"):
        if run(f"dscl . -read /{kind}/{OPERATOR}").returncode == 0:
            found.add(f"{kind}: {OPERATOR}")
    if run(f"launchctl print gui/{os.getuid()}/{LABEL}").returncode == 0:
        found.add("the job")
    if run(f"sudo grep -s {OPERATOR} /private/var/at/cron.deny /private/var/at/at.deny").returncode == 0:
        found.add("the Operator's name in cron.deny or at.deny")
    for file in (SSHD_DENY, PROFILE, f"/private/var/at/tabs/{OPERATOR}"):
        if run(f"sudo test -e {file}").returncode == 0:
            found.add(file)
    return found


# --- the scenarios ---

def refusals() -> None:
    before = leftovers()
    HERE_BEFORE.update(before)
    note(f"names like TeamAI's that this Mac had before: {sorted(before)}")
    done = terminal("root", f"sudo CURL_CA_BUNDLE={WORK}/all.pem /bin/bash -c {shlex.quote(COMMAND)}", [])
    check("root is refused", done.code == 1 and "root" in done.text, done)
    shown = subprocess.run(["/bin/bash", "-c", COMMAND], capture_output=True, text=True, start_new_session=True, timeout=60,
                           env={**os.environ, "CURL_CA_BUNDLE": str(WORK / "all.pem")}, stdin=subprocess.DEVNULL)
    check("without a terminal it is refused", shown.returncode == 1 and "terminal" in shown.stdout + shown.stderr, shown)
    with socket.socket() as taken:
        taken.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        taken.bind(("127.0.0.1", 7440))
        taken.listen()
        done = terminal("port", COMMAND, [])
        check("a taken port is refused", done.code == 1 and "Port 7440" in done.text, done)
    check("a refusal changed nothing", leftovers() == before and not ROOT.exists(), leftovers() - before)


def no_administrator() -> None:
    """The person of this Mac's desktop, without the right to administer it: out of the group admin, and out of GitHub's
    own sudo rule. sudo asks for root's password here, as in with_a_password, so that it is the right one and the account
    is what sudo refuses. A program of root's that started before gives the right back, also when this one ends early."""
    user, back, script = os.environ["USER"], WORK / "give-back", WORK / "give-back.sh"
    back.unlink(missing_ok=True)
    script.write_text(f"""for i in $(seq 600); do [ -e {back} ] && break; sleep 1; done
dseditgroup -o edit -a {user} -t user admin; mv {RULES_AWAY}/* /private/etc/sudoers.d/; rmdir {RULES_AWAY}
rm -f {RULE}; dscacheutil -flushcache\n""")
    (WORK / "rule").write_text("Defaults rootpw, timestamp_timeout=0\n")
    before, files = leftovers(), set(HOME.iterdir()) | set((HOME / ".config").glob("*")) | set((HOME / "Library").iterdir())
    root = subprocess.Popen(["sudo", "/bin/sh", str(script)], start_new_session=True)
    time.sleep(1)
    try:
        out(f"sudo dscl . -passwd /Users/root {SECRET}; sudo install -m 440 -o root -g wheel {WORK}/rule {RULE}; sudo mkdir -p {RULES_AWAY}; "
            f"sudo /bin/sh -c 'for f in $(grep -l NOPASSWD /private/etc/sudoers.d/*); do mv $f {RULES_AWAY}/; done; "
            f"dseditgroup -o edit -d {user} -t user admin; dscacheutil -flushcache'; sudo -k")
        shown = run("dseditgroup -o checkmember -m $USER admin; sudo -n true; echo; id -u")
        if not check("the person is no administrator now, and may not use sudo", "NOT a member" in shown.stdout
                     and run("sudo -n true").returncode != 0, shown):
            return
        done = terminal("no-administrator", COMMAND, [Answer(r"[Pp]assword:? ?$", SECRET, secret=True, limit=3)])
        said = " ".join(done.text.split())
        check("without administrator rights the installer stops", done.code == 1 and "Traceback" not in said, done)
        check("sudo itself refused the account, not the password", f"user {user} may not run sudo" in said
              or f"{user} is not in the sudoers file" in said, done.text)
        note(f"sudo asked it for a password {len(done.asked)} times")
        check("it says that the account is no administrator, and where to change that", "your account is not an administrator of this Mac"
              in said and "Users & Groups" in said, done.text)
        check("and has asked for nothing else", all("assword" in one.text for one in done.asked), done.asked)
        check("it left no folder of its own", not ROOT.exists())
    finally:
        back.touch()
        root.wait(60)
        back.unlink(missing_ok=True)
    check("the person is an administrator again", run("sudo -k; sudo -n true").returncode == 0)
    now = set(HOME.iterdir()) | set((HOME / ".config").glob("*")) | set((HOME / "Library").iterdir())
    check("nothing is left behind", leftovers() == before and now == files, (leftovers() ^ before, now ^ files))


def install() -> None:
    """Cut twice, once while Python is on its way and once while the environment is made."""
    away = take_git_away()

    def tools_come(_keys):
        note(f"while it waited: {out('ps -axo comm= | grep -i install.command.line | head -2')}")
        give_git_back()
    first = Answer(OPEN_GIT.question, "y", limit=1)
    # A wait of the installer is no question: it goes on once git is there.
    stop = Stop(lambda shown: "waits here and goes on by itself" in shown, tools_come)
    done = terminal("1-git", COMMAND, [first, Answer(r"Run (it|them)\? \[y/N\] ?$", "n")], stop=stop) if away else None
    if done:
        check("it waited for git, went on, and stopped at a no", "git is here." in done.text and "To continue" in done.text.replace(
            "run the same command again", "To continue"), done.text)
    done = terminal("2-cut", COMMAND, PLAIN, stop=killed_at("Downloading Python"))
    check("it was killed while it downloaded Python", done.code == GONE, done.text[-500:])
    done = terminal("3-cut", COMMAND, PLAIN, stop=killed_at("Python environment"))
    check("it was killed while it made the environment", done.code == GONE and not APP.exists(), done.text[-1500:])
    folder = AGENT.parent
    folder.mkdir(exist_ok=True)
    out(f"sudo chown root {folder}; sudo chmod 755 {folder}")
    done = terminal("3-root", COMMAND, PLAIN)
    repair = re.search(rf"^  (sudo chown \S+ {re.escape(str(folder))})$", done.text, re.MULTILINE)
    check("a LaunchAgents folder of root's is told with its repair", done.code == 1 and repair and "To continue, run the same" not in
          done.text, done.text[-1500:])
    out(repair[1] if repair else f"sudo chown {os.getuid()} {folder}")
    done = terminal("4-install", COMMAND, PLAIN)
    check("the install goes on to its end", done.code == 0 and "TeamAI 0.4.0 is installed" in done.text, done.text)
    check("it says that TeamAI starts at the login and not before", "when you log in to this Mac, not before" in done.text)
    commands = re.findall(r"^    (sudo .*)$", done.text, re.MULTILINE)
    note(f"sudo commands shown by the last run: {commands}")
    look("after the install", OLD)
    a_code_step("after the install")
    log = HOME / "Library/Logs/TeamAI/teamai.log"
    check("its log is there and closed", mode(log) == "0o600" and "Uvicorn running" in log.read_text(), mode(log))
    old = job().get("pid")
    out(f"kill -9 {old}")
    check("after a crash launchd starts it again", wait(lambda: job().get("pid") not in (None, old) and answers(), 60), job())


def again() -> None:
    pid = job().get("pid")
    done = terminal("again", COMMAND, [])
    check("running it again changes nothing and asks nothing", done.code == 0 and not done.asked and "already installed" in done.text
          and job().get("pid") == pid, done.text)


def make_claude() -> None:
    claude = HOME / ".local/bin/claude"
    claude.parent.mkdir(parents=True, exist_ok=True)
    claude.write_text(STAND_IN)
    claude.chmod(0o755)


def operator() -> None:
    make_claude()
    setup = [Answer(r"What do you want to set up\?[\s\S]*Choose \[\d+\]: ?$", "subscription", limit=1),
             Answer(r"What do you want to set up\?[\s\S]*Choose \[\d+\]: ?$", "nothing", limit=1),
             Answer(r"Which one do you want to connect\?[\s\S]*Choose \[\d+\]: ?$", "both", limit=1),
             Answer(r"May the super-operator read[^\n]*\[Y/n\] ?$", "", limit=1),
             Answer(r"user in to Codex[\s\S]*Run it\? \[y/N\] ?$", "n", limit=1),  # it needs an account
             Answer(r"What now\?[\s\S]*Choose \[\d+\]: ?$", "continue", limit=1), ALLOW, *YES_TO_SUDO]
    done = terminal("setup", "teamai setup", setup)
    told, asked = done.text.find(SSHD_DENY.removeprefix("/private")), done.text.find("setup-operator-user-macos.sh")
    check("the file for SSH is told before sudo writes it", 0 <= told < asked, (told, asked))
    check("SSH is closed to the Operator, and its programs have their profile",
          f"DenyUsers {OPERATOR}" in out(f"sudo cat {SSHD_DENY}") and run(f"sudo test -s {PROFILE}").returncode == 0)
    around = re.findall(r"^HARNESS_OPERATOR_(?:CLAUDE|CODEX|OPENCODE|SUDO)\b.*", (APP / ".env").read_text(), re.MULTILINE)
    check("no setting goes around the Operator's own session", not around, around)
    way = "/private/var/lib/harness/bin/run-as-operator"
    check("Claude and Codex start only in the Operator's own session", f"sudo {way} claude auth login" in done.text
          and f"sudo {way} codex login --device-auth" in done.text and f"-u {OPERATOR} -H /private/var/lib/{OPERATOR}/.local" not in done.text,
          done.text)
    check("`teamai setup` sets the Operator up", done.code == 0 and "Claude Code is signed in for the Operator" in done.text, done.text)
    check("Codex is the Mac's, and its sandbox works", "sandbox does not work" not in done.text
          and "0.169.1" in out(f"cd / && sudo -u {OPERATOR} -H /private/var/lib/{OPERATOR}/.local/bin/codex --version"), done.text[-1500:])
    asked = out(f"cd {APP}/backend && .venv/bin/python -c 'from app.operator.agents.codex_config import supported; "
                "print(supported(\"0.169.1\"), supported(\"0.169.99\"))'")
    check("the installed TeamAI has the list of the Codex versions that were checked on a Mac", asked == "True False", asked)
    look("after `teamai setup`", OLD, operator=True)
    check("the running TeamAI may look into the Operator's repos without a new login",
          run("ls /private/var/lib/harness/repos").returncode == 0)
    script = """set -e; cd /private/var/lib/harness/repos; git init -q demo; cd demo; echo text >file; ln file linked
ln -s /etc/hosts outside; git add .; git commit -qm 'by the Operator'; mkdir -p ~/.claude/projects/x; echo '{"talk": 1}' >~/.claude/projects/x/one.jsonl"""
    made = run(f"cd / && sudo -u {OPERATOR} -H /bin/bash -c {shlex.quote(script)}")
    out("mkdir -p /private/var/lib/harness/operator/own && echo note >/private/var/lib/harness/operator/own/note.md")
    check("the Operator has made something", made.returncode == 0, made)


def its_programs() -> None:
    """What an uninstall waits for: the Operator's own programs by their files, whatever they call themselves."""
    code = ("import sys, tempfile; from pathlib import Path; from app.installer import mac, system; "
            f"print(mac.programs_of(system.System(Path(tempfile.mkdtemp()) / 'log'), '{OPERATOR}'))")
    ask = lambda: out(f"cd {APP}/backend && .venv/bin/python -c {shlex.quote(code)}")  # noqa: E731
    one = subprocess.Popen(["/bin/bash", "-c", f"cd / && sudo -u {OPERATOR} -H /bin/bash -c 'exec -a /usr/libexec/not-apples /bin/sleep 40'"])
    found = wait(lambda: "/bin/sleep" in ask(), 15)
    check("a program of the Operator's that calls itself Apple's is found", found, ask())
    out(f"sudo pkill -KILL -u {OPERATOR} sleep; sudo pkill -KILL -U {OPERATOR}")
    one.wait()
    check("and without one, macOS's own helpers do not count", wait(lambda: ask() == "[]", 15), ask())


def upgrade_fails() -> None:
    site_has(BROKEN)
    done = terminal("broken", COMMAND, UPGRADE)
    check("a release that does not start goes back", done.code == 1 and "TeamAI 0.4.0 runs again" in done.text
          and "scratch: this release does not start" in done.text, done.text)
    check("with the data as it was", not (DATA / "written-by-the-broken-release").exists()
          and Path("/private/var/lib/harness/operator/own/note.md").exists())
    look("after the failed upgrade", OLD, operator=True)


def upgrade() -> None:
    site_has(NEWER)
    done = terminal("cut-upgrade", COMMAND, UPGRADE, stop=killed_at("making a backup of your data"))
    check("the upgrade was killed", done.code == GONE and (ROOT / "upgrade.json").exists(), done.text[-1500:])
    done = terminal("upgrade", COMMAND, UPGRADE)
    check("it is put right and then done", done.code == 0 and "was upgraded from 0.4.0 to 0.4.1" in done.text, done.text)
    look("after the upgrade", NEWER, operator=True)
    a_code_step("after the upgrade")
    pythons = [path.name for path in (ROOT / "python").iterdir()]
    check("only the new Python is left", len(pythons) == 1 and OLD_BUILD[0] not in pythons[0], pythons)
    made = run(f"cd / && sudo -u {OPERATOR} -H /private/var/lib/{OPERATOR}/mcp-venv/bin/python -c "
               "'import httpx, websockets, sys; print(sys.base_prefix)'")
    check("the Operator's environment uses it too", made.returncode == 0 and made.stdout.strip().endswith(pythons[0]), made)


def linked() -> None:
    """The person moves the data folder and leaves a link in its place."""
    real = HOME / "moved data"
    out(f"launchctl bootout gui/{os.getuid()}/{LABEL}")
    wait(lambda: not job(), 40)
    DATA.rename(real)
    DATA.symlink_to(real)
    done = terminal("linked", COMMAND, [ALLOW, *YES_TO_SUDO])
    check("a data folder behind a link is told", done.code == 0 and f"it really is {real}" in done.text, done.text)
    look("with a data folder behind a link", NEWER)
    a_code_step("with a data folder behind a link")
    out(f"launchctl bootout gui/{os.getuid()}/{LABEL}")
    wait(lambda: not job(), 40)
    DATA.unlink()
    real.rename(DATA)
    done = terminal("unlinked", COMMAND, [ALLOW, *YES_TO_SUDO])
    check("and back again", done.code == 0 and wait(answers), done.text)


def uninstall() -> None:
    scratch = Path("/private/tmp/teamai-sbx-left-by-a-crash")
    scratch.mkdir(exist_ok=True)
    number = out(f"id -u {OPERATOR}")
    note(f"what runs as the Operator before the uninstall: {runs_as(number)}")
    done = terminal("cut-uninstall", "teamai uninstall", KEEP, stop=killed_at("Removing the Operator's user"))
    check("the uninstall was killed", done.code == GONE, done.text[-1500:])
    time.sleep(3)
    done = terminal("uninstall", "teamai uninstall", KEEP)
    nothing_runs_as(number, "the uninstall")
    check("the next one finishes it", done.code == 0 and "Your data is still here" in done.text, done.text)
    left = leftovers() - HERE_BEFORE
    named = {str(DATA), str(CONFIG), str(HOME / ".local/share/harness"), str(HOME / ".local/state/teamai"),
             str(HOME / ".local/share/teamai-backups")}
    check("only what it named is left", left <= named, left - named)
    check("the file for SSH, the profile and the cron table are gone",
          all(run(f"sudo test -e {file}").returncode == 1 for file in (SSHD_DENY, PROFILE, f"/private/var/at/tabs/{OPERATOR}")))
    tars = sorted((DATA / "operator-archive").glob("*.tar"))
    names = [name for tar in tars for name in tarfile.open(tar).getnames()]
    check("the Operator's files are in the copy, without the sign-in", {"repos/demo/linked", "operator/own/note.md",
          ".claude/projects/x/one.jsonl"} <= set(names) and not any("credentials" in name for name in names), (tars, names[:40]))


def come_back() -> None:
    answers_again = [Answer(r"Which one do you want to connect\?[\s\S]*Choose \[\d+\]: ?$", "claude", limit=1),
                     Answer(r"May the super-operator read[^\n]*\[Y/n\] ?$", "", limit=1), ALLOW, *PLAIN]
    done = terminal("back", COMMAND, answers_again)
    check("a new install takes the data up again", done.code == 0, done.text)
    look("after coming back", NEWER, operator=True)
    check("the workflow and its runs are there", any(flow["slug"] == "has-a-history" for flow in api("GET", "api/workflows")))
    back = out(f"cd / && sudo -u {OPERATOR} -H /bin/ls /private/var/lib/harness/repos/demo; cat /private/var/lib/harness/operator/own/note.md")
    check("so are the Operator's files", "linked" in back and "note" in back, back)
    number = out(f"id -u {OPERATOR}")
    done = terminal("delete", "teamai uninstall", DELETE)
    nothing_runs_as(number, "an uninstall with `delete`")
    left = leftovers() - HERE_BEFORE
    check("with `delete` nothing is left", done.code == 0 and not left, (left, done.text))
    note(f"what else stays: {out('ls -ld /usr/local/bin /private/var/lib 2>&1')}")


# --- without an Operator ---

def alone() -> None:
    """Without Claude or Codex, so the uninstall has no user to remove and deletes its own Python right away."""
    site_has(OLD)
    done = terminal("alone", COMMAND, PLAIN)
    check("a new install without an Operator ends well", done.code == 0, done.text)
    for scenario in (started_by_hand, voice_elsewhere, homebrews_git):
        print(f"\n----- {scenario.__name__}", flush=True)
        scenario()
    done = terminal("alone-delete", "teamai uninstall", DELETE)
    left = leftovers() - HERE_BEFORE
    check("with `delete` and no Operator nothing is left either", done.code == 0 and not left and "Traceback" not in done.text,
          (left, done.text))


def started_by_hand() -> None:
    """What `teamai open` tells a person to type, typed."""
    def told(name: str) -> tuple[str, str]:
        text = terminal(name, "teamai open", []).text
        found = re.search(r"(launchctl (?:enable|bootstrap|kickstart) .*)$", text, re.MULTILINE)
        return text, found[1] if found else "false"
    service = f"gui/{os.getuid()}/{LABEL}"
    for how, stop in (("stopped", f"launchctl bootout {service}"),
                      ("switched off", f"launchctl bootout {service}; launchctl disable {service}")):
        out(stop)
        wait(lambda: not job(), 40)
        text, command = told(f"open-{how.replace(' ', '-')}")
        shown = run(command)
        check(f"one that was {how} starts with the command that is shown", shown.returncode == 0 and wait(answers), (text, shown))
    program, away = APP / "backend/app/main.py", APP / "backend/app/main.away"
    program.rename(away)
    out(f"kill -9 {job().get('pid')}")
    wait(lambda: "pid" not in job() and int(job().get("runs", 0)) > 2, 60)
    text, command = told("open-failing")
    look_at = re.search(r"run: (tail .*)$", text, re.MULTILINE)
    check("one that keeps failing is told as that, with its log", "keeps failing" in text and look_at
          and "app.main" in out(look_at[1]), (text, job()))
    away.rename(program)
    shown = run(command)
    check("and once it is repaired, starts with the command that is shown", shown.returncode == 0 and wait(answers), (text, shown))


class VoiceService(http.server.BaseHTTPRequestHandler):
    """In the place of transcribe. It hangs up on TeamAI the first time, as a network that macOS keeps closed."""
    clips: list[str] = []
    refused = 0

    def answer(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        by_teamai = "httpx" in self.headers.get("User-Agent", "")
        if by_teamai and not VoiceService.refused:
            VoiceService.refused += 1
            self.close_connection = True
            return
        if self.path == "/v1/audio/transcriptions":
            self.clips.append("TeamAI" if by_teamai else "the terminal")
        body = json.dumps({"ok": True, "model": "a stand-in", "loaded": True, "data": [], "text":
                           "weather workflow lunch summary bicycle garden chain kitchen"}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = answer

    def log_message(self, *args) -> None:
        pass


def voice_elsewhere() -> None:
    server = http.server.ThreadingHTTPServer(("0.0.0.0", 7391), VoiceService)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    interface = out("route -n get default | sed -n 's/.*interface: //p'")
    address = f"http://{out(f'ipconfig getifaddr {interface}')}:7391"
    done = terminal("voice", "teamai setup", [
        Answer(r"What do you want to set up\?[\s\S]*Choose \[\d+\]: ?$", "voice", limit=1),
        Answer(r"What do you want to set up\?[\s\S]*Choose \[\d+\]: ?$", "nothing", limit=1),
        Answer(r"by voice\? \[y/N\] ?$", "y", limit=1), Answer(r"Which transcribe service[\s\S]*Choose \[\d+\]: ?$", "other", limit=1),
        Answer(r"The service's address[^\n]*: ?$", address, limit=1), Answer(r"Use it anyway\? \[y/N\] ?$", "y", limit=1),
        Answer(r"The service's token[^\n]*: ?$", "a-token", secret=True, limit=1),
        Answer(r"What now\?[\s\S]*Choose \[\d+\]: ?$", "again", limit=1)])
    check("voice on another computer is tested by the running TeamAI, not only by the terminal",
          done.code == 0 and "Voice works" in done.text and VoiceService.clips == ["the terminal", "TeamAI"], (VoiceService.clips, done.text))
    check("when only TeamAI does not reach it, it says where macOS allows that", VoiceService.refused == 1
          and "Privacy & Security, Local Network" in done.text, done.text)
    server.shutdown()
    server.server_close()
    try_the_local_network(interface)


def try_the_local_network(interface: str) -> None:
    """Whether this Mac shows what macOS 15 and later do: a background program that nobody allowed is kept from the
    network's own addresses, and the terminal is not. Only noted: GitHub's Macs may be set up to allow it."""
    router = out("route -n get default | sed -n 's/.*gateway: //p'")
    code = (f"import socket, time\nfound = []\nfor port in (22, 53, 80, 443, 445):\n"
            f"    try:\n        socket.create_connection(({router!r}, port), 3).close(); found.append(f'{{port}} reached')\n"
            "    except OSError as error: found.append(f'{port} {error}')\nprint(', '.join(found), flush=True); time.sleep(5)\n")
    program, agent, shown = WORK / "network.py", WORK / "network.plist", WORK / "network.txt"
    program.write_text(code)
    python = APP / "backend/.venv/bin/python"
    from_terminal = out(f"{python} {program}")
    agent.write_text(f"""<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict><key>Label</key><string>network-probe</string>
<key>ProgramArguments</key><array><string>{python}</string><string>{program}</string></array><key>RunAtLoad</key><true/>
<key>StandardOutPath</key><string>{shown}</string></dict></plist>""")
    out(f"launchctl bootstrap gui/{os.getuid()} {agent}")
    wait(lambda: shown.exists() and shown.read_text(), 40)
    note(f"the router at {interface}: from the terminal {from_terminal}; from a LaunchAgent "
         f"{shown.read_text().strip() if shown.exists() else 'nothing was said'}")
    out(f"launchctl bootout gui/{os.getuid()}/network-probe")


def homebrews_git() -> None:
    """Apple's git refuses, as after an update of Xcode, and Homebrew's works."""
    apples, brew = f"{TOOLS}/usr/bin", "/opt/homebrew/bin"
    (WORK / "git").write_text("#!/bin/sh\necho You have not agreed to the Xcode license agreements >&2\nexit 69\n")
    out(f"sudo cp -p {apples}/git {apples}/git-real; sudo install -m 755 {WORK}/git {apples}/git; sudo mkdir -p {brew}; "
        f"sudo ln -s {apples}/git-real {brew}/git; sudo ln -s {apples}/git-real {brew}/git-upload-pack")
    refuses = run("/usr/bin/git --version")
    check("Apple's git refuses", refuses.returncode == 69, refuses)
    site_has(NEWER)
    settings = APP / "config/models.yaml"
    settings.write_text(settings.read_text().replace("https://api.together.xyz/v1", "https://example.com/mine"))
    done = terminal("homebrew", COMMAND, UPGRADE)
    check("an upgrade works with Homebrew's git", done.code == 0 and "was upgraded from 0.4.0 to 0.4.1" in done.text, done.text)
    check("and the changed settings are kept", "https://example.com/mine" in settings.read_text(), settings.read_text()[-300:])
    out(f"sudo mv {apples}/git-real {apples}/git; sudo rm -rf /opt/homebrew")


# --- where sudo asks ---

SECRET, RULE, RULES_AWAY = "only-on-this-throwaway-mac", "/private/etc/sudoers.d/00-asks", "/private/etc/sudoers-away"


def with_a_password() -> None:
    """The password is root's, because GitHub's account keeps its own. sudo asks for every command, as after five
    minutes on a person's Mac. The last rule that fits counts, so the Operator's must sort after this one."""
    rule = f"Defaults rootpw, timestamp_timeout=0\n{os.environ['USER']} ALL=(ALL) PASSWD: ALL\n"
    (WORK / "rule").write_text(rule)
    out(f"sudo dscl . -passwd /Users/root {SECRET}; sudo install -m 440 -o root -g wheel {WORK}/rule {RULE}; sudo mkdir -p {RULES_AWAY}; "
        f"sudo /bin/sh -c 'for f in $(grep -l NOPASSWD /private/etc/sudoers.d/*); do mv $f {RULES_AWAY}/; done'; sudo -k")
    try:
        if not check("sudo now needs a password", run("sudo -n true").returncode != 0):
            return
        asks = lambda one: one.text.lower().endswith("password:")  # noqa: E731
        password = lambda: Answer(r"[Pp]assword:? ?$", SECRET, secret=True, limit=80)  # noqa: E731
        site_has(OLD)
        done = terminal("p1-install", COMMAND, [password(), *PLAIN])
        check("an install with a password ends well", done.code == 0 and wait(answers), done.text)
        first = next((one.text for one in done.asked if asks(one)), "")
        explained = "the one you log in to this Mac with. Nothing shows while you type"
        check("before the first question for it, it says which password and that nothing shows", explained in " ".join(first.split()), first)
        make_claude()
        done = terminal("p2-setup", "teamai setup", [password(),
            Answer(r"What do you want to set up\?[\s\S]*Choose \[\d+\]: ?$", "subscription", limit=1),
            Answer(r"What do you want to set up\?[\s\S]*Choose \[\d+\]: ?$", "nothing", limit=1),
            Answer(r"Which one do you want to connect\?[\s\S]*Choose \[\d+\]: ?$", "claude", limit=1),
            Answer(r"May the super-operator read[^\n]*\[Y/n\] ?$", "", limit=1), ALLOW, *YES_TO_SUDO])
        check("the Operator is set up with a password", done.code == 0 and "Claude Code is signed in for the Operator" in done.text, done.text)
        out("mkdir -p /private/var/lib/harness/operator/own && echo note >/private/var/lib/harness/operator/own/note.md")
        site_has(NEWER)
        done = terminal("p3-upgrade", COMMAND, [password(), *UPGRADE])
        check("an upgrade with a password ends well", done.code == 0 and "was upgraded from 0.4.0 to 0.4.1" in done.text and wait(answers),
              done.text)
        asked = [sum(map(asks, done.asked))]
        done = terminal("p4-uninstall", "teamai uninstall", [password(), *KEEP])
        asked.append(sum(map(asks, done.asked)))
        check("an uninstall with a password ends well", done.code == 0 and "Your data is still here" in done.text, done.text)
        note(f"how often the upgrade and the uninstall asked for the password: {asked}")
        tars = sorted((DATA / "operator-archive").glob("*.tar"))
        check("and has kept the Operator's files", any("operator/own/note.md" in tarfile.open(tar).getnames() for tar in tars), tars)
    finally:
        out(f"echo {SECRET} | sudo -S /bin/sh -c 'mv {RULES_AWAY}/* /private/etc/sudoers.d/; rmdir {RULES_AWAY}; rm -f {RULE}'")
    check("sudo without a password is back", run("sudo -k; sudo -n true").returncode == 0)
    left = leftovers() - HERE_BEFORE
    named = {str(DATA), str(CONFIG), str(HOME / ".local/share/harness"), str(HOME / ".local/state/teamai"),
             str(HOME / ".local/share/teamai-backups")}
    check("only what it named is left, with a password too", left <= named, left - named)


def main() -> int:
    if sys.platform != "darwin" or os.environ.get("CI") != "true":
        print("only for a throwaway Mac in CI", file=sys.stderr)
        return 2
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    make_releases(Path(sys.argv[1]).resolve())
    clean_mac()
    for scenario in (refusals, no_administrator, install, again, operator, its_programs, upgrade_fails, upgrade, linked, uninstall, come_back, alone,
                     with_a_password):
        print(f"\n===== {scenario.__name__}", flush=True)
        try:
            scenario()
        except Exception as error:  # noqa: BLE001  (the other scenarios still say something)
            check(f"{scenario.__name__} ran to its end", False, repr(error))
            if scenario is install:
                break
    log = HOME / "Library/Logs/TeamAI/teamai.log"
    if failed and log.exists():
        print("\n===== the end of TeamAI's log\n" + "\n".join(log.read_text(errors="replace").splitlines()[-40:]))
    print(f"\n{len(failed)} checks failed" + "".join(f"\n  {name}" for name in failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
