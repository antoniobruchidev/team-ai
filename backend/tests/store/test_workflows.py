import os

from app.engine.graph import Workflow
from app.store.workflows import WorkflowStore


def test_create_seeds_goal_node(tmp_path):
    store = WorkflowStore(tmp_path)
    wf = store.create("My Flow")
    assert wf.slug == "my-flow"
    assert len(wf.nodes) == 1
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
