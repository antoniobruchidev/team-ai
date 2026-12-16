import base64
import pytest
from runs_helpers import save, start, wait_status

ST = {"id": "st", "type": "storage", "config": {}}
BIG = {"id": "py", "type": "python_code", "config": {"code": "result = 'x' * 5000", "inputs": []}}


def _tv(client, slug):
    token, _ = client.app.state.tv_tokens.issue(slug)
    return token


def _bare(client):
    client.headers.pop("Authorization", None)
    return client


@pytest.fixture
def flow(client):
    save(client, "Flow", [ST], [])
    root = client.app.state.settings.data_dir / "storage" / "flow" / "st"
    root.mkdir(parents=True)
    (root / "a.png").write_bytes(b"hello")  # not a decodable image: its thumb is an icon
    (root / "a.txt").write_bytes(b"notes")
    (root / ".env").write_bytes(b"SECRET=1")
    return "flow"


def _blob(client, name):
    save(client, name, [BIG], [])
    run = start(client, name.lower())
    events = wait_status(client, run["id"], "completed", "failed")["events"]
    ref = next(e for e in events if e["type"] == "node_finished" and e["node_id"] == "py")["payload"]["outputs"]["result"]
    return run["id"], ref["$blob"]


def _handed(client):
    body = {"path": "/home/op/r.md", "content_b64": base64.b64encode(b"# hi").decode()}
    r = client.post("/api/workflows/flow/files", json=body)
    assert r.status_code == 201
    return r.json()["id"]


def test_download_with_only_the_tv_token(client, flow):
    owner = client.get("/api/workflows/flow/storage/st/files/a.png")
    token = _tv(client, "flow")
    r = _bare(client).get("/api/tv/storage/st/files/a.png", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and r.content == owner.content == b"hello"
    assert _bare(client).get(f"/api/tv/storage/st/files/a.png?tv={token}").content == b"hello"


def test_download_refuses_without_or_with_wrong_token(client, flow):
    assert client.get("/api/tv/storage/st/files/a.png").status_code == 401  # owner bearer is not a TV token
    owner = {"Authorization": f"Bearer {client.app.state.tokens.owner_token()}"}
    assert _bare(client).get("/api/tv/storage/st/files/a.png").status_code == 401
    assert client.get("/api/tv/storage/st/files/a.png", headers=owner).status_code == 401
    assert client.get("/api/tv/storage/st/files/a.png?token=" + _tv(client, "flow")).status_code == 401


def test_download_reads_only_the_tokens_workflow(client, flow):
    other = _tv(client, "other")
    assert _bare(client).get(f"/api/tv/storage/st/files/a.png?tv={other}").status_code == 404


def test_thumb_with_tv_token(client, flow):
    owner = client.get("/api/workflows/flow/storage/st/thumbs/a.png")
    token = _tv(client, "flow")
    assert owner.status_code == 200
    r = _bare(client).get(f"/api/tv/storage/st/thumbs/a.png?tv={token}")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content == owner.content
    r = _bare(client).get("/api/tv/storage/st/thumbs/a.png", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    assert _bare(client).get("/api/tv/storage/st/thumbs/a.png").status_code == 401


def test_thumb_refuses_owner_token(client, flow):
    assert client.get("/api/tv/storage/st/thumbs/a.png").status_code == 401


def test_handed_file_with_tv_token(client, flow):
    fid = _handed(client)
    owner = client.get(f"/api/workflows/flow/files/{fid}")
    token = _tv(client, "flow")
    r = _bare(client).get(f"/api/tv/files/{fid}", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and r.content == owner.content == b"# hi"
    assert r.headers["content-type"] == owner.headers["content-type"]
    assert _bare(client).get(f"/api/tv/files/{fid}?tv={token}").content == b"# hi"


def test_handed_file_refusals(client, flow):
    fid = _handed(client)
    assert client.get(f"/api/tv/files/{fid}").status_code == 401  # owner bearer
    assert _bare(client).get(f"/api/tv/files/{fid}").status_code == 401
    assert _bare(client).get(f"/api/tv/files/{fid}?tv={_tv(client, 'other')}").status_code == 404


def test_blob_with_tv_token(client):
    run_id, blob = _blob(client, "Big")
    owner = client.get(f"/api/runs/{run_id}/blobs/{blob}")
    token = _tv(client, "big")
    r = _bare(client).get(f"/api/tv/runs/{run_id}/blobs/{blob}", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and r.json() == owner.json() == {"value": "x" * 5000}
    assert _bare(client).get(f"/api/tv/runs/{run_id}/blobs/{blob}?tv={token}").json() == {"value": "x" * 5000}
    assert _bare(client).get(f"/api/tv/runs/{run_id}/blobs/nope?tv={token}").status_code == 404


def test_blob_refusals(client):
    run_id, blob = _blob(client, "Big")
    other = _tv(client, "other")
    assert client.get(f"/api/tv/runs/{run_id}/blobs/{blob}").status_code == 401  # owner bearer
    assert _bare(client).get(f"/api/tv/runs/{run_id}/blobs/{blob}").status_code == 401
    assert _bare(client).get(f"/api/tv/runs/{run_id}/blobs/{blob}?tv={other}").status_code == 404
    assert _bare(client).get(f"/api/tv/runs/ghost/blobs/{blob}?tv={other}").status_code == 404


def test_node_last_run_with_tv_token(client):
    _blob(client, "Big")
    owner = client.get("/api/workflows/big/nodes/py/last-run")
    assert owner.status_code == 200 and owner.json()["outputs"]["result"]["$blob"]
    token = _tv(client, "big")
    r = _bare(client).get(f"/api/tv/nodes/py/last-run?tv={token}")
    assert r.status_code == 200 and r.json() == owner.json()
    r = _bare(client).get("/api/tv/nodes/py/last-run", headers={"Authorization": f"Bearer {token}"})
    assert r.json() == owner.json()


def test_node_last_run_refusals(client):
    _blob(client, "Big")
    assert client.get("/api/tv/nodes/py/last-run").status_code == 401  # owner bearer
    assert _bare(client).get("/api/tv/nodes/py/last-run").status_code == 401
    other = _tv(client, "other")  # another workflow's token reads that workflow, where py never ran
    assert _bare(client).get(f"/api/tv/nodes/py/last-run?tv={other}").json() is None


@pytest.mark.parametrize("path", [".env", "a.txt"])
def test_storage_routes_serve_only_media_to_a_tv(client, flow, path):
    assert client.get(f"/api/workflows/flow/storage/st/files/{path}").status_code == 200  # the owner still reads it
    token = _tv(client, "flow")
    assert _bare(client).get(f"/api/tv/storage/st/files/{path}?tv={token}").status_code == 404
    assert _bare(client).get(f"/api/tv/storage/st/thumbs/{path}?tv={token}").status_code == 404
