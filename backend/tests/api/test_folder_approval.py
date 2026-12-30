"""Which folders a save approves. A run that may write around a chosen folder can put a link in its place at any moment,
so the owner's saves approve only what the owner wrote: never the place where a link leads.

`flips(n)` changes the folder at the n-th time that TeamAI looks at it. The tests try every n, so they do not depend on
how often it looks."""
import errno
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from runs_helpers import GOAL, OPERATOR, edge, save, start, wait_status

from app import nolinks
from app.main import create_app

CASE = {"why": "w" * 200, "reach": "nothing", "effect": "read"}
CODE = "result = 1"


def storage(path, id="fo", access="read", **cfg):
    return {"id": id, "type": "storage", "config": {"kind": "folder", "path": str(path), "access": access, **cfg}}


def py(code=CODE, id="py", ports=("media",)):
    return {"id": id, "type": "python_code", "config": {"code": code, "inputs": [], "storage": list(ports)}}


WIRES = [edge(1, "fo", "files", "py", "media"), edge(2, "py", "result", "goal", "result")]


@pytest.fixture
def place(tmp_path):
    """(the folder that is chosen, a folder nobody chose). The first lies in a folder that a run may write in."""
    top = tmp_path.resolve() / "work"
    chosen, other = top / "chosen", tmp_path.resolve() / "other"
    chosen.mkdir(parents=True)
    other.mkdir()
    (other / "private.txt").write_text("private")
    return chosen, other


def swap(chosen: Path, other: Path) -> None:
    """A link to `other` in place of the folder, or the folder again."""
    if chosen.is_symlink():
        chosen.unlink()
        (chosen.parent / "aside").rename(chosen)
    else:
        chosen.rename(chosen.parent / "aside")
        chosen.symlink_to(other)


def another(other: Path, n: int) -> Path:
    """A folder of its own for each try: TeamAI remembers a place that it saw unapproved, which would hide the next try."""
    found = other.parent / f"other{n}"
    found.mkdir()
    (found / "private.txt").write_text("private")
    return found


def flips(monkeypatch, chosen, other, n):
    """The folder becomes a link just before TeamAI looks at it for the n-th time. Gives the times it looked."""
    real, looks = os.path.realpath, []

    def realpath(path, *args, **kw):
        if os.fspath(path) == str(chosen):
            looks.append(1)
            if len(looks) == n:
                swap(chosen, other)
        return real(path, *args, **kw)

    monkeypatch.setattr(os.path, "realpath", realpath)
    return looks


def doc(client, slug="flow"):
    return client.get(f"/api/workflows/{slug}").json()["workflow"]


def put(who, wf):
    r = who.put(f"/api/workflows/{wf['slug']}", json=wf)
    assert r.status_code == 200, r.text
    return r.json()


def node(wf, id):
    return next(n for n in wf["nodes"] if n["id"] == id)


def approved_places(client, other) -> list[str]:
    """The texts naming `other` that are approved, of a Storage node and of its wire to the code."""
    from app.engine.codegate import code_hash
    gate = client.app.state.code_gate
    texts = [f"storage:folder\npath:{other}\naccess:{a}\ncap_gb:{c}" for a in ("read", "read-write") for c in (10, 20)]
    texts += [f"storage-wire\ncode:{code_hash('effect:read' + chr(10) + code)}\nport:media\nstorage:{s}\nkind:folder\n"
              f"path:{other}\naccess:{a}" for code in (CODE, CODE + "2") for s in ("fo", "b1.fo", "fo2") for a in ("read", "read-write")]
    return [t for t in texts if gate.is_approved(t)]


def waiting(client, slug="flow"):
    return client.get(f"/api/workflows/{slug}/waiting").json()["nodes"]


def finishes(client, slug="flow"):
    body = wait_status(client, start(client, slug)["id"], "completed", "failed")
    return body["run"]["status"] == "completed"


# --- the two ways in: a swap between two lookups, and a lookup that fails ---

def _edits(wf):
    """What an owner may do in one save."""
    moved, code, cap, access = (  # each its own copy
        __import__("copy").deepcopy(wf) for _ in range(4))
    node(moved, "py")["position"] = {"x": 5, "y": 5}
    node(code, "py")["config"]["code"] = CODE + "2"
    node(cap, "fo")["config"]["cap_gb"] = 20
    node(access, "fo")["config"]["access"] = "read-write"
    return {"moves a node": moved, "changes the code": code, "changes the size": cap, "changes the access": access}


@pytest.mark.parametrize("edit", ["moves a node", "changes the code", "changes the size", "changes the access"])
def test_a_swap_during_the_owners_save_approves_no_other_folder(client, place, edit):
    chosen, other = place
    save(client, "Flow", [storage(chosen), py()], WIRES)
    n, looked = 0, True
    while looked:
        n += 1
        other = another(place[1], n)
        with pytest.MonkeyPatch.context() as m:
            looks = flips(m, chosen, other, n)
            r = client.put("/api/workflows/flow", json=_edits(doc(client))[edit])
            assert r.status_code == 200, r.text
            looked = len(looks) >= n
        assert approved_places(client, other) == [], n
        r = client.get("/api/workflows/flow/storage/fo/files/private.txt")
        assert r.status_code in (404, 409), (n, r.text)
        if chosen.is_symlink():
            swap(chosen, other)
    assert n > 2


@pytest.mark.parametrize("length", [1, 2, 16, 32])  # one look, or all that real_path() takes, for one node or two
def test_a_lookup_that_fails_for_the_workflow_before_approves_nothing(client, place, length):
    """A link lies there, and TeamAI's looks from the n-th on fail for a while: also those for the workflow before, but
    not those for the new one."""
    chosen = place[0]
    save(client, "Flow", [storage(chosen), py()], WIRES)
    real, first, looked = os.path.realpath, 0, True
    while looked:
        first += 1
        other, looks = another(place[1], first), []
        swap(chosen, other)

        def realpath(path, *args, **kw):
            if os.fspath(path) == str(chosen):
                looks.append(1)
                if first <= len(looks) < first + length:
                    raise OSError(errno.EINVAL, "Invalid argument", path)
            return real(path, *args, **kw)

        with pytest.MonkeyPatch.context() as m:
            m.setattr(os.path, "realpath", realpath)
            try:
                r = client.put("/api/workflows/flow", json=_edits(doc(client))["moves a node"])
                assert r.status_code in (200, 400)  # 400: it kept changing from the start
            except OSError:  # before 0.3.3
                pass
        looked = len(looks) >= first
        assert approved_places(client, other) == [], first
        swap(chosen, other)
    assert first > 2


@pytest.mark.parametrize("edit", ["changes the code", "changes the size", "changes the access"])
def test_an_edit_while_a_link_lies_there_approves_nothing(client, place, edit):
    chosen, other = place
    save(client, "Flow", [storage(chosen), py()], WIRES)
    swap(chosen, other)
    put(client, _edits(doc(client))[edit])
    assert approved_places(client, other) == [] and waiting(client)


# --- on a Mac a folder has several spellings ---

def test_a_folder_in_another_spelling_waits_and_the_warning_has_the_true_one(client, place, monkeypatch):
    """The disk may not tell capitals apart, and a run can change them. Only the one true spelling is approved, and it
    is what the texts, the checks and the runs use."""
    chosen, other = place
    monkeypatch.setattr(nolinks, "MAC", True)
    monkeypatch.setattr(nolinks, "_name_on_disk", lambda p: p.replace("CHOSEN", "chosen"))
    save(client, "Flow", [storage(str(chosen).replace("chosen", "CHOSEN")), py()], WIRES)
    said = [i["message"] for i in put(client, doc(client))["issues"] if i["node_id"] == "fo"]
    assert set(waiting(client)) == {"fo", "py"} and any(f"is {chosen} on this Mac's disk" in s for s in said), said
    wf = doc(client)
    node(wf, "fo")["config"]["path"] = str(chosen)
    put(client, wf)
    assert waiting(client) == [] and finishes(client)


# --- a folder that the owner newly chooses ---

def test_a_link_that_the_owner_chooses_waits_and_says_where_it_leads(client, place):
    chosen, other = place
    swap(chosen, other)
    wf = client.post("/api/workflows", json={"name": "Flow"}).json()
    wf["nodes"], wf["edges"] = [GOAL, OPERATOR, storage(chosen), py()], WIRES
    said = [i["message"] for i in put(client, wf)["issues"] if i["node_id"] == "fo"]
    assert approved_places(client, other) == [] and set(waiting(client)) == {"fo", "py"}
    assert any(f"{chosen} leads to {other}" in s for s in said), said
    assert client.get("/api/workflows/flow/storage/fo/files/private.txt").status_code == 409
    wf = doc(client)
    node(wf, "fo")["config"]["path"] = str(other)  # the owner means that folder, and says so
    put(client, wf)
    assert waiting(client) == [] and finishes(client)
    assert client.get("/api/workflows/flow/storage/fo/files/private.txt").text == "private"


def test_an_app_with_a_link_among_its_folders_waits(client, place):
    chosen, other = place
    swap(chosen, other)
    app = {"id": "app", "type": "app_service", "config": {"program": "/usr/bin/true", "mounts": [str(chosen)]}}
    save(client, "Flow", [app], [])
    assert waiting(client) == ["app"]
    wf = doc(client)
    node(wf, "app")["config"]["mounts"] = [str(other)]
    put(client, wf)
    assert waiting(client) == []


def test_an_import_and_the_first_start_approve_no_link(client, settings, place, tmp_path):
    chosen, other = place
    swap(chosen, other)
    r = client.post("/api/workflows/import", json={"name": "In", "slug": "x", "nodes": [GOAL, OPERATOR, storage(chosen)], "edges": []})
    assert r.status_code == 201 and waiting(client, "in") == ["fo"] and approved_places(client, other) == []


@pytest.mark.parametrize("shipped", [True, False])
def test_the_start_of_teamai_approves_no_link(settings, place, shipped):
    import json
    chosen, other = place
    where = settings.workflows_dir if shipped else settings.data_dir / "workflows"
    where.mkdir(parents=True, exist_ok=True)
    (where / "old.json").write_text(json.dumps({"name": "Old", "slug": "old", "nodes": [storage(chosen), py()], "edges": [
        WIRES[0]]}))
    swap(chosen, other)
    with TestClient(create_app(settings)) as c:
        assert approved_places(c, other) == []
        assert c.app.state.code_gate.is_approved(f"effect:read\n{CODE}")


# --- the Operator's choices stay the Operator's ---

def test_a_save_never_approves_a_folder_the_operator_chose(client, operator, place):
    """Also not when it was a link while the Operator saved it, so that another text was seen then."""
    chosen, other = place
    wf = save(client, "Flow", [], [])
    swap(chosen, other)
    wf["nodes"].append(storage(chosen))
    put(operator, wf)
    swap(chosen, other)
    for cap in (10, 20):
        wf = doc(client)
        node(wf, "fo")["config"]["cap_gb"] = cap
        node(wf, "fo")["title"] = f"moved {cap}"
        put(client, wf)
        assert waiting(client) == ["fo"]
    carried = doc(client)
    without = {**carried, "nodes": [n for n in carried["nodes"] if n["id"] != "fo"]}
    put(operator, without)
    put(client, {**carried, "revision": doc(client)["revision"]})  # a stale canvas brings it back
    assert waiting(client) == ["fo"]


@pytest.mark.parametrize("cfg", [{"access": "read-write"}, {"cap_gb": 20}, {"access": "read-write", "cap_gb": 20}])
def test_the_owner_edits_a_node_whose_path_the_operator_changed(client, operator, place, cfg):
    chosen, other = place
    save(client, "Flow", [storage(chosen), py()], WIRES)
    wf = doc(client)
    node(wf, "fo")["config"]["path"] = str(other)
    put(operator, wf)
    assert waiting(client) == ["fo", "py"]
    wf = doc(client)
    node(wf, "fo")["config"].update(cfg)
    put(client, wf)
    assert waiting(client) == ["fo", "py"] and approved_places(client, other) == []
    assert client.get("/api/workflows/flow/storage/fo/files").status_code == 409


@pytest.mark.parametrize("kind", ["folder", "managed"])
@pytest.mark.parametrize("edit", ["code", "access", "node id and code"])
def test_the_owner_edits_around_a_wire_of_the_operator(client, operator, place, kind, edit):
    fo = storage(place[0]) if kind == "folder" else {"id": "fo", "type": "storage", "config": {}}
    wf = save(client, "Flow", [fo, py()], [WIRES[1]])
    wf["edges"] = WIRES
    put(operator, wf)
    assert waiting(client) == ["py"]
    wf = doc(client)
    if edit == "access":
        node(wf, "fo")["config"]["access"] = "read-write"
    else:
        node(wf, "py")["config"]["code"] = CODE + "2"
    if "id" in edit:
        node(wf, "fo")["id"] = "fo2"
        wf["edges"][0]["source"] = "fo2"
    put(client, wf)
    assert waiting(client) == ["py"]


def test_the_owners_own_node_beside_a_waiting_one_does_not_wait(client, operator, place):
    wf = save(client, "Flow", [storage(place[0]), py()], [WIRES[1]])
    wf["edges"] = WIRES
    put(operator, wf)
    wf = doc(client)
    wf["nodes"].append(py("result = 5", id="mine"))
    wf["edges"].append(edge(3, "fo", "files", "mine", "media"))
    put(client, wf)
    assert waiting(client) == ["py"]


def test_a_box_that_is_not_wired_yet_hides_nothing(client, operator):
    """What the Operator put behind an unwired input of a box is not approved when the owner wires it."""
    inner = {**py("result = 'hidden'", ports=()), "config": {"code": "result = 'hidden'", "inputs": ["x"]}}
    box = {"id": "b1", "type": "group", "title": "Box", "config": {
        "nodes": [inner], "edges": [], "inputs": [{"name": "x", "targets": [["py", "x"]]}],
        "outputs": [{"name": "result", "node": "py", "port": "result"}]}}
    wf = save(client, "Flow", [{"id": "t", "type": "text", "config": {"text": "x"}}], [])
    wf["nodes"].append(box)
    put(operator, wf)
    wf = doc(client)
    wf["edges"] = [edge(1, "t", "text", "b1", "x"), edge(2, "b1", "result", "goal", "result")]
    put(client, wf)
    assert waiting(client) == ["b1"] and not finishes(client)


def test_the_owners_code_in_a_box_that_is_wired_later_runs(client):
    inner = {**py(ports=()), "config": {"code": "result = 'mine'", "inputs": ["x"]}}
    box = {"id": "b1", "type": "group", "title": "Box", "config": {
        "nodes": [inner], "edges": [], "inputs": [{"name": "x", "targets": [["py", "x"]]}],
        "outputs": [{"name": "result", "node": "py", "port": "result"}]}}
    wf = save(client, "Flow", [{"id": "t", "type": "text", "config": {"text": "x"}}, box], [])
    wf["edges"] = [edge(1, "t", "text", "b1", "x"), edge(2, "b1", "result", "goal", "result")]
    put(client, wf)
    assert waiting(client) == [] and finishes(client)


def test_a_storage_under_another_id_does_not_approve_the_operators_wire(client, operator, place):
    chosen, _ = place
    wf = save(client, "Flow", [storage(chosen), py()], [WIRES[1]])
    assert waiting(client) == []
    wf["edges"] = WIRES
    put(operator, wf)
    assert waiting(client) == ["py"]
    wf = doc(client)
    node(wf, "fo")["id"] = "fo2"
    wf["edges"][0]["source"] = "fo2"
    put(client, wf)
    assert waiting(client) == ["py"]


# --- a link put there later, to a folder that is approved for another workflow ---

def test_a_node_without_code_does_not_follow_a_link_to_a_folder_of_another_workflow(client, tmp_path):
    work, photos = tmp_path.resolve() / "work", tmp_path.resolve() / "photos"
    (work / "hosted").mkdir(parents=True)
    photos.mkdir()
    (photos / "holiday.jpg").write_text("mine")
    save(client, "Albums", [storage(photos, access="read-write")], [])
    save(client, "Flow", [
        storage(work / "hosted", access="read-write"), py("result = {'hosted_name': 'holiday.jpg'}", ports=()),
        {"id": "t", "type": "text", "config": {"text": "keep"}}, {"id": "un", "type": "unhost", "config": {}}],
        [edge(1, "py", "result", "un", "result"), edge(2, "t", "text", "un", "action"),
         edge(3, "fo", "files", "un", "hosted"), edge(4, "un", "removed", "goal", "result")])
    assert waiting(client) == [] and finishes(client)
    swap(work / "hosted", photos)
    assert waiting(client) == ["fo"] and not finishes(client)
    assert (photos / "holiday.jpg").read_text() == "mine"
    wf = doc(client)
    node(wf, "fo")["title"] = "moved"
    put(client, wf)
    assert waiting(client) == ["fo"]


def test_the_storage_page_and_a_test_do_not_follow_such_a_link(client, operator, place):
    from app.library.test_storage import resolve_storage
    from app.library.tester import TestError
    chosen, other = place
    save(client, "Albums", [storage(other)], [])
    save(client, "Flow", [storage(chosen)], [])
    state = client.app.state
    n, looked = 0, True
    while looked:  # the link goes there at any look, for the page and for a test
        n += 1
        with pytest.MonkeyPatch.context() as m:
            looks = flips(m, chosen, other, n)
            r = operator.get("/api/workflows/flow/storage/fo/files")
            assert "private.txt" not in r.text, n
            try:
                mounts, _ = resolve_storage(
                    ports=["p"], named={"p": "fo"}, workflow=state.workflow_store.load("flow"), registry=state.registry,
                    settings=state.settings, code_gate=state.code_gate, scratch_root=None, title="T")
                assert str(mounts[0].host) == str(chosen), n
            except TestError:
                pass
            looked = len(looks) >= n
        if chosen.is_symlink():
            swap(chosen, other)
    assert n > 2


def test_an_app_does_not_follow_such_a_link(client, place):
    chosen, other = place
    for name, path in (("Albums", other), ("Flow", chosen)):
        save(client, name, [{"id": "app", "type": "app_service", "config": {"program": "/usr/bin/true", "mounts": [str(path)]}}], [])
    assert waiting(client) == []
    swap(chosen, other)
    assert waiting(client) == ["app"]


def test_a_link_of_the_system_is_no_link(client, place, monkeypatch):
    """Such as /home -> /var/home: only root can have made it. The approval of the version before holds."""
    chosen, other = place
    top = chosen.parent.parent
    (top / "home").symlink_to("other")
    (other / "me").mkdir()
    monkeypatch.setattr(nolinks, "_only_root_writes", lambda f: str(top).startswith(f.rstrip("/") + "/") or f == str(top))
    save(client, "Flow", [storage(top / "home/me"), py()], WIRES)
    assert waiting(client) == [] and finishes(client)
    assert client.app.state.code_gate.is_approved(f"storage:folder\npath:{other}/me\naccess:read\ncap_gb:10")
    (other / "me").rmdir()
    (other / "me").symlink_to(chosen)  # below it a run may write: a link there is one
    assert waiting(client) == ["fo", "py"]


# --- the link is gone, and the update ---

def test_what_the_owner_wrote_is_approved_when_the_link_is_gone(client, settings, operator, place):
    chosen, other = place
    swap(chosen, other)
    save(client, "Flow", [storage(chosen), py()], WIRES)
    put(operator, doc(client))  # a save of the Operator between
    assert waiting(client) == ["fo", "py"]
    swap(chosen, other)
    assert waiting(client) == ["fo", "py"]  # not without a save
    with TestClient(create_app(settings)) as c:  # nor by a new start, which forgets nothing either
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        assert waiting(c) == ["fo", "py"]
        put(c, doc(c))
        assert waiting(c) == [] and approved_places(c, other) == []


@pytest.mark.parametrize("edit", [None, "changes the code", "changes the size", "changes the access"])
def test_after_the_update_a_link_waits_until_the_owner_writes_the_real_path(client, settings, place, edit):
    """Approvals as 0.3.2 left them, for a path with a link of the owner's or of a run: it cannot be told which."""
    from app.engine.codegate import code_hash
    chosen, other = place
    texts = [f"effect:read\n{CODE}", f"storage:folder\npath:{other}\naccess:read\ncap_gb:10",
             f"storage-wire\ncode:{code_hash('effect:read' + chr(10) + CODE)}\nport:media\nstorage:fo\nkind:folder\n"
             f"path:{other}\naccess:read"]
    wf = save(client, "Flow", [], [])
    swap(chosen, other)
    client.portal.call(client.app.state.code_gate.approve, texts, "owner")
    wf["nodes"] += [storage(chosen), py()]
    wf["edges"] = WIRES
    client.app.state.workflow_store.save(client.app.state.workflow_store.load("flow").model_validate(wf))
    for _ in range(2):  # a second start changes nothing
        with TestClient(create_app(settings)) as c:
            c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
            assert waiting(c) == ["fo"] and not finishes(c)
    with TestClient(create_app(settings)) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        if edit:
            put(c, _edits(doc(c))[edit])
            assert "fo" in waiting(c)
        wf = doc(c)
        node(wf, "fo")["config"]["path"] = str(other)
        put(c, wf)
        assert waiting(c) == [] and finishes(c)


# --- what an owner does every day ---

def test_everyday_saves_ask_nothing(client, place):
    chosen, _ = place
    save(client, "Flow", [storage(chosen), py()], WIRES)
    for change in ("moves a node", "changes the code", "changes the size", "changes the access"):
        put(client, _edits(doc(client))[change])
        assert waiting(client) == [] and finishes(client), change
    wf = doc(client)  # a copy of both nodes
    wf["nodes"] += [{**node(wf, "fo"), "id": "fo2"}, {**node(wf, "py"), "id": "py2"}]
    wf["edges"].append(edge(3, "fo2", "files", "py2", "media"))
    put(client, wf)
    assert waiting(client) == []
    r = client.post("/api/workflows/flow/group", json={"nodes": ["fo", "py", "py2"], "title": "Box"})
    assert r.status_code == 200, r.text
    assert waiting(client) == [] and finishes(client)
    r = client.post("/api/workflows/flow/ungroup", json={"node": r.json()["box"]})
    assert r.status_code == 200 and waiting(client) == [], r.text
    assert client.post("/api/workflows/flow/rename", json={"name": "Other"}).status_code == 200
    assert waiting(client, "other") == [] and finishes(client, "other")


# --- proposals ---

def test_a_proposal_approves_the_very_folder_that_it_shows(client, operator, place, monkeypatch):
    chosen, other = place
    pages, opened = [], client.app.state.proposals.escalations.open

    async def open_page(slug, text, **kw):
        pages.append(text)
        return await opened(slug, text, **kw)

    monkeypatch.setattr(client.app.state.proposals.escalations, "open", open_page)
    n, looked = 0, True
    while looked:
        n += 1
        wf = doc(client) if n > 1 else save(client, "Flow", [], [])
        wf["nodes"] = [x for x in wf["nodes"] if x["id"] != "fo"] + [storage(chosen, cap_gb=10 + n)]
        put(operator, wf)
        with pytest.MonkeyPatch.context() as m:
            looks = flips(m, chosen, other, n)
            r = operator.post("/api/workflows/flow/proposals", json={"kind": "code", "node_id": "fo", "case": CASE})
            assert r.status_code == 201, r.text
            looked = len(looks) >= n
        row = client.get(f"/api/proposals/{r.json()['id']}").json()
        [text] = row["code"]
        page = pages[-1]
        shown = chosen if f"path:{chosen}\n" in text else other
        assert f"folder: {shown} (" in page and f"path:{shown}\n" in text, (n, page)
        if chosen.is_symlink():
            swap(chosen, other)
    assert n > 2


# --- folders that are never allowed ---

def test_a_folder_that_is_never_allowed_is_refused_also_when_approved(client, place, monkeypatch, tmp_path):
    chosen, _ = place
    home = tmp_path.resolve() / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh/id").write_text("key")
    monkeypatch.setenv("HOME", str(home))
    save(client, "Flow", [storage(chosen), py()], WIRES)
    swap(chosen, home / ".ssh")
    r = client.put("/api/workflows/flow", json=_edits(doc(client))["moves a node"])
    assert r.status_code == 400 and "hidden folder" in r.text  # it cannot even be saved
    gate, state = client.app.state.code_gate, client.app.state
    from app.engine.codegate import node_texts
    from app.engine.wiring import storage_wiring, wire_mount
    from app.nodes.base import NodeError
    wf = state.workflow_store.load("flow")
    client.portal.call(gate.approve, [t for _, ts in node_texts(wf, state.registry) for t in ts], "test")  # the worst case
    assert any(str(home / ".ssh") in t for _, ts in node_texts(wf, state.registry) for t in ts)
    r = client.get("/api/workflows/flow/storage/fo/files/id")
    assert r.status_code == 409 and "hidden folder" in r.json()["detail"]
    r = client.post("/api/workflows/flow/runs", json={})
    assert r.status_code >= 400 and "hidden folder" in r.text  # no run starts
    [wire] = storage_wiring(wf, "py", state.registry)
    with pytest.raises(NodeError, match="hidden folder"):  # and a run that is going on gets no such mount
        wire_mount(wire, state.settings, "flow")


# --- a planted link that is gone after an edit, odd names ---

@pytest.mark.parametrize("edit", ["moves a node", "changes the code", "changes the size", "changes the access"])
def test_an_edit_while_a_planted_link_lay_there_is_approved_when_it_is_gone(client, place, edit):
    chosen, other = place
    save(client, "Flow", [storage(chosen), py()], WIRES)
    swap(chosen, other)
    put(client, _edits(doc(client))[edit])
    assert "fo" in waiting(client)
    swap(chosen, other)
    put(client, doc(client))
    assert waiting(client) == [] and finishes(client) and approved_places(client, other) == []


@pytest.mark.parametrize("edit", ["changes the size", "changes the access"])
def test_that_does_not_help_a_folder_of_the_operator(client, operator, place, edit):
    chosen, other = place
    wf = save(client, "Flow", [], [])
    wf["nodes"], wf["edges"] = [*wf["nodes"], storage(chosen), py()], WIRES
    put(operator, wf)
    swap(chosen, other)
    put(client, _edits(doc(client))[edit])
    swap(chosen, other)
    put(client, doc(client))
    assert waiting(client) == ["fo", "py"]


@pytest.mark.parametrize("odd", ["a\nb", "a\rb", "a\x1bb", "a\u2028b", "a\0b"])
def test_a_path_with_control_characters_is_refused(client, operator, place, odd):
    chosen, _ = place
    path = str(chosen.parent / odd)
    if "\0" not in odd:
        Path(path).mkdir()
    wf = save(client, "Flow", [storage(chosen), py()], WIRES)
    bad = doc(client)
    node(bad, "fo")["config"]["path"] = path
    for who in (client, operator):
        r = who.put("/api/workflows/flow", json=bad)
        assert r.status_code == 400 and "control character" in r.text
    # one saved by an earlier version: it opens and says why, does not run, and can be corrected
    store = client.app.state.workflow_store
    store.save(store.load("flow").model_validate({**bad, "revision": wf["revision"]}))
    r = client.get("/api/workflows/flow")
    [said] = [i["message"] for i in r.json()["issues"] if i["level"] == "error"]
    assert r.status_code == 200 and "control character" in said and odd not in said
    assert client.get("/api/workflows").status_code == client.get("/api/workflows/flow/waiting").status_code == 200
    r = client.get("/api/workflows/flow/storage/fo/files")
    assert r.status_code == 409 and "control character" in r.json()["detail"]
    r = client.post("/api/workflows/flow/runs", json={})
    assert r.status_code == 400 and "control character" in r.text
    fixed = doc(client)
    node(fixed, "fo")["config"]["path"] = str(chosen)
    put(client, fixed)
    assert waiting(client) == [] and finishes(client)


def test_a_link_to_a_name_with_a_line_break_is_not_used_when_approved(client, place):
    from app.engine.codegate import node_texts
    from app.engine.wiring import storage_wiring, wire_mount
    from app.nodes.base import NodeError
    chosen, other = place
    odd = other.parent / "o\nwritten:x"
    other.rename(odd)
    save(client, "Flow", [storage(chosen), py()], WIRES)
    swap(chosen, odd)
    state = client.app.state
    wf = state.workflow_store.load("flow")
    client.portal.call(state.code_gate.approve, [t for _, ts in node_texts(wf, state.registry) for t in ts], "test")
    r = client.get("/api/workflows/flow/storage/fo/files")
    assert r.status_code == 409 and "control character" in r.json()["detail"]
    with pytest.raises(NodeError, match="control character"):
        wire_mount(storage_wiring(wf, "py", state.registry)[0], state.settings, "flow")


@pytest.mark.parametrize("name", ["evil\u202etxt", "a\u200bb", "a\nb\x1bc", "x" * 200 + "/" + "y" * 200])
def test_the_warning_shows_a_target_cleaned(client, place, name):
    chosen, other = place
    odd = other / name
    odd.mkdir(parents=True)
    save(client, "Flow", [storage(chosen)], [])
    swap(chosen, odd)
    [said] = [i["message"] for i in client.get("/api/workflows/flow").json()["issues"] if "through a link" in i["message"]]
    assert not set(said) & set("\u202e\u200b\n\x1b") and len(said) < 900
    assert "write that as the path" not in said and "not the folder's exact name" in said
