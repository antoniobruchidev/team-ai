import asyncio
import gzip
import json
import os
import zlib

import httpcore
import httpx
import pytest
import respx

from app.agents.profiles import Profile
from app.package import agent_tools, jobs as jobs_mod, steps as steps_mod
from app.package.agent_loop import AgentTool, ToolFailed, run_agent
from app.package.agent_tools import _PublicOnly, checked_address, fetch_url, file_tools, profile_tools
from app.nodes.base import NodeError
from app.package.home import PackageHome
from app.providers.anthropic_provider import AnthropicProvider
from app.providers.base import Done, Message, ProviderRequest, ToolCall, ToolSpec, Usage
from app.providers.openai_compat import OpenAICompatProvider
from tests.package.test_engine import HOOK, _done, _edge, _finished_outputs, engine_and_jobs


class Scripted:
    """The fake provider, scripted: each turn is the next Done; every request is kept."""

    name = "fake"

    def __init__(self, turns):
        self.turns = list(turns)
        self.requests: list[ProviderRequest] = []

    async def stream(self, req):
        self.requests.append(req)
        yield self.turns.pop(0)


def _turn(*calls, text=""):
    return Done(text=text, usage=Usage(), model="fake-echo",
                tool_calls=[ToolCall(id=f"c{i}", name=n, arguments=a) for i, (n, a) in enumerate(calls)])


def _answer(value):
    return ("answer_step", {"answer": value})


def _agents(home, **extra):
    h = PackageHome(home)
    h.root.mkdir(parents=True, exist_ok=True)
    h.settings_path.write_text(json.dumps({"agents": {"provider": "fake", "model": "fake-echo", **extra}}))


@pytest.fixture
def step_package(client, make_package):
    def make(name, *, tools=(), **config):
        r = client.put("/api/agent-profiles/watch", json={"actions": [], "tools": list(tools)})
        assert r.status_code == 200, r.text
        step = {"id": "step", "type": "agent_step",
                "config": {"profile": "watch", "instructions": "Say what the order is.", **config}}
        code = {"id": "code", "type": "python_code", "config": {"code": "result = inputs['input']"}}
        return make_package(name, [HOOK, step, code], [
            _edge(1, "hook", "body", "step", "input"), _edge(2, "step", "answer", "code", "input")])

    return make


def _script(monkeypatch, turns):
    provider = Scripted(turns)
    monkeypatch.setattr(steps_mod, "get_provider", lambda name, catalog, keys: provider)
    return provider


async def test_a_step_agent_answers_and_the_run_continues(step_package, home, monkeypatch):
    archive = step_package("Answers")
    _agents(home)
    provider = _script(monkeypatch, [_turn(_answer("order seven"))])
    async with engine_and_jobs(archive, home) as (engine, jobs):
        job = await _done(engine, await jobs.submit({"order": 7}))
        run = await engine.run_store.get_run(job["run_id"])
        assert run.status == "completed"
        events = await engine.run_store.events(run.id)
        assert _finished_outputs(events, "code") == {"result": "order seven"}
    (req,) = provider.requests
    assert req.model == "fake-echo"
    assert req.messages[0].role == "system"
    assert req.messages[0].content == "Say what the order is.\n\nAnswer only with answer_step."
    assert json.loads(req.messages[1].content) == {"input": {"order": 7}}
    assert [t.name for t in req.tools] == ["answer_step"] and req.server_tools == []


async def test_a_wrong_answer_gets_the_reason_and_retries(step_package, home, monkeypatch):
    schema = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}
    archive = step_package("Retries", output="json", schema=schema)
    _agents(home)
    provider = _script(monkeypatch, [_turn(_answer({"n": "x"})), _turn(_answer({"n": 3}))])
    async with engine_and_jobs(archive, home) as (engine, jobs):
        job = await _done(engine, await jobs.submit({}))
        run = await engine.run_store.get_run(job["run_id"])
        assert run.status == "completed"
        events = await engine.run_store.events(run.id)
        assert _finished_outputs(events, "code") == {"result": {"n": 3}}
    assert provider.requests[0].tools[0].input_schema["properties"]["answer"] == schema
    reply = provider.requests[1].messages[-1]
    assert reply.role == "tool" and reply.is_error and reply.tool_call_id == "c0"
    assert "'x' is not of type 'integer'" in reply.content


async def test_a_step_agent_out_of_rounds_stops_the_run(step_package, home, monkeypatch):
    archive = step_package("Gives Up")
    _agents(home, max_rounds=2)
    failures = []

    async def on_failure(failure):
        failures.append(failure)

    provider = _script(monkeypatch, [_turn(("list_files", {})), _turn(_answer(7))])
    async with engine_and_jobs(archive, home, on_failure=on_failure) as (engine, jobs):
        job = await _done(engine, await jobs.submit({}))
        run = await engine.run_store.get_run(job["run_id"])
        reason = "the package's agent gave no valid answer for step"
        assert run.status == "stopped" and run.stop_reason == reason
        assert failures == [{"run_id": run.id, "node": "step", "error": reason}]
    assert len(provider.requests) == 2
    assert provider.requests[1].messages[-1].content == "error: there is no tool named list_files"
    assert not provider.turns


# ---- the tools a profile gives

def _names(tools):
    return [t.spec.name for t in tools]


def test_tools_follow_the_profile(tmp_path):
    none = Profile(name="p", actions=[])
    assert profile_tools(none, tmp_path, provider_kind="anthropic") == ([], [])
    tools, server = profile_tools(Profile(name="p", actions=[], tools=["web"]), tmp_path, provider_kind="fake")
    assert _names(tools) == ["fetch_url"] and server == []
    tools, _ = profile_tools(Profile(name="p", actions=[], tools=["files"]), tmp_path, provider_kind="fake")
    assert _names(tools) == ["list_files", "read_file", "write_file"]


def test_web_search_only_for_anthropic(tmp_path):
    web = Profile(name="p", actions=[], tools=["web", "files"])
    assert profile_tools(web, tmp_path, provider_kind="anthropic")[1] == ["web_search"]
    for kind in ("openai_compat", "fake"):
        assert profile_tools(web, tmp_path, provider_kind=kind)[1] == []
    req = ProviderRequest(model="m", messages=[Message(role="user", content="q")], server_tools=["web_search"])
    sent = AnthropicProvider(api_key="t")._kwargs(req)
    assert sent["tools"] == [{"type": "web_search_20260209", "name": "web_search", "max_uses": 5}]
    assert "tools" not in OpenAICompatProvider("o", "https://api.example.com/v1", "k")._body(req)


# ---- fetch_url

@pytest.fixture
def names(monkeypatch):
    table = {"public.example": ["203.0.113.7"], "inner.example": ["10.0.0.1"],
             "rebind.example": ["203.0.113.8", "127.0.0.1"]}

    async def resolve(host):
        return table.get(host) or ([host] if host[0].isdigit() else [])

    async def own():
        return ["203.0.113.99"]

    monkeypatch.setattr(agent_tools, "resolve", resolve)
    monkeypatch.setattr(agent_tools, "own_addresses", own)
    return table


async def test_fetch_url_refuses_private_addresses(names):
    for host in ("127.0.0.1", "10.0.0.1", "inner.example", "rebind.example", "203.0.113.99"):
        with pytest.raises(ToolFailed, match="address on this machine or network"):
            await checked_address(host)
    assert await checked_address("public.example") == "203.0.113.7"
    for url in ("https://127.0.0.1/", "https://10.0.0.1/x"):
        with pytest.raises(ToolFailed, match="address on this machine or network"):
            await fetch_url(url)
    with pytest.raises(httpcore.ConnectError, match="address on this machine"):  # checked again at connect
        await _PublicOnly().connect_tcp("rebind.example", 443)

    with respx.mock(assert_all_called=False) as mock:
        start = mock.get("https://public.example/start").respond(302, headers={"location": "https://inner.example/"})
        inner = mock.get("https://inner.example/")
        with pytest.raises(ToolFailed, match="inner.example resolves to an address on this machine"):
            await fetch_url("https://public.example/start")
        assert start.called and not inner.called
        literal = mock.get("https://203.0.113.7/").respond(302, headers={"location": "https://127.0.0.1/"})
        with pytest.raises(ToolFailed, match="address on this machine"):
            await fetch_url("https://203.0.113.7/")
        assert literal.called


async def test_fetch_url_reads_text_within_its_limits(names, monkeypatch):
    for url, match in (("http://public.example/", "only https"), ("https://u:p@public.example/", "user name"),
                       ("https://public.example:8443/", "port 443")):
        with pytest.raises(ToolFailed, match=match):
            await fetch_url(url)
    with respx.mock as mock:
        mock.get("https://public.example/a").respond(301, headers={"location": "/b"})
        mock.get("https://public.example/b").respond(200, text="é" * 60_000, headers={"content-type": "text/plain"})
        text = await fetch_url("https://public.example/a")
        assert text.startswith("HTTP 200 https://public.example/b\n\n")
        assert text.count("é") == 50_000 and text.endswith("[cut at 50000 characters]")
        for i in range(4):
            mock.get(f"https://public.example/r{i}").respond(302, headers={"location": f"/r{i + 1}"})
        with pytest.raises(ToolFailed, match="more than 3 redirects"):
            await fetch_url("https://public.example/r0")
        mock.get("https://public.example/big").respond(200, content=b"x" * (1024 * 1024 + 1),
                                                       headers={"content-type": "text/plain"})
        with pytest.raises(ToolFailed, match="over 1024 KB"):
            await fetch_url("https://public.example/big")
        mock.get("https://public.example/img").respond(200, content=b"\x89PNG", headers={"content-type": "image/png"})
        with pytest.raises(ToolFailed, match="image/png is not text"):
            await fetch_url("https://public.example/img")


# ---- files

def _tools(scratch):
    return {t.spec.name: t.call for t in file_tools(scratch)}


async def test_files_stay_in_scratch(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("no")
    tools = _tools(scratch)
    assert await tools["write_file"]({"path": "notes/a.txt", "text": "hi"}) == "wrote 2 bytes to notes/a.txt"
    assert await tools["read_file"]({"path": "notes/a.txt"}) == "hi"
    assert await tools["list_files"]({}) == "notes/a.txt  2 bytes"

    os.symlink(outside / "secret.txt", scratch / "link.txt")
    os.symlink(outside, scratch / "linkdir")
    refused = [
        ("read_file", {"path": "../outside/secret.txt"}), ("write_file", {"path": "../x.txt", "text": "x"}),
        ("read_file", {"path": str(outside / "secret.txt")}), ("write_file", {"path": "/tmp/x", "text": "x"}),
        ("read_file", {"path": "link.txt"}), ("write_file", {"path": "link.txt", "text": "x"}),
        ("read_file", {"path": "linkdir/secret.txt"}), ("write_file", {"path": "linkdir/new.txt", "text": "x"}),
        ("read_file", {"path": "notes"}),
    ]
    for name, args in refused:
        with pytest.raises(ToolFailed):
            await tools[name](args)
    assert (outside / "secret.txt").read_text() == "no" and sorted(os.listdir(outside)) == ["secret.txt"]
    assert "link" not in await tools["list_files"]({})


async def test_files_have_size_limits(tmp_path, monkeypatch):
    tools = _tools(tmp_path)
    with pytest.raises(ToolFailed, match="at most 1024 KB"):
        await tools["write_file"]({"path": "big.txt", "text": "x" * (1024 * 1024 + 1)})
    (tmp_path / "huge.txt").write_bytes(b"x" * (1024 * 1024 + 1))
    with pytest.raises(ToolFailed, match="over 1024 KB"):
        await tools["read_file"]({"path": "huge.txt"})
    monkeypatch.setattr(agent_tools, "FOLDER_MAX_BYTES", 1024 * 1024 + 10)
    await tools["write_file"]({"path": "a.txt", "text": "x" * 8})
    with pytest.raises(ToolFailed, match="your folder is at most"):
        await tools["write_file"]({"path": "b.txt", "text": "x" * 8})
    await tools["write_file"]({"path": "a.txt", "text": "x" * 9})  # a rewrite counts the new size only


# ---- fix round 1

async def test_a_name_that_turns_private_at_connect_is_refused_end_to_end(names, monkeypatch):
    answers = {"flip.example": [["203.0.113.7"], ["10.0.0.1"]]}
    connected = []

    async def resolve(host):
        return answers[host].pop(0) if host in answers else names.get(host, [])

    async def connect_tcp(self, host, port, **kwargs):
        connected.append((host, port))
        raise httpcore.ConnectError("no network in tests")

    monkeypatch.setattr(agent_tools, "resolve", resolve)
    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect_tcp)
    with pytest.raises(ToolFailed, match="flip.example resolves to an address on this machine"):
        await fetch_url("https://flip.example/")
    assert connected == [] and answers["flip.example"] == []
    with pytest.raises(ToolFailed, match="no network in tests"):
        await fetch_url("https://public.example/")
    assert connected == [("203.0.113.7", 443)]  # the checked address, not the name again


async def test_fetch_url_caps_what_it_inflates(names):
    bomb = gzip.compress(bytes(50 * 1024 * 1024))
    with respx.mock as mock:
        route = mock.get("https://public.example/bomb").respond(
            200, content=bomb, headers={"content-type": "text/plain", "content-encoding": "gzip"})
        with pytest.raises(ToolFailed, match="over 1024 KB"):
            await fetch_url("https://public.example/bomb")
        assert route.calls.last.request.headers["accept-encoding"] == "gzip, deflate"
        mock.get("https://public.example/small").respond(
            200, content=zlib.compress(b"hello"), headers={"content-type": "text/plain", "content-encoding": "deflate"})
        assert (await fetch_url("https://public.example/small")).endswith("\n\nhello")
        mock.get("https://public.example/br").respond(
            200, content=b"x", headers={"content-type": "text/plain", "content-encoding": "br"})
        with pytest.raises(ToolFailed, match="encoded as br"):
            await fetch_url("https://public.example/br")


async def test_tool_calls_past_the_cap_get_an_error():
    ran = []

    async def note(args):
        ran.append(args["i"])
        return "ok"

    tool = AgentTool(ToolSpec(name="note", description="d", input_schema={"type": "object"}), note)
    provider = Scripted([_turn(*[("note", {"i": i}) for i in range(21)]), _turn(text="done")])
    assert await run_agent(provider, "fake-echo", "", "go", [tool], max_rounds=3, max_tokens=10) == "done"
    assert ran == list(range(20))
    last = provider.requests[1].messages[-1]
    assert last.is_error and last.content == "error: too many tool calls in one turn"


class Silent(Scripted):
    async def stream(self, req):
        self.requests.append(req)
        await asyncio.sleep(3600)
        yield  # pragma: no cover


async def test_a_step_agent_out_of_time_stops_the_run(step_package, home, monkeypatch):
    assert steps_mod.STEP_TIMEOUT_S == 30 * 60  # "... in 30 min"
    archive = step_package("Too Slow")
    _agents(home)
    monkeypatch.setattr(steps_mod, "STEP_TIMEOUT_S", 0.3)
    monkeypatch.setattr(steps_mod, "get_provider", lambda name, catalog, keys: Silent([]))
    failures = []

    async def on_failure(failure):
        failures.append(failure)

    async with engine_and_jobs(archive, home, on_failure=on_failure) as (engine, jobs):
        job = await _done(engine, await jobs.submit({}))
        run = await engine.run_store.get_run(job["run_id"])
        assert run.status == "stopped"
        assert run.stop_reason == "the package's agent gave no valid answer for step in 0.005 min"
        assert [f["error"] for f in failures] == [run.stop_reason]


async def test_scratch_caps_entries_and_depth(tmp_path, monkeypatch):
    tools = _tools(tmp_path)
    with pytest.raises(ToolFailed, match="at most 16 levels"):
        await tools["write_file"]({"path": "/".join(["d"] * 16 + ["f.txt"]), "text": "x"})
    assert os.listdir(tmp_path) == []
    monkeypatch.setattr(agent_tools, "ENTRIES_MAX", 3)
    await tools["write_file"]({"path": "a/b.txt", "text": "x"})
    await tools["write_file"]({"path": "c.txt", "text": "x"})
    for path in ("d.txt", "x/y/z.txt"):
        with pytest.raises(ToolFailed, match="at most 3 files and folders"):
            await tools["write_file"]({"path": path, "text": "x"})
    assert sorted(os.listdir(tmp_path)) == ["a", "c.txt"]
    await tools["write_file"]({"path": "c.txt", "text": "again"})  # a rewrite makes nothing new


async def test_a_pruned_run_takes_its_scratch_with_it(step_package, home, monkeypatch):
    monkeypatch.setattr(jobs_mod, "RUNS_KEEP", 1)
    archive = step_package("Scratchy", tools=["files"])
    _agents(home)
    _script(monkeypatch, [t for _ in range(3) for t in (
        _turn(("write_file", {"path": "notes.txt", "text": "n"})), _turn(_answer("ok")))])
    async with engine_and_jobs(archive, home, max_runs=1) as (engine, jobs):
        run_ids = [(await _done(engine, await jobs.submit({"i": i})))["run_id"] for i in range(3)]
        scratch = engine.home.data_dir / "scratch"
        assert os.listdir(scratch) == [run_ids[-1]]
        assert (scratch / run_ids[-1] / "step" / "notes.txt").read_text() == "n"


# ---- fix round 2

def test_scratch_folder_takes_plain_names_inside_scratch(tmp_path):
    expected = tmp_path.resolve() / "scratch" / "r-1" / "group.step"
    assert steps_mod.scratch_folder(tmp_path, "r-1", "group.step") == expected
    for run_id, path in (("..", "step"), ("r/x", "step"), ("", "step"), ("r", ""), ("r", "../x"), ("r", "a/b"),
                         ("r", "a..b"), ("r", ".")):
        with pytest.raises(NodeError, match="not a plain name"):
            steps_mod.scratch_folder(tmp_path, run_id, path)
    (tmp_path / "scratch").mkdir()
    (tmp_path / "elsewhere").mkdir()
    os.symlink(tmp_path / "elsewhere", tmp_path / "scratch" / "r-link")
    with pytest.raises(NodeError, match="outside"):
        steps_mod.scratch_folder(tmp_path, "r-link", "step")


async def test_prune_scratch_logs_and_goes_on(tmp_path, monkeypatch, caplog):
    class Store:
        async def run_ids(self):
            return {"kept"}

    scratch = tmp_path / "scratch"
    for name in ("kept", "gone", "stuck"):
        (scratch / name).mkdir(parents=True)
    real = steps_mod.shutil.rmtree

    def rmtree(path, *args, **kwargs):
        if path.name == "stuck":
            raise PermissionError("no")
        real(path, *args, **kwargs)

    monkeypatch.setattr(steps_mod.shutil, "rmtree", rmtree)
    await steps_mod.prune_scratch(tmp_path, Store())
    assert sorted(os.listdir(scratch)) == ["kept", "stuck"]
    assert "the scratch of run stuck was not removed" in caplog.text
    scratch.chmod(0)
    try:
        await steps_mod.prune_scratch(tmp_path, Store())  # an unlistable folder is logged, not raised
    finally:
        scratch.chmod(0o700)
    assert "cannot be listed" in caplog.text
