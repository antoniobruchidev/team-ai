"""Testing a box: a master node, published or not, run on its own like a single node."""

import pytest

import test_tester as tt
from app.library.node import LibraryNodeType, MasterNodeType
from app.library.node_tests import TestRequest, spec_hash
from app.library.spec import MasterSpec
from app.library.tester import NODE_ID, UNREVIEWED, TestError

SLUG = tt.SLUG


@pytest.fixture
async def w(tmp_path):
    world = await tt.World().open(tmp_path)
    try:
        yield world
    finally:
        await world.close()


def publish(w, **over):
    """Store and register a single library node (a `probe` doubling x into y unless told otherwise)."""
    version = w.library.add(tt.spec(**over), proposal=None, proposed_by="o", proposed_at=1.0, approved_by="o")
    w.registry.register_library(LibraryNodeType(version, w.envs, w.secrets, w.services))
    return version.type_key


def node(id_, type_, **over):
    return {"id": id_, "type": type_, "position": {"x": 0, "y": 0}, **over}


def one_node_graph(type_, inner="dbl", inputs=(("n", "x"),), outputs=(("out", "y"),)):
    return {
        "nodes": [node(inner, type_)],
        "edges": [],
        "inputs": [{"name": name, "targets": [[inner, port]]} for name, port in inputs],
        "outputs": [{"name": name, "node": inner, "port": port} for name, port in outputs],
    }


def master(graph, **over):
    return MasterSpec.model_validate({"name": "boxy", "title": "Boxy", "description": "a box", "graph": graph,
                                      **over})


def box_request(m, inputs=None, expected=None, **over):
    return TestRequest.model_validate({
        "target": {"master": m.model_dump(mode="json")}, "inputs": {"n": 3} if inputs is None else inputs,
        "expected": expected or {"out": {"equals": 6}}, **over,
    })


async def test_a_free_box_test_runs_at_once_and_checks_its_outputs(w):
    m = master(one_node_graph(publish(w)))
    started = await w.tester.submit(SLUG, box_request(m))
    assert started == {"id": started["id"], "status": "running"}
    row = await tt.done(w, started["id"])
    assert row["status"] == "passed", row["error"]
    assert row["outputs"] == {"out": 6}
    assert row["checks"] == [{"output": "out", "expected": {"equals": 6}, "actual": 6, "ok": True, "note": ""}]
    assert row["spec_hash"] == spec_hash(m)
    assert w.escalations.opened == []
    run = await w.store.get_run(row["run_id"])
    assert run.kind == "test" and run.status == "completed"
    assert [n["id"] for n in run.workflow_snapshot["nodes"]] == [f"{NODE_ID}.dbl"]
    assert run.boxes[NODE_ID]["outputs"] == {"out": [f"{NODE_ID}.dbl", "y"]}

    failed = await w.tester.submit(SLUG, box_request(m, expected={"out": {"equals": 7}}))
    row = await tt.done(w, failed["id"])
    assert row["status"] == "failed"
    assert row["checks"] == [{"output": "out", "expected": {"equals": 7}, "actual": 6, "ok": False,
                              "note": "not equal"}]

    with pytest.raises(TestError, match="Boxy has no input x"):
        await w.tester.submit(SLUG, box_request(m, inputs={"x": 1}))
    with pytest.raises(TestError, match="Boxy has no output y"):
        await w.tester.submit(SLUG, box_request(m, expected={"y": {"equals": 1}}))


async def test_a_published_master_is_tested_by_its_library_ref(w):
    m = master(one_node_graph(publish(w)))
    version = w.library.add(m, proposal=None, proposed_by="o", proposed_at=1.0, approved_by="o")
    w.registry.register_library(MasterNodeType(version, w.registry))
    req = box_request(m).model_copy(update={"target": TestRequest.model_validate(
        {"target": {"library": {"name": "boxy", "version": 1}}, "expected": {"out": {"equals": 6}}}).target})
    started = await w.tester.submit(SLUG, req)
    assert started["status"] == "running"
    row = await tt.done(w, started["id"])
    assert row["status"] == "passed", row["error"]
    assert row["outputs"] == {"out": 6}
    run = await w.store.get_run(row["run_id"])
    assert [n["id"] for n in run.workflow_snapshot["nodes"]] == [f"{NODE_ID}.dbl"]


async def test_a_box_with_a_keyed_inner_node_waits_and_the_page_names_the_inner_node(w):
    w.secrets.set("TOKEN", "tok-123456")
    keyed = publish(w, name="keyed", secrets=["TOKEN"], code="y = inputs['x'] * 2 if secrets['TOKEN'] else 0")
    graph = {
        "nodes": [node("g", "group", config=one_node_graph(keyed, inner="k", inputs=(("x", "x"),),
                                                            outputs=(("y", "y"),)))],
        "edges": [],
        "inputs": [{"name": "n", "targets": [["g", "x"]]}],
        "outputs": [{"name": "out", "node": "g", "port": "y"}],
    }
    m = master(graph)
    assert w.tester.approval_needed_box(m, reads=()) == {
        "nodes": {"g.k": {"keys": ["TOKEN"], "services": []}}, "storage": []}
    assert w.tester.approval_needed_box(master(one_node_graph(publish(w))), reads=()) is None

    started = await w.tester.submit(SLUG, box_request(m))
    assert started["status"] == "waiting"
    assert await w.store.list_runs(SLUG) == []
    [page] = w.escalations.opened
    assert page["kind"] == "test" and page["ref"] == started["id"]
    name = w.registry.get(keyed).library()["registry_name"]
    assert f"Inside: g.k ({name}): Keys: TOKEN. " in page["text"]
    assert "Boxy" in page["text"] and UNREVIEWED in page["text"]
    assert page["text"].endswith(f"Budget and ceiling of {SLUG} apply.")

    assert await w.tester.decide(started["id"], True, "telegram") is True
    row = await tt.done(w, started["id"])
    assert row["status"] == "passed", row["error"]
    assert row["outputs"] == {"out": 6}


async def test_the_inside_lines_are_never_clipped(w):
    from app.library.proposals import PAGE_RESERVE
    from app.operator.escalation import MAX_TEXT

    keys = [f"K{i:03}_" + "X" * 40 for i in range(20)]
    keyed = publish(w, name="keyed", secrets=keys, services=["paid-api"])
    m = master(one_node_graph(keyed, inner="k"), title="T" * 500)
    started = await w.tester.submit(SLUG, box_request(m))
    assert started["status"] == "waiting"
    [page] = w.escalations.opened
    assert len(f"[{SLUG}] {page['text']}") + PAGE_RESERVE <= MAX_TEXT
    name = w.registry.get(keyed).library()["registry_name"]
    assert (f"Inside: k ({name}): Keys: {', '.join(keys)}. "
            "Services: Paid API, $0.50 per call, sites: api.example.com. ") in page["text"]

    many = publish(w, name="many", secrets=[f"K{i:03}_" + "X" * 58 for i in range(70)])
    with pytest.raises(TestError, match="too many keys or ports to show on one page"):
        await w.tester.submit(SLUG, box_request(master(one_node_graph(many))))


async def test_a_draft_inner_node_runs_in_the_box_test(w):
    twice = tt.spec(name="twice", title="Twice", code="y = inputs['x'] * 2")
    m = master(one_node_graph("draft:twice"), drafts={"twice": twice.model_dump()})
    started = await w.tester.submit(SLUG, box_request(m))
    assert started["status"] == "running" and w.escalations.opened == []
    row = await tt.done(w, started["id"])
    assert row["status"] == "passed", row["error"]
    assert row["outputs"] == {"out": 6} and row["reached"] == []
    with pytest.raises(KeyError):
        w.registry.get("draft:twice")  # the run's own type, never registered

    # The hash covers the drafts: a changed draft is another master.
    changed = master(one_node_graph("draft:twice"), drafts={"twice": tt.spec(code="y = 0").model_dump()})
    assert spec_hash(changed) != spec_hash(m) and row["spec_hash"] == spec_hash(m)

    keyed = master(one_node_graph("draft:twice"),
                   drafts={"twice": tt.spec(title="Keyed twice", secrets=["TOKEN"]).model_dump()})
    assert w.tester.approval_needed_box(keyed, reads=()) == {
        "nodes": {"dbl": {"keys": ["TOKEN"], "services": []}}, "storage": []}
    waiting = await w.tester.submit(SLUG, box_request(keyed))
    assert waiting["status"] == "waiting"
    assert "Inside: dbl (Keyed twice): Keys: TOKEN. " in w.escalations.opened[-1]["text"]

    with pytest.raises(TestError, match="dbl: no draft missing"):
        await w.tester.submit(SLUG, box_request(master(one_node_graph("draft:missing"))))


async def test_a_box_with_an_llm_call_inside_is_refused(w):
    inner = {"nodes": [node("ask", "llm_call")], "edges": [], "inputs": [], "outputs": []}
    graph = one_node_graph(publish(w))
    graph["nodes"].append(node("g", "group", config=inner))
    with pytest.raises(TestError) as refused:
        await w.tester.submit(SLUG, box_request(master(graph)))
    assert str(refused.value) == "llm_call cannot be in a tested box: only library nodes, boxes, text, condition, guard and agent_step"
    assert await w.store.test_list(SLUG) == [] and w.escalations.opened == []


async def test_storage_inputs_of_a_box_follow_test_storage(w, tmp_path):
    scratch = tt._storage(w, tmp_path, [tt._photos(tmp_path)])
    code = ("import os\nf = inputs['frames']\n"
            "y = open(f + '/a.txt').read() if os.path.exists(f + '/a.txt') else open(f + '/out.png', 'wb').write(b'png')")
    saver = publish(w, name="saver", inputs=[{"name": "x", "description": "n"},
                                             {"name": "frames", "type": "storage", "description": "a folder"}],
                    code=code)
    m = master(one_node_graph(saver, inner="sv", inputs=(("n", "x"), ("media", "frames"))))

    # Unnamed: scratch, at once, and what the node wrote is listed by the box's input.
    started = await w.tester.submit(SLUG, box_request(m, expected={"out": {"equals": 3}}))
    assert started["status"] == "running" and w.escalations.opened == []
    row = await tt.done(w, started["id"])
    assert row["status"] == "passed", row["error"]
    assert row["written"] == {"media": [{"name": "out.png", "size": 3}]}
    assert list(scratch.iterdir()) == []

    # Named: a real folder, read-only, after the owner approves.
    req = box_request(m, expected={"out": {"equals": "hello"}}, storage={"media": "s1"})
    assert w.tester.approval_needed_box(m, reads=w.tester._check_box_storage(SLUG, m, req)) == {
        "nodes": {}, "storage": [{"port": "media", "storage_id": "s1", "title": "Photos", "kind": "folder"}]}
    started = await w.tester.submit(SLUG, req)
    assert started["status"] == "waiting"
    [page] = w.escalations.opened
    assert "Reads your files: media ← Photos (a folder you chose), read-only. " in page["text"]
    assert w.tester.storage_reads(SLUG, req.model_dump(mode="json", by_alias=True, exclude_unset=True)) == [
        {"port": "media", "storage_id": "s1", "title": "Photos", "kind": "folder"}]
    assert await w.tester.decide(started["id"], True, "telegram") is True
    row = await tt.done(w, started["id"])
    assert row["status"] == "passed", row["error"]
    assert row["written"] == {}

    with pytest.raises(TestError, match="Boxy has no Storage port n"):
        await w.tester.submit(SLUG, box_request(m, storage={"n": "s1"}))


async def test_a_nested_group_inside_a_tested_box_runs(w):
    from app.nodes.builtin import register_builtin

    register_builtin(w.registry)
    probe = publish(w)
    inner = one_node_graph(probe, inputs=(("x", "x"),), outputs=(("y", "y"),))
    graph = {
        "nodes": [node("g", "group", title="Inner", config=inner), node("t", "text", config={"text": "unused"})],
        "edges": [],
        "inputs": [{"name": "n", "targets": [["g", "x"]]}],
        "outputs": [{"name": "out", "node": "g", "port": "y"}, {"name": "note", "node": "t", "port": "text"}],
    }
    started = await w.tester.submit(SLUG, box_request(master(graph), expected={
        "out": {"equals": 6}, "note": {"equals": "unused"}}))
    row = await tt.done(w, started["id"])
    assert row["status"] == "passed", row["error"]
    assert row["outputs"] == {"out": 6, "note": "unused"}
    run = await w.store.get_run(row["run_id"])
    assert sorted(n["id"] for n in run.workflow_snapshot["nodes"]) == [f"{NODE_ID}.g.dbl", f"{NODE_ID}.t"]


async def test_one_draft_at_two_paths_reports_every_site_it_reached(w, monkeypatch):
    import app.library.node as node_mod

    async def fake_run_python(code, inputs, outputs, timeout_s, **kw):
        kw["on_reach"]([{"host": f"h{inputs['x']}.example.com", "connections": 1}])
        return {"y": inputs["x"] * 2}

    monkeypatch.setattr(node_mod, "run_python", fake_run_python)
    fetch = tt.spec(name="fetch", title="Fetch", network=True, services=["free-api"])
    graph = {
        "nodes": [node("a", "draft:fetch"), node("b", "draft:fetch")],
        "edges": [],
        "inputs": [{"name": "n", "targets": [["a", "x"]]}, {"name": "m", "targets": [["b", "x"]]}],
        "outputs": [{"name": "out", "node": "a", "port": "y"}, {"name": "other", "node": "b", "port": "y"}],
    }
    m = master(graph, drafts={"fetch": fetch.model_dump()})
    started = await w.tester.submit(SLUG, box_request(m, inputs={"n": 1, "m": 2}, sites=["h1.example.com"],
                                                      expected={"out": {"equals": 2}, "other": {"equals": 4}}))
    row = await tt.done(w, started["id"])
    assert sorted(r["host"] for r in row["reached"]) == ["h1.example.com", "h2.example.com"]
    assert row["status"] == "failed"
    out, other, sites = row["checks"]
    assert out["ok"] and other["ok"]
    assert sites["ok"] is False and sites["actual"] == ["h2.example.com"]


async def test_a_keyed_node_in_a_published_master_inside_a_draft_box_waits_and_runs_on_its_test_side(
        w, tmp_path, monkeypatch):
    tt._local(w, tmp_path, "  redis: {address: '127.0.0.1:6379', key: REDIS_KEY, test_key: REDIS_TEST, "
                           "tests: key}\n")
    w.secrets.set("TOKEN", "tok-123456")
    w.secrets.set("REDIS_KEY", "run-secret")
    w.secrets.set("REDIS_TEST", "test-secret")
    calls = tt._capture(monkeypatch, out={"y": 6})
    keyed = publish(w, name="keyed", secrets=["TOKEN"], services=["redis"])
    outer = MasterSpec.model_validate({"name": "outer", "title": "Outer", "description": "d",
                                       "graph": one_node_graph(keyed, inner="k", inputs=(("x", "x"),),
                                                               outputs=(("y", "y"),))})
    version = w.library.add(outer, proposal=None, proposed_by="o", proposed_at=1.0, approved_by="o")
    w.registry.register_library(MasterNodeType(version, w.registry))
    m = master(one_node_graph(version.type_key, inner="inner", inputs=(("n", "x"),), outputs=(("out", "y"),)))

    started = await w.tester.submit(SLUG, box_request(m))
    assert started["status"] == "waiting"
    [page] = w.escalations.opened
    name = w.registry.get(keyed).library()["registry_name"]
    assert f"Inside: inner.k ({name}): Keys: TOKEN. " in page["text"]
    assert await w.tester.decide(started["id"], True, "canvas") is True
    row = await tt.done(w, started["id"])
    assert row["status"] == "passed", row["error"]
    [kw] = calls
    assert kw["local"]["redis"]["key"] == "test-secret"  # the test key, not the run key
    assert kw["secrets"]["TOKEN"] == "tok-123456"


async def test_a_library_type_that_is_neither_node_nor_master_is_refused(w):
    from app.nodes.base import NodeType

    class Odd(NodeType):
        name = "lib:odd@1"
        title = "Odd"
        description = "d"

    w.registry.register_library(Odd())
    with pytest.raises(TestError, match="lib:odd@1 is not a library node or master node"):
        await w.tester.submit(SLUG, box_request(master(one_node_graph("lib:odd@1"))))
