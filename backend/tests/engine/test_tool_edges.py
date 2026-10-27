import asyncio
import sys

import pytest

from app.config import Settings
from app.engine.codegate import CodeGate
from app.engine.graph import Edge, Node, Workflow, validate
from app.engine.runner import RunManager
from app.library.node import LibraryNodeType
from app.library.spec import LibraryInput, LibraryOutput, LibrarySpec, LibraryVersion
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry
from app.providers.base import Done, ToolCall, ToolSpec, Usage
from app.providers.catalog import Catalog
from app.providers.fake import FakeProvider
from app.store.runs import RunStore
from app.store.secrets import SecretStore

SHOUT = "result = inputs['input'].upper()"


class FakeEscalations:
    def __init__(self):
        self.opened = []
        self.closed = []

    async def open(self, slug, text, run_id=None, *, kind="page", ref=None):
        self.opened.append({"slug": slug, "text": text, "run_id": run_id, "kind": kind, "ref": ref})
        return len(self.opened)

    async def close_ref(self, kind, ref, via):
        self.closed.append((kind, ref, via))


class FakeEnvs:
    async def ensure(self, packages):
        return sys.executable


class Capture(FakeProvider):
    def __init__(self, script):
        super().__init__(script=script)
        self.reqs = []

    async def stream(self, req):
        self.reqs.append(req)
        async for e in super().stream(req):
            yield e


def _done(text="", calls=()):
    return Done(text=text, usage=Usage(input_tokens=1, output_tokens=1), model="m", tool_calls=list(calls))


def _call(cid, name, **arguments):
    return ToolCall(id=cid, name=name, arguments=arguments)


@pytest.fixture
async def run_store(tmp_path):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    yield s
    await s.close()


@pytest.fixture
async def manager(run_store):
    registry = Registry()
    register_builtin(registry)
    m = RunManager(registry, run_store, Catalog(Settings().models_yaml), {})
    gate = CodeGate()
    await gate.load(run_store)
    m.code_gate = gate
    m.escalations = FakeEscalations()
    yield m
    await m.shutdown()


@pytest.fixture
def provider(monkeypatch):
    """Set .script before starting a run; every llm_call node uses this provider."""
    holder = {}

    def get(name, catalog, env):
        return holder["p"]

    monkeypatch.setattr("app.engine.runner.get_provider", get)

    def script(*dones):
        holder["p"] = Capture(list(dones))
        return holder["p"]

    return script


def _py(nid, title="", code=SHOUT, effect="read", inputs=("input",)):
    return Node(id=nid, type="python_code", title=title,
                config={"code": code, "effect": effect, "inputs": list(inputs)})


def _tool(nid):
    return Edge(id=f"t-{nid}", kind="tool", source=nid, source_port="tool", target="llm", target_port="tools")


def _wf(tools, edges=()):
    """goal; src "hi" -> llm; llm -> goal; tools wired into llm."""
    return Workflow(
        name="Flow", slug="flow",
        nodes=[
            Node(id="goal", type="goal", config={"objective": "o"}),
            Node(id="op", type="operator"),
            Node(id="src", type="text", config={"text": "hi"}),
            Node(id="llm", type="llm_call", config={"provider": "fake", "include_goal": False}),
            *tools,
        ],
        edges=[
            Edge(id="e1", source="src", source_port="text", target="llm", target_port="input"),
            Edge(id="e2", source="llm", source_port="text", target="goal", target_port="result"),
            *[_tool(n.id) for n in tools],
            *edges,
        ],
    )


async def _approve(manager, *nodes):
    await manager.code_gate.approve([f"effect:{n.config['effect']}\n{n.config['code']}" for n in nodes], "owner")


async def _until(pred, timeout=10.0):
    async with asyncio.timeout(timeout):
        while not pred():
            await asyncio.sleep(0.01)


async def _finished(manager, run_id):
    await _until(lambda: not manager.is_live(run_id))
    return await manager.run_store.get_run(run_id), await manager.run_store.events(run_id)


async def _requested(manager, run_id, n=1):
    for _ in range(1000):
        events = await manager.run_store.events(run_id)
        req = [e for e in events if e.type == "write_approval_requested"]
        if len(req) >= n:
            return req[n - 1]
        await asyncio.sleep(0.01)
    raise AssertionError("no write_approval_requested")


def _tool_messages(req):
    return [(m.tool_call_id, m.content, m.is_error) for m in req.messages if m.role == "tool"]


async def test_a_tool_only_node_never_runs_on_its_own(manager, provider):
    py = _py("py", "Shout")
    await _approve(manager, py)
    provider(_done("final"))
    record = await manager.start(_wf([py]))
    run, events = await _finished(manager, record.id)
    assert run.status == "completed" and run.goal_result == "final"
    assert not [e for e in events if e.node_id == "py"]


async def test_llm_calls_a_wired_tool_and_gets_its_outputs(manager, provider):
    py = _py("py", "Shout")
    await _approve(manager, py)
    p = provider(_done("let me shout", [_call("c1", "shout", input="abc")]), _done("ABC it is"))
    record = await manager.start(_wf([py]))
    run, events = await _finished(manager, record.id)
    assert run.status == "completed" and run.goal_result == "ABC it is"
    first, second = p.reqs
    assert second.messages[:len(first.messages)] == first.messages
    assistant, tool = second.messages[len(first.messages):]
    assert assistant.role == "assistant" and assistant.content == "let me shout"
    assert assistant.tool_calls == [_call("c1", "shout", input="abc")]
    assert _tool_messages(second) == [("c1", '{"result": "ABC"}', False)]
    called = [(e.type, e.node_id, e.payload) for e in events if e.type in ("tool_called", "tool_result")]
    assert called == [
        ("tool_called", "llm", {"tool": "shout", "node_id": "py", "arguments": {"input": "abc"}}),
        ("tool_result", "llm", {"tool": "shout", "node_id": "py", "outputs": {"result": "ABC"}}),
    ]
    assert not [e for e in events if e.node_id == "py"]  # out of band: no step of its own
    [done] = [e for e in events if e.type == "node_finished" and e.node_id == "llm"]
    assert done.payload["outputs"] == {"text": "ABC it is"}


async def test_only_wired_tools_are_offered(manager, provider, tmp_path):
    spec = LibrarySpec(
        name="gh-issues", title="GH issues", description="Lists a repo's issues",
        inputs=[LibraryInput(name="repo", type="text", description="owner/name of the repo"),
                LibraryInput(name="limit", type="number", description="how many")],
        outputs=[LibraryOutput(name="out", type="list")], effect="read", code="out = []",
    )
    version = LibraryVersion(spec=spec, version=1, proposed_by="o", proposed_at=1.0,
                             approved_by="o", approved_at=1.0)
    manager.registry.register_library(LibraryNodeType(version, FakeEnvs(), SecretStore(tmp_path / "s.json")))
    a, b, c = _py("a", "Shout"), _py("b", "Shout"), _py("c", "Unwired", code="result = 1")
    lib = Node(id="lib", type="lib:gh-issues@1", title="")
    await _approve(manager, a, b, c)
    p = provider(_done("ok"))
    wf = _wf([a, b, lib])
    wf.nodes.append(c)
    record = await manager.start(wf)
    run, _ = await _finished(manager, record.id)
    assert run.status == "completed"
    py_desc = "Runs Python code in a killable subprocess (no sandbox)"
    py_schema = {"type": "object", "properties": {"input": {}}, "required": ["input"]}
    assert p.reqs[0].tools == [
        ToolSpec(name="shout", description=py_desc, input_schema=py_schema),
        ToolSpec(name="shout-2", description=py_desc, input_schema=py_schema),
        ToolSpec(
            name="lib",
            description="Lists a repo's issues\n\nInputs:\n- repo: owner/name of the repo\n- limit: how many",
            input_schema={
                "type": "object",
                "properties": {"repo": {"type": "string", "description": "owner/name of the repo"},
                               "limit": {"type": "number", "description": "how many"}},
                "required": ["repo", "limit"],
            },
        ),
    ]


async def test_a_write_tool_call_waits_and_a_rejection_goes_back_to_the_llm(manager, provider):
    py = _py("py", "Send", effect="write")
    await _approve(manager, py)
    p = provider(
        _done("", [_call("c1", "send", input="one")]),
        _done("", [_call("c2", "send", input="two")]),
        _done("sent"),
    )
    record = await manager.start(_wf([py]))
    req = await _requested(manager, record.id)
    assert req.node_id == "py" and req.payload["inputs"] == {"input": "one"}
    assert manager.overlay(await manager.run_store.get_run(record.id)).status == "waiting"
    assert manager.escalations.opened[0]["text"] == 'Flow: Send wants to run. Inputs: {"input": "one"}'
    await manager.decide_write(record.id, req.payload["approval_id"], False, "no", "canvas")
    req2 = await _requested(manager, record.id, 2)
    assert req2.payload["inputs"] == {"input": "two"}
    await manager.decide_write(record.id, req2.payload["approval_id"], True, None, "canvas")
    run, events = await _finished(manager, record.id)
    assert run.status == "completed" and run.goal_result == "sent"
    assert _tool_messages(p.reqs[2]) == [("c1", "refused: no", True), ("c2", '{"result": "TWO"}', False)]
    results = [e.payload for e in events if e.type == "tool_result"]
    assert results == [{"tool": "send", "node_id": "py", "error": "refused: no"},
                       {"tool": "send", "node_id": "py", "outputs": {"result": "TWO"}}]


async def test_a_stop_while_a_tool_call_waits_cancels_the_approval(manager, provider):
    py = _py("py", "Send", effect="write")
    await _approve(manager, py)
    provider(_done("", [_call("c1", "send", input="one")]), _done("never"))
    record = await manager.start(_wf([py]))
    aid = (await _requested(manager, record.id)).payload["approval_id"]
    await manager.stop(record.id)
    run, _ = await _finished(manager, record.id)
    assert run.status == "stopped"
    row = await manager.run_store.write_approval_get(aid)
    assert row["status"] == "cancelled" and row["via"] == "stopped"
    assert manager.escalations.closed == [("write", aid, "stopped")]


async def test_an_unapproved_tool_is_refused_to_the_llm(manager, provider):
    py = _py("py", "Shout", effect="write")  # not approved: refused before any write approval
    p = provider(_done("", [_call("c1", "shout", input="abc")]), _done("could not"))
    record = await manager.start(_wf([py]))
    run, events = await _finished(manager, record.id)
    assert run.status == "completed" and run.goal_result == "could not"
    assert _tool_messages(p.reqs[1]) == [("c1", "refused: code waits for the owner's approval", True)]
    assert not any(e.type.startswith("write_approval") for e in events)


async def test_an_unknown_tool_name_is_an_error_result(manager, provider):
    py = _py("py", "Shout")
    await _approve(manager, py)
    p = provider(_done("", [_call("c1", "nope")]), _done("sorry"))
    record = await manager.start(_wf([py]))
    run, _ = await _finished(manager, record.id)
    assert run.status == "completed"
    assert _tool_messages(p.reqs[1]) == [("c1", "error: unknown tool nope", True)]


async def test_wired_inputs_are_fixed_and_not_parameters(manager, provider):
    py = _py("py", "Join", code="result = inputs['a'] + '-' + inputs['b']", inputs=("a", "b"))
    await _approve(manager, py)
    p = provider(_done("", [_call("c1", "join", a="evil", b="x")]), _done("joined"))
    wired = Edge(id="e3", source="src", source_port="text", target="py", target_port="a")
    record = await manager.start(_wf([py], [wired]))
    run, events = await _finished(manager, record.id)
    assert run.status == "completed"
    assert p.reqs[0].tools[0].input_schema == {"type": "object", "properties": {"b": {}}, "required": ["b"]}
    assert _tool_messages(p.reqs[1]) == [("c1", '{"result": "hi-x"}', False)]
    assert not [e for e in events if e.node_id == "py"]  # a wired input never fires a tool-only node


def test_tool_edge_into_a_node_that_takes_no_tools_is_an_error():
    registry = Registry()
    register_builtin(registry)
    py = _py("py")
    wf = _wf([py], [
        Edge(id="bad", kind="tool", source="py", source_port="tool", target="src", target_port="tools"),
        Edge(id="goal", kind="tool", source="goal", source_port="tool", target="llm", target_port="tools"),
        Edge(id="op", kind="tool", source="op", source_port="tool", target="llm", target_port="tools"),
        Edge(id="back", kind="tool", back=True, source="src", source_port="tool", target="llm",
             target_port="tools"),
    ])
    out, issues = validate(wf, registry)
    errors = {i.edge_id: i.message for i in issues if i.level == "error"}
    assert errors == {
        "bad": "text takes no tools",
        "goal": "goal cannot be a tool",
        "op": "operator cannot be a tool",
        "back": "a tool edge cannot be a back edge",
    }
    assert "t-py" in {e.id for e in out.edges} and not [i for i in issues if i.edge_id == "t-py"]
