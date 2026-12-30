import os
import shutil
import sys

import pytest
from runs_helpers import edge, save

from app.api import storage as storage_api
from conftest import OperatorClient

ST = {"id": "st", "type": "storage", "config": {}}


def _folder(path, access="read"):
    return {"id": "fo", "type": "storage", "config": {"kind": "folder", "path": str(path), "access": access}}


def _make(client, nodes=(ST,), name="Flow"):
    return save(client, name, list(nodes), [])


def _managed(client, slug="flow", node="st"):
    return client.app.state.settings.data_dir / "storage" / slug / node


def _up(client, name="a.txt", data=b"hello", node="st", slug="flow", **kw):
    return client.post(f"/api/workflows/{slug}/storage/{node}/files", files={"file": (name, data)}, **kw)


def test_empty_listing_before_first_use(client):
    _make(client)
    r = client.get("/api/workflows/flow/storage/st/files")
    assert r.status_code == 200
    assert r.json() == {"files": [], "total": 0, "cut": False}


def test_unknown_node_and_workflow_give_404(client):
    _make(client)
    assert client.get("/api/workflows/flow/storage/nope/files").status_code == 404
    assert client.get("/api/workflows/ghost/storage/st/files").status_code == 404
    assert client.get("/api/workflows/flow/storage/goal/files").status_code == 404  # not a Storage node


def test_upload_list_download_delete(client):
    _make(client)
    assert _up(client, "a.txt", b"hello").status_code == 200
    assert _up(client, "pic.PNG", b"x" * 10).status_code == 200
    body = client.get("/api/workflows/flow/storage/st/files").json()
    assert body["total"] == 2 and body["cut"] is False
    kinds = {f["name"]: f["kind"] for f in body["files"]}
    assert kinds == {"a.txt": "text", "pic.PNG": "image"}
    first = body["files"][0]
    assert set(first) == {"name", "size", "modified", "kind"}
    r = client.get("/api/workflows/flow/storage/st/files/a.txt")
    assert r.status_code == 200 and r.content == b"hello"
    assert client.delete("/api/workflows/flow/storage/st/files/a.txt").status_code == 204
    assert client.get("/api/workflows/flow/storage/st/files/a.txt").status_code == 404
    assert client.delete("/api/workflows/flow/storage/st/files/a.txt").status_code == 404


def test_download_must_revalidate_so_a_rewritten_file_is_not_stale(client):
    _make(client)
    assert _up(client, "a.png", b"one").status_code == 200
    r = client.get("/api/workflows/flow/storage/st/files/a.png")
    assert r.headers["cache-control"] == "no-cache"
    assert r.headers["etag"]


def test_listing_is_newest_first_and_recursive(client):
    _make(client)
    root = _managed(client)
    (root / "sub").mkdir(parents=True)
    old, new = root / "old.txt", root / "sub" / "new.mp3"
    old.write_text("o")
    new.write_text("n")
    os.utime(old, (1000, 1000))
    os.utime(new, (2000, 2000))
    names = [(f["name"], f["kind"]) for f in client.get("/api/workflows/flow/storage/st/files").json()["files"]]
    assert names == [("sub/new.mp3", "audio"), ("old.txt", "text")]


def test_listing_is_cut_at_500_and_skips_symlinks(client, tmp_path):
    _make(client)
    root = _managed(client)
    root.mkdir(parents=True)
    for i in range(502):
        (root / f"f{i}.bin").write_text("x")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (root / "link.txt").symlink_to(outside)
    (root / "dirlink").symlink_to(tmp_path)
    body = client.get("/api/workflows/flow/storage/st/files").json()
    assert len(body["files"]) == 500 and body["total"] == 502 and body["cut"] is True
    assert all("link" not in f["name"] for f in body["files"])


def test_upload_name_is_reduced_to_basename(client):
    _make(client)
    assert _up(client, "../../evil.txt", b"x").status_code == 200
    assert (_managed(client) / "evil.txt").read_text() == "x"
    for bad in (".hidden", "..", "", "."):
        assert _up(client, bad, b"x").status_code == 422, bad


def test_upload_replaces_an_existing_name(client):
    _make(client)
    _up(client, "a.txt", b"one")
    assert _up(client, "a.txt", b"two!").status_code == 200
    assert client.get("/api/workflows/flow/storage/st/files/a.txt").content == b"two!"
    assert [p.name for p in _managed(client).iterdir()] == ["a.txt"]  # no temp file left


def test_upload_only_for_managed(client, tmp_path):
    folder = tmp_path / "pics"
    folder.mkdir()
    _make(client, [_folder(folder, "read-write")])
    assert _up(client, node="fo").status_code == 400
    assert client.delete("/api/workflows/flow/storage/fo/files/x").status_code == 400
    assert list(folder.iterdir()) == []


def test_upload_over_the_limit_gives_413_and_leaves_nothing(client, monkeypatch):
    _make(client)
    monkeypatch.setattr(storage_api, "MAX_UPLOAD", 100)
    assert _up(client, "big.bin", b"x" * 101).status_code == 413
    assert list(_managed(client).iterdir()) == []
    assert _up(client, "ok.bin", b"x" * 100).status_code == 200


def test_upload_over_the_node_cap_gives_413(client):
    _make(client, [{"id": "st", "type": "storage", "config": {"cap_gb": 0.00001}}])  # about 10 KB
    r = _up(client, "big.bin", b"x" * 20000)
    assert r.status_code == 413 and r.json()["detail"].startswith("storage full (limit ")
    assert list(_managed(client).iterdir()) == []
    assert _up(client, "small.bin", b"x" * 5000).status_code == 200


def test_cap_message_matches_the_runner(client):
    _make(client, [{"id": "st", "type": "storage", "config": {"cap_gb": 1}}])
    assert storage_api.cap_message(1) == "storage full (limit 1 GB)"
    assert storage_api.cap_message(0.5) == "storage full (limit 512 MB)"
    assert storage_api.cap_message(10) == "storage full (limit 10 GB)"


def test_replacing_a_file_does_not_count_against_the_cap_twice(client):
    _make(client, [{"id": "st", "type": "storage", "config": {"cap_gb": 0.00001}}])
    assert _up(client, "a.bin", b"x" * 8000).status_code == 200
    assert _up(client, "a.bin", b"y" * 9000).status_code == 200


def test_upload_refused_on_a_nearly_full_disk(client, monkeypatch):
    _make(client)
    monkeypatch.setattr(storage_api, "MIN_FREE_BYTES", 1 << 62)
    r = _up(client)
    assert r.status_code == 507 and r.json()["detail"] == "not enough free disk (under 2 GB free)"
    assert list(_managed(client).iterdir()) == []


def test_download_cannot_leave_the_folder(client, tmp_path):
    _make(client)
    root = _managed(client)
    root.mkdir(parents=True)
    (tmp_path / "secret.txt").write_text("secret")
    (root / "link.txt").symlink_to(tmp_path / "secret.txt")
    (root / "dirlink").symlink_to(tmp_path)
    assert client.get("/api/workflows/flow/storage/st/files/link.txt").status_code == 404
    assert client.get("/api/workflows/flow/storage/st/files/dirlink/secret.txt").status_code == 404
    assert client.get("/api/workflows/flow/storage/st/files/..%2F..%2F..%2Fsecret.txt").status_code == 404
    assert client.get("/api/workflows/flow/storage/st/files/../../x").status_code in (404, 400)


def test_folder_storage_waits_for_approval(client, operator, tmp_path):
    folder = tmp_path / "pics"
    folder.mkdir()
    (folder / "a.txt").write_text("hi")
    wf = _make(client)
    wf["nodes"] = [*wf["nodes"], _folder(folder)]
    r = operator.put("/api/workflows/flow", json=wf)  # an Operator save is not approved
    assert r.status_code == 200, r.text
    got = client.get("/api/workflows/flow/storage/fo/files")
    assert got.status_code == 409 and got.json()["detail"] == "the folder is not approved yet"
    assert client.get("/api/workflows/flow/storage/fo/files/a.txt").status_code == 409
    # another access from the owner is no approval of the path: the Operator wrote it, and the owner may not have read it
    wf = client.get("/api/workflows/flow").json()["workflow"]
    wf["nodes"] = [n if n["id"] != "fo" else {**n, "config": {**n["config"], "access": "read-write"}} for n in wf["nodes"]]
    assert client.put("/api/workflows/flow", json=wf).status_code == 200
    assert client.get("/api/workflows/flow/storage/fo/files").status_code == 409
    state = client.app.state  # the owner approves the Operator's proposal
    client.portal.call(state.code_gate.approve, state.registry.get("storage").code_texts(
        state.registry.parse_config("storage", _folder(folder, access="read-write")["config"])), "test")
    body = client.get("/api/workflows/flow/storage/fo/files").json()
    assert [f["name"] for f in body["files"]] == ["a.txt"]
    assert client.get("/api/workflows/flow/storage/fo/files/a.txt").content == b"hi"


def test_folder_storage_follows_the_refusal_rules(client, tmp_path):
    folder = tmp_path / "pics"
    folder.mkdir()
    wf = _make(client, [_folder(folder)])
    # the folder later turns into a link to a refused place
    folder.rmdir()
    folder.symlink_to("/etc")
    r = client.get("/api/workflows/flow/storage/fo/files")  # the text names the real path: approval is gone
    assert r.status_code == 409 and r.json()["detail"] == "the folder is not approved yet"
    state = client.app.state
    client.portal.call(state.code_gate.approve, state.registry.get("storage").code_texts(
        state.registry.parse_config("storage", _folder(folder)["config"])), "test")
    r = client.get("/api/workflows/flow/storage/fo/files")
    assert r.status_code == 409 and "/etc" in r.json()["detail"]
    assert wf["slug"] == "flow"
    assert client.get("/api/workflows/flow/storage/fo/files/anything").status_code == 409


def test_folder_download_stays_inside_the_folder(client, tmp_path):
    folder = tmp_path / "pics"
    folder.mkdir()
    (tmp_path / "secret.txt").write_text("s")
    (folder / "ok.txt").write_text("ok")
    (folder / "link.txt").symlink_to(tmp_path / "secret.txt")
    _make(client, [_folder(folder)])
    assert client.get("/api/workflows/flow/storage/fo/files/ok.txt").content == b"ok"
    assert client.get("/api/workflows/flow/storage/fo/files/link.txt").status_code == 404


def test_operator_may_list_but_not_change(client, operator):
    _make(client)
    _up(client, "a.txt")
    assert operator.get("/api/workflows/flow/storage/st/files").status_code == 200
    assert operator.post("/api/workflows/flow/storage/st/files", files={"file": ("b.txt", b"x")}).status_code == 403
    assert operator.get("/api/workflows/flow/storage/st/files/a.txt").status_code == 403
    assert operator.delete("/api/workflows/flow/storage/st/files/a.txt").status_code == 403
    other = OperatorClient(client, "other")
    assert other.get("/api/workflows/flow/storage/st/files").status_code == 403
    assert (_managed(client) / "a.txt").exists()


def test_leftover_after_deleting_a_workflow(client):
    _make(client)
    _up(client, "a.txt", b"12345")
    assert client.get("/api/storage/leftover").json() == []
    assert client.delete("/api/workflows/flow").status_code == 204
    assert client.get("/api/storage/leftover").json() == [{"slug": "flow", "node_id": "st", "size": 5}]
    assert client.delete("/api/storage/leftover/flow/st").status_code == 204
    assert not _managed(client).exists()
    assert client.get("/api/storage/leftover").json() == []


def test_leftover_after_removing_the_node(client):
    wf = _make(client, [ST, {"id": "keep", "type": "storage", "config": {}}])
    _up(client, "a.txt", b"12")
    _up(client, "b.txt", b"123", node="keep")
    wf["nodes"] = [n for n in wf["nodes"] if n["id"] != "st"]
    assert client.put("/api/workflows/flow", json=wf).status_code == 200
    assert client.get("/api/storage/leftover").json() == [{"slug": "flow", "node_id": "st", "size": 2}]


def test_a_node_that_is_still_a_storage_node_owns_its_folder(client, tmp_path):
    wf = _make(client)
    _up(client, "a.txt")
    folder = tmp_path / "f"
    folder.mkdir()
    wf["nodes"] = [n if n["id"] != "st" else {**n, "config": {"kind": "folder", "path": str(folder)}} for n in wf["nodes"]]
    assert client.put("/api/workflows/flow", json=wf).status_code == 200
    assert client.get("/api/storage/leftover").json() == []


def test_leftover_delete_refuses_what_is_not_a_leftover(client, tmp_path):
    _make(client)
    _up(client, "a.txt")
    assert client.delete("/api/storage/leftover/flow/st").status_code == 409
    assert (_managed(client) / "a.txt").exists()
    assert client.delete("/api/storage/leftover/flow/nothing").status_code == 409


def test_leftover_ignores_files_and_symlinks_and_rejects_bad_segments(client, tmp_path):
    base = client.app.state.settings.data_dir / "storage"
    (base / "gone").mkdir(parents=True)
    (base / "gone" / "note.txt").write_text("x")  # not a directory: ignored
    target = tmp_path / "victim"
    target.mkdir()
    (target / "keep.txt").write_text("k")
    (base / "gone" / "lnk").symlink_to(target)  # never followed
    (base / "stray.txt").write_text("x")
    assert client.get("/api/storage/leftover").json() == []
    assert client.delete("/api/storage/leftover/gone/lnk").status_code == 409
    assert (target / "keep.txt").exists()
    assert client.delete("/api/storage/leftover/gone/..").status_code in (404, 405, 409, 422)
    assert client.delete("/api/storage/leftover/../st").status_code in (404, 405, 409, 422)
    assert client.delete("/api/storage/leftover/..%2F../x").status_code in (404, 405, 409, 422)
    assert client.delete("/api/storage/leftover/gone/%2E%2E").status_code in (404, 405, 409, 422)


def test_leftover_is_owner_only(client, operator):
    assert operator.get("/api/storage/leftover").status_code == 403
    assert operator.delete("/api/storage/leftover/a/b").status_code == 403


def _no_parser(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the body was parsed")

    monkeypatch.setattr(storage_api, "MultipartParser", boom)
    monkeypatch.setattr(storage_api, "_Sink", boom)


def test_unauthenticated_upload_is_refused_before_the_body_is_read(client, monkeypatch):
    _make(client)
    _no_parser(monkeypatch)
    r = client.post("/api/workflows/flow/storage/st/files", files={"file": ("a.txt", b"x" * 100000)},
                    headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401
    assert not _managed(client).exists()


def test_oversized_content_length_is_refused_up_front(client, monkeypatch):
    _make(client)
    monkeypatch.setattr(storage_api, "MAX_UPLOAD", 100)
    _no_parser(monkeypatch)
    assert _up(client, "big.bin", b"x" * 70000).status_code == 413
    assert not _managed(client).exists() or list(_managed(client).iterdir()) == []


def test_disk_is_rechecked_while_streaming(client, monkeypatch):
    _make(client)
    monkeypatch.setattr(storage_api, "DISK_CHECK", 100)
    real = shutil.disk_usage
    calls = []

    def fake(path):
        calls.append(path)
        u = real(path)
        free = u.free if len(calls) == 1 else 0
        return type("U", (), {"total": u.total, "used": u.used, "free": free})()

    monkeypatch.setattr(shutil, "disk_usage", fake)
    r = _up(client, "a.bin", b"x" * 5000)
    assert r.status_code == 507
    assert list(_managed(client).iterdir()) == []


def test_known_length_must_leave_the_floor_free(client, monkeypatch):
    _make(client)
    free = shutil.disk_usage(client.app.state.settings.data_dir).free
    monkeypatch.setattr(storage_api, "MIN_FREE_BYTES", free - 1_000_000)
    assert _up(client, "a.bin", b"x" * 3_000_000).status_code == 507


def test_nul_in_a_path_is_a_404(client):
    _make(client)
    assert client.get("/api/workflows/flow/storage/st/files/a%00b").status_code == 404
    assert client.delete("/api/workflows/flow/storage/st/files/a%00b").status_code == 404


def test_delete_removes_the_link_not_its_target(client):
    _make(client)
    root = _managed(client)
    root.mkdir(parents=True)
    (root / "real.txt").write_text("keep")
    (root / "link.txt").symlink_to(root / "real.txt")
    assert client.delete("/api/workflows/flow/storage/st/files/link.txt").status_code == 204
    assert (root / "real.txt").read_text() == "keep" and not (root / "link.txt").is_symlink()


def test_listing_hides_upload_temp_files(client):
    _make(client)
    root = _managed(client)
    root.mkdir(parents=True)
    (root / ".upload-abc").write_text("partial")
    (root / "a.txt").write_text("a")
    assert [f["name"] for f in client.get("/api/workflows/flow/storage/st/files").json()["files"]] == ["a.txt"]


def test_upload_onto_a_folder_is_in_the_way(client):
    _make(client)
    (_managed(client) / "dir").mkdir(parents=True)
    r = _up(client, "dir", b"x")
    assert r.status_code == 409 and r.json()["detail"] == "a folder or link with that name is in the way"
    assert [p.name for p in _managed(client).iterdir()] == ["dir"]


def test_missing_file_part_is_422(client):
    _make(client)
    r = client.post("/api/workflows/flow/storage/st/files", data={"other": "x"},
                    files={"other2": ("a.txt", b"x")})
    assert r.status_code == 422


def test_listing_keeps_only_the_newest(client):
    _make(client)
    root = _managed(client)
    root.mkdir(parents=True)
    for i in range(510):
        f = root / f"f{i}.bin"
        f.write_text("x")
        os.utime(f, (1000 + i, 1000 + i))
    body = client.get("/api/workflows/flow/storage/st/files").json()
    assert body["files"][0]["name"] == "f509.bin" and body["files"][-1]["name"] == "f10.bin"
    assert body["total"] == 510


def test_a_workflow_that_cannot_be_read_still_owns_its_folder(client):
    _make(client)
    _up(client, "a.txt")
    (client.app.state.settings.data_dir / "workflows" / "flow.json").write_text("{not json")
    assert client.get("/api/storage/leftover").json() == []
    assert client.delete("/api/storage/leftover/flow/st").status_code == 409


def test_new_workflows_never_inherit_a_deleted_ones_files(client):
    _make(client)
    _up(client, "a.txt")
    assert client.delete("/api/workflows/flow").status_code == 204
    msg = "a deleted workflow with that name left its history; pick another name"
    r = client.post("/api/workflows", json={"name": "Flow"})
    assert r.status_code == 409 and r.json()["detail"] == msg
    doc = client.post("/api/workflows", json={"name": "Other"}).json()
    doc["name"] = "Flow"
    r = client.post("/api/workflows/import", json=doc)
    assert r.status_code == 409 and r.json()["detail"] == msg
    assert client.get("/api/workflows/flow").status_code == 404
    assert client.delete("/api/storage/leftover/flow/st").status_code == 204
    assert client.post("/api/workflows", json={"name": "Flow"}).status_code == 201


def test_a_body_without_the_closing_boundary_is_refused(client):
    _make(client)
    _up(client, "a.txt", b"old")
    body = (b"--XX\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.txt\"\r\n"
            b"Content-Type: text/plain\r\n\r\nnew content")
    r = client.post("/api/workflows/flow/storage/st/files", content=body,
                    headers={"Content-Type": "multipart/form-data; boundary=XX"})
    assert r.status_code == 422
    assert (_managed(client) / "a.txt").read_bytes() == b"old"
    assert [p.name for p in _managed(client).iterdir()] == ["a.txt"]


def test_delete_cannot_climb_out_through_a_deep_link(client):
    _make(client, [ST, {"id": "n2", "type": "storage", "config": {}}])
    root, other = _managed(client), _managed(client, node="n2")
    (root / "d" / "inner").mkdir(parents=True)
    other.mkdir(parents=True)
    (other / "f").write_text("keep")
    (root / "d" / "lnk").symlink_to(other)
    assert client.delete("/api/workflows/flow/storage/st/files/d/lnk/f").status_code == 404
    assert client.delete("/api/workflows/flow/storage/st/files/d/inner/%2E%2E/%2E%2E/%2E%2E/n2/f").status_code == 404
    assert client.delete("/api/workflows/flow/storage/st/files/%2Fetc%2Fpasswd").status_code == 404
    assert (other / "f").read_text() == "keep"


def test_stale_upload_temp_files_are_swept(client):
    _make(client)
    root = _managed(client)
    root.mkdir(parents=True)
    old, fresh = root / ".upload-old", root / ".upload-fresh"
    old.write_text("x" * 10)
    fresh.write_text("y")
    os.utime(old, (1000, 1000))
    assert _up(client, "a.txt").status_code == 200
    assert not old.exists() and fresh.exists()


def _hardened(r):
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["content-security-policy"] == "sandbox"


def test_svg_and_html_downloads_are_attachments(client):
    _make(client)
    for name in ("pic.svg", "page.html", "blob.bin"):
        assert _up(client, name, b"<script>alert(1)</script>").status_code == 200
        r = client.get(f"/api/workflows/flow/storage/st/files/{name}")
        assert r.status_code == 200
        assert r.headers["content-disposition"].startswith("attachment")
        _hardened(r)


def test_png_is_inline_image(client):
    _make(client)
    _up(client, "p.png", b"\x89PNG")
    r = client.get("/api/workflows/flow/storage/st/files/p.png")
    assert r.headers["content-type"] == "image/png"
    assert "attachment" not in r.headers.get("content-disposition", "")
    _hardened(r)


def test_text_is_plain_text_inline_whatever_its_extension(client):
    _make(client)
    for name in ("n.md", "s.py", "d.json"):
        _up(client, name, b"hi")
        r = client.get(f"/api/workflows/flow/storage/st/files/{name}")
        assert r.headers["content-type"] == "text/plain; charset=utf-8"
        assert "attachment" not in r.headers.get("content-disposition", "")
        _hardened(r)


def test_range_request_gives_206(client):
    _make(client)
    _up(client, "n.md", b"0123456789" * 300)
    r = client.get("/api/workflows/flow/storage/st/files/n.md", headers={"Range": "bytes=0-2047"})
    assert r.status_code == 206 and len(r.content) == 2048
    _hardened(r)


def _png(w=1200, h=800):
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGBA", (w, h), (200, 30, 30, 128)).save(buf, "PNG")
    return buf.getvalue()


def _thumb_image(r):
    import io
    from PIL import Image
    return Image.open(io.BytesIO(r.content))


def test_thumb_of_an_image_is_a_small_jpeg_made_again_when_the_file_changes(client):
    _make(client)
    _up(client, "big.png", _png())
    r = client.get("/api/workflows/flow/storage/st/thumbs/big.png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    img = _thumb_image(r)
    assert img.format == "JPEG" and max(img.size) == 320 and len(r.content) < 20_000
    first = r.headers["etag"]
    assert client.get("/api/workflows/flow/storage/st/thumbs/big.png").headers["etag"] == first
    _up(client, "big.png", _png(600, 600))
    os.utime(_managed(client) / "big.png", (1, 1))
    again = client.get("/api/workflows/flow/storage/st/thumbs/big.png")
    assert again.headers["etag"] != first and _thumb_image(again).size == (320, 320)
    assert len(list((client.app.state.settings.data_dir / "cache" / "thumbs").glob("*.jpg"))) == 1


def test_thumb_of_other_kinds_and_svg_is_an_icon_never_the_file(client):
    _make(client)
    _up(client, "s.svg", b"<svg onload='alert(1)'/>")
    _up(client, "n.txt", b"hello")
    _up(client, "s.mp4", b"not a video")
    _up(client, "bad.png", b"not a png")
    for name in ("s.svg", "n.txt", "s.mp4", "bad.png"):
        r = client.get(f"/api/workflows/flow/storage/st/thumbs/{name}")
        assert r.status_code == 200, name
        assert _thumb_image(r).format == "JPEG" and max(_thumb_image(r).size) <= 320


def test_thumb_cannot_leave_the_folder(client):
    _make(client)
    assert client.get("/api/workflows/flow/storage/st/thumbs/nope.png").status_code == 404
    assert client.get("/api/workflows/flow/storage/st/thumbs/..%2F..%2Fetc%2Fpasswd").status_code == 404


# --- a container's volume ---------------------------------------------------------

@pytest.fixture
def fake_podman(monkeypatch, tmp_path):
    import sys
    from pathlib import Path
    from app.serving import volumes
    state = tmp_path / "podman"
    state.mkdir()
    fake = str(Path(__file__).parent.parent / "nodes" / "fake_podman.py")
    monkeypatch.setattr(volumes, "podman_argv", lambda args: [sys.executable, "-I", fake, str(state), *args])
    return state


def _with_volume(client, fake_podman, size=4096, wired=True, cap_gb=2):
    from app.engine.graph import Edge, Node
    wf = _make(client, [{**ST, "config": {"cap_gb": cap_gb}}])
    slug = wf["slug"]
    stored = client.app.state.workflow_store.load(slug)
    stored.nodes.append(Node(id="dk", type="docker_service", title="Web",
                             config={"image": "x", "ports": [], "volumes": [{"port": "data", "path": "/d"}]}))
    if wired:
        stored.edges.append(Edge(id="e", source="st", source_port="files", target="dk", target_port="data"))
    client.app.state.workflow_store.save(stored)
    name = client.app.state.volumes.make(slug, "st", "inst")
    (fake_podman / f"{name}.volume").touch()
    (fake_podman / f"{name}.size").write_text(str(size))
    return slug, name


no_volumes = pytest.mark.skipif(sys.platform == "darwin", reason="a Mac has no podman volumes: container nodes need Linux")


@no_volumes
def test_volume_status_reports_size_cap_and_user(client, fake_podman):
    slug, _ = _with_volume(client, fake_podman)
    r = client.get(f"/api/workflows/{slug}/storage/st/volume")
    assert r.status_code == 200
    assert r.json() == {"bytes": 4096, "cap_bytes": 2 * 1024 ** 3, "used_by": "Web"}
    op = OperatorClient(client, slug)
    assert op.get(f"/api/workflows/{slug}/storage/st/volume").status_code == 200


def test_volume_status_without_a_user_or_a_measure(client, fake_podman):
    slug, _ = _with_volume(client, fake_podman, wired=False)
    (fake_podman / "fail-volume").touch()
    assert client.get(f"/api/workflows/{slug}/storage/st/volume").json() == {
        "bytes": None, "cap_bytes": 2 * 1024 ** 3, "used_by": None}


def test_volume_status_is_404_without_an_entry(client, fake_podman):
    _make(client)
    assert client.get("/api/workflows/flow/storage/st/volume").status_code == 404


@no_volumes
def test_delete_data_is_owner_only_and_refused_while_live(client, fake_podman, monkeypatch):
    slug, name = _with_volume(client, fake_podman)
    url = f"/api/workflows/{slug}/storage/st/volume"
    assert OperatorClient(client, slug).delete(url).status_code == 403
    assert client.app.state.volumes.get(slug, "st") == name
    with monkeypatch.context() as live:
        live.setattr(client.app.state.run_manager, "live_by_slug", lambda: {slug: "r"})
        r = client.delete(url)
    assert r.status_code == 409 and r.json()["detail"] == "stop the operator and the run first"
    assert client.app.state.volumes.get(slug, "st") == name
    assert client.delete(url).status_code == 204
    assert client.app.state.volumes.get(slug, "st") is None
    assert not (fake_podman / f"{name}.volume").exists()


@no_volumes
def test_delete_data_keeps_the_entry_when_removal_fails(client, fake_podman):
    slug, name = _with_volume(client, fake_podman)
    (fake_podman / "fail-volume").touch()
    r = client.delete(f"/api/workflows/{slug}/storage/st/volume")
    assert r.status_code == 502 and "volume rm" in r.json()["detail"]
    assert client.app.state.volumes.get(slug, "st") == name


@no_volumes
def test_delete_data_of_a_box_removed_from_the_canvas(client, fake_podman):
    slug, name = _with_volume(client, fake_podman)
    stored = client.app.state.workflow_store.load(slug)
    stored.nodes = [n for n in stored.nodes if n.id != "st"]
    stored.edges = []
    client.app.state.workflow_store.save(stored)
    assert client.delete(f"/api/workflows/{slug}/storage/st/volume").status_code == 204
    assert client.app.state.volumes.get(slug, "st") is None
