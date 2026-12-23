"""The phone step: Tailscale. Commands and the address check are made up; nothing is reached."""
import io
import json
import urllib.request

import pytest

from app.installer import cli, subscription, vpn
from app.installer.cli import Ctx
from app.installer.state import State, env_get, env_set
from app.installer.system import Declined, Result, StepFailed

from .fakes import ServiceSystem

REAL_FETCH = vpn._fetch  # conftest.py replaces it in every test
NAME = "box.example.ts.net"
ADDRESS = f"https://{NAME}"
OURS = "http://127.0.0.1:7440"
UP = "sudo tailscale up"
SERVE = "sudo tailscale serve --bg --https=443 http://127.0.0.1:7440"


def web(port=443, proxy=OURS, name=NAME):
    return {"TCP": {str(port): {"HTTPS": True}}, "Web": {f"{name}:{port}": {"Handlers": {"/": {"Proxy": proxy}}}}}


def both(*configs):
    merged = {}
    for config in configs:
        for key, value in config.items():
            merged.setdefault(key, {}).update(value)
    return merged


OTHER = "http://127.0.0.1:3000"


# --- serve_port ---

@pytest.mark.parametrize("config, expected", [
    ({}, (443, False)),
    (web(proxy=OTHER), (7443, False)),
    ({"TCP": {"443": {"TCPForward": "127.0.0.1:22"}}}, (7443, False)),
    ({"Web": web(proxy=OTHER)["Web"]}, (7443, False)),
    (web(), (443, True)),
    (web(proxy="http://localhost:7440"), (443, True)),
    (web(7443), (7443, True)),
    (both(web(proxy=OTHER), web(7443)), (7443, True)),
    (both(web(proxy=OTHER), web(7443, OTHER)), None),
    (web(name="old.example.ts.net"), (443, False)),
    (web(7443, name="old.example.ts.net"), (7443, False)),
    (both(web(name="old.example.ts.net"), web(7443)), (7443, True)),
    (both(web(name="old.example.ts.net"), web(proxy=OTHER)), (7443, False)),
    ({"TCP": {"443": {"HTTPS": True}}, "Web": {"old.example.ts.net:443": {"Handlers": {
        "/": {"Proxy": OURS}, "/files": {"Path": "/srv"}}}}}, (7443, False)),
    ({"Foreground": {"abc": web()}}, (7443, False)),
    ({"Services": {"svc:x": web()}, "Other": 1, "TCP": None, "Web": None}, (443, False)),
])
def test_serve_port(config, expected):
    assert vpn.serve_port(config, NAME) == expected


@pytest.mark.parametrize("config, listening, expected", [
    ({}, {443}, (7443, False)),
    ({}, {443, 7443}, None),
    (web(), {443}, (443, True)),
    (web(name="old.example.ts.net"), {443}, (443, False)),
    (web(proxy=OTHER), {7443}, None),
])
def test_serve_port_with_programs_listening(config, listening, expected):
    assert vpn.serve_port(config, NAME, listening) == expected


# --- the step ---

class Tailnet(ServiceSystem):
    """A computer with Tailscale. `state` is its BackendState, `config` what it serves. `up` and `serve`
    say whether those commands work, `listening` the ports that other programs listen on."""

    def __init__(self, answers=None, results=None, *, state="Running", name=NAME + ".", config=None,
                 installed=True, up=True, serve=True, listening=()):
        super().__init__(answers, results, running=True)
        self.state, self.name, self.config = state, name, config or {}
        self.installed, self.up, self.serve = installed, up, serve
        self.listening = listening

    def run(self, argv, **kwargs) -> Result:
        if argv == ["ss", "-ltnH"]:
            if "ss" in self.results:
                return self.results["ss"]
            served = [f"100.64.0.1:{port}" for port in self.config.get("TCP") or {}]  # tailscaled's own
            local = [*(f"0.0.0.0:{port}" for port in self.listening), *served, "[::1]:631"]
            return Result(0, "".join(f"LISTEN 0 4096 {address} 0.0.0.0:*\n" for address in local), "")
        done = super().run(argv, **kwargs)
        command = self.calls[-1] if self.calls else ""
        if done != Result(0, "", ""):
            return done
        if command.startswith("sh ") and command.endswith("install-tailscale.sh"):
            self.installed = True
        elif command == "tailscale version" and not self.installed:
            return Result(127, "", "No such file")
        elif command.endswith("tailscale status --json"):
            return Result(0, json.dumps({"BackendState": self.state, "Self": {"DNSName": self.name}}), "")
        elif command.endswith("tailscale serve status --json"):
            return Result(0, json.dumps(self.config) if self.config else "", "")
        elif command == UP:
            if not self.up:
                return Result(1, "", "")
            self.state = "Running"
        elif command.startswith("sudo tailscale serve --bg"):
            if not self.serve:
                return Result(1, "", "")
            self.config = both(self.config, web(int(argv[4].split("=")[1])))
        return done


@pytest.fixture
def healthy(monkeypatch):
    """The addresses that were checked; each answers as TeamAI does."""
    asked = []
    monkeypatch.setattr(vpn, "_fetch", lambda url: asked.append(url) or {"ok": True})
    monkeypatch.setattr(vpn, "POLL_S", 0.01)
    return asked


@pytest.fixture
def ctx(paths, teamai):
    paths.config.mkdir(parents=True, exist_ok=True)
    (paths.config / "owner_token").write_text(teamai.token)
    paths.unit.write_text(cli.service.unit_text(paths))

    def make(system, **recorded) -> Ctx:
        state = State.load(paths)
        for key, value in {"version": "0.4.0", "phone": "yes", **recorded}.items():
            setattr(state, key, value)
        state.save()
        return Ctx(system, paths, state)
    return make


def url(ctx):
    return env_get(ctx.paths.app / ".env", "HARNESS_PUBLIC_URL")


def untouched(system):
    """No funnel and no reset, in any command."""
    return not any({"funnel", "reset"} & set(call.split()) for call in system.calls)


def test_serves_and_writes_the_address_after_it_answers(ctx, healthy, monkeypatch):
    seen = []
    c = ctx(Tailnet(["y"]))
    monkeypatch.setattr(vpn, "_fetch", lambda address: seen.append((address, url(c))) or {"ok": True})
    vpn.run(c)
    system = c.sys
    assert SERVE in system.calls and untouched(system)
    assert seen == [(f"{ADDRESS}/healthz", None)] and url(c) == ADDRESS
    saved = State.load(c.paths)
    assert saved.serve_port == 443 and saved.skipped == [] and not saved.restart_needed
    assert "systemctl --user stop teamai" in system.calls and system.calls[-1] == "systemctl --user start teamai"
    assert {"tailscale status --json", "tailscale serve status --json"} <= set(system.private)
    assert "install Tailscale" in system.output.getvalue() and "same account" in system.output.getvalue()


def test_port_7443_when_443_is_taken(ctx, healthy):
    c = ctx(Tailnet(["y"], config=web(proxy=OTHER)))
    vpn.run(c)
    assert "sudo tailscale serve --bg --https=7443 http://127.0.0.1:7440" in c.sys.calls
    assert url(c) == f"{ADDRESS}:7443" and State.load(c.paths).serve_port == 7443
    assert c.sys.config["Web"][f"{NAME}:443"] == web(proxy=OTHER)["Web"][f"{NAME}:443"]


def test_a_web_server_on_443_is_not_taken_over(ctx, healthy):
    c = ctx(Tailnet(["y"], listening=[443]))
    vpn.run(c)
    assert SERVE not in c.sys.calls and url(c) == f"{ADDRESS}:7443"
    assert "Another program on this computer listens on port 443" in c.sys.output.getvalue()


def test_web_servers_on_both_ports(ctx, healthy):
    c = ctx(Tailnet(listening=[443, 7443]))
    vpn.run(c)
    assert not any(call.startswith("sudo") for call in c.sys.calls)
    assert State.load(c.paths).skipped == ["phone"]


def test_listeners_that_cannot_be_read(ctx):
    c = ctx(Tailnet(["y"], {"ss": Result(1, "", "ss: not found")}))
    vpn.run(c)
    assert not any(call.startswith("sudo") for call in c.sys.calls)
    assert State.load(c.paths).skipped == ["phone"] and "ss: not found" in c.sys.output.getvalue()


def test_a_renamed_computer_is_served_again_under_its_new_name(ctx, healthy):
    c = ctx(Tailnet(["y"], config=web(name="old.example.ts.net")))
    vpn.run(c)
    assert SERVE in c.sys.calls and url(c) == ADDRESS


def test_nothing_to_do_when_already_served(ctx, healthy):
    c = ctx(Tailnet(config=web()))
    env_set(c.paths.app / ".env", {"HARNESS_PUBLIC_URL": ADDRESS})
    vpn.run(c)
    assert not any(call.startswith(("sudo", "systemctl --user stop")) for call in c.sys.calls)
    assert State.load(c.paths).serve_port == 443


def test_both_ports_taken(ctx, healthy):
    c = ctx(Tailnet(config=both(web(proxy=OTHER), web(7443, OTHER))))
    vpn.run(c)
    assert not any(call.startswith("sudo") for call in c.sys.calls)
    assert url(c) is None and State.load(c.paths).skipped == ["phone"]
    assert "7443" in c.sys.output.getvalue() and "teamai setup" in c.sys.output.getvalue()


@pytest.mark.parametrize("config", [
    {**web(), "AllowFunnel": {f"{NAME}:443": True}},
    {**web(8443), "AllowFunnel": {f"{NAME}:8443": True}},
    {"AllowFunnel": {f"{NAME}:443": True}},
    {"Foreground": {"abc": {**web(), "AllowFunnel": {f"{NAME}:443": True}}}},
])
def test_funnel_stops_the_step(ctx, healthy, config):
    c = ctx(Tailnet(config=config))
    with pytest.raises(StepFailed, match="from the internet.*funnel --https=(8?443) off"):
        vpn.run(c)
    assert not any(call.startswith("sudo") for call in c.sys.calls) and url(c) is None


@pytest.mark.parametrize("config", [
    web(8443, f"{OURS}/some/path"),
    web(8443, "http://[::1]:7440"),
    web(8443, "http://127.0.1.1:7440/"),
    web(8443, "https+insecure://LocalHost:7440"),
    {"TCP": {"8443": {"TCPForward": "[::1]:7440"}}},
])
def test_funnel_to_teamai_by_any_local_address(ctx, healthy, config):
    c = ctx(Tailnet(config={**config, "AllowFunnel": {f"{NAME}:8443": True}}))
    with pytest.raises(StepFailed, match="funnel --https=8443 off"):
        vpn.run(c)


def test_funnel_for_another_program_is_left_alone(ctx, healthy):
    c = ctx(Tailnet(["y"], config={**web(proxy=OTHER), "AllowFunnel": {f"{NAME}:443": True}}))
    vpn.run(c)
    assert url(c) == f"{ADDRESS}:7443" and untouched(c.sys)


@pytest.fixture
def installer(monkeypatch):
    """Tailscale's download. Holds the addresses asked for."""
    asked = []

    class Response(io.BytesIO):
        headers = {}

    monkeypatch.setattr(subscription, "_open", lambda address: asked.append(address) or Response(b"script"))
    return asked


def test_missing_tailscale_is_named_asked_and_run_as_the_person(ctx, healthy, installer):
    c = ctx(Tailnet(["y", "y"], installed=False))
    vpn.run(c)
    shown = c.sys.output.getvalue()
    assert installer == ["https://tailscale.com/install.sh"]
    assert shown.index(installer[0]) < shown.index("Download and run it?")
    assert shown.index("sudo itself") < shown.index("Download and run it?")
    assert any(call.startswith("sh ") and call.endswith("install-tailscale.sh") for call in c.sys.calls)
    assert url(c) == ADDRESS and not (c.paths.root / "download").exists()


def test_missing_tailscale_and_no(ctx, installer):
    c = ctx(Tailnet([""], installed=False))
    vpn.run(c)
    assert installer == [] and c.sys.calls == ["tailscale version"]
    assert State.load(c.paths).skipped == ["phone"] and "teamai setup" in c.sys.output.getvalue()


def test_an_installer_that_does_not_install(ctx, installer):
    c = ctx(Tailnet(["y"], {"sh ": Result(1, "", "")}, installed=False))
    vpn.run(c)
    assert State.load(c.paths).skipped == ["phone"]


@pytest.mark.parametrize("state", ["NeedsLogin", "Stopped"])
def test_signs_in_when_not_running_and_checks_again(ctx, healthy, state):
    c = ctx(Tailnet(["y", "y"], state=state))
    vpn.run(c)
    calls = c.sys.calls
    assert calls.index(UP) < calls.index(SERVE)
    assert calls[calls.index(UP) + 1] == "tailscale status --json" and url(c) == ADDRESS


def test_still_not_connected_can_try_again_or_give_up(ctx, healthy):
    c = ctx(Tailnet(["y", "again", "y", ""], state="NeedsLogin", up=False))
    vpn.run(c)
    assert c.sys.calls.count(UP) == 2 and SERVE not in c.sys.calls
    assert State.load(c.paths).skipped == ["phone"]


def test_a_no_to_tailscale_up_stops_the_install(ctx):
    with pytest.raises(Declined):
        vpn.run(ctx(Tailnet([""], state="NeedsLogin")))


def test_a_no_to_serve_goes_on_without_the_phone(ctx, healthy):
    c = ctx(Tailnet([""]))
    vpn.run(c)
    assert SERVE not in c.sys.calls and healthy == []
    assert State.load(c.paths).skipped == ["phone"] and "teamai setup" in c.sys.output.getvalue()


def test_a_serve_that_fails(ctx, healthy):
    c = ctx(Tailnet(["y", "again", "y", ""], serve=False))
    vpn.run(c)
    assert c.sys.calls.count(SERVE) == 2 and State.load(c.paths).skipped == ["phone"]
    assert State.load(c.paths).serve_port is None and url(c) is None


def test_no_magicdns_then_fixed(ctx, healthy):
    class Fixed(Tailnet):
        def run(self, argv, **kwargs):
            done = super().run(argv, **kwargs)
            if argv[1:] == ["status", "--json"]:
                self.name = NAME + "."
            return done
    c = ctx(Fixed(["", "y"], name=""))
    vpn.run(c)
    assert "https://tailscale.com/kb/1081/magicdns" in c.sys.output.getvalue() and url(c) == ADDRESS


def test_no_magicdns_and_giving_up(ctx):
    c = ctx(Tailnet(["2"], name=""))
    vpn.run(c)
    assert State.load(c.paths).skipped == ["phone"] and SERVE not in c.sys.calls


def test_a_tailscale_that_does_not_answer(ctx):
    c = ctx(Tailnet([""], {"tailscale status --json": Result(1, "", "failed to connect to local tailscaled")}))
    vpn.run(c)
    assert "tailscaled" in c.sys.output.getvalue() and State.load(c.paths).skipped == ["phone"]
    assert not any(call.startswith("sudo") for call in c.sys.calls)


@pytest.mark.parametrize("out", ["nonsense", "[]"])
def test_an_unreadable_serve_status_changes_nothing(ctx, out):
    c = ctx(Tailnet([""], {"tailscale serve status --json": Result(0, out, "")}))
    vpn.run(c)
    assert not any(call.startswith("sudo") for call in c.sys.calls)
    assert State.load(c.paths).skipped == ["phone"]


def test_reading_that_is_refused_asks_before_sudo(ctx, healthy):
    refused = Result(1, "", "Access denied: status access denied")
    results = {"tailscale status --json": refused, "tailscale serve status --json": refused}
    c = ctx(Tailnet(["y", "y"], results))
    vpn.run(c)
    calls = c.sys.calls
    assert "sudo -n tailscale status --json" in calls and "sudo -n tailscale serve status --json" in calls
    assert c.sys.output.getvalue().count("Allow these commands?") == 1 and url(c) == ADDRESS
    with pytest.raises(Declined):
        other = ctx(Tailnet([""], results))
        vpn.run(other)
    assert not any(call.startswith("sudo") for call in other.sys.calls)


def test_an_address_that_never_answers_is_not_written(ctx, healthy, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(vpn.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(vpn.time, "sleep", lambda s: now.__setitem__(0, now[0] + 20))

    def fail(address):
        healthy.append(address)
        raise OSError("certificate not there yet")
    monkeypatch.setattr(vpn, "_fetch", fail)
    c = ctx(Tailnet(["y", ""]))
    vpn.run(c)
    assert len(healthy) == 4 and url(c) is None and State.load(c.paths).skipped == ["phone"]
    assert State.load(c.paths).serve_port == 443 and "can take a minute" in c.sys.output.getvalue()
    shown = c.sys.output.getvalue()
    assert "still served inside your Tailscale network" in shown
    assert "sudo tailscale serve --https=443 off" in shown


def test_giving_up_before_anything_is_served_names_no_command_to_stop_it(ctx):
    c = ctx(Tailnet([""]))
    vpn.run(c)
    assert "still served" not in c.sys.output.getvalue()


def test_the_check_is_https_without_a_token_or_a_proxy(monkeypatch):
    opened, handlers = [], []

    class Response(io.BytesIO):
        def geturl(self):
            return f"{ADDRESS}/healthz"

    class Opener:
        def open(self, request, timeout):
            opened.append((request, timeout))
            return Response(b'{"ok": true}')

    monkeypatch.setattr(urllib.request, "build_opener", lambda *h: handlers.extend(h) or Opener())
    assert REAL_FETCH(f"{ADDRESS}/healthz") == {"ok": True}
    assert opened == [(f"{ADDRESS}/healthz", vpn.TRY_S)]
    assert [h.proxies for h in handlers] == [{}]


def test_done(ctx, healthy):
    c = ctx(Tailnet(["y"]))
    assert not vpn.done(c)
    vpn.run(c)
    assert vpn.done(c)
    for change in ({"state": "Stopped"}, {"config": {}},
                   {"config": {**web(), "AllowFunnel": {f"{NAME}:443": True}}}):
        system = Tailnet(**{"config": web(), **change})
        assert not vpn.done(Ctx(system, c.paths, c.state))
    again = Ctx(Tailnet(config=web()), c.paths, c.state)
    assert vpn.done(again)
    c.state.skipped = ["phone"]
    assert vpn.done(Ctx(Tailnet(installed=False), c.paths, c.state))  # given up
    c.state.skipped, c.state.phone = [], "no"
    assert not vpn.done(again)
    c.state.phone = "yes"
    env_set(c.paths.app / ".env", {"HARNESS_PUBLIC_URL": None})
    assert not vpn.done(again)


def test_the_step_is_registered_after_the_subscription():
    names = [step.name for step in cli.STEPS]
    assert names.index("phone") == names.index("subscription") + 1
    assert next(step for step in cli.STEPS if step.name == "phone").needs_phone


def test_a_phone_that_was_given_up_is_not_asked_about_again(ctx, monkeypatch):
    monkeypatch.setattr(cli, "STEPS", [step for step in cli.STEPS if step.name == "phone"])
    monkeypatch.setattr(cli, "hold_lock", lambda home: None)
    c = ctx(Tailnet([""], installed=False))
    assert cli.main(["install"], c.sys, c.paths) == 0
    assert State.load(c.paths).skipped == ["phone"]
    state = State.load(c.paths)
    state.finished = False  # as when a later step stopped
    state.save()
    resumed = Tailnet([], installed=False)
    assert cli.main(["install"], resumed, c.paths) == 0
    assert "Already done" not in resumed.output.getvalue() and "Left for later: phone" in resumed.output.getvalue()
    again = Tailnet([], installed=False)
    assert cli.main(["install"], again, c.paths) == 0 and again.calls == []
