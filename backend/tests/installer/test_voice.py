"""The voice step. The transcribe service is a made-up one on a free port, uv and transcribe are made-up
commands; no network, no real service, no real home."""
import io
import json
import re
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.installer import cli, subscription, voice
from app.installer.cli import Ctx
from app.installer.state import State, env_get, env_set
from app.installer.system import Result

from .fakes import FakeSystem

SMALL, LARGE = "Systran/faster-whisper-small", "Systran/faster-whisper-large-v3"
HEARD = "Good morning. Please open the whether workflow. The blue bicycle in the garden shed needs a new chain."
NEW, OLD = "new-token-abc", "old-token-xyz"
INSTALL = "tool install git+https://github.com/antoniobruchidev/transcribe@v0.2.0"


class Transcribe:
    """A transcribe service. `health` is what /healthz says, `tokens` those it takes, `clip` the code and
    answer for a recording."""

    def __init__(self):
        self.health = [{"ok": True, "model": SMALL, "loaded": True}]  # the last one stays
        self.tokens = {OLD}
        self.clip = (200, {"text": HEARD})
        self.clips: list[tuple[str, bytes]] = []
        self.port = 0

    @property
    def address(self):
        return f"http://127.0.0.1:{self.port}"


@pytest.fixture
def server():
    state = Transcribe()

    class Handler(BaseHTTPRequestHandler):
        def answer(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            token = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
            if self.path == "/healthz":
                assert not token
                code, reply = 200, state.health.pop(0) if len(state.health) > 1 else state.health[0]
            elif token not in state.tokens:
                code, reply = 401, {"error": {"message": "Incorrect API key provided."}}
            elif self.path == "/v1/models":
                code, reply = 200, {"object": "list", "data": []}
            else:
                state.clips.append((self.headers["Content-Type"], body))
                code, reply = state.clip
            data = json.dumps(reply).encode()
            self.send_response(code)
            if code == 302:
                self.send_header("Location", "http://127.0.0.1:1/elsewhere")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = answer

        def log_message(self, *args):
            pass

    made = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    state.port = made.server_port
    threading.Thread(target=made.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    yield state
    made.shutdown()
    made.server_close()


@pytest.fixture
def home(tmp_path, monkeypatch):
    """The home folder, with nothing on PATH."""
    (tmp_path / "empty").mkdir()
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    return tmp_path / "home"


def program(home, name):
    file = home / ".local/bin" / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("#!/bin/sh\n")
    file.chmod(0o755)
    return str(file)


def configure(home, port, **values):
    folder = home / ".config/transcribe"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.json").write_text(json.dumps({
        "port": port, "model": SMALL, "device": "cpu", "clip_timeout_s": 240, **values}))


class Computer(FakeSystem):
    """`uv tool install` puts transcribe there, its setup writes the settings and starts the service."""

    def __init__(self, answers, home, server, results=None, *, tokens=(), **settings):
        super().__init__(answers, results)
        self.home, self.server, self.settings, self.tokens = home, server, settings, set(tokens)
        self.paths_given = []
        self.secrets = []

    def ask(self, question, *, secret=False):
        answer = super().ask(question, secret=secret)
        if secret:
            self.secrets.append(answer)
        return answer

    def run(self, argv, *, env=None, **kwargs):
        done = super().run(argv, env=env, **kwargs)
        command = " ".join(argv)
        if env:
            self.paths_given.append(env["PATH"])
        if done != Result(0, "", ""):
            return done
        if command.endswith("install-uv.sh"):
            program(self.home, "uv")
        elif INSTALL in command:
            program(self.home, "transcribe")
        elif command.endswith("transcribe setup --service"):
            configure(self.home, self.server.port, **self.settings)
        elif command.endswith("transcribe token list"):
            return Result(0, "".join(f"{name}\n" for name in sorted(self.tokens)), "")
        elif command.endswith("transcribe token revoke teamai"):
            self.tokens.remove("teamai")
        elif command.endswith("transcribe token add teamai"):
            if "teamai" in self.tokens:
                return Result(1, "app 'teamai' already has a token\n", "")
            self.server.tokens.add(NEW)
            return Result(0, NEW + "\n", "")
        return done


@pytest.fixture
def ctx(paths, system_root):
    linger = system_root / "var/lib/systemd/linger"
    linger.mkdir(parents=True)
    (linger / subscription.service.account()).touch()

    def make(system, **recorded):
        state = State.load(paths)
        for key, value in {"version": "0.4.0", "phone": "yes", **recorded}.items():
            setattr(state, key, value)
        state.save()
        return Ctx(system, paths, state)
    return make


def setting(c, key):
    return env_get(c.paths.app / ".env", key)


def shown(c):
    return c.sys.output.getvalue()


def failed(c):
    assert State.load(c.paths).skipped == ["voice"] and voice.done(c)
    assert "teamai setup" in shown(c) and "On this phone" in shown(c)
    return True


# --- a service that is there ---

def test_a_running_service_is_offered_first(ctx, home, server):
    program(home, "transcribe")
    configure(home, server.port)
    c = ctx(Computer(["y", ""], home, server, tokens=["eyeball"]))
    voice.run(c)
    assert f"1) The one that runs on this computer (model {SMALL})" in shown(c)
    assert setting(c, voice.URL) == server.address and setting(c, voice.TOKEN) == NEW
    assert setting(c, voice.TIMEOUT) == "250"
    saved = State.load(c.paths)
    assert saved.voice == "local" and saved.skipped == [] and saved.restart_needed and voice.done(c)
    assert not any("uv" in call or "revoke" in call for call in c.sys.calls)
    assert NEW not in shown(c) and NEW not in c.sys.log.read_text()
    assert [call for call in c.sys.private if "token add" in call]
    kind, body = server.clips[0]
    assert kind.startswith("multipart/form-data") and voice.CLIP.read_bytes() in body and b'name="file"' in body


def test_a_running_service_that_still_loads_is_waited_for(ctx, home, server):
    program(home, "transcribe")
    configure(home, server.port)
    loading = {"ok": True, "model": SMALL, "loaded": False}
    server.health = [loading, loading, loading, {"ok": True, "model": SMALL, "loaded": True}]
    c = ctx(Computer(["y", ""], home, server))
    voice.run(c)
    assert len(server.health) == 1 and "Waiting until the service" in shown(c)
    assert State.load(c.paths).voice == "local"


def test_a_later_success_clears_what_was_skipped(ctx, home, server):
    program(home, "transcribe")
    configure(home, server.port)
    c = ctx(Computer(["y", ""], home, server), skipped=["voice", "sandbox"])
    voice.run(c)
    assert State.load(c.paths).skipped == ["sandbox"]


def test_the_restart_is_recorded_before_the_settings_are_written(ctx, home, server, monkeypatch):
    program(home, "transcribe")
    configure(home, server.port)
    c, recorded = ctx(Computer(["y", ""], home, server)), []
    monkeypatch.setattr(voice, "env_set", lambda *_: recorded.append(State.load(c.paths).restart_needed))
    voice.run(c)
    assert recorded == [True]


def test_an_earlier_token_is_revoked_first(ctx, home, server):
    program(home, "transcribe")
    configure(home, server.port)
    c = ctx(Computer(["y", ""], home, server, tokens=["teamai", "eyeball"]))
    voice.run(c)
    asked = [call.split("transcribe ", 1)[1] for call in c.sys.calls if "transcribe token" in call]
    assert asked == ["token list", "token revoke teamai", "token add teamai"]


def test_a_token_that_still_works_is_kept(ctx, home, server):
    program(home, "transcribe")
    configure(home, server.port)
    c = ctx(Computer(["y", ""], home, server, tokens=["teamai"]))
    env_set(c.paths.app / ".env", {voice.URL: server.address, voice.TOKEN: OLD, voice.TIMEOUT: "400"})
    voice.run(c)
    assert not any("token" in call for call in c.sys.calls)
    assert setting(c, voice.TOKEN) == OLD and setting(c, voice.TIMEOUT) == "400"
    assert not State.load(c.paths).restart_needed and OLD not in c.sys.log.read_text()


def test_a_service_whose_program_is_elsewhere(ctx, home, server):
    configure(home, server.port)
    c = ctx(Computer(["y", "", "wrong-token", "again", OLD], home, server))
    voice.run(c)
    assert setting(c, voice.TOKEN) == OLD and "transcribe token add teamai" in shown(c)
    assert c.sys.secrets == ["wrong-token", OLD]
    assert "refuses this token" in shown(c)
    assert not {"wrong-token", OLD} & set(re.findall(r"[\w-]+", c.sys.log.read_text()))


def test_a_service_that_refuses_its_own_new_token(ctx, home, server):
    program(home, "transcribe")
    configure(home, server.port)
    c = ctx(Computer(["y", ""], home, server, {f"{home}/.local/bin/transcribe token add": Result(0, "other\n", "")}))
    voice.run(c)
    assert failed(c) and "another account" in shown(c) and setting(c, voice.URL) is None


def test_starting_at_boot_is_checked(ctx, home, server, system_root):
    program(home, "transcribe")
    configure(home, server.port)
    (system_root / "var/lib/systemd/linger" / subscription.service.account()).unlink()
    c = ctx(Computer(["y", ""], home, server, {"systemctl --user is-enabled": Result(1, "disabled\n", "")}))
    voice.run(c)
    assert "enable-linger" in shown(c) and "systemctl --user enable transcribe" in shown(c)
    assert State.load(c.paths).voice == "local"


# --- another computer ---

def test_another_computers_service(ctx, home, server):
    c = ctx(Computer(["y", "other", server.address + "/", OLD], home, server))
    voice.run(c)
    assert setting(c, voice.URL) == server.address and setting(c, voice.TOKEN) == OLD
    assert setting(c, voice.TIMEOUT) is None and State.load(c.paths).voice == "remote"
    assert not any("transcribe" in call for call in c.sys.calls) and c.sys.secrets == [OLD]
    assert OLD not in c.sys.log.read_text() and OLD not in shown(c)


def test_a_wrong_token_is_told_apart_from_no_service(ctx, home, server):
    c = ctx(Computer(["y", "other", "http://127.0.0.1:1", "again", server.address, "bad", "stop"], home, server))
    voice.run(c)
    assert "nothing usable answers at http://127.0.0.1:1" in shown(c) and "refuses this token" in shown(c)
    assert shown(c).index("nothing usable") < shown(c).index("refuses this token")
    assert failed(c) and setting(c, voice.URL) is None and server.clips == []


@pytest.mark.parametrize("address", ["box.example.ts.net", "ftp://box", "https://", "https://me:pw@box",
                                     "https://b?x=1", "https://box:port", "https://box /x"])
def test_an_address_that_is_none(ctx, home, server, address):
    c = ctx(Computer(["y", "other", address, server.address, OLD], home, server))
    voice.run(c)
    assert "not a full address" in shown(c) and setting(c, voice.URL) == server.address


@pytest.mark.parametrize("yes", [False, True])
def test_an_unencrypted_address_needs_a_yes(ctx, home, server, monkeypatch, yes):
    asked = []

    def send(request, timeout):
        asked.append(request.full_url)
        raise urllib.error.URLError("no route")
    monkeypatch.setattr(voice, "_send", send)
    c = ctx(Computer(["y", "other", "http://box.example", *(["y"] if yes else ["", "https://box.example"]), "stop"],
                     home, server))
    voice.run(c)
    assert "not encrypted" in shown(c) and failed(c)
    assert asked[1:] == [("http" if yes else "https") + "://box.example/healthz"]


def test_a_redirect_is_not_followed(ctx, home, server):
    server.clip = (302, {})
    c = ctx(Computer(["y", "other", server.address, OLD, "stop"], home, server))
    voice.run(c)
    assert failed(c) and "error 302" in shown(c)


# --- installing ---

@pytest.fixture
def downloads(monkeypatch):
    asked = []

    def run_installer(sys, paths, address, shell, name):
        asked.append(address)
        sys.attach([shell, name])
    monkeypatch.setattr(subscription, "run_installer", run_installer)
    return asked


def test_installs_uv_and_the_service(ctx, home, server, downloads):
    server.health = [{"ok": True, "model": LARGE, "loaded": True}, {"ok": True, "model": SMALL, "loaded": False},
                     {"ok": True, "model": SMALL, "loaded": True}]
    c = ctx(Computer(["y", "", "y", "y"], home, server))
    voice.run(c)
    bin_folder = home / ".local/bin"
    ours = [call for call in c.sys.calls if call.startswith(("sh ", str(home)))]
    assert ours[:3] == ["sh install-uv.sh", f"{bin_folder}/uv {INSTALL}", f"{bin_folder}/transcribe setup --service"]
    assert downloads == ["https://astral.sh/uv/install.sh"] and downloads[0] in shown(c)
    assert all(path.startswith(f"{bin_folder}:") for path in c.sys.paths_given) and len(c.sys.paths_given) == 2
    assert shown(c).index("3 GB") < shown(c).index("Install it?")
    warned = shown(c).split("Now transcribe asks")[1]  # before it starts, because nothing moves then
    assert all(part in warned for part in ("3 GB", "500 MB", "half an hour", "Ctrl-C is safe",
                                          "from the beginning"))  # a stopped download of the model is not resumed
    assert "Waiting until the service" in shown(c) and "AMD" not in shown(c)
    assert setting(c, voice.TOKEN) == NEW and setting(c, voice.TIMEOUT) == "250"
    assert State.load(c.paths).voice == "local"


def test_uv_that_is_there_is_used(ctx, home, server, downloads):
    program(home, "uv")
    c = ctx(Computer(["y", "", "y"], home, server))
    voice.run(c)
    assert downloads == [] and State.load(c.paths).voice == "local"


def test_a_graphics_card_gets_the_usual_time(ctx, home, server, system_root):
    program(home, "uv")
    server.health = [{"ok": True, "model": LARGE, "loaded": True}]
    c = ctx(Computer(["y", "", "y"], home, server, model=LARGE, device="cuda", clip_timeout_s=120))
    env_set(c.paths.app / ".env", {voice.TIMEOUT: "250"})  # from when it had none
    voice.run(c)
    assert State.load(c.paths).voice == "local" and setting(c, voice.TIMEOUT) is None


def test_amd_graphics(ctx, home, server, system_root):
    (system_root / "dev").mkdir()
    (system_root / "dev/kfd").touch()
    c = ctx(Computer(["y", "", ""], home, server))
    voice.run(c)
    assert "type: cpu" in shown(c) and "part of the processor" in shown(c) and voice.AMD_BUILDS in shown(c)
    assert failed(c) and not any("tool install" in call for call in c.sys.calls)


@pytest.mark.parametrize("amd", [True, False])
def test_the_last_words_before_transcribes_questions(ctx, home, server, system_root, amd):
    """Its own suggestion for AMD graphics leads to a question that takes nothing but a file."""
    (system_root / "dev").mkdir()
    if amd:
        (system_root / "dev/kfd").touch()
    program(home, "uv")
    c = ctx(Computer(["y", "", "y"], home, server))
    before = []
    attach = c.sys.attach
    c.sys.attach = lambda argv, **kwargs: before.append(shown(c)) or attach(argv, **kwargs)
    voice.run(c)
    last = before[-1].strip().splitlines()[-1]
    assert ("type cpu at the first question" in last) == amd and ("Enter takes what it suggests" in last) != amd


@pytest.mark.parametrize("answers, results, reason", [
    (["y", "", "y", "n"], {}, "uv was not installed"),
    (["y", "", "y", "y"], {"sh install-uv.sh": Result(1, "", "")}, "uv's installer"),
    (["y", "", "y", "y"], {"{bin}/uv": Result(2, "", "")}, "could not be installed"),
    (["y", "", "y", "y"], {"{bin}/transcribe setup": Result(1, "", "")}, "did not finish"),
    (["y", "", "y", "y"], {"{bin}/transcribe token list": Result(1, "", "x")}, "tokens could not be read"),
    (["y", "", "y", "y"], {"{bin}/transcribe token add": Result(1, "secret-ish", "")}, "did not make a token"),
])
def test_whatever_fails_the_install_goes_on(ctx, home, server, downloads, answers, results, reason):
    results = {key.format(bin=home / ".local/bin"): value for key, value in results.items()}
    c = ctx(Computer(answers, home, server, results))
    voice.run(c)
    assert failed(c) and reason in shown(c) and setting(c, voice.URL) is None
    assert "secret-ish" not in c.sys.log.read_text()


# --- what transcribe's own setup leaves behind: from v0.2.0 it waits up to a minute for the service ---

def test_a_setup_that_ends_well_while_the_model_still_loads_is_waited_for(ctx, home, server, downloads):
    loading = {"ok": True, "model": SMALL, "loaded": False}
    server.health = [loading, loading, loading, {"ok": True, "model": SMALL, "loaded": True}]
    program(home, "uv")
    c = ctx(Computer(["y", "", "y"], home, server))
    voice.run(c)
    assert "Waiting until the service has loaded its model" in shown(c)
    assert State.load(c.paths).voice == "local" and len(server.clips) == 1


class FailingSetup(Computer):
    """transcribe's setup writes its settings and then exits with an error, as when its service does not come up."""

    def run(self, argv, **kwargs):
        done = super().run(argv, **kwargs)
        return Result(1, "", "") if argv[-2:] == ["setup", "--service"] else done


@pytest.mark.parametrize("health, said", [
    (None, "Nothing answers at {address}"),
    ({"ok": True, "model": LARGE, "loaded": True}, f"answers at {{address}} with the model {LARGE}, not {SMALL}"),
    ({"ok": False, "model": SMALL, "loaded": False, "error": "no libcublas"}, "could not load its model: no libcublas"),
])
def test_a_setup_that_fails_says_what_answers_now(ctx, home, server, health, said):
    program(home, "uv")
    server.health = [health]
    c = ctx(FailingSetup(["y", "", "y"], home, server))
    if health is None:  # its settings name a port where nothing listens
        server.port = 1
    voice.run(c)
    address = f"http://127.0.0.1:{server.port}"
    assert failed(c) and "did not finish" in shown(c) and said.format(address=address) in shown(c)
    assert "journalctl --user -u transcribe" in shown(c) and setting(c, voice.URL) is None
    assert not any("token" in call for call in c.sys.calls)


@pytest.mark.parametrize("health, reason", [
    ({"ok": True, "model": LARGE, "loaded": True}, f"{SMALL} is the one that was chosen"),
    ({"ok": True, "model": SMALL, "loaded": False}, "still loading"),
    ({"ok": False, "model": SMALL, "loaded": False, "error": "no libcublas"}, "no libcublas"),
    ({"ok": True}, "not transcribe"),
])
def test_a_service_that_never_gets_ready(ctx, home, server, monkeypatch, health, reason):
    monkeypatch.setattr(voice, "LOAD_S", 0.05)
    program(home, "uv")
    server.health = [health]
    c = ctx(Computer(["y", "", "y"], home, server))
    voice.run(c)
    assert failed(c) and reason in shown(c) and server.clips == []


def test_a_port_that_another_program_uses(ctx, home, server):
    c = ctx(Computer(["y", ""], home, server, {"ss -ltnH": Result(0, "LISTEN 0 5 127.0.0.1:1 0.0.0.0:*\n", "")}))
    voice.run(c)
    assert failed(c) and "uses port 1." in shown(c) and not any("install" in call for call in c.sys.calls)


# --- through TeamAI, for a Mac ---

@pytest.mark.parametrize("code,answer,problem", [
    (200, {"text": HEARD}, ""), (200, {"text": ""}, "no text came back."), (500, ["x"], "error 500."),
    (502, {"detail": "transcribe service unreachable: ConnectError"}, "transcribe service unreachable: ConnectError.")])
def test_the_running_teamai_makes_the_text(ctx, home, server, monkeypatch, code, answer, problem):
    c, asked = ctx(Computer([], home, server)), []
    (c.paths.config / "owner_token").write_text("the-owners\n")

    def send(request, timeout):
        asked.append((request.full_url, request.unredirected_hdrs["Authorization"], request.data))
        if code != 200:
            raise urllib.error.HTTPError(request.full_url, code, "x", {}, io.BytesIO(json.dumps(answer).encode()))
        return json.dumps(answer).encode()
    monkeypatch.setattr(voice, "_send", send)
    assert voice._through_teamai(c.paths) == problem
    (address, token, body), = asked
    assert address == f"{voice.service.BASE}/api/voice/transcribe" and token == "Bearer the-owners"
    assert b'name="audio"; filename="voice-test.ogg"' in body and voice.CLIP.read_bytes() in body


# --- the test recording ---

@pytest.mark.parametrize("clip, reason", [
    ((200, {"text": " "}), "heard nothing"), ((200, {"text": "Thank you for watching."}), "not what"),
    ((200, ["x"]), "could not be read"), ((504, {}), "smaller model"), ((500, {}), "error 500")])
def test_a_recording_that_does_not_come_back(ctx, home, server, clip, reason):
    program(home, "transcribe")
    configure(home, server.port)
    server.clip = clip
    c = ctx(Computer(["y", ""], home, server))
    voice.run(c)
    assert failed(c) and reason in shown(c) and setting(c, voice.URL) is None


@pytest.mark.parametrize("seconds, settings, warned", [
    (49, {}, True), (47, {}, False), (13, {"device": "cuda", "clip_timeout_s": 120}, True),
    (11, {"device": "cuda", "clip_timeout_s": 120}, False), (30, {"clip_timeout_s": 120}, True)])
def test_a_slow_service_is_told(ctx, home, server, monkeypatch, seconds, settings, warned):
    program(home, "transcribe")
    configure(home, server.port, **settings)
    monkeypatch.setattr(voice, "_transcribe", lambda address, token: (HEARD, seconds))
    c = ctx(Computer(["y", ""], home, server))
    voice.run(c)
    assert ("long recordings may fail" in shown(c)) == warned and State.load(c.paths).skipped == []


def test_a_slow_service_elsewhere_gets_more_time(ctx, home, server, monkeypatch):
    monkeypatch.setattr(voice, "_transcribe", lambda address, token: (HEARD, 13))
    c = ctx(Computer(["y", "other", server.address, OLD], home, server))
    voice.run(c)
    assert setting(c, voice.TIMEOUT) == "250" and "may fail" not in shown(c)


def test_the_recording_is_the_one_whose_words_are_expected():
    assert voice.CLIP.stat().st_size < 500_000 and voice.CLIP.read_bytes()[:4] == b"OggS"


# --- declining, done ---

@pytest.mark.parametrize("answers", [[""], ["y", "later"]])
def test_declining(ctx, home, server, answers):
    c = ctx(Computer(answers, home, server))
    assert not voice.done(c)
    voice.run(c)
    assert failed(c) and "Apple or Google" in shown(c) and "browser" in shown(c) and c.sys.calls == []


def test_declining_a_change_keeps_what_works(ctx, home, server):
    configure(home, server.port)
    c = ctx(Computer([""], home, server), voice="local")
    env_set(c.paths.app / ".env", {voice.URL: server.address})
    voice.run(c)
    assert State.load(c.paths).skipped == [] and voice.done(c)


@pytest.mark.parametrize("answers", [["y", "", ""], ["y", "later"], [""]])
def test_a_failed_change_keeps_what_works(ctx, home, server, answers):
    server.clip = (500, {})
    program(home, "transcribe")
    configure(home, server.port)
    c = ctx(Computer(answers, home, server), voice="local", skipped=["voice", "sandbox"])
    env_set(c.paths.app / ".env", {voice.URL: server.address, voice.TOKEN: OLD})
    voice.run(c)
    assert State.load(c.paths).skipped == ["sandbox"] and setting(c, voice.TOKEN) == OLD
    assert "stay" in shown(c) and voice.WITHOUT not in shown(c)
    assert ("error 500" in shown(c)) == (len(answers) == 3)


@pytest.mark.parametrize("kind", ["local", "remote"])
def test_a_configured_service_that_is_gone_is_told_and_not_asked_about(ctx, home, server, monkeypatch, kind):
    monkeypatch.setattr(cli, "STEPS", [step for step in cli.STEPS if step.name == "voice"])
    monkeypatch.setattr(cli, "hold_lock", lambda home: None)
    c = ctx(Computer([], home, server), voice=kind)
    env_set(c.paths.app / ".env", {voice.URL: server.address})
    assert cli.main(["install"], c.sys, c.paths) == 0 and "does not answer" not in shown(c)
    env_set(c.paths.app / ".env", {voice.URL: "http://127.0.0.1:1"})
    again = Computer([], home, server)
    assert cli.main(["install"], again, c.paths) == 0
    assert again.output.getvalue().count("does not answer") == 1 and again.calls == []
