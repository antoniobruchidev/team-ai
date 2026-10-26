import os

from app.engine.graph import Workflow
from app.store.workflows import WorkflowStore


def test_create_seeds_goal_node(tmp_path):
    store = WorkflowStore(tmp_path)
    wf = store.create("My Flow")
    assert wf.slug == "my-flow"
    assert [n.id for n in wf.nodes] == ["goal", "operator"]
    n = wf.nodes[0]
    assert (n.id, n.type, n.title) == ("goal", "goal", "Goal")
    assert (n.position.x, n.position.y) == (40, 40)
    assert (tmp_path / "my-flow.json").exists()


def test_save_load_roundtrip(tmp_path):
    store = WorkflowStore(tmp_path)
    wf = store.create("A")
    wf2 = wf.model_copy(update={"name": "Renamed"})
    store.save(wf2)
    assert store.load("a") == wf2
    assert isinstance(store.load("a"), Workflow)


def test_list_sorted_by_updated(tmp_path):
    store = WorkflowStore(tmp_path)
    store.create("old")
    store.create("new")
    os.utime(tmp_path / "old.json", (1000, 1000))
    os.utime(tmp_path / "new.json", (2000, 2000))
    assert [w["slug"] for w in store.list()] == ["new", "old"]
    assert set(store.list()[0]) == {"slug", "name", "updated_at"}


def test_create_includes_operator_node(tmp_path):
    wf = WorkflowStore(tmp_path).create("Op")
    ops = [n for n in wf.nodes if n.type == "operator"]
    assert len(ops) == 1
    assert (ops[0].id, ops[0].title) == ("operator", "Operator")
    assert (ops[0].position.x, ops[0].position.y) == (40, 140)


def test_load_inserts_operator_when_missing(tmp_path):
    store = WorkflowStore(tmp_path)
    wf = store.create("Old")
    wf = wf.model_copy(update={"nodes": [n for n in wf.nodes if n.type != "operator"]})
    store.save(wf)
    loaded = store.load("old")
    assert [n.id for n in loaded.nodes if n.type == "operator"] == ["operator"]


def test_load_keeps_existing_operator(tmp_path):
    store = WorkflowStore(tmp_path)
    store.create("Keep")
    loaded = store.load("keep")
    assert sum(1 for n in loaded.nodes if n.type == "operator") == 1
