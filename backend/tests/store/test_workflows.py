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
    assert set(store.list()[0]) == {"slug", "name", "updated_at", "source", "has_example"}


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


# --- examples: a read-only folder under the user's own -------------------


def _example(examples, slug, name):
    wf = WorkflowStore(examples).create(name)
    assert wf.slug == slug
    return wf


def test_examples_are_listed_and_loaded(tmp_path):
    _example(tmp_path / "ex", "demo", "Demo")
    store = WorkflowStore(tmp_path / "mine", examples=tmp_path / "ex")
    assert [w["slug"] for w in store.list()] == ["demo"]
    assert store.load("demo").name == "Demo"


def test_saving_an_example_writes_the_users_copy_and_leaves_the_example(tmp_path):
    _example(tmp_path / "ex", "demo", "Demo")
    before = (tmp_path / "ex" / "demo.json").read_text()
    store = WorkflowStore(tmp_path / "mine", examples=tmp_path / "ex")
    store.save(store.load("demo").model_copy(update={"name": "Mine now"}))
    assert (tmp_path / "ex" / "demo.json").read_text() == before
    assert store.load("demo").name == "Mine now"
    assert [(w["slug"], w["name"]) for w in store.list()] == [("demo", "Mine now")]


def test_list_says_which_file_opens_and_whether_an_example_is_behind_it(tmp_path):
    _example(tmp_path / "ex", "demo", "Demo")
    _example(tmp_path / "ex", "shipped", "Shipped")
    store = WorkflowStore(tmp_path / "mine", examples=tmp_path / "ex")
    store.save(store.load("demo"))
    store.create("Own")
    rows = {w["slug"]: (w["source"], w["has_example"]) for w in store.list()}
    assert rows == {"demo": ("user", True), "shipped": ("example", True), "own": ("user", False)}


def test_create_refuses_a_name_an_example_holds(tmp_path):
    _example(tmp_path / "ex", "demo", "Demo")
    store = WorkflowStore(tmp_path / "mine", examples=tmp_path / "ex")
    try:
        store.create("Demo")
    except FileExistsError:
        pass
    else:
        raise AssertionError("expected FileExistsError")


def test_add_takes_a_free_slug_from_the_name(tmp_path):
    _example(tmp_path / "ex", "demo", "Demo")
    store = WorkflowStore(tmp_path / "mine", examples=tmp_path / "ex")
    other = store.create("Other")
    incoming = other.model_copy(update={"name": "Demo", "slug": "whatever", "revision": 7})
    first = store.add(incoming)
    second = store.add(incoming)
    assert (first.slug, first.revision) == ("demo-2", 0)
    assert second.slug == "demo-3"
    assert store.load("demo-2").name == "Demo"


def test_delete_removes_only_the_users_copy(tmp_path):
    _example(tmp_path / "ex", "demo", "Demo")
    store = WorkflowStore(tmp_path / "mine", examples=tmp_path / "ex")
    store.save(store.load("demo").model_copy(update={"name": "Mine"}))
    store.delete("demo")
    assert store.load("demo").name == "Demo"


def test_a_workflow_cannot_be_named_super(tmp_path):
    import pytest

    store = WorkflowStore(tmp_path)
    for name in ("super", "Super!"):
        with pytest.raises(ValueError, match="reserved"):
            store.create(name)
        with pytest.raises(ValueError, match="reserved"):
            store.add(Workflow(name=name, slug="x", nodes=[], edges=[]))
    assert store.list() == []
