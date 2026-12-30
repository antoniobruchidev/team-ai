"""Voice commands: a transcribe service, on this computer or another one, that turns the phone's
recordings into text. A test recording goes through it before TeamAI is told to use it.

The step never stops the install: whatever fails here is told and left for `teamai setup`. The
service's token goes from here to the service in a header, and is never shown."""
import http.client
import json
import os
import re
import shutil
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from . import mac, service, subscription
from .state import Paths, env_get, env_set
from .system import Declined, StepFailed, System

if TYPE_CHECKING:
    from .cli import Ctx

TAG = "v0.2.0"
SOURCE = f"git+https://github.com/antoniobruchidev/transcribe@{TAG}"
UV_INSTALLER = "https://astral.sh/uv/install.sh"
AMD_BUILDS = "https://github.com/OpenNMT/CTranslate2/releases"
APP = "teamai"  # the token's name in the service
SKIPPED = "voice"  # in state.skipped
BLOCKED = "voice-network"  # in state.skipped: set up, but TeamAI itself has not reached it; only on a Mac
PORT = 7390  # unless transcribe's own settings name another
URL, TOKEN, TIMEOUT = "HARNESS_VOICE_SERVICE_URL", "HARNESS_VOICE_SERVICE_TOKEN", "HARNESS_VOICE_TIMEOUT_S"

TEAMAI_LIMIT_S = 60  # how long TeamAI waits for a text, unless TIMEOUT says otherwise
SLOW_LIMIT_S = 250  # with a service on a processor, which itself gives up after SERVICE_SLOW_LIMIT_S
SERVICE_SLOW_LIMIT_S, SERVICE_LIMIT_S = 240, 120
LOAD_S, STILL_S, POLL_S, ASK_S = 300.0, 30.0, 2.0, 15.0

CLIP = Path(__file__).with_name("assets") / "voice-test.ogg"  # about a minute of a computer's voice
CLIPS_IN_LONGEST = 5  # the phone records five minutes at most
# Some of what it says. A small model gets a few words wrong.
WORDS = {"weather", "workflow", "lunch", "summary", "bicycle", "garden", "chain", "kitchen", "yellow", "window",
         "tomato", "plants", "thursday", "train", "coast", "tickets", "pocket", "shopping", "rice", "soap", "oranges",
         "backup", "disk", "delete"}
ENOUGH_WORDS = 4

WITHOUT = ("Without the service, the phone app can still use the phone's own speech recognition: choose \"On this "
           "phone\" in the app. Apple or Google may then process the audio. TeamAI's page in the phone's browser has "
           "no voice without the service.")


class _Problem(Exception):
    """str() says what does not work, in a sentence."""


# --- the step ---

def done(ctx: "Ctx") -> bool:
    """Set up or declined: only `teamai setup` changes that. A service that is gone is told, not asked about."""
    address = env_get(ctx.paths.app / ".env", URL)
    if not address:
        return SKIPPED in ctx.state.skipped
    if not ctx.state.voice:  # the settings came back from before an uninstall, the record did not
        ctx.state.voice = "local" if _is_here(address) else "remote"
        ctx.state.save()
    if _health(address)[0] is None:
        ctx.sys.say(f"The voice service at {address} does not answer now, so voice does not work until it does.")
    return True


def _is_here(address: str) -> bool:
    try:
        return urlsplit(address).hostname in ("127.0.0.1", "localhost", "::1")
    except ValueError:
        return False


def has_token_here(settings: Path) -> bool:
    """Whether this .env has a token of a service on this computer."""
    return _is_here(env_get(settings, URL) or "") and bool(env_get(settings, TOKEN))


def _configured(paths: Paths) -> bool:
    return bool(env_get(paths.app / ".env", URL))


def run(ctx: "Ctx") -> None:
    sys = ctx.sys
    sys.say("With voice, you record a message on the phone and it reaches the Operator as text. A service called "
            "transcribe, on a computer of yours, turns the recording into text.")
    try:
        if not sys.yes("Do you want to talk to the Operator by voice?", default=False) or not _set_up(ctx):
            _leave(ctx)
    except (_Problem, StepFailed, Declined, OSError) as problem:
        reason = f"this was not allowed to run: {problem}" if isinstance(problem, Declined) else problem
        if _configured(ctx.paths):
            _unskip(ctx)
            sys.say(f"Voice was not changed: {reason}\nThe earlier setting stays.")
            return
        _skip(ctx)
        sys.say(f"Voice is not set up: {reason}\nThe installer goes on without it. To try again later, run: "
                f"teamai setup\n{WITHOUT}")


def _leave(ctx: "Ctx") -> None:
    if _configured(ctx.paths):
        _unskip(ctx)
        ctx.sys.say("Voice stays as it was.")
        return
    _skip(ctx)
    ctx.sys.say(f"{WITHOUT} To set the service up later, run: teamai setup")


def _skip(ctx: "Ctx") -> None:
    if SKIPPED not in ctx.state.skipped:
        ctx.state.skipped.append(SKIPPED)
    ctx.state.save()


def _unskip(ctx: "Ctx") -> None:
    ctx.state.skipped = [item for item in ctx.state.skipped if item != SKIPPED]
    ctx.state.save()


def _mark(ctx: "Ctx", *, blocked: bool) -> None:
    ctx.state.skipped = [item for item in ctx.state.skipped if item != BLOCKED] + ([BLOCKED] if blocked else [])
    ctx.state.save()


def _set_up(ctx: "Ctx") -> bool:
    """False when the person chose to do it later."""
    sys, paths = ctx.sys, ctx.paths
    health, _ = _health(_here())
    if health is not None:
        first = ("here", f"The one that runs on this computer (model {_plain(health['model'])})")
    elif mac.HERE:
        first = None
        sys.say("transcribe has not been tried on a Mac, so this installer does not set it up here. It can run on a Linux "
                "computer of yours that this Mac reaches, or the phone can do it alone, as is told next if you decide later.")
    else:
        first = ("install", "Install one on this computer")
    choice = sys.choose("Which transcribe service do you want to use?",
                        [*([first] if first else []), ("other", "One on another computer"), ("later", "Decide later")],
                        first[0] if first else "later")
    if choice == "later":
        return False
    if choice == "other":
        address, token, seconds = _other_computer(sys)
        # Its processor is not known, so the time it took decides.
        slow, service_limit = seconds * CLIPS_IN_LONGEST > TEAMAI_LIMIT_S, SERVICE_SLOW_LIMIT_S
    else:
        if choice == "install":
            _install(sys, paths)
        address = _here()
        _wait_loaded(sys, address, model=_settings().get("model") if choice == "install" else None,
                     starting=choice == "install")
        token = _token_here(sys, paths, address)
        seconds = _test(sys, address, token)
        slow = _settings().get("device", "cpu") == "cpu"
        service_limit = _settings().get("clip_timeout_s")
        if isinstance(service_limit, bool) or not isinstance(service_limit, (int, float)):
            service_limit = SERVICE_LIMIT_S
        _check_boot(sys)
    _save(ctx, address, token, slow)
    ctx.state.voice = "remote" if choice == "other" else "local"
    _unskip(ctx)
    asks_first = mac.HERE and not _is_here(address)
    _mark(ctx, blocked=asks_first)
    if asks_first:
        sys.say(f"The service works from this terminal: the test recording became text in {seconds:.0f} seconds. TeamAI "
                "itself tries it too, once it has its new settings.")
    else:
        sys.say(f"Voice works: the test recording became text in {seconds:.0f} seconds.")
    if seconds * CLIPS_IN_LONGEST > min(service_limit, SLOW_LIMIT_S if slow else TEAMAI_LIMIT_S):
        sys.say("That is slow for this service's time limit, so long recordings may fail: the phone records up to 5 "
                "minutes. Keep them short, or choose a smaller model with: transcribe setup --service")
    return True


def _save(ctx: "Ctx", address: str, token: str, slow: bool) -> None:
    settings = ctx.paths.app / ".env"
    values: dict[str, str | None] = {URL: address, TOKEN: token}
    limit = env_get(settings, TIMEOUT)
    if slow and _seconds(limit) < SLOW_LIMIT_S:
        values[TIMEOUT] = str(SLOW_LIMIT_S)
    elif not slow and limit == str(SLOW_LIMIT_S):
        values[TIMEOUT] = None  # from an earlier, slower service
    if any(env_get(settings, key) != value for key, value in values.items()):
        ctx.state.restart_needed = True
        ctx.state.save()
        env_set(settings, values)


def _seconds(text: str | None) -> float:
    try:
        return float(text or 0)
    except ValueError:
        return 0


# --- a service on this computer ---

def _settings() -> dict:
    """What transcribe's own settings file says."""
    try:
        found = json.loads((Path.home() / ".config/transcribe/config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _here() -> str:
    port = _settings().get("port")
    return f"http://127.0.0.1:{port if type(port) is int else PORT}"


def _find(name: str) -> str | None:
    """The full path of a program of the person's. This process began before uv put its folder in PATH."""
    own = Path.home() / ".local/bin" / name
    return shutil.which(str(own)) or shutil.which(name)


def _install(sys: System, paths: Paths) -> None:
    sys.say("transcribe is free and open, by the author of TeamAI. It works without a graphics card, more slowly and "
            "with more mistakes. Its model takes about 3 GB of disk, or about 500 MB for the small one that it "
            "suggests without a graphics card. The program itself takes some hundreds of MB more.\n"
            f"It comes from {SOURCE.removeprefix('git+')}")
    if _find("transcribe"):
        sys.say("transcribe is on this computer already, but does not answer. This installs it again and keeps its "
                "settings.")
    amd = (service.SYSTEM_ROOT / "dev/kfd").exists()
    if amd:
        sys.say("This computer has AMD graphics. To use them, transcribe needs a file that you download by hand: the "
                f"ROCm build of CTranslate2, from {AMD_BUILDS}\n"
                "The easy choice is to go without: when it asks for the device, type: cpu\n"
                "Type cpu too if your AMD graphics are part of the processor.")
    port = urlsplit(_here()).port
    if sys.run(["ss", "-ltnH", f"sport = :{port}"]).out.strip():
        raise _Problem(f"a program that does not answer as transcribe uses port {port}. Stop it first. To see which "
                       f"one it is, run: sudo ss -ltnp 'sport = :{port}'")
    if not sys.yes("Install it?", default=False):
        raise _Problem("the service was not installed.")
    uv = _get_uv(sys, paths)
    # Its setup runs uv by name when it adds a graphics card's files.
    path = {"PATH": f"{Path(uv).parent}:{os.environ.get('PATH', os.defpath)}"}
    if sys.attach([uv, "tool", "install", SOURCE], env=path):
        raise _Problem("transcribe could not be installed. The reason is above.")
    program = _find("transcribe")
    if not program:
        raise _Problem("uv did not put transcribe in ~/.local/bin. What it said is above.")
    sys.say("Now transcribe asks for the device, your language and the model, downloads the model and tests it. It "
            "then runs in the background.\n"
            "The download is about 3 GB for a graphics card, or about 500 MB for the small model. It can take half an "
            "hour or more, and for long stretches nothing on the screen may move: leave it alone then. If you have to "
            "stop it, Ctrl-C is safe: run the same command again later. The model is then downloaded from the beginning.\n"
            + ("Do not press Enter for the device: type cpu at the first question, unless you downloaded the file for "
               "AMD graphics." if amd else "Enter takes what it suggests."))
    # It waits up to a minute for its service. It ends well also when the model is still loading then,
    # which _wait_loaded goes on with, and with an error when nothing or another model answers.
    if sys.attach([program, "setup", "--service"], env=path):
        raise _Problem(f"transcribe's own setup did not finish. The reason is above. {_after_failed_setup()}")


def _after_failed_setup() -> str:
    """What answers now, and where to look."""
    address, chosen = _here(), _settings().get("model")
    health, _ = _health(address)
    if health is None:
        found = f"Nothing answers at {address} now."
    elif health.get("error"):
        found = f"Its service could not load its model: {_plain(health['error'])}"
    elif chosen and health["model"] != chosen:
        found = (f"A service answers at {address} with the model {_plain(health['model'])}, not {_plain(chosen)}: "
                 "another program may be using that port.")
    else:
        found = f"A service answers at {address} now."
    return f"{found}\nIf its service did not start, this says why: journalctl --user -u transcribe"


def _get_uv(sys: System, paths: Paths) -> str:
    uv = _find("uv")
    if uv:
        return uv
    sys.say("transcribe is installed with uv, a tool by Astral for Python programs, which is not on this computer. "
            "Its own installer puts it in ~/.local/bin and adds that folder to your shell's PATH, for your account "
            f"only and without sudo. It is this script: {UV_INSTALLER}")
    if not sys.yes("Download and run it?", default=False):
        raise _Problem("uv was not installed.")
    subscription.run_installer(sys, paths, UV_INSTALLER, "sh", "install-uv.sh")
    uv = _find("uv")
    if not uv:
        raise _Problem("uv's installer did not put it in ~/.local/bin. What it said is above.")
    return uv


def _token_here(sys: System, paths: Paths, address: str) -> str:
    """The token that TeamAI has, if the service still takes it, or a new one."""
    settings = paths.app / ".env"
    token = env_get(settings, TOKEN) or ""
    if env_get(settings, URL) == address and _can_be_sent(token) and _takes(address, token):
        sys.hide(token)
        return token
    program = _find("transcribe")
    if not program:
        sys.say("The program transcribe was not found in your account, so the installer cannot make a token for "
                f"TeamAI. Where it is, run this and copy what it prints: transcribe token add {APP}")
        return _ask_token(sys, address)
    listed = sys.run([program, "token", "list"])
    if listed.code:
        raise _Problem("transcribe's tokens could not be read. The reason is in the installer's log.")
    if APP in listed.out.split():
        sys.say(f"transcribe has a token named {APP} from before. A new one takes its place.")
        if sys.run([program, "token", "revoke", APP]).code:
            raise _Problem(f"transcribe's earlier token named {APP} could not be removed. The reason is in the "
                           "installer's log.")
    made = sys.run([program, "token", "add", APP], private=True)
    token = made.out.strip()
    sys.hide(token)
    if made.code or not _can_be_sent(token):
        raise _Problem(f"transcribe did not make a token. To see why, run: transcribe token add {APP}")
    if not _takes(address, token):
        raise _Problem(f"the service at {address} refuses the token that transcribe made for it. It may run in "
                       "another account, or with other settings.")
    return token


def revoke_token(sys: System) -> bool:
    """Takes TeamAI's token out of the service on this computer."""
    program = _find("transcribe")
    return bool(program) and sys.run([program, "token", "revoke", APP]).code == 0


def _check_boot(sys: System) -> None:
    if mac.HERE:  # how it starts there is the person's own doing
        return
    if sys.run(["systemctl", "--user", "is-enabled", "transcribe"]).code:
        sys.say("The transcribe service is not set to start by itself. If you do not start it in another way, run: "
                "systemctl --user enable transcribe")
    if not service.starts_at_boot():
        sys.say("Your services start only when you log in, so after a restart voice works only from then on. To "
                f"change that, run: sudo loginctl enable-linger {service.account()}")


# --- a service on another computer ---

def _other_computer(sys: System) -> tuple[str, str, float]:
    while True:
        try:
            address = _ask_address(sys)
            _wait_loaded(sys, address)
            token = _ask_token(sys, address)
            return address, token, _test(sys, address, token)
        except _Problem as problem:
            sys.say(f"This service cannot be used yet: {problem}")
            _again(sys)


def _again(sys: System) -> None:
    if sys.choose("What now?", [("again", "Try again"), ("stop", "Go on without voice")], "stop") == "stop":
        raise _Problem("no service was chosen.")


def test_from_teamai(ctx: "Ctx", *, ask: bool) -> None:
    """What the voice step sends to a service goes from the Terminal app, which macOS lets into the local network. TeamAI
    runs in the background, and macOS may keep it out until the person allows it, so only TeamAI's own try counts:
    https://developer.apple.com/documentation/technotes/tn3179-understanding-local-network-privacy
    To be called after the restart for the new settings. `ask`: the person is setting voice up now."""
    sys, address = ctx.sys, env_get(ctx.paths.app / ".env", URL)
    if not address or BLOCKED not in ctx.state.skipped:
        return
    if ctx.state.restart_needed:
        sys.say("TeamAI itself tries the voice service only after its restart: run the install command again then.")
        return
    if ask:
        sys.say("Now TeamAI itself sends the recording to the voice service. If macOS asks whether a program such as "
                "python3.13 may find devices on your local network, that is TeamAI: click Allow.")
    while problem := _try_from_teamai(ctx, address, wait=ask):
        if not ask or sys.choose("What now?", [("again", "Try again"), ("stop", "Go on. Voice works once TeamAI can use the "
                                               "service")], "stop") == "stop":
            return
    _mark(ctx, blocked=False)
    sys.say("Voice works: TeamAI itself had the test recording turned into text.")


def after_upgrade(ctx: "Ctx") -> None:
    """On a Mac. macOS knows a program by its signature, and an upgrade can bring another Python."""
    address = env_get(ctx.paths.app / ".env", URL)
    if not address or _is_here(address) or BLOCKED in ctx.state.skipped or _health(address)[0] is None:
        return
    if _try_from_teamai(ctx, address, wait=False):
        _mark(ctx, blocked=True)


def _try_from_teamai(ctx: "Ctx", address: str, *, wait: bool) -> str:
    """Returns what went wrong, which it has told, or nothing."""
    sys = ctx.sys
    try:
        if wait:
            _wait_loaded(sys, address)
        else:
            health, problem = _health(address)
            if health is None:
                raise _Problem(problem)
            if health.get("loaded") is not True:
                raise _Problem("it is still loading its model.")
    except _Problem as problem:
        sys.say(f"The voice service is not ready, so TeamAI did not try it: {problem}")
        return str(problem)
    sys.say("Testing whether TeamAI itself can use the voice service.")
    problem = _through_teamai(ctx.paths)
    if problem:
        sys.say(f"TeamAI itself could not use the voice service: {problem}"
                + (f"\n{mac.NETWORK}" if "unreachable" in problem else ""))
    return problem


def _through_teamai(paths: Paths) -> str:
    """Has the running TeamAI turn the test recording into text. Returns what went wrong, or nothing."""
    try:
        token = (paths.config / "owner_token").read_text(encoding="utf-8").strip()
        body, kind = _form("audio")
        answer = json.loads(_send(_request(f"{service.BASE}/api/voice/transcribe", token, body, kind), SLOW_LIMIT_S + ASK_S))
        return "" if isinstance(answer, dict) and answer.get("text") else "no text came back."
    except urllib.error.HTTPError as error:
        try:
            detail = json.loads(error.read())["detail"]
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
            detail = f"error {error.code}"
        return f"{_plain(detail)}."
    except (OSError, ValueError, http.client.HTTPException):  # an error may quote the token
        return "TeamAI did not answer."


def _ask_address(sys: System) -> str:
    while True:
        address = sys.ask("The service's address, such as https://my-box.example.ts.net:").rstrip("/")
        try:
            parts = urlsplit(address)
            valid = (parts.scheme in ("http", "https") and parts.hostname and parts.port != 0
                     and not re.search(r"[\s\x00-\x1f\x7f?#@]", address) and address.isascii())
        except ValueError:
            valid = False
        if not valid:
            sys.say("That is not a full address. It starts with https:// and has no user name, ? or # in it.")
            continue
        if parts.scheme == "https" or parts.hostname in ("127.0.0.1", "localhost"):
            return address
        sys.say("This address is not encrypted: whoever can listen on the network between the two computers gets your "
                "voice and the token.")
        if sys.yes("Use it anyway?", default=False):
            return address


def _ask_token(sys: System, address: str) -> str:
    """One that the service takes."""
    while True:
        token = sys.ask("The service's token (it is not shown):", secret=True).strip()
        if _can_be_sent(token) and _takes(address, token):
            return token
        sys.say("The service answers, but refuses this token.")
        _again(sys)


# --- talking to a service ---

def _wait_loaded(sys: System, address: str, *, model: str | None = None, starting: bool = False) -> None:
    """Until the service has loaded its model, which must be `model` if one is given. One that is
    `starting` may not answer yet."""
    began = noted = time.monotonic()
    told = False
    while True:
        health, problem = _health(address)
        if health is None:
            if not starting:
                raise _Problem(f"nothing usable answers at {address}: {problem}")
        elif health.get("error"):
            raise _Problem(f"the service could not load its model: {_plain(health['error'])}")
        elif model and health["model"] != model:
            problem = f"it runs with the model {_plain(health['model'])}, and {model} is the one that was chosen."
        elif health.get("loaded") is True:
            return
        else:
            problem = "it is still loading its model."
        now = time.monotonic()
        if now - began >= LOAD_S:
            raise _Problem(f"the service was not ready within {LOAD_S / 60:.0f} minutes: {problem}")
        if not told:
            sys.say("Waiting until the service has loaded its model. This can take up to 5 minutes.")
            told = True
        elif now - noted >= STILL_S:
            sys.say("Still waiting for the service.")
            noted = now
        time.sleep(POLL_S)


def _health(address: str) -> tuple[dict | None, str]:
    """What the service says of itself, or None and why."""
    try:
        health = json.loads(_send(urllib.request.Request(f"{address}/healthz"), ASK_S))
    except urllib.error.HTTPError as error:
        return None, f"it answers with error {error.code}, so it is not transcribe."
    except (OSError, http.client.HTTPException) as error:
        return None, str(error)
    except ValueError:
        health = None
    if not isinstance(health, dict) or not {"ok", "model"} <= set(health):
        return None, "what answers there is not transcribe."
    return health, ""


def _can_be_sent(token: str) -> bool:
    return bool(token) and token.isascii() and token.isprintable() and " " not in token


def _takes(address: str, token: str) -> bool:
    """Whether the service accepts the token."""
    try:
        _send(_request(f"{address}/v1/models", token), ASK_S)
        return True
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            return False
        raise _Problem(f"the service answers with error {error.code} when asked about the token.") from None
    except (OSError, http.client.HTTPException) as error:
        raise _Problem(f"the service stopped answering: {error}") from None


def _test(sys: System, address: str, token: str) -> float:
    """Sends the test recording and returns how many seconds it took."""
    sys.say("Testing it with a recording of about a minute, spoken by a computer.")
    text, seconds = _transcribe(address, token)
    heard = set(re.findall(r"[a-z]+", text.lower()))
    if not heard:
        raise _Problem("the service heard nothing in the test recording.")
    if len(heard & WORDS) < ENOUGH_WORDS:
        raise _Problem("the text that came back is not what the test recording says.")
    return seconds


def _transcribe(address: str, token: str) -> tuple[str, float]:
    """The text of the test recording, and how long it took, asked for as TeamAI does."""
    request = _request(f"{address}/v1/audio/transcriptions", token, *_form("file", response_format="json"))
    began = time.monotonic()
    try:
        answer = json.loads(_send(request, SLOW_LIMIT_S))
        text = answer["text"] if isinstance(answer, dict) else None
    except urllib.error.HTTPError as error:
        raise _Problem({401: "the service refuses the token.", 503: "the service is busy or still starting.",
                        504: "the test recording took the service too long. A smaller model is faster."}.get(
                            error.code, f"the service answers the test recording with error {error.code}.")) from None
    except (OSError, http.client.HTTPException) as error:
        raise _Problem(f"the test recording got no answer: {error}") from None
    except (ValueError, KeyError):
        text = None
    if not isinstance(text, str):
        raise _Problem("the service's answer to the test recording could not be read.")
    return text, time.monotonic() - began


def _form(name: str, **fields: str) -> tuple[bytes, str]:
    """The test recording as a form's file, and the form's type."""
    mark = uuid.uuid4().hex
    parts = [f'--{mark}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n' for key, value in fields.items()]
    parts.append(f'--{mark}\r\nContent-Disposition: form-data; name="{name}"; filename="{CLIP.name}"\r\n'
                 "Content-Type: audio/ogg\r\n\r\n")
    return "".join(parts).encode() + CLIP.read_bytes() + f"\r\n--{mark}--\r\n".encode(), f"multipart/form-data; boundary={mark}"


def _request(url: str, token: str, body: bytes | None = None, kind: str = "") -> urllib.request.Request:
    request = urllib.request.Request(url, data=body, headers={"Content-Type": kind} if kind else {})
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    return request


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """TeamAI follows none either, and the token is for this address only."""

    def redirect_request(self, *args):
        return None


def _send(request: urllib.request.Request, timeout: float) -> bytes:
    """Past any proxy of the environment, as TeamAI does it."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirects())
    with opener.open(request, timeout=timeout) as response:
        return response.read()


def _plain(text: object) -> str:
    """Another program's words, safe to show."""
    return "".join(c if c.isprintable() else " " for c in str(text))[:300]
