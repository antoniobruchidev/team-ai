"""Deploy, update, settings push and remove wait for the owner's approval. The Operator asks, the owner
approves with the keys; the keys reach the Deployer and nowhere else. The host is the fake deploy
command of test_ops."""

import asyncio
import functools
import logging
from types import SimpleNamespace

import pytest

from app.deployer import servers
from app.deployer.proposals import needs_approval
from app.library.proposals import ApprovalRefused
from tests.deployer.test_ops import KEY, Host, _build, _manifest

SLUG = "flow"
OTHER_KEY = "sk-other-4567"


class Recorder:
    """Stands in for the Deployer: records each call."""

    def __init__(self):
        self.calls: list[tuple] = []

    async def deploy(self, inp, keys, agents, *, listen_tailnet=False):
        self.calls.append(("deploy", inp.server, inp.slug, inp.version, dict(keys), agents, listen_tailnet))

    async def update(self, inp, keys):
        self.calls.append(("update", inp.server, inp.slug, inp.version, dict(keys)))

    async def push(self, server, slug, *, keys, destinations, rotate_hook):
        self.calls.append(("push", server, slug, dict(keys), destinations, rotate_hook))

    async def remove(self, server, slug):
        self.calls.append(("remove", server, slug))

    async def stop(self, server, slug):
        self.calls.append(("stop", server, slug))
        return {"active": False}

    async def start(self, server, slug):
        self.calls.append(("start", server, slug))
        return {"active": True}

    async def size(self, server, slug):
        return 4096

    async def close(self):
        pass


@pytest.fixture
def env(client, monkeypatch):
    state = client.app.state
    host = Host(state.run_store)

    async def transport_for(st, name):
        return host

    monkeypatch.setattr(servers, "transport_for", transport_for)
    call = client.portal.call
    call(state.run_store.deploy_server_put, {
        "name": "box", "address": "192.0.2.10", "port": 22, "state": "connected",
        "teamai_url": "http://teamai.example:7440", "helper": 1, "created_at": 1.0})
    call(_build, SimpleNamespace(state=state, store=state.run_store), _manifest(slug=SLUG))
    said: list[tuple[str, str]] = []
    real_say = state.proposals.escalations.say

    async def say(slug, text):
        said.append((slug, text))
        await real_say(slug, text)

    monkeypatch.setattr(state.proposals.escalations, "say", say)
    return SimpleNamespace(state=state, host=host, call=call, said=said)


@pytest.fixture
def rec(env, monkeypatch):
    r = Recorder()
    monkeypatch.setattr(env.state, "deployer", r)
    return r


def _deployed(env, version=1, state="deployed"):
    env.call(env.state.run_store.deployment_put, {
        "server": "box", "slug": SLUG, "version": version, "previous": None, "port": 7450,
        "listen_tailnet": False, "instance": f"box-{SLUG}", "agents": None, "state": state,
        "step": "done", "error": None, "log": [], "healthy_version": version})


def _propose(operator, kind, **body):
    return operator.post(f"/api/workflows/{SLUG}/proposals", json={"kind": kind, **body})


# ------------------------------------------------------------------------------------------ deploy

def test_operator_submits_deploy_and_owner_approves_with_keys(client, operator, env, rec):
    r = _propose(operator, "deploy", server="box", version=1, listen_tailnet=False)
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    row = client.get(f"/api/proposals/{pid}").json()
    assert row["kind"] == "deploy" and row["workflow_slug"] == SLUG and row["status"] == "pending"
    assert row["body"] == {"server": "box", "version": 1, "listen_tailnet": False,
                           "agents_provider": None, "agents_model": None}
    assert operator.post(f"/api/proposals/{pid}/approve", json={"keys": {"provider:openai": KEY}}).status_code == 403
    assert rec.calls == []

    r = client.post(f"/api/proposals/{pid}/approve", json={"keys": {"provider:openai": KEY}})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved"
    assert KEY not in r.text
    assert rec.calls == [("deploy", "box", SLUG, 1, {"provider:openai": KEY}, None, False)]
    stored = client.get(f"/api/proposals/{pid}").json()
    assert KEY not in str(stored) and stored["body"]["server"] == "box"


def test_the_agents_are_chosen_on_the_approval_page(client, operator, env, rec):
    agents = {"steps": ["think"], "boxes": [], "profiles": [], "actions_offered": []}
    env.call(_build, SimpleNamespace(state=env.state, store=env.state.run_store),
             _manifest(version=2, slug=SLUG, providers=[], agents=agents), ("openai", "anthropic"),
             {"anthropic": ["m1"]})
    r = _propose(operator, "deploy", server="box", version=2)
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    r = client.post(f"/api/proposals/{pid}/approve", json={"keys": {"provider:openai": KEY}})
    assert r.status_code == 422
    assert r.json()["detail"] == {"problems": ["agents: choose the provider for the agent steps and box agents"]}
    r = client.post(f"/api/proposals/{pid}/approve", json={"agents": {"provider": "anthropic", "model": "m1"}})
    assert r.status_code == 422 and r.json()["detail"] == "missing keys: provider:anthropic"
    r = client.post(f"/api/proposals/{pid}/approve", json={"agents": {"provider": "anthropic", "model": "m1"},
                                                          "keys": {"provider:anthropic": OTHER_KEY}})
    assert r.status_code == 200, r.text
    assert rec.calls == [("deploy", "box", SLUG, 2, {"provider:anthropic": OTHER_KEY},
                          {"provider": "anthropic", "model": "m1"}, False)]


def test_deploy_over_a_deployed_package_is_refused_when_proposed(operator, env, rec):
    _deployed(env)
    r = _propose(operator, "deploy", server="box", version=1)
    assert r.status_code == 422
    assert r.json()["detail"] == {"problems": [f"{SLUG} is already deployed on box: use update"]}


def test_a_refused_deploy_names_its_problems(operator, env, rec):
    r = _propose(operator, "deploy", server="box", version=9)
    assert r.status_code == 422
    assert r.json()["detail"] == {"problems": [f"package {SLUG} v9: no such build"]}


def test_approve_without_keys_stays_pending(client, operator, env, rec):
    pid = _propose(operator, "deploy", server="box", version=1).json()["id"]
    r = client.post(f"/api/proposals/{pid}/approve", json={})
    assert r.status_code == 422
    assert r.json()["detail"] == "missing keys: provider:openai"
    r = client.post(f"/api/proposals/{pid}/approve")
    assert r.status_code == 422
    assert client.get(f"/api/proposals/{pid}").json()["status"] == "pending"
    assert rec.calls == []


def test_phone_approval_refused_for_key_needing_kinds(client, operator, env, rec):
    svc = env.state.proposals
    pid = _propose(operator, "deploy", server="box", version=1).json()["id"]
    with pytest.raises(ApprovalRefused) as exc:
        env.call(lambda: svc.decide(pid, True, None, "telegram"))
    assert exc.value.detail == "open TeamAI to paste the keys"
    assert client.get(f"/api/proposals/{pid}").json()["status"] == "pending"

    # a tap on the bot page decides in the background: the owner is told there
    assert env.call(svc.start_decision, pid, True, "telegram")
    env.call(lambda: svc_settle(svc))
    assert (SLUG, f"proposal {pid}: open TeamAI to paste the keys") in env.said
    assert client.get(f"/api/proposals/{pid}").json()["status"] == "pending"
    assert rec.calls == []

    # a removal needs no key: the phone may approve it
    _deployed(env)
    rid = _propose(operator, "remove", server="box").json()["id"]
    assert env.call(lambda: svc.decide(rid, True, None, "telegram"))["status"] == "approved"
    assert rec.calls == [("remove", "box", SLUG)]


async def svc_settle(svc):
    while svc._background:
        await asyncio.gather(*list(svc._background), return_exceptions=True)


def test_keys_never_stored_anywhere(client, operator, env, caplog):
    caplog.set_level(logging.DEBUG)
    pid = _propose(operator, "deploy", server="box", version=1).json()["id"]
    r = client.post(f"/api/proposals/{pid}/approve", json={"keys": {"provider:openai": KEY}})
    assert r.status_code == 200, r.text
    env.call(env.state.deployer.settle)
    assert (env.call(env.state.run_store.deployment_get, "box", SLUG))["state"] == "deployed"
    assert KEY not in r.text

    # the owner's click: submitted and approved in one request
    env.call(env.state.run_store.deployment_delete, "box", SLUG)
    env.call(env.state.run_store.package_instance_delete, f"box-{SLUG}")
    r = client.post("/api/deployer/deploy", json={"server": "box", "slug": SLUG, "version": 1,
                                                  "listen_tailnet": False, "agents": None,
                                                  "keys": {"provider:openai": OTHER_KEY}})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved"
    env.call(env.state.deployer.settle)
    assert OTHER_KEY not in r.text
    # a body FastAPI would refuse is not echoed back
    r = client.post("/api/deployer/deploy", json={"server": "box", "slug": SLUG, "version": "x",
                                                  "keys": {"provider:openai": OTHER_KEY}})
    assert r.status_code == 422 and OTHER_KEY not in r.text
    r = client.post(f"/api/proposals/{pid}/approve", json={"keys": {"provider:openai": OTHER_KEY}, "agents": 3})
    assert r.status_code == 422 and OTHER_KEY not in r.text

    # the host got them (in the settings verb's stdin) ...
    assert any(KEY.encode() in s for s in env.host.stdin("settings"))
    assert any(OTHER_KEY.encode() in s for s in env.host.stdin("settings"))
    # ... and TeamAI kept none
    rows = client.get("/api/proposals").json()
    assert len(rows) == 2
    settings = env.state.settings
    for value in (KEY, OTHER_KEY):
        assert value not in str(rows)
        assert value not in caplog.text
        for root in (settings.data_dir, settings.tokens_dir):
            for f in root.rglob("*"):
                if f.is_file():
                    assert value.encode() not in f.read_bytes(), f


# ------------------------------------------------------------------------------- the other kinds

def test_update_asks_only_for_new_keys(client, operator, env, rec):
    _deployed(env)
    m2 = _manifest(version=2, slug=SLUG, secrets=["WEATHER"])
    env.call(_build, SimpleNamespace(state=env.state, store=env.state.run_store), m2)
    pid = _propose(operator, "update", server="box", version=2).json()["id"]
    assert client.get(f"/api/proposals/{pid}").json()["body"] == {"server": "box", "version": 2, "from_version": 1}
    r = client.post(f"/api/proposals/{pid}/approve", json={"keys": {"provider:openai": KEY}})
    assert r.status_code == 422 and r.json()["detail"] == "missing keys: secret:WEATHER"
    r = client.post(f"/api/proposals/{pid}/approve", json={"keys": {"secret:WEATHER": "weather-key-9d2a"}})
    assert r.status_code == 200, r.text
    assert rec.calls == [("update", "box", SLUG, 2, {"secret:WEATHER": "weather-key-9d2a"})]


def test_settings_push_and_remove(client, operator, env, rec):
    _deployed(env)
    r = _propose(operator, "settings_push", server="box", keys=["provider:nope"])
    assert r.status_code == 422
    pid = _propose(operator, "settings_push", server="box", keys=["provider:openai"],
                   destinations=True, rotate_hook=False).json()["id"]
    assert client.get(f"/api/proposals/{pid}").json()["body"] == {
        "server": "box", "keys": ["provider:openai"], "destinations": True, "rotate_hook": False, "from_version": 1}
    assert client.post(f"/api/proposals/{pid}/approve", json={}).status_code == 422
    r = client.post(f"/api/proposals/{pid}/approve", json={"keys": {"provider:openai": KEY, "secret:X": OTHER_KEY}})
    assert r.status_code == 200, r.text
    assert rec.calls == [("push", "box", SLUG, {"provider:openai": KEY}, True, False)]
    r = client.post("/api/deployer/remove", json={"server": "box", "slug": SLUG})
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert rec.calls[-1] == ("remove", "box", SLUG)


def test_stop_and_start_need_no_approval_and_are_the_owners(client, operator, env, rec):
    _deployed(env)
    assert operator.post(f"/api/deployer/box/{SLUG}/stop").status_code == 403
    assert operator.post(f"/api/deployer/box/{SLUG}/start").status_code == 403
    assert rec.calls == []
    assert client.post(f"/api/deployer/box/{SLUG}/stop").status_code == 200
    assert client.post(f"/api/deployer/box/{SLUG}/start").status_code == 200
    assert rec.calls == [("stop", "box", SLUG), ("start", "box", SLUG)]
    assert client.get("/api/proposals").json() == []


def test_operator_refused_on_other_workflow(client, operator, env, rec):
    r = operator.post("/api/workflows/other/proposals", json={"kind": "deploy", "server": "box", "version": 1})
    assert r.status_code == 403
    for path, body in (("/api/deployer/deploy", {"server": "box", "slug": SLUG, "version": 1, "keys": {}}),
                       ("/api/deployer/update", {"server": "box", "slug": SLUG, "version": 1}),
                       ("/api/deployer/push", {"server": "box", "slug": SLUG}),
                       ("/api/deployer/remove", {"server": "box", "slug": SLUG})):
        assert operator.post(path, json=body).status_code == 403, path
    assert operator.get(f"/api/deployer/box/{SLUG}/hook-secret").status_code == 403
    assert operator.get(f"/api/deployer/preview?server=box&slug={SLUG}&version=1").status_code == 403
    assert rec.calls == []


def test_preview_deployments_and_hook_secret(client, env, rec):
    r = client.get(f"/api/deployer/preview?server=box&slug={SLUG}&version=1")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["keys_needed"] == ["provider:openai"] and body["problems"] == []
    assert f"package: {SLUG} v1" in body["summary"]
    r = client.get(f"/api/deployer/preview?server=box&slug={SLUG}&version=7")
    assert r.json()["problems"] == [f"package {SLUG} v7: no such build"]
    _deployed(env)
    [row] = client.get("/api/deployer/deployments").json()
    assert row["server"] == "box" and row["slug"] == SLUG and "health" in row
    assert client.get(f"/api/deployer/box/{SLUG}/hook-secret").status_code == 404
    env.state.deploy_secrets.set(f"box/{SLUG}", "hook-secret-value")
    assert client.get(f"/api/deployer/box/{SLUG}/hook-secret").json() == {"secret": "hook-secret-value"}


def test_used_destination_cannot_be_deleted(client, env):
    assert client.put("/api/destinations/out", json={"url": "https://hooks.server.example/in",
                                                     "secret": "dest-secret-77a1"}).status_code == 200
    env.call(env.state.run_store.webhook_put, "inbox", SLUG, True)  # a TeamAI webhook of the workflow
    assert client.put("/api/destinations/loop", json={"url": "http://127.0.0.1:7440/hooks/inbox",
                                                      "secret": "loop-secret-5b2c"}).status_code == 200
    m = _manifest(version=1, slug=SLUG, destinations=["out", "loop"])
    env.call(_build, SimpleNamespace(state=env.state, store=env.state.run_store), {**m, "package_version": 2})
    _deployed(env, version=2)
    assert client.put("/api/destinations/spare", json={"url": "https://other.server.example/in",
                                                       "secret": "spare-secret-1c3d"}).status_code == 200
    assert client.delete("/api/destinations/spare").status_code == 200  # not used: deletable
    r = client.delete("/api/destinations/out")
    assert r.status_code == 409 and r.json()["detail"] == f"used by the deployed package box/{SLUG}"
    r = client.delete("/api/webhooks/inbox")
    assert r.status_code == 409 and r.json()["detail"] == f"used by the deployed package box/{SLUG}"
    env.call(env.state.run_store.deployment_delete, "box", SLUG)
    assert client.delete("/api/destinations/out").status_code == 200
    assert client.delete("/api/webhooks/inbox").status_code == 200


def test_needs_approval_set():
    for op in ("deploy", "update", "settings_push", "remove"):
        assert needs_approval(op)
    for op in ("stop", "start", "runs", "anything"):
        assert not needs_approval(op)


# ------------------------------------------------------------------ an approval runs what was asked

def _build_version(env, version, **kw):
    env.call(_build, SimpleNamespace(state=env.state, store=env.state.run_store),
             _manifest(version=version, slug=SLUG, **kw))


def _status(client, pid):
    return client.get(f"/api/proposals/{pid}").json()


CHANGED = "the deployment changed since this was asked: ask again"


def test_a_stale_update_is_refused_after_another_went_live(client, operator, env, rec):
    _build_version(env, 2)
    _build_version(env, 3)
    _deployed(env)
    pid = _propose(operator, "update", server="box", version=2).json()["id"]
    _deployed(env, version=3)  # v3 went live meanwhile
    r = client.post(f"/api/proposals/{pid}/approve", json={})
    assert r.status_code == 409 and r.json()["detail"] == CHANGED
    row = _status(client, pid)
    assert row["status"] == "rejected" and row["reason"] == f"not applied: {CHANGED}"
    assert rec.calls == []


def test_a_stale_remove_and_push_are_refused(client, operator, env, rec):
    _build_version(env, 2)
    _deployed(env)
    rid = _propose(operator, "remove", server="box").json()["id"]
    pid = _propose(operator, "settings_push", server="box", destinations=True).json()["id"]
    _deployed(env, version=2)
    assert client.post(f"/api/proposals/{rid}/approve").status_code == 409
    assert client.post(f"/api/proposals/{pid}/approve").status_code == 409
    _deployed(env, version=2)
    rid2 = _propose(operator, "remove", server="box").json()["id"]
    env.call(env.state.run_store.deployment_delete, "box", SLUG)  # gone altogether
    r = client.post(f"/api/proposals/{rid2}/approve")
    assert r.status_code == 409 and r.json()["detail"] == CHANGED
    assert rec.calls == []


def test_push_rechecks_its_key_names_at_approval(client, operator, env, rec):
    agents = {"steps": ["think"], "boxes": [], "profiles": [], "actions_offered": []}
    _build_version(env, 2, providers=[], agents=agents)
    _deployed(env, version=2)
    env.call(lambda: env.state.run_store.deployment_update("box", SLUG, agents={"provider": "openai", "model": "m"}))
    pid = _propose(operator, "settings_push", server="box", keys=["provider:openai"]).json()["id"]
    # same version, but its agents now use another provider: the key is no longer the package's
    env.call(lambda: env.state.run_store.deployment_update("box", SLUG, agents={"provider": "anthropic", "model": "m"}))
    r = client.post(f"/api/proposals/{pid}/approve", json={"keys": {"provider:openai": KEY}})
    assert r.status_code == 422
    assert r.json()["detail"] == {"problems": ["key provider:openai: the package on box does not use it"]}
    assert _status(client, pid)["status"] == "rejected"
    assert rec.calls == []


def test_an_update_to_an_older_version_is_refused(client, operator, env, rec):
    _build_version(env, 2)
    _deployed(env, version=2)
    r = _propose(operator, "update", server="box", version=1)
    assert r.status_code == 422
    assert r.json()["detail"] == {"problems": ["v1 is not newer than the running v2"]}
    r = _propose(operator, "update", server="box", version=2)
    assert r.json()["detail"] == {"problems": ["v2 is not newer than the running v2"]}


def test_a_permanent_refusal_rejects_and_missing_keys_keeps_pending(client, operator, env, rec):
    pid = _propose(operator, "deploy", server="box", version=1).json()["id"]
    assert client.post(f"/api/proposals/{pid}/approve", json={}).status_code == 422
    assert _status(client, pid)["status"] == "pending"  # missing keys: the owner pastes them
    _deployed(env)  # deployed meanwhile: a deploy can never run now
    r = client.post(f"/api/proposals/{pid}/approve", json={"keys": {"provider:openai": KEY}})
    assert r.status_code == 422
    row = _status(client, pid)
    assert row["status"] == "rejected"
    assert row["reason"] == f"not applied: {SLUG} is already deployed on box: use update"
    assert KEY not in str(row)
    assert client.post(f"/api/proposals/{pid}/approve", json={"keys": {"provider:openai": KEY}}).status_code == 409
    assert rec.calls == []


def test_a_second_approve_is_409(client, operator, env, rec):
    pid = _propose(operator, "deploy", server="box", version=1).json()["id"]
    assert client.post(f"/api/proposals/{pid}/approve", json={"keys": {"provider:openai": KEY}}).status_code == 200
    assert client.post(f"/api/proposals/{pid}/approve", json={"keys": {"provider:openai": KEY}}).status_code == 409
    assert len(rec.calls) == 1


def test_the_owners_click_pages_nobody(client, env, rec, monkeypatch):
    svc = env.state.proposals
    sent = []

    def spy(name):
        async def f(*a, **kw):
            sent.append(name)
        return f

    for name in ("open", "say", "retext", "close_ref"):
        monkeypatch.setattr(svc.escalations, name, spy(name))
    monkeypatch.setattr(svc.wake, "enqueue", spy("wake"))
    r = client.post("/api/deployer/deploy", json={"server": "box", "slug": SLUG, "version": 1,
                                                  "keys": {"provider:openai": KEY}})
    assert r.status_code == 200 and r.json()["status"] == "approved"
    # refused: rejected for the record, still nobody paged
    r = client.post("/api/deployer/remove", json={"server": "box", "slug": "nothing"})
    assert r.status_code == 422
    r = client.post("/api/deployer/deploy", json={"server": "box", "slug": SLUG, "version": 1, "keys": {}})
    assert r.status_code == 422 and r.json()["detail"] == "missing keys: provider:openai"
    assert sent == []
    rows = client.get("/api/proposals").json()
    assert sorted((x["kind"], x["status"]) for x in rows) == [("deploy", "approved"), ("deploy", "rejected")]
    refused = next(x for x in rows if x["status"] == "rejected")
    assert refused["reason"] == "not applied: missing keys: provider:openai"


def test_a_click_refused_after_the_proposal_was_decided_is_409(client, env, rec, monkeypatch):
    svc = env.state.proposals
    real = svc.decide

    async def decide(id, approved, reason, via, **kw):
        if approved:  # decided elsewhere first, then this approval is refused for a passing reason
            await real(id, False, "elsewhere", via, notify=False)
            raise ApprovalRefused(409, "an operation is running on box/flow")
        return await real(id, approved, reason, via, **kw)

    monkeypatch.setattr(svc, "decide", decide)
    _deployed(env)
    r = client.post("/api/deployer/remove", json={"server": "box", "slug": SLUG})
    assert r.status_code == 409 and r.json()["detail"] == "the proposal is already decided"


def test_operator_submit_in_monitor_mode_is_403(client, operator, env, rec):
    env.call(env.state.run_store.set_operator_mode, SLUG, "monitor", "owner")
    r = _propose(operator, "deploy", server="box", version=1)
    assert r.status_code == 403 and r.json()["detail"]["error"] == "monitor_mode"


def test_size_is_the_owners_read_of_the_data_a_remove_deletes(client, operator, env, rec):
    assert client.get(f"/api/deployer/box/{SLUG}/size").status_code == 404  # not deployed
    _deployed(env)
    assert operator.get(f"/api/deployer/box/{SLUG}/size").status_code == 403
    r = client.get(f"/api/deployer/box/{SLUG}/size")
    assert r.status_code == 200, r.text
    assert r.json() == {"data_bytes": 4096}
    assert rec.calls == []  # a read: nothing changes


def test_deployments_name_the_webhooks_whose_old_secret_a_deployment_still_holds(client, operator, env, rec):
    _deployed(env)
    [row] = client.get("/api/deployer/deployments").json()
    assert row["held"] == []
    secrets = env.state.webhook_secrets
    secrets.set("inbox", "first-secret-value")
    secrets.rotate("inbox", [f"box/{SLUG}"])
    secrets.set("other", "other-secret-value")
    secrets.rotate("other", ["elsewhere/flow"])
    [row] = client.get("/api/deployer/deployments").json()
    assert row["held"] == ["inbox"]
    [seen] = operator.get("/api/deployer/deployments").json()
    assert "held" not in seen  # the owner's: another workflow's webhook names stay out


def test_preview_lists_the_agent_providers_before_one_is_chosen(client, env, rec):
    agents = {"steps": ["think"], "boxes": [], "profiles": [], "actions_offered": []}
    env.call(_build, SimpleNamespace(state=env.state, store=env.state.run_store),
             _manifest(version=2, slug=SLUG, providers=[], agents=agents), ("openai", "anthropic"))
    body = client.get(f"/api/deployer/preview?server=box&slug={SLUG}&version=2").json()
    assert body["problems"] == [] and sorted(body["agent_providers"]) == ["anthropic", "openai"]
    assert "provider:anthropic" not in body["keys_needed"]
    body = client.get(f"/api/deployer/preview?server=box&slug={SLUG}&version=2&agents_provider=anthropic").json()
    assert body["problems"] == [] and "provider:anthropic" in body["keys_needed"]
    body = client.get(f"/api/deployer/preview?server=box&slug={SLUG}&version=2&agents_provider=nope").json()
    assert body["problems"] == ["agents: provider nope is not in the package's config/models.yaml"]


def _agents_build(env, model_ids):
    agents = {"steps": ["think"], "boxes": [], "profiles": [], "actions_offered": []}
    env.call(_build, SimpleNamespace(state=env.state, store=env.state.run_store),
             _manifest(version=2, slug=SLUG, providers=[], agents=agents), ("openai", "anthropic"), model_ids)


def test_preview_lists_the_models_each_shipped_provider_has(client, env, rec):
    _agents_build(env, {"anthropic": ["m1", "m2"], "openai": ["gpt-x"]})
    body = client.get(f"/api/deployer/preview?server=box&slug={SLUG}&version=2").json()
    assert body["agent_models"] == {"anthropic": ["m1", "m2"], "openai": ["gpt-x"]}
    plain = client.get(f"/api/deployer/preview?server=box&slug={SLUG}&version=1").json()
    assert plain["agent_models"] == {}  # no agents: nothing to choose


def test_a_model_the_package_does_not_ship_is_refused(client, env, rec):
    _agents_build(env, {"anthropic": ["m1"]})
    r = client.post("/api/deployer/deploy", json={"server": "box", "slug": SLUG, "version": 2,
                                                  "agents": {"provider": "anthropic", "model": "m9"},
                                                  "keys": {"provider:anthropic": OTHER_KEY}})
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == {"problems": ['the package has no model "m9" for anthropic']}
    assert rec.calls == []
    r = client.post("/api/deployer/deploy", json={"server": "box", "slug": SLUG, "version": 2,
                                                  "agents": {"provider": "anthropic", "model": "m1"},
                                                  "keys": {"provider:anthropic": OTHER_KEY}})
    assert r.status_code == 200, r.text
    assert rec.calls[0][5] == {"provider": "anthropic", "model": "m1"}


def test_an_approval_naming_an_unshipped_model_stays_pending(client, operator, env, rec):
    _agents_build(env, {"anthropic": ["m1"]})
    pid = _propose(operator, "deploy", server="box", version=2).json()["id"]
    r = client.post(f"/api/proposals/{pid}/approve", json={"agents": {"provider": "anthropic", "model": "m9"},
                                                          "keys": {"provider:anthropic": OTHER_KEY}})
    assert r.status_code == 422
    assert r.json()["detail"] == {"problems": ['the package has no model "m9" for anthropic']}
    assert client.get(f"/api/proposals/{pid}").json()["status"] == "pending"


def test_size_answers_502_when_the_server_does_not_answer(client, env, rec, monkeypatch):
    from app.deployer.transport import TransportError

    async def size(server, slug):
        raise TransportError("box did not answer")

    _deployed(env)
    monkeypatch.setattr(rec, "size", size)
    r = client.get(f"/api/deployer/box/{SLUG}/size")
    assert r.status_code == 502 and r.json()["detail"] == "box did not answer"


def test_forget_a_deployment_is_the_owners_and_only_off_a_gone_server(client, operator, env):
    _deployed(env)
    url = f"/api/deployer/box/{SLUG}/forget"
    assert operator.post(url).status_code == 403
    r = client.post(url)
    assert r.status_code == 409 and r.json()["detail"] == "box is connected: use Remove"
    env.call(functools.partial(env.state.run_store.deploy_server_update, "box", state="unreachable"))
    assert client.post(url).status_code == 200
    assert client.get("/api/deployer/deployments").json() == []
    assert client.post(url).status_code == 404
    assert client.post(f"/api/deployer/BAD/{SLUG}/forget").status_code == 404
    assert env.host.calls == []


def test_rotate_says_which_destination_needs_the_new_secret(client, env):
    env.call(_build, SimpleNamespace(state=env.state, store=env.state.run_store),
             _manifest(version=2, slug=SLUG, destinations=["out"]))
    _deployed(env, version=2)
    env.call(env.state.run_store.webhook_put, "inbox", SLUG, True)
    env.state.webhook_secrets.set("inbox", "first-webhook-secret")
    env.state.destinations.put("out", "https://hooks.example/hooks/inbox", "first-webhook-secret")
    r = client.post("/api/webhooks/inbox/rotate")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["held_by"] == [f"box/{SLUG}"] and body["destinations"] == ["out"]
    assert body["hint"] == ("Paste the new secret into Settings → Webhooks → Destinations for out, "
                            "then push the destinations.")
    assert env.state.destinations.get("out")["secret"] == "first-webhook-secret"  # not linked: left alone
    [row] = client.get("/api/deployer/deployments").json()
    assert row["held"] == ["inbox"] and row["held_destinations"] == ["out"]



def test_an_unknown_server_on_an_owner_route_is_404(client, env):
    for verb in ("stop", "start", "forget"):
        r = client.post(f"/api/deployer/BAD/{SLUG}/{verb}")
        assert r.status_code == 404, (verb, r.status_code, r.text)
    assert client.get(f"/api/deployer/BAD/{SLUG}/runs").status_code == 404
    for path, body in (("remove", {}), ("push", {}), ("update", {"version": 2}), ("deploy", {"version": 1})):
        r = client.post(f"/api/deployer/{path}", json={"server": "BAD", "slug": SLUG, **body})
        assert r.status_code < 500, (path, r.status_code, r.text)
    assert client.get(f"/api/deployer/BAD/{SLUG}/size").status_code == 404
    assert client.get(f"/api/deployer/BAD/{SLUG}/hook-secret").status_code == 404


def test_a_click_that_fails_after_submit_leaves_no_pending_proposal(client, env, rec):
    async def boom(inp, keys, agents, *, listen_tailnet=False):
        raise RuntimeError("the deployer broke")

    rec.deploy = boom
    with pytest.raises(RuntimeError):
        client.post("/api/deployer/deploy", json={"server": "box", "slug": SLUG, "version": 1,
                                                  "keys": {"provider:openai": KEY}})
    [row] = client.get("/api/proposals").json()
    assert row["status"] == "rejected"


def test_deployments_carry_the_actions_the_backend_allows(client, env):
    _deployed(env, state="stopped")
    [row] = client.get("/api/deployer/deployments").json()
    assert row["can_start"] is True and row["update_above"] == 1


def test_a_proposal_may_name_a_local_service_key():
    from app.deployer.proposals import KEY_NAME
    assert KEY_NAME.fullmatch("local:site-qdrant") and KEY_NAME.fullmatch("provider:openai")
    assert not KEY_NAME.fullmatch("local:") and not KEY_NAME.fullmatch("other:x")


LOCAL_KEY = "qd-key-77aa1c2e9f"


def _with_service(env, takes_key):
    env.call(env.state.run_store.deploy_server_service_put, "box",
             {"id": "site-qdrant", "address": "127.0.0.1:6343", "takes_key": takes_key})


def test_a_push_may_name_the_key_of_a_service_the_package_uses(client, operator, env, rec):
    _build_version(env, 2, local_services=["site-qdrant"])
    _deployed(env, version=2)
    _with_service(env, takes_key=True)
    r = _propose(operator, "settings_push", server="box", keys=["local:site-qdrant"])
    assert r.status_code == 201, r.text
    r = client.post(f"/api/proposals/{r.json()['id']}/approve", json={"keys": {"local:site-qdrant": LOCAL_KEY}})
    assert r.status_code == 200, r.text
    assert rec.calls == [("push", "box", SLUG, {"local:site-qdrant": LOCAL_KEY}, False, False)]


@pytest.mark.parametrize("named, takes_key", [(False, True), (True, False)])
def test_a_push_of_a_service_key_the_package_does_not_take_is_refused(client, operator, env, rec,
                                                                      named, takes_key):
    _build_version(env, 2, local_services=["site-qdrant"] if named else [])
    _deployed(env, version=2)
    _with_service(env, takes_key=takes_key)
    r = _propose(operator, "settings_push", server="box", keys=["local:site-qdrant"])
    assert r.status_code == 422
    assert "key local:site-qdrant: the package on box does not use it" in r.text
    assert rec.calls == []


def test_a_service_key_push_is_rechecked_at_approval(client, operator, env, rec):
    _build_version(env, 2, local_services=["site-qdrant"])
    _deployed(env, version=2)
    _with_service(env, takes_key=True)
    pid = _propose(operator, "settings_push", server="box", keys=["local:site-qdrant"]).json()["id"]
    _with_service(env, takes_key=False)  # the server's entry no longer takes a key
    r = client.post(f"/api/proposals/{pid}/approve", json={"keys": {"local:site-qdrant": LOCAL_KEY}})
    assert r.status_code == 422
    assert r.json()["detail"] == {"problems": ["key local:site-qdrant: the package on box does not use it"]}
    assert rec.calls == []
