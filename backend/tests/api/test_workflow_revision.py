import json

from runs_helpers import save


def test_put_increments_revision_and_stale_put_gets_409(client):
    wf = save(client, "flow", [], [])  # revision 0 after create, 1 after this PUT
    assert wf["revision"] == 1
    stale = dict(wf, revision=0)
    r = client.put("/api/workflows/flow", json=stale)
    assert r.status_code == 409
    assert r.json()["detail"]["revision"] == 1
    assert r.json()["detail"]["workflow"]["revision"] == 1


def test_loaded_legacy_file_without_revision_reads_zero(client):
    doc = {"version": 1, "name": "Old", "slug": "old", "nodes": [], "edges": []}
    (client.app.state.workflow_store.dir / "old.json").write_text(json.dumps(doc))
    assert client.get("/api/workflows/old").json()["workflow"]["revision"] == 0
