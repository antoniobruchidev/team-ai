"""The end of the walkthrough: the terminal password, pairing a phone, opening TeamAI in the browser
and the summary.

Links that sign someone in are shown on the terminal only. The browser gets its link through a private
file, because other accounts can read a command line. That file is in a folder made for it in the
person's home, one whose name does not begin with a dot: a browser from a snap cannot read hidden
folders, and has a /tmp of its own. A browser from a flatpak is handed the file by the desktop."""
import html
import io
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

from . import mac, service, subscription, voice, vpn
from .state import Paths, env_get, env_set, write_private
from .system import StepFailed, System

if TYPE_CHECKING:
    from .cli import Ctx

SITE = "https://antoniobruchi.dev"
EXAMPLE = "example-loop"  # the workflow that the installer ends at
PASSWORD, PAIRING, NOT_WANTED = "password", "pairing", "no-phone"  # the first two are in state.skipped
HANDOFF = "HARNESS_SHELL_HANDOFF"
CODE_S, POLL_S = 600.0, 2.0  # a pair code lasts 10 minutes
SILENCE_S = 30.0  # how long TeamAI may not answer while a phone is waited for
READ_S = 20.0  # for a browser to start and read the file
PHONE_NAME = "My phone"
NAME_MAX = 60  # TeamAI cuts a longer one
_FOLDER = "teamai-sign-in-"


def _skip(ctx: "Ctx", name: str) -> None:
    if name not in ctx.state.skipped:
        ctx.state.skipped.append(name)
    ctx.state.save()


def _unskip(ctx: "Ctx", name: str) -> None:
    ctx.state.skipped = [item for item in ctx.state.skipped if item != name]
    ctx.state.save()


# --- the terminal password ---

def password_done(ctx: "Ctx") -> bool:
    return PASSWORD in ctx.state.skipped or _has_password(ctx.paths)


def _has_password(paths: Paths) -> bool:
    return env_get(paths.app / ".env", HANDOFF) == "1" and (paths.config / "shell_password").exists()


def password(ctx: "Ctx") -> None:
    sys, paths = ctx.sys, ctx.paths
    sys.say("The Operator can hand you a command to run, and you can type to the super-operator. From a phone, both "
            "need a second password, the terminal password, so that a lost phone cannot run commands here.")
    wanted = sys.yes("Set the terminal password now?", default=False)
    # It asks twice, hidden, and refuses a short one or two that differ.
    while wanted and sys.attach(["bash", str(paths.app / "scripts/shell-password.sh")]):
        wanted = sys.choose("The password was not set. What now?",
                            [("again", "Try again"), ("stop", "Go on without it")], "again") == "again"
    if not wanted:
        if _has_password(paths):
            sys.say("The terminal password stays as it was.")
            return
        _skip(ctx, PASSWORD)
        sys.say("Without it, a phone cannot run commands here. To set it later, run: teamai setup")
        return
    if env_get(paths.app / ".env", HANDOFF) != "1":
        ctx.state.restart_needed = True
        ctx.state.save()
        env_set(paths.app / ".env", {HANDOFF: "1"})
    _unskip(ctx, PASSWORD)


# --- pairing ---

def pairing_done(ctx: "Ctx") -> bool:
    if PAIRING in ctx.state.skipped or ctx.state.paired:
        return True
    try:
        return any(device["status"] == "allowed" for device in _devices(ctx.paths).values())
    except StepFailed:
        return False


def _devices(paths: Paths) -> dict[str, dict]:
    return {device["id"]: device for device in service.owner_api(paths, "GET", "/api/devices")}


def pair(ctx: "Ctx") -> None:
    sys, paths = ctx.sys, ctx.paths
    address = env_get(paths.app / ".env", "HARNESS_PUBLIC_URL")
    if not address:
        sys.say("A phone cannot reach this TeamAI yet. First run `teamai setup` and choose: TeamAI on your phone")
        return
    if ctx.state.restart_needed:
        _leave_pairing(ctx)
        sys.say("Pairing needs TeamAI to restart with its new settings, which was put off. When it may restart, run "
                "`teamai setup` and choose: Pair a phone")
        return
    sys.say("Now your phone. It needs Tailscale, signed in to the same account as this computer. Then there are three "
            f"ways to use TeamAI on it:\n  Android: get the app from the TeamAI page at {SITE}\n"
            "  iPhone: contact Antonio for an invitation to the app (TestFlight)\n"
            "  Without an app: the phone's browser")
    if sys.yes("Pair a phone now?", default=False):
        try:
            device = _pair(sys, paths, address)
        except StepFailed as problem:
            sys.say(f"The phone was not paired: {problem}")
            device = None
        if device:
            ctx.state.paired = True
            _unskip(ctx, PAIRING)
            _name(sys, paths, device)
            return
    _leave_pairing(ctx)
    sys.say("To pair a phone later, run: teamai setup")


def _leave_pairing(ctx: "Ctx") -> None:
    if not pairing_done(ctx):  # with another phone paired, nothing is missing
        _skip(ctx, PAIRING)


def _pair(sys: System, paths: Paths, address: str) -> str | None:
    """The id of the paired phone, or None when the person gives up."""
    # Once, before the first code: a phone that came too late for it is there, waiting, when the next is made.
    known = _devices(paths)
    before = {key for key, device in known.items() if device["status"] == "allowed"}
    told = set(known)  # those that are no news
    while True:
        made = service.owner_api(paths, "POST", "/api/devices/pair-code", {"base": address, "typed": True})
        link = made["url"]
        for secret in (link, made["code"], link.partition("token=")[2].partition("&")[0]):
            sys.hide(secret)
        _show_qr_code(sys, link)
        sys.show(f"\n{link}\n")
        sys.say("Scan the code with the TeamAI app or the phone's camera, or open the link on the phone. It works "
                "once, for 10 minutes, and lets the phone in: keep it to yourself.\nWaiting for the phone. To stop "
                "waiting, press Ctrl-C.")
        try:
            device = _wait_for_phone(sys, paths, before, told)
            problem = "The code has expired: 10 minutes have passed."
        except KeyboardInterrupt:
            device, problem = None, "\nNo longer waiting."
        if device:
            return device
        sys.say(problem)
        if sys.choose("What now?", [("new", "Show a new code"), ("stop", "Go on without the phone")],
                      "stop") == "stop":
            return None


def _wait_for_phone(sys: System, paths: Paths, before: set[str], told: set[str]) -> str | None:
    """The id of a device that is allowed and is not in `before`, or None when the code has expired. A new
    one that is not allowed is explained once, and added to `told`."""
    answered = time.monotonic()
    end = answered + CODE_S
    while True:
        try:
            devices = _devices(paths)
            answered = time.monotonic()
        except StepFailed:
            if time.monotonic() - answered >= SILENCE_S:
                raise
            devices = {}
        allowed = next((key for key, device in devices.items()
                        if device["status"] == "allowed" and key not in before), None)
        if allowed:
            return allowed
        if set(devices) - told - before:
            told |= set(devices)
            sys.say("A new device has reached TeamAI, but it is not allowed in: it did not use this code, or the code "
                    "was used already. If it is your phone, open TeamAI on this computer and press Allow in "
                    "Settings, under Devices.")
        if time.monotonic() >= end:
            return None
        time.sleep(POLL_S)


def _name(sys: System, paths: Paths, device: str) -> None:
    name = " ".join(sys.ask(f"The phone is paired. What do you want to call it? [{PHONE_NAME}]").split())
    name = name[:NAME_MAX] or PHONE_NAME
    try:
        service.owner_api(paths, "POST", f"/api/devices/{quote(device, safe='')}/rename", {"name": name})
        sys.say(f"{name} is paired.")
    except StepFailed as problem:
        sys.say(f"The phone is paired, but has no name yet: {problem}\nYou can name it in Settings, under Devices.")


def _show_qr_code(sys: System, link: str) -> None:
    """Drawn on this computer, and only where its lines fit."""
    import segno  # here, because an upgrade runs this package while the environment's files move

    code, drawn = segno.make(link, error="l", micro=False), io.StringIO()
    if code.symbol_size()[0] > _columns(sys):
        return
    code.terminal(drawn, compact=True)
    # White on black whatever the terminal's colours are: some phones do not read an inverted code.
    try:
        sys.show("\n".join(f"\033[97;40m{line}\033[0m" for line in drawn.getvalue().splitlines()))
    except UnicodeEncodeError:
        pass  # a terminal without these characters; the link follows


def _columns(sys: System) -> int:
    """The width of the terminal, 0 when there is none."""
    try:
        return os.get_terminal_size(sys.stdout.fileno()).columns
    except (OSError, ValueError):
        return 0


# --- the browser ---

def open_signed_in(ctx: "Ctx", workflow: str = "") -> None:
    """Opens TeamAI in the browser, signed in, or shows the link where there is no desktop."""
    sys = ctx.sys
    _check_running(ctx)
    service.hide_tokens(sys, ctx.paths)
    backend = ctx.paths.app / "backend"
    made = sys.run([str(backend / ".venv/bin/python"), "-m", "app.tokens", "url", "--base",
                    f"http://127.0.0.1:{service.PORT}", *(["--workflow", workflow] if workflow else [])], private=True)
    link = made.out.strip()
    if made.code or not link:
        raise StepFailed("The sign-in link could not be made. To see why, look at: " + service.HOW_TO_LOOK)
    sys.hide(link)
    desktop = mac.at_the_screen() if mac.HERE else bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    if desktop and _open_browser(sys, link):
        return
    sys.say("Open this link in a browser on this computer. It signs you in, so keep it to yourself:")
    sys.show(link)
    if not desktop:
        address = vpn.served_address(ctx)
        if address and vpn.SKIPPED not in ctx.state.skipped:
            sys.say(f"If you are connected to it over SSH, your own computer can use {address} once it is in the same "
                    "Tailscale network. For a link that signs it in, run `teamai setup` and choose: Pair a phone")
        else:
            sys.say(f"If you are connected to it over SSH, run this on your own computer, leave it open, and open the "
                    f"link there: ssh -L {service.PORT}:127.0.0.1:{service.PORT} <this computer>")


def _check_running(ctx: "Ctx") -> None:
    if service.is_running(ctx.sys):
        return
    if service.port_is_taken(ctx.sys):  # the link would hand it the owner's token
        raise StepFailed(service.PORT_TAKEN)
    raise StepFailed(service.not_running(ctx.sys, ctx.paths))


def _open_browser(sys: System, link: str) -> bool:
    page = ('<!doctype html><meta charset="utf-8"><meta name="referrer" content="no-referrer">'
            f'<meta http-equiv="refresh" content="0; url={html.escape(link)}"><title>TeamAI</title>\n')
    delete_left_pages()
    try:
        with tempfile.TemporaryDirectory(prefix=_FOLDER, dir=Path.home()) as folder:
            file = Path(folder) / "open.html"
            write_private(file, page)
            sys.say(f"Opening TeamAI in your browser, and waiting {READ_S:.0f} seconds until it has read the link.")
            began = time.monotonic()
            if sys.launch([mac.program("open") if mac.HERE else "xdg-open", str(file)], READ_S):
                return False
            time.sleep(max(0.0, READ_S - (time.monotonic() - began)))
    except (OSError, StepFailed):
        return False
    return sys.yes("Did TeamAI open in your browser?")


def delete_left_pages() -> None:
    """Those of a terminal that was closed in the middle."""
    for left in Path.home().glob(f"{_FOLDER}*"):
        shutil.rmtree(left, ignore_errors=True)


# --- the end ---

def finish_done(ctx: "Ctx") -> bool:
    return ctx.state.finished


# What state.skipped may name, in the order of the walkthrough.
_LEFT_OUT = {
    subscription.SKIPPED: "The Operator cannot start, or not with every subscription you chose, until you connect it",
    subscription.LOGIN_CHECK: "The check that the Operator's sign-in is closed to your account",
    subscription.SANDBOX: f"Codex's own sandbox does not work here, so a Codex Operator is not safe to run yet. See "
                          f"{subscription.GUIDE}",
    NOT_WANTED: "TeamAI on a phone, with voice, the terminal password and pairing",
    voice.SKIPPED: "Talking to the Operator by voice",
    voice.BLOCKED: "Voice: TeamAI itself has not yet turned a recording into text with the service on the other computer. "
                   "To test it again, run the install command again",
    PASSWORD: "The terminal password, so a phone cannot run commands here",
    PAIRING: "Pairing a phone",
}


def finish(ctx: "Ctx") -> None:
    sys, paths, state = ctx.sys, ctx.paths, ctx.state
    _check_running(ctx)
    left_out = dict(_LEFT_OUT)
    if service.SANDBOX in state.skipped:
        problem = service.sandbox_problem(paths)
        if problem:
            left_out = {service.SANDBOX: f"The sandbox does not fully work: {problem}", **left_out}
        else:  # repaired since the person went on without it
            state.skipped = [item for item in state.skipped if item != service.SANDBOX]
    skipped = set(state.skipped)
    if state.phone != "yes" or vpn.SKIPPED in skipped:
        skipped = skipped - {vpn.SKIPPED, voice.SKIPPED, voice.BLOCKED, PASSWORD, PAIRING} | {NOT_WANTED}
    lines = [f"TeamAI {service.installed_version(paths)} is installed. {service.RUNS}"]
    if state.agents and subscription.SKIPPED not in skipped:
        lines.append(f"The Operator works with {' and '.join(subscription.NAMES[agent] for agent in state.agents)}.")
    if NOT_WANTED not in skipped:
        works = [text for name, text in ((voice.SKIPPED, "voice"), (PASSWORD, "the terminal password"),
                                         (PAIRING, "a paired phone"))
                 if name not in skipped and not (name == voice.SKIPPED and voice.BLOCKED in skipped)]
        lines.append(f"On your phone: {env_get(paths.app / '.env', 'HARNESS_PUBLIC_URL')}"
                     + (f", with {', '.join(works)}" if works else ""))
    if state.restart_needed:
        lines += ["", "TeamAI still runs with its old settings, because its restart was put off. To restart it, run "
                  "`teamai setup` and choose: Nothing else"]
    if skipped:
        lines += ["", "Not set up, or not working:"]
        lines += [f"  - {text}" for name, text in left_out.items() if name in skipped]
        lines += [f"  - {name}" for name in sorted(skipped - set(left_out))]
        lines.append("To set up a part that was skipped, run: teamai setup")
    lines += ["", f"Your data is in {paths.data}",
              f"To upgrade, run the same command again: {service.COMMAND}",
              "To remove TeamAI, run: teamai uninstall"]
    if "claude" in state.agents:
        lines.append("The super-operator uses your own Claude Code sign-in, not the Operator's. If you have not signed "
                     "in there, run claude once.")
    if not mac.HERE:  # which takes a new member of a group, and has got no new permissions
        lines.append("Restart the computer once when it suits you"
                     + (": only then does your account belong to the Operator's group." if state.agents else
                        ", so that all the new permissions apply."))
    sys.say("\n" + "\n".join(lines) + "\n")
    state.finished = True  # all is set up: what the browser does changes nothing
    state.save()
    try:
        open_signed_in(ctx, _example(paths))
    except KeyboardInterrupt:
        sys.say("\nNo longer waiting for the browser.")
    except StepFailed as problem:
        sys.say(str(problem))


def _example(paths: Paths) -> str:
    """Nothing when the person has deleted it."""
    try:
        return EXAMPLE if any(flow["slug"] == EXAMPLE for flow in service.owner_api(paths, "GET", "/api/workflows")) else ""
    except (StepFailed, KeyError, TypeError):
        return ""
