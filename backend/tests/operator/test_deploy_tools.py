"""The Operator's deployer tools: it sees servers by name and state and its own workflow's deployments
and instances, and asks for deploy, update, settings push and remove. It never reaches a server: no
transport, no remote command, no key. Stop, start and every other deployer route are the owner's."""

import asyncio
import functools
import re

import pytest

from app.deployer import servers
from app.deployer.transport import LocalTransport
from app.operator.mcp_server import BOX_TOOLS, STEP_TOOLS, TOOLS, HarnessMcp
from tests.deployer.test_ops import Pkg
from tests.deployer.test_deploy_proposals import SLUG, _deployed, env, rec  # noqa: F401 - fixtures

READS = ("list_servers", "list_deployments", "deployment_runs", "deployment_run")
WRITES = ("propose_deploy", "propose_update", "propose_settings_push", "propose_remove")
OPERATOR_READS = {("GET", "/api/deployer/servers"), ("GET", "/api/deployer/deployments"),
                  ("GET", "/api/deployer/{server}/{slug}/runs"), ("GET", "/api/deployer/{server}/{slug}/runs/{run_id}")}


class _Api:
    """HarnessMcp's api, answered by the app through the operator token."""

    def __init__(self, operator):
        self.operator = operator

    async def request(self, method, path, **kw):
        return self.operator.request(method, path, **kw)


def _mcp(operator) -> HarnessMcp:
    return HarnessMcp(_Api(operator), SLUG, None)


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def no_host(env, monkeypatch):  # noqa: F811
    """Any reach for a server fails the test."""
    reached: list[str] = []

    async def transport_for(st, name):
        reached.append(name)
        raise AssertionError(f"an Operator path reached the transport for {name}")

    async def local_state():
        reached.append("local_state")
        raise AssertionError("an Operator path ran the local info")

    async def run(self, *a, **kw):
        reached.append("LocalTransport.run")
        raise AssertionError("an Operator path ran a local command")

    monkeypatch.setattr(servers, "transport_for", transport_for)
    monkeypatch.setattr(servers, "local_state", local_state)
    monkeypatch.setattr(LocalTransport, "run", run)
    return reached


# ------------------------------------------------------------------------------------- the tools

def test_the_tools_and_their_schemas():
    for name in READS:
        assert TOOLS[name][2] is False, name
    for name in WRITES:
        assert TOOLS[name][2] is True, name
    assert TOOLS["propose_deploy"][1]["required"] == ["server", "version"]
    assert set(TOOLS["propose_deploy"][1]["properties"]) == {
        "server", "version", "listen_tailnet", "agents_provider", "agents_model"}
    assert TOOLS["propose_update"][1]["required"] == ["server", "version"]
    assert set(TOOLS["propose_update"][1]["properties"]) == {"server", "version"}
    assert TOOLS["propose_settings_push"][1]["required"] == ["server"]
    assert set(TOOLS["propose_settings_push"][1]["properties"]) == {"server", "keys", "destinations", "rotate_hook"}
    assert TOOLS["propose_remove"][1]["required"] == ["server"]
    for name in (*READS, *WRITES):
        assert name not in BOX_TOOLS and name not in STEP_TOOLS
    # The owner's buttons and the server-reaching reads have no tool.
    for name in TOOLS:
        assert not re.search(r"(^|_)(stop|start)_(deploy|package|service)", name), name
    assert not any("key" in name for name in TOOLS)
    # A push names its keys; their values are pasted by the owner on the approval page.
    assert TOOLS["propose_settings_push"][1]["properties"]["keys"]["items"] == {"type": "string"}


def test_monitor_mode_hides_and_refuses_the_writes(client, operator, env, rec, no_host):  # noqa: F811
    env.call(env.state.run_store.set_operator_mode, SLUG, "monitor", "owner")
    mcp = _mcp(operator)
    listed = {t["name"] for t in _run(mcp._tool_list())}
    assert set(READS) <= listed and not set(WRITES) & listed
    for name, args in (("propose_deploy", {"server": "box", "version": 1}),
                       ("propose_update", {"server": "box", "version": 1}),
                       ("propose_settings_push", {"server": "box", "destinations": True}),
                       ("propose_remove", {"server": "box"})):
        out = _run(mcp._call_tool(name, args))
        assert out["isError"] is True, name
        assert "monitor_mode" in out["content"][0]["text"], name
    assert client.get("/api/proposals").json() == []
    assert rec.calls == [] and no_host == []


# ---------------------------------------------------------------------------------------- reads

def test_an_operator_sees_servers_by_name_and_state_only(client, operator, env, no_host):  # noqa: F811
    env.call(functools.partial(env.state.run_store.deploy_server_update, "box",
                               host_key="box ssh-ed25519 AAAA", fingerprint="SHA256:x"))
    r = operator.get("/api/deployer/servers")
    assert r.status_code == 200, r.text
    assert r.json() == [{"name": "box", "state": "connected"}, {"name": "local", "state": "unknown"}]
    assert "192.0.2.10" not in r.text and "teamai.example" not in r.text and "SHA256" not in r.text
    assert no_host == []
    assert _run(_mcp(operator).tool_list_servers()) == r.json()
    assert no_host == []


def test_an_operator_never_sees_a_servers_services_or_folders(client, operator, env, no_host):  # noqa: F811
    store = env.state.run_store
    env.call(functools.partial(store.deploy_server_service_put, "box",
                               {"id": "site-qdrant", "address": "127.0.0.1:6343", "takes_key": True}))
    env.call(functools.partial(store.deploy_server_folder_put, "box", {"name": "content", "path": "/srv/content"}))
    assert env.call(functools.partial(store.deploy_server_services, "box"))  # stored: the guard is real
    assert env.call(functools.partial(store.deploy_server_folders, "box"))
    r = operator.get("/api/deployer/servers")
    assert r.status_code == 200, r.text
    for row in r.json():
        assert set(row) == {"name", "state"}
    for leak in ("127.0.0.1:6343", "/srv/content", "site-qdrant", "content"):
        assert leak not in r.text
    assert _run(_mcp(operator).tool_list_servers()) == r.json()


def test_an_operator_sees_only_its_own_deployments(client, operator, env, no_host):  # noqa: F811
    _deployed(env)
    env.call(env.state.run_store.deployment_put, {
        "server": "box", "slug": "other", "version": 3, "previous": None, "port": 7451,
        "listen_tailnet": False, "instance": "box-other", "agents": None, "state": "deployed",
        "step": "done", "error": None, "log": [], "healthy_version": 3})
    assert len(client.get("/api/deployer/deployments").json()) == 2
    r = operator.get("/api/deployer/deployments")
    assert r.status_code == 200, r.text
    rows = r.json()
    assert [(x["server"], x["slug"]) for x in rows] == [("box", SLUG)]
    assert "health" in rows[0]
    assert _run(_mcp(operator).tool_list_deployments()) == rows
    assert no_host == []


def test_an_operator_lists_only_its_own_instances(client, operator, env):  # noqa: F811
    store = env.state.run_store
    env.call(store.package_instance_add, "box-flow", SLUG, 1, 1.0, 60.0)
    env.call(store.package_instance_add, "box-other", "other", 1, 1.0, 60.0)
    assert len(client.get("/api/packages/instances").json()) == 2
    r = operator.get("/api/packages/instances")
    assert r.status_code == 200, r.text
    assert [x["name"] for x in r.json()] == ["box-flow"]
    out = _run(_mcp(operator).tool_list_packages())
    assert [x["name"] for x in out["instances"]] == ["box-flow"]
    assert [p["version"] for p in out["packages"]] == [1]


# ---------------------------------------------------------------------------------------- writes

def _row(client, out):
    assert out.get("isError") is not True, out
    return client.get(f"/api/proposals/{out['id']}").json()


def test_propose_deploy_opens_a_pending_proposal(client, operator, env, rec, no_host):  # noqa: F811
    mcp = _mcp(operator)
    row = _row(client, _run(mcp.tool_propose_deploy(server="box", version=1, listen_tailnet=True)))
    assert row["kind"] == "deploy" and row["status"] == "pending" and row["workflow_slug"] == SLUG
    assert row["body"] == {"server": "box", "version": 1, "listen_tailnet": True,
                           "agents_provider": None, "agents_model": None}
    row = _row(client, _run(mcp.tool_propose_deploy(server="box", version=1, agents_provider="openai",
                                                    agents_model="m1")))
    assert row["body"]["agents_provider"] == "openai" and row["body"]["agents_model"] == "m1"
    assert rec.calls == [] and no_host == []


def test_propose_deploy_over_a_deployed_package_says_use_update(client, operator, env, rec, no_host):  # noqa: F811
    _deployed(env)
    out = _run(_mcp(operator)._call_tool("propose_deploy", {"server": "box", "version": 1}))
    assert out["isError"] is True and "use update" in out["content"][0]["text"]
    assert client.get("/api/proposals").json() == []


def test_propose_update_push_and_remove(client, operator, env, rec, no_host):  # noqa: F811
    from tests.deployer.test_deploy_proposals import _build_version
    _deployed(env)
    _build_version(env, 2)
    mcp = _mcp(operator)
    row = _row(client, _run(mcp.tool_propose_update(server="box", version=2)))
    assert row["kind"] == "update" and row["status"] == "pending"
    assert row["body"] == {"server": "box", "version": 2, "from_version": 1}
    row = _row(client, _run(mcp.tool_propose_settings_push(server="box", keys=["provider:openai"],
                                                           destinations=True)))
    assert row["kind"] == "settings_push" and row["status"] == "pending"
    assert row["body"] == {"server": "box", "keys": ["provider:openai"], "destinations": True,
                           "rotate_hook": False, "from_version": 1}
    row = _row(client, _run(mcp.tool_propose_remove(server="box")))
    assert row["kind"] == "remove" and row["status"] == "pending"
    assert row["body"] == {"server": "box", "from_version": 1}
    assert rec.calls == []
    assert no_host == []  # the remove's page says no size rather than ask the server


def test_an_operators_remove_never_asks_the_server_for_its_size(client, operator, env, rec):  # noqa: F811
    _deployed(env)
    asked: list = []

    async def size(server, slug):
        asked.append((server, slug))
        return 4096

    rec.size = size
    r = operator.post(f"/api/workflows/{SLUG}/proposals", json={"kind": "remove", "server": "box"})
    assert r.status_code == 201, r.text
    assert asked == []
    r = client.post("/api/deployer/remove", json={"server": "box", "slug": SLUG})
    assert r.status_code == 200, r.text
    assert asked == [("box", SLUG)]  # the owner's click still shows it


def test_an_operator_cannot_approve_its_own_proposal(client, operator, env, rec, no_host):  # noqa: F811
    out = _run(_mcp(operator).tool_propose_deploy(server="box", version=1))
    assert operator.post(f"/api/proposals/{out['id']}/approve", json={}).status_code == 403
    assert operator.post(f"/api/proposals/{out['id']}/reject", json={}).status_code == 403
    assert rec.calls == []


# ------------------------------------------------------------------------- every other route

def _deployer_routes():
    from app.api import deployer, packages
    for route in [*deployer.router.routes, *packages.router.routes]:
        path = "/api" + route.path
        if path.startswith("/api/deployer") or path.startswith("/api/packages/instances") \
                or path.endswith("/archive"):
            for method in route.methods - {"HEAD", "OPTIONS"}:
                yield method, path


def test_the_operator_token_is_refused_on_every_owner_only_route(client, operator, env, rec, no_host):  # noqa: F811
    _deployed(env)
    fill = {"name": "box", "server": "box", "slug": SLUG, "version": "1"}
    seen = 0
    for method, path in _deployer_routes():
        if (method, path) in OPERATOR_READS or (method, path) == ("GET", "/api/packages/instances"):
            continue
        url = re.sub(r"\{(\w+)\}", lambda m: fill.get(m.group(1), "x"), path)
        if path.startswith("/api/deployer/preview"):
            url += f"?server=box&slug={SLUG}&version=1"
        r = operator.request(method, url, json={})
        assert r.status_code == 403, (method, path, r.status_code, r.text)
        seen += 1
    assert seen >= 20  # servers, setup, scan, confirm, test, url, delete, local, ops, listener, ...
    assert rec.calls == [] and no_host == []
    assert client.get("/api/proposals").json() == []


def test_an_operators_deploy_to_local_or_an_unconnected_server_reaches_nothing(client, operator, env, rec,  # noqa: F811
                                                                              no_host):
    mcp = _mcp(operator)
    row = _row(client, _run(mcp.tool_propose_deploy(server="local", version=1)))
    assert row["kind"] == "deploy" and row["body"]["server"] == "local"
    env.call(functools.partial(env.state.run_store.deploy_server_update, "box", state="scanned"))
    out = _run(mcp._call_tool("propose_deploy", {"server": "box", "version": 1}))
    assert out["isError"] is True and "server box: not connected" in out["content"][0]["text"]
    assert no_host == [] and rec.calls == []


def test_an_operators_deployments_never_show_the_servers_address(client, operator, env, no_host):  # noqa: F811
    env.call(env.state.run_store.deployment_put, {
        "server": "box", "slug": SLUG, "version": 1, "previous": None, "port": 7450,
        "listen_tailnet": False, "instance": f"box-{SLUG}", "agents": None, "state": "failed",
        "step": "install", "error": "ssh: connect to host 192.0.2.10 port 22: refused",
        "log": ["reaching 192.0.2.10", "failed"], "healthy_version": None})
    [row] = operator.get("/api/deployer/deployments").json()
    assert "192.0.2.10" not in str(row)
    assert row["error"] == "ssh: connect to host box port 22: refused" and row["log"][0] == "reaching box"
    [owner_row] = client.get("/api/deployer/deployments").json()
    assert "192.0.2.10" in owner_row["error"]


# ------------------------------------------------------------------------- runs (read-only verbs)

RUN_ID = "0123456789ab"


@pytest.fixture
def host(env, monkeypatch):  # noqa: F811
    """The fake deploy command answers for `box` and for this machine alike."""
    async def transport_for(st, name):
        return env.host

    monkeypatch.setattr(servers, "transport_for", transport_for)
    monkeypatch.setattr(servers, "LocalTransport", lambda: env.host)
    env.host.pkgs.setdefault(SLUG, Pkg())
    return env.host


def test_an_operator_reads_runs_of_a_deployed_package(client, operator, env, host):  # noqa: F811
    _deployed(env)
    host.answers["runs"] = {"runs": [{"id": RUN_ID, "error": "posting to 192.0.2.10 failed"}]}
    host.answers["run"] = {"events": [{"type": "run_started", "at": "192.0.2.10"}]}
    mcp = _mcp(operator)
    runs = _run(mcp.tool_deployment_runs(server="box"))
    assert runs == {"runs": [{"id": RUN_ID, "error": "posting to box failed"}], "truncated": False}
    events = _run(mcp.tool_deployment_run(server="box", run_id=RUN_ID))
    assert events == {"events": [{"type": "run_started", "at": "box"}], "truncated": False}
    assert [v for v, _ in host.calls] == [["runs", SLUG], ["run", SLUG, RUN_ID]]


def test_runs_are_refused_unless_connected_and_deployed(client, operator, env, host):  # noqa: F811
    mcp = _mcp(operator)
    out = _run(mcp._call_tool("deployment_runs", {"server": "box"}))  # no deployments row
    assert out["isError"] is True and "not deployed" in out["content"][0]["text"]
    _deployed(env)
    for state in ("scanned", "host_key_changed"):
        env.call(functools.partial(env.state.run_store.deploy_server_update, "box", state=state))
        out = _run(mcp._call_tool("deployment_runs", {"server": "box"}))
        assert out["isError"] is True and "box is not connected" in out["content"][0]["text"], state
    env.call(functools.partial(env.state.run_store.deploy_server_update, "box", state="setup_old"))
    out = _run(mcp._call_tool("deployment_runs", {"server": "box"}))
    assert out["isError"] is True and "box needs its setup step run again" in out["content"][0]["text"]
    out = _run(mcp._call_tool("deployment_runs", {"server": "nope"}))
    assert out["isError"] is True
    assert host.calls == []


def test_runs_on_local_need_a_fresh_check_first(client, operator, env, host):  # noqa: F811
    env.call(env.state.run_store.deployment_put, {
        "server": "local", "slug": SLUG, "version": 1, "previous": None, "port": 7450,
        "listen_tailnet": False, "instance": f"local-{SLUG}", "agents": None, "state": "deployed",
        "step": "done", "error": None, "log": [], "healthy_version": 1})
    host.answers["info"] = {"error": "not set up"}
    out = _run(_mcp(operator)._call_tool("deployment_runs", {"server": "local"}))
    assert out["isError"] is True and "local is not set up" in out["content"][0]["text"]
    assert [v for v, _ in host.calls] == [["info"]]  # the check only, never `runs`


def test_the_verb_and_ids_never_come_from_the_operator(client, operator, env, host):  # noqa: F811
    _deployed(env)
    schema = TOOLS["deployment_run"][1]
    assert set(schema["properties"]) == {"server", "run_id"} and set(TOOLS["deployment_runs"][1]["properties"]) == {"server"}
    assert TOOLS["deployment_runs"][2] is False and TOOLS["deployment_run"][2] is False
    mcp = _mcp(operator)
    for bad in ("../x", "stop", "0123456789AB", "x" * 13, "--help"):
        out = _run(mcp._call_tool("deployment_run", {"server": "box", "run_id": bad}))
        assert out["isError"] is True, bad
    out = _run(mcp._call_tool("deployment_run", {"server": "box", "run_id": RUN_ID, "verb": "stop"}))
    assert out["isError"] is True  # no such argument
    # The route takes no verb either, and another slug is refused.
    assert operator.get(f"/api/deployer/box/{SLUG}/runs?verb=stop").status_code == 200
    assert operator.get("/api/deployer/box/other/runs").status_code == 403
    assert [v[0] for v, _ in host.calls] == ["runs"]


# ------------------------------------------------------------------- no address reaches the Operator

from app.deployer.servers import hide_addresses  # noqa: E402
from app.deployer.transport import TransportError  # noqa: E402

BOXES = [{"name": "box", "address": "192.0.2.10"}, {"name": "six", "address": "2001:db8::7"},
         {"name": "web", "address": "Server.Example"}]


def test_hide_addresses_covers_the_port_and_bracket_forms():
    assert hide_addresses("could not reach 192.0.2.10:22: refused", BOXES) == "could not reach box: refused"
    assert hide_addresses("at 192.0.2.10.", BOXES) == "at box."
    assert hide_addresses("192.0.2.100 is another host", BOXES) == "<address> is another host"
    assert hide_addresses("ssh [2001:db8::7]:2222 failed, 2001:db8::7 down", BOXES) == "ssh six failed, six down"
    assert hide_addresses("connect to server.example:22 or SERVER.EXAMPLE", BOXES) == "connect to web or web"
    assert hide_addresses("nothing here", []) == "nothing here"


def test_a_runs_error_never_shows_the_address(client, operator, env, host):  # noqa: F811
    _deployed(env)

    async def refuse(verb, stdin):
        return TransportError("could not reach 192.0.2.10:22: refused")

    host.on["runs"] = refuse
    out = _run(_mcp(operator)._call_tool("deployment_runs", {"server": "box"}))
    text = out["content"][0]["text"]
    assert out["isError"] is True and "192.0.2.10" not in text and "could not reach box" in text


def test_runs_and_events_are_capped(client, operator, env, host):  # noqa: F811
    _deployed(env)
    host.answers["runs"] = {"runs": [{"id": f"{i:012x}"} for i in range(60)]}  # newest first
    host.answers["run"] = {"events": [{"n": i} for i in range(600)]}
    mcp = _mcp(operator)
    runs = _run(mcp.tool_deployment_runs(server="box"))
    assert len(runs["runs"]) == 50 and runs["runs"][0] == {"id": f"{0:012x}"} and runs["truncated"] is True
    events = _run(mcp.tool_deployment_run(server="box", run_id=RUN_ID))
    assert len(events["events"]) == 500 and events["events"][-1] == {"n": 599} and events["truncated"] is True
    assert "truncated" in TOOLS["deployment_runs"][0] and "truncated" in TOOLS["deployment_run"][0]


def test_a_fresh_local_check_is_kept_30_seconds(client, operator, env, host):  # noqa: F811
    env.call(env.state.run_store.deployment_put, {
        "server": "local", "slug": SLUG, "version": 1, "previous": None, "port": 7450,
        "listen_tailnet": False, "instance": f"local-{SLUG}", "agents": None, "state": "deployed",
        "step": "done", "error": None, "log": [], "healthy_version": 1})
    now = [1000.0]
    monkey = env.state.deployer
    monkey.clock = lambda: now[0]
    mcp = _mcp(operator)
    _run(mcp.tool_deployment_runs(server="local"))
    _run(mcp.tool_deployment_runs(server="local"))
    assert [v[0] for v, _ in host.calls] == ["info", "runs", "runs"]
    now[0] += 31
    _run(mcp.tool_deployment_runs(server="local"))
    assert [v[0] for v, _ in host.calls] == ["info", "runs", "runs", "info", "runs"]


def test_a_rejection_reason_never_shows_the_address(client, operator, env, rec, monkeypatch):  # noqa: F811
    from app.deployer.inputs import DeployRefused
    from tests.deployer.test_ops import KEY
    woken: list = []
    real = env.state.wake.enqueue

    async def enqueue(slug, run_id, port, iteration, value, mode):
        woken.append((port, value))
        return await real(slug, run_id, port, iteration, value, mode)

    monkeypatch.setattr(env.state.wake, "enqueue", enqueue)

    async def deploy(inp, keys, agents, *, listen_tailnet=False):
        raise DeployRefused(["server box: 192.0.2.10:22 said no"])

    rec.deploy = deploy
    pid = _run(_mcp(operator).tool_propose_deploy(server="box", version=1))["id"]
    r = client.post(f"/api/proposals/{pid}/approve", json={"keys": {"provider:openai": KEY}})
    assert r.status_code == 422
    seen = operator.get(f"/api/proposals/{pid}").json()
    assert seen["status"] == "rejected" and "192.0.2.10" not in str(seen) and "box" in seen["reason"]
    [(port, value)] = [w for w in woken if w[0] == "proposal"]
    assert "192.0.2.10" not in str(value)


def test_the_deploy_wake_never_shows_the_address(client, env, monkeypatch):  # noqa: F811
    woken: list = []
    said: list = []

    async def enqueue(slug, run_id, port, iteration, value, mode):
        woken.append((port, value))

    async def say(slug, text):
        said.append(text)

    monkeypatch.setattr(env.state.wake, "enqueue", enqueue)
    monkeypatch.setattr(env.state.escalations, "say", say)
    env.call(env.state.deployer._end, "box", SLUG, 1, "deploy", False, "ssh: connect to host 192.0.2.10 port 22")
    [(port, value)] = woken
    assert port == "deploy" and "192.0.2.10" not in str(value) and "connect to host box" in value["error"]
    assert any("192.0.2.10" in t for t in said)  # the owner's bot line keeps it


def test_an_unreachable_server_at_approval_keeps_the_proposal_pending(client, operator, env, rec):  # noqa: F811
    from tests.deployer.test_ops import KEY

    async def down(verb, stdin):
        return TransportError("could not reach 192.0.2.10:22: timed out")

    env.host.on["info"] = down
    pid = _run(_mcp(operator).tool_propose_deploy(server="box", version=1))["id"]
    r = client.post(f"/api/proposals/{pid}/approve", json={"keys": {"provider:openai": KEY}})
    assert r.status_code == 422, r.text
    assert client.get(f"/api/proposals/{pid}").json()["status"] == "pending"
    assert rec.calls == []
    r = client.get(f"/api/deployer/preview?server=box&slug={SLUG}&version=1")
    assert r.status_code == 200 and r.json()["problems"]


def test_an_owners_click_stores_a_reason_the_operator_reads_without_the_address(client, operator, env, rec):  # noqa: F811
    from tests.deployer.test_ops import KEY

    async def down(verb, stdin):
        return TransportError("could not reach 192.0.2.10:22: refused")

    env.host.on["info"] = down
    # The owner's submit asks the server too: let it answer, then fail at the approval's ask.
    calls = {"n": 0}

    async def flaky(verb, stdin):
        calls["n"] += 1
        return None if calls["n"] == 1 else TransportError("could not reach 192.0.2.10:22: refused")

    env.host.on["info"] = flaky
    r = client.post("/api/deployer/deploy", json={"server": "box", "slug": SLUG, "version": 1,
                                                  "keys": {"provider:openai": KEY}})
    assert r.status_code == 422, r.text
    [row] = operator.get("/api/proposals").json()
    assert row["status"] == "rejected" and "192.0.2.10" not in str(row) and "could not reach box" in row["reason"]
    assert "192.0.2.10" not in str(operator.get(f"/api/proposals/{row['id']}").json())


def test_every_other_ip_literal_is_hidden_too():
    named = [{"name": "web", "address": "server.example"}]
    assert hide_addresses("Connection closed by 192.0.2.10 port 22", named) == \
        "Connection closed by <address> port 22"
    assert hide_addresses("listening on 100.64.0.7:7450 and 127.0.0.1:7450", named) == \
        "listening on <address> and 127.0.0.1:7450"
    assert hide_addresses("ssh [2001:db8::9]:22, 2001:db8::9 and ::1 and [::1]:80", named) == \
        "ssh <address>, <address> and ::1 and [::1]:80"
    assert hide_addresses("10.1.2.3 then server.example:22", named) == "<address> then web"
    assert hide_addresses("python 3.12.3 at 12:30:45, 999.1.1.1", named) == "python 3.12.3 at 12:30:45, 999.1.1.1"
    assert hide_addresses("box 192.0.2.10 down", BOXES) == "box box down"  # a stored one keeps its name
    for text, hidden in [
        ("could not reach 100.64.0.7:22: refused", "could not reach <address>: refused"),
        ("dial tcp 10.0.0.5:5432: connect: refused", "dial tcp <address>: connect: refused"),
        ("connect to 10.0.0.5: refused", "connect to <address>: refused"),
        ("listening on 100.64.0.7.", "listening on <address>."),
        ("at [2001:db8::9]:22: x", "at <address>: x"),
        ("addr 2001:db8::9: down", "addr <address>: down"),
        ("inet addr:10.0.0.5 up", "inet addr:<address> up"),
        ("loop ::1: ok, 127.0.0.1: ok", "loop ::1: ok, 127.0.0.1: ok"),
        ("v1.2.3.4 and 3.12.1", "v1.2.3.4 and 3.12.1"),
    ]:
        assert hide_addresses(text, named) == hidden


def test_a_tailnet_address_in_a_log_line_never_reaches_the_operator(client, operator, env, no_host):  # noqa: F811
    env.call(functools.partial(env.state.run_store.deploy_server_update, "box", address="server.example"))
    env.call(env.state.run_store.deployment_put, {
        "server": "box", "slug": SLUG, "version": 1, "previous": None, "port": 7450,
        "listen_tailnet": True, "instance": f"box-{SLUG}", "agents": None, "state": "failed",
        "step": "installing", "error": "Connection closed by 192.0.2.10 port 22",
        "log": ["serving on 100.64.0.7:7450"], "healthy_version": None})
    [row] = operator.get("/api/deployer/deployments").json()
    assert row["error"] == "Connection closed by <address> port 22"
    assert row["log"] == ["serving on <address>"]
    [owner_row] = client.get("/api/deployer/deployments").json()
    assert owner_row["log"] == ["serving on 100.64.0.7:7450"]


def test_a_runs_answer_hides_any_ip(client, operator, env, host):  # noqa: F811
    _deployed(env)
    host.answers["runs"] = {"runs": [{"id": RUN_ID, "error": "posting to 100.64.0.7:7450 failed"}]}
    runs = _run(_mcp(operator).tool_deployment_runs(server="box"))
    assert runs["runs"][0]["error"] == "posting to <address> failed"
    r = client.get(f"/api/deployer/box/{SLUG}/runs")
    assert r.json()["runs"][0]["error"] == "posting to 100.64.0.7:7450 failed"  # the owner's view is unchanged
