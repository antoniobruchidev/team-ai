import httpx

from app.operator.mcp_server import TOOLS, HarnessMcp


class _Recorder:
    def __init__(self, status=201, payload=None):
        self.calls = []
        self.status = status
        self.payload = payload if payload is not None else {"id": 1, "status": "running"}

    async def request(self, method, path, **kw):
        self.calls.append((method, path, kw.get("json")))
        return httpx.Response(self.status, json=self.payload)


SPEC = {"name": "shout", "title": "Shout", "description": "d", "effect": "read",
        "inputs": [], "outputs": [{"name": "out", "type": "json"}], "code": "out = {}"}


async def test_run_test_posts_the_body():
    rec = _Recorder()
    mcp = HarnessMcp(rec, "flow", None)
    expected = {"out": {"schema": {"type": "object", "required": ["ok"]}}}
    out = await mcp.tool_run_test({"text": "hi"}, expected, spec=SPEC, sites=["api.example.com"])
    assert out == {"id": 1, "status": "running"}
    [(method, path, body)] = rec.calls
    assert (method, path) == ("POST", "/api/workflows/flow/tests")
    assert body == {"target": {"spec": SPEC}, "inputs": {"text": "hi"}, "expected": expected,
                    "sites": ["api.example.com"]}

    rec.calls.clear()
    await mcp.tool_run_test({}, {"out": {"present": True}}, library={"name": "shout", "version": 2},
                            config={"k": 1})
    assert rec.calls[0][2] == {"target": {"library": {"name": "shout", "version": 2}}, "inputs": {},
                               "expected": {"out": {"present": True}}, "config": {"k": 1}}


async def test_run_test_passes_the_storage_ports_it_reads():
    rec = _Recorder()
    mcp = HarnessMcp(rec, "flow", None)
    await mcp.tool_run_test({}, {"out": {"present": True}}, spec=SPEC, storage={"media": "s1"})
    assert rec.calls[0][2]["storage"] == {"media": "s1"}
    desc, schema, _ = TOOLS["run_test"]
    assert schema["properties"]["storage"] == {"type": "object", "additionalProperties": {"type": "string"}}
    assert ("Storage ports you name read that Storage node of this workflow, read-only, after the owner "
            "approves; every other Storage port gets an empty scratch folder, listed in `written` and "
            "then deleted.") in desc


async def test_run_test_passes_the_new_services_it_brings():
    rec = _Recorder()
    mcp = HarnessMcp(rec, "flow", None)
    hub = {"title": "Hub", "charge": "unit", "sites": ["hub.example.org"]}
    await mcp.tool_run_test({}, {"out": {"present": True}}, spec=SPEC, new_services={"hub": hub})
    assert rec.calls[0][2]["new_services"] == {"hub": hub}
    desc, schema, _ = TOOLS["run_test"]
    assert schema["properties"]["new_services"] == TOOLS["propose_node"][1]["properties"]["new_services"]
    assert "sites" in schema["properties"]["new_services"]["additionalProperties"]["properties"]
    assert "such a test always waits for the owner, and once approved the draft reaches their sites" in desc


async def test_get_test_reads_it():
    rec = _Recorder(200, {"id": 7, "status": "passed"})
    mcp = HarnessMcp(rec, "flow", None)
    assert await mcp.tool_get_test(7) == {"id": 7, "status": "passed"}
    assert rec.calls == [("GET", "/api/tests/7", None)]
    rec.payload = []
    assert await mcp.tool_list_tests() == []
    assert rec.calls[-1][:2] == ("GET", "/api/workflows/flow/tests")


def test_the_tools_are_listed():
    desc, schema, write = TOOLS["run_test"]
    assert write and set(schema["required"]) == {"inputs", "expected"}
    assert desc.startswith("Run one node on its own before proposing it:")
    assert "read it with get_test." in desc and desc.endswith("listed in `written` and then deleted.")
    assert TOOLS["get_test"][2] is False and TOOLS["list_tests"][2] is False


def _graph():
    return {"nodes": [], "edges": [], "inputs": [], "outputs": []}


async def test_run_test_takes_a_master_target():
    rec = _Recorder()
    mcp = HarnessMcp(rec, "flow", None)
    master = {"name": "loud", "title": "Loud", "description": "d", "graph": _graph()}
    await mcp.tool_run_test({}, {"out": {"present": True}}, master=master)
    assert rec.calls[0][2]["target"] == {"master": master}
    desc, schema, _ = TOOLS["run_test"]
    assert schema["properties"]["master"]["type"] == "object"
    assert "master" in desc


async def test_get_box_reads_the_box_route():
    rec = _Recorder(200, {"node": "g", "graph": _graph()})
    mcp = HarnessMcp(rec, "flow", None)
    assert (await mcp.tool_get_box("g"))["node"] == "g"
    assert rec.calls == [("GET", "/api/workflows/flow/box/g", None)]
    assert TOOLS["get_box"][2] is False and TOOLS["get_box"][1]["required"] == ["node"]


async def test_propose_master_node_posts_the_master_proposal():
    rec = _Recorder()
    mcp = HarnessMcp(rec, "flow", None)
    master = {"name": "loud", "title": "Loud", "description": "d", "graph": _graph()}
    why = "w" * 200
    await mcp.tool_propose_master_node(
        master, why, "reach", "read", 7, box="g", draft_names={"d1": {"family": "a", "variant": "b"}},
        group_names={"h": {"family": "c", "variant": "d"}}, replaces=2, family="f", variant="v",
        family_description="fd")
    [(method, path, body)] = rec.calls
    assert (method, path) == ("POST", "/api/workflows/flow/proposals")
    assert body == {
        "kind": "master", "spec": master, "test_id": 7, "case": {"why": why, "reach": "reach", "effect": "read"},
        "box": "g", "draft_names": {"d1": {"family": "a", "variant": "b"}},
        "group_names": {"h": {"family": "c", "variant": "d"}}, "replaces": 2, "family": "f",
        "variant": "v", "family_description": "fd"}
    rec.calls.clear()
    await mcp.tool_propose_master_node(master, why, "reach", "read", 7, group_nodes=["a", "b"])
    assert rec.calls[0][2] == {"kind": "master", "spec": master, "test_id": 7,
                               "case": {"why": why, "reach": "reach", "effect": "read"},
                               "group_nodes": ["a", "b"]}
    desc, schema, write = TOOLS["propose_master_node"]
    assert write and desc.startswith("Propose a master node: a box of approved nodes and their wires")
    assert desc.endswith("Name `box` (a group in this workflow) or `group_nodes` (nodes to group).")
    assert {"spec", "why", "reach", "effect", "test_id"} <= set(schema["required"])
    assert {"box", "group_nodes", "draft_names", "group_names"} <= set(schema["properties"])
