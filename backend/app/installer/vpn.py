"""Phone access over Tailscale: getting it, signing the computer in, serving TeamAI inside the
person's own tailnet with `tailscale serve`, and writing the address to .env.

Funnel, which would put TeamAI on the internet, is never turned on, and no serve entry of another
program is replaced. The step is one that the person may give up: the install then goes on."""
import http.client
import json
import time
import urllib.request
from typing import TYPE_CHECKING

from . import service, subscription
from .state import env_get, env_set
from .system import NOT_STARTED, Declined, Result, StepFailed, System

if TYPE_CHECKING:
    from .cli import Ctx

INSTALLER = "https://tailscale.com/install.sh"
MAGICDNS = "https://tailscale.com/kb/1081/magicdns"
SKIPPED = "phone"  # in state.skipped
PORTS = (443, 7443)
CHECK_S, TRY_S, POLL_S = 60.0, 10.0, 2.0  # the address check

_PROXIES = {f"http://{host}:{service.PORT}" for host in ("127.0.0.1", "localhost")}
_STATUS = ["status", "--json"]
_SERVE_STATUS = ["serve", "status", "--json"]
# Only where the person's own account may not ask.
LOOK_UPS = [["sudo", "-n", "tailscale", *argv] for argv in (_STATUS, _SERVE_STATUS)]


class _GiveUp(Exception):
    """The install goes on without the phone. str() says why."""


# --- the step ---

def done(ctx: "Ctx") -> bool:
    state = ctx.state
    address = env_get(ctx.paths.app / ".env", "HARNESS_PUBLIC_URL")
    if state.phone != "yes" or SKIPPED in state.skipped or not address or state.serve_port is None:
        return False
    if ctx.sys.run(["tailscale", "version"]).code == NOT_STARTED:
        return False
    status, _ = _read(ctx.sys, _STATUS)
    config, _ = _read(ctx.sys, _SERVE_STATUS)
    if status is None or config is None or status.get("BackendState") != "Running":
        return False
    return (serve_port(config, _dns_name(status)) == (state.serve_port, True)
            and _funneled(config, state.serve_port) is None)


def run(ctx: "Ctx") -> None:
    sys, paths, state = ctx.sys, ctx.paths, ctx.state
    sys.say("To reach TeamAI from your phone, this computer and the phone join a private network of your own with "
            "Tailscale, a VPN. TeamAI is not put on the internet.")
    try:
        _get_tailscale(sys, paths)
        name = _connect(sys)
        port = _serve(sys, name)
        state.serve_port = port  # from here on there is an entry of ours, whatever the address check says
        state.save()
        address = f"https://{name}" + ("" if port == 443 else f":{port}")
        _check_address(sys, address)
    except _GiveUp as why:
        if SKIPPED not in state.skipped:
            state.skipped.append(SKIPPED)
        state.save()
        sys.say(f"{why}\nThe installer goes on without the phone. To finish it later, run: teamai setup")
        return
    state.skipped = [item for item in state.skipped if item != SKIPPED]
    settings = paths.app / ".env"
    if env_get(settings, "HARNESS_PUBLIC_URL") != address:
        state.restart_needed = True
        state.save()
        env_set(settings, {"HARNESS_PUBLIC_URL": address})
    state.save()
    service.restart_if_needed(sys, paths, state)
    sys.say(f"TeamAI's address for your phone is {address}\nOn the phone, install Tailscale from the phone's app "
            "store and sign in to the same account as on this computer.")


# --- Tailscale itself ---

def _get_tailscale(sys: System, paths) -> None:
    if sys.run(["tailscale", "version"]).code != NOT_STARTED:
        return
    sys.say("Tailscale is not installed. Its own installer adds it to this computer's packages. It is this "
            f"script: {INSTALLER}\nIt runs as you and calls sudo itself, so it may ask for your password.")
    if not sys.yes("Download and run it?", default=False):
        raise _GiveUp("Tailscale was not installed.")
    subscription.run_installer(sys, paths, INSTALLER, "sh", "install-tailscale.sh")
    if sys.run(["tailscale", "version"]).code == NOT_STARTED:
        raise _GiveUp("Tailscale's installer did not install it. What it said is above.")


def _connect(sys: System) -> str:
    """Signs in if needed. Returns this computer's name in the tailnet."""
    tried = False
    while True:
        status, problem = _read(sys, _STATUS)
        if status is None:
            sys.say(f"Tailscale does not answer: {problem}\nIf its service is not running, this starts it: "
                    "sudo systemctl enable --now tailscaled")
            _again(sys, "Tailscale does not answer.")
        elif status.get("BackendState") == "Running":
            name = _dns_name(status)
            if name:
                return name
            sys.say("This computer has no name in your Tailscale network, because MagicDNS is off. Turn it on as "
                    f"described here: {MAGICDNS}")
            _again(sys, "This computer has no name in your Tailscale network.", default="again")
        elif not tried:
            tried = True
            sys.sudo("This signs this computer in to your Tailscale network. Open the link that it shows.",
                     ["tailscale", "up"], attach=True)
        else:
            sys.say("Tailscale is still not connected. If your network asks for an approval of new devices, "
                    "approve this computer in Tailscale's admin console.")
            _again(sys, "Tailscale is not connected.")
            tried = False


def _again(sys: System, problem: str, default: str = "stop") -> None:
    """Returns to try again, or gives the phone up for now."""
    if sys.choose("What now?", [("again", "Try again"), ("stop", "Go on without the phone")], default) == "stop":
        raise _GiveUp(problem)


# --- serving ---

def serve_port(config: dict, dns_name: str) -> tuple[int, bool] | None:
    """The port to use, from `tailscale serve status --json`, and whether it serves TeamAI already.
    None when another program has both."""
    foreground = _layers(config)[1:]
    free = None
    for port in PORTS:
        if any(_uses(layer, port) for layer in foreground):
            continue  # it ends with the terminal that runs it, and it is not ours to change
        if not _uses(config, port):
            free = free or port
            continue
        handlers = (config.get("Web") or {}).get(f"{dns_name}:{port}", {}).get("Handlers") or {}
        https = (config.get("TCP") or {}).get(str(port), {}).get("HTTPS")
        if https and str(handlers.get("/", {}).get("Proxy", "")).rstrip("/") in _PROXIES:
            return port, True
    return None if free is None else (free, False)


def _layers(config: dict) -> list[dict]:
    """The config itself, then those of `tailscale serve` runs in a terminal."""
    return [config, *(config.get("Foreground") or {}).values()]


def _uses(layer: dict, port: int) -> bool:
    return str(port) in (layer.get("TCP") or {}) or any(key.endswith(f":{port}") for key in layer.get("Web") or {})


def _funneled(config: dict, port: int | None) -> int | None:
    """A port that Funnel opens to the internet and that is `port` or leads to TeamAI."""
    layers = _layers(config)
    for layer in layers:
        for key, on in (layer.get("AllowFunnel") or {}).items():
            number = int(key.rsplit(":", 1)[1])
            if on and (number == port or any(_leads_to_us(other, key, number) for other in layers)):
                return number
    return None


def _leads_to_us(layer: dict, key: str, port: int) -> bool:
    handlers = (layer.get("Web") or {}).get(key, {}).get("Handlers") or {}
    forward = (layer.get("TCP") or {}).get(str(port), {}).get("TCPForward")
    return (any(str(handler.get("Proxy", "")).rstrip("/") in _PROXIES for handler in handlers.values())
            or forward in {proxy.removeprefix("http://") for proxy in _PROXIES})


def _serve(sys: System, name: str) -> int:
    """Makes `tailscale serve` give TeamAI a port, if it has none. Returns the port."""
    ran = False
    while True:
        config, problem = _read(sys, _SERVE_STATUS)
        if config is None:
            sys.say(f"What Tailscale serves could not be read, so nothing was changed: {problem}")
            _again(sys, "What Tailscale serves is not known.")
            continue
        found = serve_port(config, name)
        public = _funneled(config, found[0] if found else None)
        if public is not None:
            raise StepFailed(f"Tailscale Funnel is on for port {public}, so TeamAI would be reachable from the "
                             f"internet. To turn it off, run: sudo tailscale funnel --https={public} off")
        if found is None:
            raise _GiveUp(f"Tailscale already serves other programs on ports {PORTS[0]} and {PORTS[1]}, which are "
                          "left alone. Free one of them first.")
        port, ours = found
        if ours:
            return port
        if ran:
            sys.say("TeamAI is not served yet. What Tailscale said is above.")
            _again(sys, "TeamAI is not served over Tailscale.")
        try:
            sys.sudo("This serves TeamAI over HTTPS to the devices in your Tailscale network only. If it shows a "
                     "link to turn on HTTPS or Serve, open it: the command waits until you have.",
                     ["tailscale", "serve", "--bg", f"--https={port}", f"http://127.0.0.1:{service.PORT}"],
                     attach=True)
        except Declined:
            raise _GiveUp("TeamAI was not served over Tailscale.") from None
        ran = True


# --- the address ---

def _check_address(sys: System, address: str) -> None:
    sys.say(f"Checking that TeamAI answers at {address}. The first time, Tailscale gets a certificate for it, "
            "which can take a minute.")
    while True:
        problem = _wait_for(address)
        if not problem:
            return
        sys.say(f"TeamAI does not answer there: {problem}\nTo see whether it runs: teamai status. This computer "
                "must also use Tailscale's names (MagicDNS).")
        _again(sys, f"TeamAI did not answer at {address}.")


def _wait_for(address: str) -> str:
    """Nothing once TeamAI answers at the address, or why it did not within CHECK_S."""
    end = time.monotonic() + CHECK_S
    while True:
        try:
            if _fetch(f"{address}/healthz") == {"ok": True}:
                return ""
            problem = "what answers there is not TeamAI."
        except (OSError, ValueError, http.client.HTTPException) as error:
            problem = str(error)
        if time.monotonic() >= end:
            return problem
        time.sleep(POLL_S)


def _fetch(url: str) -> object:
    """One try, with no token, and past any proxy of the environment: the name is in the tailnet."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=TRY_S) as response:
        return json.loads(response.read())


# --- reading Tailscale ---

def _read(sys: System, argv: list[str]) -> tuple[dict | None, str]:
    """What a --json command of tailscale says, or None and why. What it says names the network's
    devices and people, so it stays out of the log."""
    shown = sys.run(["tailscale", *argv], private=True)
    if shown.code and "denied" in f"{shown.err}{shown.out}".lower():
        sys.approve("Your account may not ask Tailscale how it is set up. These commands only read, as root:",
                    LOOK_UPS)
        shown = sys.run_approved(["sudo", "-n", "tailscale", *argv], private=True)
    return _parse(shown)


def _parse(shown: Result) -> tuple[dict | None, str]:
    if shown.code:
        return None, (shown.err.strip() or shown.out.strip() or f"error {shown.code}")
    try:
        value = json.loads(shown.out) if shown.out.strip() else {}
    except ValueError:
        value = None
    if not isinstance(value, dict):
        return None, "its answer could not be read."
    return value, ""


def _dns_name(status: dict) -> str:
    return str((status.get("Self") or {}).get("DNSName") or "").rstrip(".")
