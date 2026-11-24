import asyncio
import base64

from runs_helpers import save

from app.operator.handed import FILE_MAX


def body(path="/home/op/report.md", data=b"# hi", **kw):
    return {"path": path, "content_b64": base64.b64encode(data).decode(), **kw}


def test_operator_hands_a_file_in_monitor_mode(client, operator):
    save(client, "Flow", [], [])
    assert client.put("/api/workflows/flow/operator/mode", json={"mode": "monitor"}).status_code == 200
    r = operator.post("/api/workflows/flow/files", json=body(title="Report"))
    assert r.status_code == 201
    e = r.json()
    assert e["title"] == "Report" and e["kind"] == "md" and e["size"] == 4
    assert [x["id"] for x in client.get("/api/workflows/flow/files").json()] == [e["id"]]
    got = client.get(f"/api/workflows/flow/files/{e['id']}")
    assert got.content == b"# hi"
    assert got.headers["content-type"] == "text/markdown; charset=utf-8"
    assert got.headers["x-content-type-options"] == "nosniff"


def test_title_defaults_to_the_file_name(client):
    save(client, "Flow", [], [])
    r = client.post("/api/workflows/flow/files", json=body())
    assert r.status_code == 201 and r.json()["title"] == "report.md"


def test_operator_of_another_workflow_is_refused(client, operator):
    save(client, "Flow", [], [])
    save(client, "Other", [], [])
    assert operator.post("/api/workflows/other/files", json=body()).status_code == 403
    assert operator.get("/api/workflows/other/files").status_code == 403


def test_over_2_mb_is_413(client, operator):
    save(client, "Flow", [], [])
    r = operator.post("/api/workflows/flow/files", json=body("/a/big.txt", b"x" * (FILE_MAX + 1)))
    assert r.status_code == 413 and "2 MB" in r.json()["detail"]


def test_unknown_kind_is_415(client, operator):
    save(client, "Flow", [], [])
    r = operator.post("/api/workflows/flow/files", json=body("/a/blob.bin", b"\xff\xfe\x00"))
    assert r.status_code == 415
    assert "md, text, html, png, jpg, jpeg, webp, gif" in r.json()["detail"]


def test_bad_base64_is_422(client, operator):
    save(client, "Flow", [], [])
    r = operator.post("/api/workflows/flow/files", json={"path": "/a.md", "content_b64": "!!notb64"})
    assert r.status_code == 422


def test_unknown_workflow_is_404(client):
    assert client.post("/api/workflows/nope/files", json=body()).status_code == 404


def test_html_is_served_as_attachment_with_nosniff(client, operator):
    save(client, "Flow", [], [])
    e = operator.post("/api/workflows/flow/files", json=body("/a/p.html", b"<script>1</script>")).json()
    r = client.get(f"/api/workflows/flow/files/{e['id']}")
    assert r.headers["content-type"] == "text/html; charset=utf-8"
    assert r.headers["content-disposition"].startswith("attachment")
    assert r.headers["x-content-type-options"] == "nosniff"


def test_image_content_type(client):
    save(client, "Flow", [], [])
    e = client.post("/api/workflows/flow/files", json=body("/a/p.png", b"\x89PNG")).json()
    assert client.get(f"/api/workflows/flow/files/{e['id']}").headers["content-type"] == "image/png"


def test_operator_cannot_delete(client, operator):
    save(client, "Flow", [], [])
    e = operator.post("/api/workflows/flow/files", json=body()).json()
    assert operator.delete(f"/api/workflows/flow/files/{e['id']}").status_code == 403
    assert client.delete(f"/api/workflows/flow/files/{e['id']}").status_code == 204
    assert client.get(f"/api/workflows/flow/files/{e['id']}").status_code == 404
    assert client.delete(f"/api/workflows/flow/files/{e['id']}").status_code == 404


def test_unknown_id_is_404(client):
    save(client, "Flow", [], [])
    assert client.get("/api/workflows/flow/files/../index.json").status_code in (404, 405)
    assert client.get("/api/workflows/flow/files/zzzz").status_code == 404


def test_handing_publishes_file_handed(client, operator):
    save(client, "Flow", [], [])
    q = client.app.state.workflow_bus.subscribe("flow")
    e = operator.post("/api/workflows/flow/files", json=body()).json()
    msg = q.get_nowait()
    assert msg == {"type": "file_handed", "file": e}
