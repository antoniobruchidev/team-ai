"""Claude Code and Codex for TeamAI's Operator: getting them, setting up the Operator's own user with
scripts/setup-operator-user.sh (on a Mac setup-operator-user-macos.sh), and signing that user in.

The commands that only look something up as the Operator's user, LOOK_UPS, are shown and allowed
together, once, before the first of them runs. `sudo -n` keeps them from asking for a password.
Every other sudo command asks for itself, through System.sudo."""
import base64
import hashlib
import http.client
import json
import os
import platform
import re
import shlex
import shutil
import tarfile
import urllib.error
import urllib.request
import zlib
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING

from . import mac, service
from .state import Paths, State, env_get, env_set
from .system import TIMED_OUT, Declined, Result, StepFailed, System

if TYPE_CHECKING:
    from .cli import Ctx

CODEX_VERSION = "0.169.1"  # one that app.operator.agents.codex_config supports
_CODEX_FILES = "https://registry.npmjs.org/@openai/codex/-/codex-"
CODEX = {  # architecture: address, integrity (as the npm registry gives it)
    "x86_64": (f"{_CODEX_FILES}{CODEX_VERSION}-linux-x64.tgz",
               "sha512-KmlHQ/lB9jcn8Yy5z/tWCpSPsqBvI3pU+0PUPccr+pKiiU2NJSCvZcAD7s3dmIFq5ZvGYtGcSn2KdFFdaPQICg=="),
    "aarch64": (f"{_CODEX_FILES}{CODEX_VERSION}-linux-arm64.tgz",
                "sha512-6vRE7ZxkngT6L5JQ9WUQ2UnztS6hqyfcQiFqvk0yhcvWsrZLJNiiDZcKzGbLfJK2sDy7tSt9uWdP1cIgMHIkaw=="),
}
_BUILD = "unknown-linux-musl"  # how Codex names the program's folder, after the architecture
if mac.HERE:
    _BUILD = "apple-darwin"
    CODEX = {
        "x86_64": (f"{_CODEX_FILES}{CODEX_VERSION}-darwin-x64.tgz",
                   "sha512-IbHIskdPWGAXFCdGiB8CosfXXtdvMmusrQ2AdW2kFHd6aSJZ+dvgalwjpxmAytalnNM3pQgXwS/6fU1OclFv8Q=="),
        "aarch64": (f"{_CODEX_FILES}{CODEX_VERSION}-darwin-arm64.tgz",
                    "sha512-yOKvCJktlbxdETtXAidz2GcC4z/WMYPmu2plncYJtUI5AhnFIExen8n9eL/El6n9hYbzzZFf1JgyW7yHx6kwTw=="),
    }
CLAUDE_INSTALLER = "https://claude.ai/install.sh"
GUIDE = "https://github.com/antoniobruchidev/team-ai/blob/main/docs/guide/operator.md"

# As scripts/setup-operator-user.sh has them.
USER = "harness-operator"
_LIB = mac.LIB if mac.HERE else "/var/lib"
HOME = f"{_LIB}/harness-operator"
FILES = f"{_LIB}/harness/operator"
REPOS = f"{_LIB}/harness/repos"
RUN_AS_OPERATOR = f"{_LIB}/harness/bin/run-as-operator"  # only on a Mac
LOGINS = {"claude": f"{HOME}/.claude/.credentials.json", "codex": f"{HOME}/.codex/auth.json"}

NAMES = {"claude": "Claude Code", "codex": "Codex"}
_STATUS = {"claude": ["auth", "status"], "codex": ["login", "status"]}
_SIGN_IN = {"claude": ["auth", "login"], "codex": ["login", "--device-auth"]}
_VERSION = ["--version"]
# With the permissions an Operator gets in monitor mode (app.operator.agents.codex_config).
_SANDBOX_TEST = ["sandbox", "-c", 'default_permissions="harness"', "-c", 'permissions.harness.extends=":read-only"',
                 "-c", f'permissions.harness.filesystem={{"{FILES}"="deny"}}', "--", "/usr/bin/true"]
# Prints the files it can read, then a word that says it got to the end.
_READABLE = 'for file; do if [ -r "$file" ]; then echo "$file"; fi; done; echo checked'

# Names in state.skipped.
SKIPPED, SANDBOX, LOGIN_CHECK = "subscription", "codex-sandbox", "login-check"
_UNKNOWN = "unknown"  # in state.operator_python
_ANYWHERE = "/"  # a working folder that the Operator's user can enter; the person's home is not one
_CHUNK = 1 << 20
_PROGRESS = 20 << 20


def as_operator(*argv: str) -> list[str]:
    """How the installer runs a program of the system's as the Operator's user, for System.approve. Without its first
    word it is one for System.sudo. For Claude Code and Codex there is start()."""
    return ["sudo", "-u", USER, "-H", *argv]


def start(agent: str, *argv: str) -> list[str]:
    """The one way in which it starts Claude Code or Codex as that user. On a Mac `sudo -u` would leave them in the
    person's desktop session, where they could act as the person: root's program there opens a session of their own."""
    if mac.HERE:
        return ["sudo", RUN_AS_OPERATOR, agent, *argv]
    return as_operator(f"{HOME}/.local/bin/{agent}", *argv)


def setup_script(paths: Paths, *options: str) -> list[str]:
    """The one way in which it runs the script that makes and removes that user; it is a command for root."""
    if mac.HERE:
        return ["/bin/bash", str(paths.app / "scripts/setup-operator-user-macos.sh"), *options]
    return ["bash", str(paths.app / "scripts/setup-operator-user.sh"), *options]


def _look_up(agent: str, argv: list[str]) -> list[str]:
    sudo, *command = start(agent, *argv)
    return [sudo, "-n", *command]


LOOK_UPS = [_look_up(agent, argv) for agent in NAMES for argv in (_VERSION, _STATUS[agent])]
LOOK_UPS.append(_look_up("codex", _SANDBOX_TEST))


# --- the step ---

def done(ctx: "Ctx") -> bool:
    state = ctx.state
    if SKIPPED in state.skipped and not state.setup_pending:
        return True  # the person chose that; `teamai setup` offers it again
    # Looking up a sign-in needs the person's yes, so what is known without it goes first.
    return _is_set_up(ctx.paths, state) and all(signed_in(ctx.sys, agent) for agent in state.agents)


def _is_set_up(paths: Paths, state: State) -> bool:
    """As far as the record and .env say."""
    return (bool(state.agents) and not state.setup_pending and LOGIN_CHECK not in state.skipped
            and _settings_ready(paths, state))


def run(ctx: "Ctx") -> None:
    sys, paths, state = ctx.sys, ctx.paths, ctx.state
    choice = sys.choose(
        "TeamAI's Operator, the agent that works on your workflows with you, runs on your own subscription. "
        "Which one do you want to connect?",
        [("claude", "Claude (with Claude Code)"), ("codex", "ChatGPT (with Codex)"), ("both", "Both"),
         ("later", "Later")], "later")
    if choice == "later":
        if not _is_set_up(paths, state):
            _skip(state, SKIPPED)
            sys.say("The Operator's setup was not finished, so your last answers do not apply yet. To finish it, "
                    "run: teamai setup" if state.setup_pending else
                    "The Operator cannot start until you connect one. To do it, run: teamai setup")
        return
    chosen = ["claude", "codex"] if choice == "both" else [choice]
    reads = state.owner_reads_home
    if "claude" in chosen:
        _get_claude(sys, paths)
        reads = _ask_to_read(sys)
    # What is there stays. The record alone is not enough: an earlier try may have stopped before it was there.
    agents = [agent for agent in NAMES
              if agent in chosen or agent in state.agents and not _is_missing(sys, agent)]
    state.setup_pending = True  # before the answers: they are never recorded without it
    state.agents = agents
    state.owner_reads_home = reads and "claude" in agents  # the yes was for Claude's conversations
    _unskip(state, SKIPPED)
    state.save()
    if state.agents == ["codex"]:
        sys.say("With Codex alone, the Operator works, but the super-operator does not: it needs Claude Code. "
                "You can add that later with: teamai setup")
    operator_setup(sys, paths, state)
    _write_settings(paths, state)
    _sign_in(sys, state)
    if "codex" in state.agents:
        _test_codex_sandbox(sys, state)
    service.restart_if_needed(sys, paths, state)


def _ask_to_read(sys: System) -> bool:
    sys.say("The super-operator is an agent of your own account that helps you with all your Operators. For that "
            "it reads their conversations, which then become readable to your account. The Operator's Claude and "
            "Codex sign-ins stay closed to it.")
    return sys.yes("May the super-operator read the Operators' conversations, so it can supervise them?")


def _skip(state: State, name: str) -> None:
    if name not in state.skipped:
        state.skipped.append(name)


def _unskip(state: State, name: str) -> None:
    state.skipped = [item for item in state.skipped if item != name]


# --- getting the tools ---

def _get_claude(sys: System, paths: Paths) -> None:
    """The person's own Claude Code, which the Operator's user gets a copy of."""
    claude = Path.home() / ".local/bin/claude"
    if os.access(claude, os.X_OK):
        return
    sys.say(f"Claude Code is not at {claude}. Anthropic's own installer puts it there, for your account only and "
            f"without sudo. It is this script: {CLAUDE_INSTALLER}")
    if not sys.yes("Download and run it?", default=False):
        raise StepFailed("Claude cannot be connected without Claude Code. You can install it yourself, or choose "
                         "something else.")
    run_installer(sys, paths, CLAUDE_INSTALLER, "bash", "install-claude.sh")
    if not os.access(claude, os.X_OK):
        raise StepFailed(f"Claude Code's installer did not put it at {claude}. What it said is above.")


def run_installer(sys: System, paths: Paths, address: str, shell: str, name: str) -> None:
    """Downloads an official installer's script and runs it as the person, with the terminal. The caller
    has named it and asked, and checks afterwards that it installed what it should."""
    with _download_folder(paths) as folder:
        script = folder / name
        _download(sys, address, script)
        sys.attach([shell, str(script)])


def fetch_codex(sys: System, dest: Path, arch: str) -> Path:
    """Downloads Codex into the folder `dest` and returns its program, in the layout that
    setup-operator-user.sh takes. When it fails it leaves nothing there."""
    arch = {"arm64": "aarch64", "amd64": "x86_64"}.get(arch, arch)
    if arch not in CODEX:
        raise StepFailed(f"There is no Codex for this computer's processor ({arch}).")
    address, integrity = CODEX[arch]
    archive, unpacked = dest / "codex.tgz", dest / "codex"
    sys.say(f"Downloading Codex {CODEX_VERSION} from {address}. It takes about 420 MB on the disk.")
    try:
        _download(sys, address, archive, integrity)
        sys.say("Unpacking it.")
        _unpack(archive, unpacked)
        program = unpacked / "package/vendor" / f"{arch}-{_BUILD}" / "bin/codex"
        if not os.access(program, os.X_OK):
            raise StepFailed("The download of Codex does not hold the program where it should be.")
    except BaseException:
        shutil.rmtree(unpacked, ignore_errors=True)
        raise
    finally:
        archive.unlink(missing_ok=True)
    return program


@contextmanager
def _download_folder(paths: Paths) -> Iterator[Path]:
    """A private folder on the program's own disk: /tmp may be small, or in memory. One that a power cut
    left behind is emptied."""
    folder = paths.root / "download"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(mode=0o700)
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.lower().startswith("https://"):
            raise urllib.error.URLError("it was sent on to an address that is not https")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(address: str):
    if not address.startswith("https://"):
        raise urllib.error.URLError("the address is not https")
    # claude.ai refuses the name that urllib gives itself.
    request = urllib.request.Request(address, headers={"User-Agent": "teamai-installer"})
    return urllib.request.build_opener(_HttpsOnly()).open(request, timeout=60)


def _download(sys: System, address: str, file: Path, integrity: str | None = None) -> None:
    """The file is there afterwards only when all of it arrived, with that checksum if one is given."""
    digest, got, told = hashlib.sha512(), 0, 0
    complete = False
    try:
        with _open(address) as response, open(file, "wb") as out:
            size = int(response.headers.get("Content-Length") or 0)
            while chunk := response.read(_CHUNK):
                out.write(chunk)
                digest.update(chunk)
                got += len(chunk)
                if got - told >= _PROGRESS:
                    told = got
                    sys.say(f"  {got >> 20}" + (f" of {size >> 20}" if size else "") + " MB")
        if size and got != size:
            raise StepFailed(f"The download from {address} stopped before its end.")
        if integrity and "sha512-" + base64.b64encode(digest.digest()).decode() != integrity:
            raise StepFailed(f"The download from {address} is not the file that was expected (its checksum "
                             "differs), so it was deleted.")
        complete = True
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise StepFailed(f"{address} could not be downloaded: {error}") from error
    finally:
        if not complete:
            file.unlink(missing_ok=True)


def _unpack(archive: Path, folder: Path) -> None:
    try:
        with tarfile.open(archive, "r:gz") as tar:
            if hasattr(tarfile, "data_filter"):
                tar.extractall(folder, filter="data")
            else:  # an early Python 3.11, such as Debian 12's
                tar.extractall(folder, members=[_plain(member) for member in tar])
    except (tarfile.TarError, OSError, EOFError, zlib.error) as error:
        raise StepFailed(f"The download could not be unpacked: {error}") from error


def _plain(member: tarfile.TarInfo) -> tarfile.TarInfo:
    """What Codex's archive holds: files and folders, all inside it."""
    if not (member.isreg() or member.isdir()) or member.name.startswith("/") or ".." in member.name.split("/"):
        raise tarfile.TarError(f"{member.name!r} may not be in it")
    member.mode &= 0o755
    return member


# --- the Operator's user ---

def operator_setup(sys: System, paths: Paths, state: State) -> None:
    """Makes or updates the Operator's user with what `state` says, and asks only for the sudo command.
    Codex is downloaded when the Operator does not have this release's version; finding that out asks
    for the look-ups, unless they were allowed already. What is left of an earlier user is moved aside first,
    which is a question of its own. state.setup_pending stays until it succeeded."""
    from . import cli, uninstall  # they load this module themselves
    state.setup_pending = True
    state.save()
    uninstall.make_room(sys, state)
    options = ["--owner", service.account(), "--repo", str(paths.app), "--from-installer"]
    if mac.HERE:
        options += ["--python", mac.python_program()]
    copies = claude_program() if "claude" in state.agents else ""
    if "claude" not in state.agents:
        options.append("--no-claude")
    if state.owner_reads_home:
        options.append("--owner-reads-home")

    def run_setup(options: list[str]) -> None:
        with mac.without_other_pythons(paths.root) if mac.HERE else nullcontext():
            _run_setup(sys, setup_script(paths, *options))

    if "codex" in state.agents and _codex_version(sys) != CODEX_VERSION:
        with _download_folder(paths) as folder:
            program = fetch_codex(sys, folder, platform.machine())
            run_setup([*options, "--codex", str(program)])
    else:
        run_setup(options)
    state.claude_copied = copies or state.claude_copied
    state.operator_python = python_version()
    if state.to_restore or (paths.data / "operator-archive").is_dir():  # from an earlier TeamAI here
        uninstall.restore_operator(cli.Ctx(sys, paths, state))
    state.setup_pending = False
    state.save()


def claude_program() -> str:
    """The sha256 of the person's own Claude Code, or nothing without one."""
    claude = Path.home() / ".local/bin/claude"
    if not os.access(claude, os.X_OK):
        return ""
    with open(claude, "rb") as program:
        return hashlib.file_digest(program, "sha256").hexdigest()


def python_version() -> str:
    """The computer's own Python, which this program's environment and the Operator's are both made with. On a Mac it is the one that TeamAI brings, by its version and build."""
    if mac.HERE:
        return mac.python_folder().name
    return ".".join(platform.python_version_tuple()[:2])


def needs_repair(state: State) -> bool:
    """Whether the computer got another Python since the Operator's user was set up, as an upgrade of the system
    brings. The Operator would start without its tools. When it is not known, it is set up once more. One that was
    never set up to its end is not repaired: the step asks which subscription to connect."""
    if not state.agents or not state.operator_python and state.setup_pending:
        return False
    return state.operator_python != python_version()


def repair(ctx: "Ctx") -> bool:
    """Sets the Operator's user up again, as it was, if it needs that. Returns whether it did. A record that
    stays the old one brings the question back, whatever stops this."""
    sys, state = ctx.sys, ctx.state
    if not needs_repair(state):
        return False
    known = state.operator_python not in ("", _UNKNOWN)
    sys.say((f"{'TeamAI' if mac.HERE else 'This computer'} now has Python {python_version()}. The Operator's user was set up with "
             f"{state.operator_python}, so the Operator would start without its tools." if known else
             "It is not known which Python the Operator's user was set up with. If this computer got a new one since, "
             "the Operator would start without its tools.")
            + " So that user is set up again, as it was. Its files and sign-ins stay.")
    state.operator_python = state.operator_python or _UNKNOWN
    was_pending = state.setup_pending
    operator_setup(sys, ctx.paths, state)
    if was_pending:  # an upgrade that could not do this has marked it; what is still missing is found by done()
        _unskip(state, SKIPPED)
        state.save()
    return True


def _run_setup(sys: System, script: list[str]) -> None:
    why = (f"The Operator runs as a user of its own, {USER}, so that it cannot read the files in your home folder."
           if _home_is_closed(sys) else
           f"The Operator runs as a user of its own, {USER}. Your home folder stays open, so the Operator can read "
           "every file in there that is open to other users.")
    if mac.HERE:
        sys.say(mac.ELSEWHERE)
        sys.say(mac.MAY_ASK)
    result = sys.sudo(f"{why} This script makes that user, gives it a copy of what it needs, and lets your account "
                      "start and stop it. It can take a few minutes.", script, attach=True, cwd=_ANYWHERE)
    if result.code:
        raise StepFailed("The Operator's user could not be set up. The reason is above."
                         + (f" {mac.AFTER_A_NO}" if mac.HERE else ""))


def _home_is_closed(sys: System) -> bool:
    """To other users, of which the Operator is one. Homes that an older system made are often open, and stay so
    when the system is upgraded. Offers to close one."""
    home = Path.home()
    if not _is_open(home):
        return True
    command = ["chmod", "o-rwx", "--", str(home)]
    sys.say(f"Your home folder, {home}, is open to all users of this computer. The Operator is one of them, so it could "
            "read every file in there that is open to other users. This command closes the folder to them. It "
            "needs no sudo. If a program of another user needs something in there, such as a web server, say no.")
    sys.say(f"    {shlex.join(command)}")
    if sys.yes("Run it?", default=False):
        done = sys.run(command)
        if not _is_open(home):
            return True
        sys.say(f"Your home folder could not be closed: {done.err.strip() or f'error {done.code}'}")
    return False


def _is_open(folder: Path) -> bool:
    return bool(folder.stat().st_mode & 0o007)


def _settings(paths: Paths, state: State) -> dict[str, str | None]:
    return {
        "HARNESS_OPERATOR_OS_USER": USER,
        "HARNESS_OPERATOR_DIR": str(paths.operator_files),
        "HARNESS_OPERATOR_PYTHON": f"{HOME}/mcp-venv/bin/python",
        "HARNESS_OPERATOR_REPOS": REPOS,
        # Without it, it is Claude Code.
        "HARNESS_DEFAULT_OPERATOR_AGENT": "codex" if state.agents == ["codex"] else None,
    }


def _settings_ready(paths: Paths, state: State) -> bool:
    return all(env_get(paths.app / ".env", key) == value for key, value in _settings(paths, state).items())


def _write_settings(paths: Paths, state: State) -> None:
    if not _settings_ready(paths, state):
        state.restart_needed = True
        state.save()
        env_set(paths.app / ".env", _settings(paths, state))


# --- commands as the Operator's user ---

def _look(sys: System, agent: str, argv: list[str], *, private: bool = False) -> Result:
    how = (f"These commands only read. {RUN_AS_OPERATOR} is made by TeamAI's setup, and only root can change it. It "
           f"starts them as the Operator's user, {USER}, in a session apart from your desktop:" if mac.HERE else
           f"These commands only read, as the Operator's user, {USER}, not as root:")
    sys.approve("The installer has to check whether the Operator's Claude or Codex is installed, signed in and safely "
                f"sandboxed. {how}", LOOK_UPS)
    return sys.run_approved(_look_up(agent, argv), timeout=60, cwd=_ANYWHERE, private=private)


def _is_missing(sys: System, agent: str) -> bool:
    """A look-up that took too long does not say so."""
    return _look(sys, agent, _VERSION).code not in (0, TIMED_OUT)


def _codex_version(sys: System) -> str:
    """The version the Operator has, or nothing."""
    shown = _look(sys, "codex", _VERSION)
    found = re.search(r"\d+\.\d+\.\d+\S*", shown.out)
    return found[0] if found and shown.code == 0 else ""


# --- signing in ---

def signed_in(sys: System, agent: str) -> bool:
    """Whether the Operator's user is signed in. The answer names the account, so it is kept private."""
    shown = _look(sys, agent, _STATUS[agent], private=True)
    if agent == "codex":
        return shown.code == 0
    try:
        status = json.loads(shown.out)
    except ValueError:
        return False
    return isinstance(status, dict) and status.get("loggedIn") is True


def _sign_in(sys: System, state: State) -> None:
    """Signs in every agent that is not yet, then makes sure that the person cannot read the sign-ins."""
    _skip(state, LOGIN_CHECK)  # until the check is done, whatever stops this
    state.save()
    ready = [agent for agent in state.agents if _sign_in_one(sys, agent)]
    if ready:
        _close_logins(sys, [LOGINS[agent] for agent in state.agents])
    _unskip(state, LOGIN_CHECK)
    if ready != state.agents:  # only now: with this mark the step is not run again by itself
        _skip(state, SKIPPED)
    state.save()


def _sign_in_one(sys: System, agent: str) -> bool:
    name = NAMES[agent]
    follow = "Follow what it shows."
    if mac.HERE:
        follow += (" It cannot open a browser, because it runs apart from your desktop. So it shows an address: open that "
                   "in your own browser and sign in there. If the page gives you a code, type or paste it here.")
    if signed_in(sys, agent):
        sys.say(f"{name} is already signed in for the Operator.")
        return True
    while True:
        try:
            sys.sudo(f"This signs the Operator's user in to {name}, with your subscription. {follow}",
                     start(agent, *_SIGN_IN[agent])[1:], attach=True, cwd=_ANYWHERE)
        except Declined:
            pass
        if signed_in(sys, agent):
            sys.say(f"{name} is signed in for the Operator.")
            return True
        sys.say(f"{name} is not signed in for the Operator.")
        if sys.choose("What now?", [("again", "Try again"), ("continue", "Go on without it")],
                      "continue") == "continue":
            sys.say(f"The Operator cannot use {name} until it is signed in. To do it later, run: teamai setup")
            return False


def _close_logins(sys: System, files: list[str]) -> None:
    readable = _readable(sys, files)
    if not readable:
        return
    closed = sys.sudo("Your account can read the Operator's sign-in. This closes it.",
                      as_operator(mac.program("chmod"), "600", *readable)[1:], cwd=_ANYWHERE)
    if closed.code or _readable(sys, files):
        raise StepFailed("The Operator's sign-in could not be closed to your account: "
                         f"{', '.join(readable)} can still be read.")


def _readable(sys: System, files: list[str]) -> list[str]:
    """Those of the files that the person can read, as a member of the Operator's group: this session may
    be older than the membership. Through root, because the person's own sudo rule may not allow -g."""
    shown = sys.sudo("This checks that your account cannot read the Operator's sign-in.",
                     ["sudo", "-u", service.account(), "-g", USER, "sh", "-c", _READABLE, "sh", *files], cwd=_ANYWHERE)
    *readable, end = shown.out.splitlines() or [""]
    if shown.code or end != "checked":
        raise StepFailed("It could not be checked that the Operator's sign-in is closed to your account. The "
                         "reason is in the installer's log.")
    return readable


# --- Codex's sandbox ---

def _test_codex_sandbox(sys: System, state: State) -> None:
    sys.say("Testing the sandbox that Codex runs its commands in.")
    tested = _look(sys, "codex", _SANDBOX_TEST)
    _unskip(state, SANDBOX)
    if tested.code == 0:
        return
    _skip(state, SANDBOX)
    reason = (tested.err.strip() or tested.out.strip() or f"error {tested.code}").splitlines()[-1]
    sys.say(f"Codex's own sandbox does not work on this computer: {reason}\n"
            "Without it nothing keeps a Codex Operator to its workflow, so it is not safe to run one here yet. "
            f"What you can do is in {GUIDE}, under Codex.")
