#!/usr/bin/env python3
"""Installs TeamAI for real on a throwaway Mac in CI, through a terminal as a person would, and then looks at the
Mac: refusals, a missing git, an install that is killed twice, running it again, the Operator, a release that does not
start, an upgrade that is killed, an upgrade with another Python, uninstalling with and without the data.

    python3.13 scripts/macos/test-installer.py FRONTEND.tar.gz

The releases are made here from the checked out commit; the web pages come built. It prints PASS or FAIL for each
check, and all that the terminals showed is in ~/teamai-test. What a CI Mac has and a new one lacks is moved away
first: Homebrew, Python, and for the first install Apple's developer tools. What stays different: sudo asks for no
password, and nobody sits at the screen."""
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
    print(out("sw_vers; uname -m; echo; xcode-select -p; ls -d /Library/Developer/CommandLineTools /usr/local /opt/* 2>&1; "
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
    """As when the computer loses its power: everything that this terminal started, at once and without a word."""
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
        for file in (APP / ".env", CONFIG / "owner_token", DATA):
            check(f"the Operator cannot read {file.name} {when}",
                  run(f"cd / && sudo -u {OPERATOR} -H /bin/cat {file} || sudo -u {OPERATOR} -H /bin/ls {file}/").returncode != 0)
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


def operator() -> None:
    claude = HOME / ".local/bin/claude"
    claude.parent.mkdir(parents=True, exist_ok=True)
    claude.write_text(STAND_IN)
    claude.chmod(0o755)
    setup = [Answer(r"What do you want to set up\?[\s\S]*Choose \[\d+\]: ?$", "subscription", limit=1),
             Answer(r"What do you want to set up\?[\s\S]*Choose \[\d+\]: ?$", "nothing", limit=1),
             Answer(r"Which one do you want to connect\?[\s\S]*Choose \[\d+\]: ?$", "both", limit=1),
             Answer(r"May the super-operator read[^\n]*\[Y/n\] ?$", "", limit=1),
             Answer(r"user in to Codex[\s\S]*Run it\? \[y/N\] ?$", "n", limit=1),  # it needs an account
             Answer(r"What now\?[\s\S]*Choose \[\d+\]: ?$", "continue", limit=1), ALLOW, *YES_TO_SUDO]
    done = terminal("setup", "teamai setup", setup)
    way = "/private/var/lib/harness/bin/run-as-operator"
    check("Claude and Codex start only in the Operator's own session", f"sudo {way} claude auth login" in done.text
          and f"sudo {way} codex login --device-auth" in done.text and f"-u {OPERATOR} -H /private/var/lib/{OPERATOR}/.local" not in done.text,
          done.text)
    check("`teamai setup` sets the Operator up", done.code == 0 and "Claude Code is signed in for the Operator" in done.text, done.text)
    check("Codex is the Mac's, and its sandbox works", "sandbox does not work" not in done.text
          and "0.169.1" in out(f"cd / && sudo -u {OPERATOR} -H /private/var/lib/{OPERATOR}/.local/bin/codex --version"), done.text[-1500:])
    look("after `teamai setup`", OLD, operator=True)
    check("the running TeamAI may look into the Operator's repos without a new login",
          run("ls /private/var/lib/harness/repos").returncode == 0)
    script = """set -e; cd /private/var/lib/harness/repos; git init -q demo; cd demo; echo text >file; ln file linked
ln -s /etc/hosts outside; git add .; git commit -qm 'by the Operator'; mkdir -p ~/.claude/projects/x; echo '{"talk": 1}' >~/.claude/projects/x/one.jsonl"""
    made = run(f"cd / && sudo -u {OPERATOR} -H /bin/bash -c {shlex.quote(script)}")
    out("mkdir -p /private/var/lib/harness/operator/own && echo note >/private/var/lib/harness/operator/own/note.md")
    check("the Operator has made something", made.returncode == 0, made)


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
    done = terminal("cut-uninstall", "teamai uninstall", KEEP, stop=killed_at("Removing the Operator's user"))
    check("the uninstall was killed", done.code == GONE, done.text[-1500:])
    time.sleep(3)
    done = terminal("uninstall", "teamai uninstall", KEEP)
    check("the next one finishes it", done.code == 0 and "Your data is still here" in done.text, done.text)
    left = leftovers() - HERE_BEFORE
    named = {str(DATA), str(CONFIG), str(HOME / ".local/share/harness"), str(HOME / ".local/state/teamai"),
             str(HOME / ".local/share/teamai-backups")}
    check("only what it named is left", left <= named, left - named)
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
    done = terminal("delete", "teamai uninstall", DELETE)
    left = leftovers() - HERE_BEFORE
    check("with `delete` nothing is left", done.code == 0 and not left, (left, done.text))
    note(f"what else stays: {out('ls -ld /usr/local/bin /private/var/lib 2>&1')}")


def main() -> int:
    if sys.platform != "darwin" or os.environ.get("CI") != "true":
        print("only for a throwaway Mac in CI", file=sys.stderr)
        return 2
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    make_releases(Path(sys.argv[1]).resolve())
    clean_mac()
    for scenario in (refusals, install, again, operator, upgrade_fails, upgrade, linked, uninstall, come_back):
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
