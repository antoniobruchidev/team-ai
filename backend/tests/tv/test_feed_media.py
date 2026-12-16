import base64
import io
import json
import sys
from pathlib import Path

from PIL import Image

from app.tv.feed import media_refs

sys.path.insert(0, str(Path(__file__).parent.parent / "api"))  # shared helpers of the API tests
from runs_helpers import edge, save, start, wait_status  # noqa: E402
from test_ws import _recv  # noqa: E402


def test_media_refs_single_and_list():
    one = {"clip": {"storage": "st", "path": "a/b.png"}}
    assert media_refs("display", one) == [("st", "a/b.png")]
    many = {"clip": [{"storage": "st", "path": "a.mp4"}, {"storage": "s2", "path": "c.JPG"}]}
    assert media_refs("picker", many) == [("st", "a.mp4"), ("s2", "c.JPG")]


def test_media_refs_ignores_unsafe_paths_other_nodes_and_junk():
    bad = [{"storage": "st", "path": p} for p in
           ("../a.png", "/etc/x.png", "a/../b.png", "a\\b.png", "file:x.png", "a//b.png", "a.txt", "png", "a\x00.png")]
    bad += [{"storage": "../st", "path": "a.png"}, {"storage": 1, "path": "a.png"}, "x", None, {"path": "a.png"}]
    assert media_refs("display", {"clip": bad}) == []
    good = {"clip": {"storage": "st", "path": "a.png"}}
    assert media_refs("text", good) == [] and media_refs("display", {}) == [] and media_refs("display", {"clip": None}) == []


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), (200, 30, 30)).save(buf, "PNG")
    return buf.getvalue()


def _display_run(client, clip):
    nodes = [
        {"id": "txt", "type": "text", "config": {"text": "hello"}},
        {"id": "py", "type": "python_code", "config": {"code": f"result = {clip!r}", "inputs": [], "outputs": ["result"]}},
        {"id": "disp", "type": "display"},
        {"id": "st", "type": "storage", "config": {"kind": "managed"}},
    ]
    edges = [edge(1, "txt", "text", "disp", "markdown"), edge(2, "txt", "text", "disp", "html"),
             edge(3, "py", "result", "disp", "clip"), edge(4, "txt", "text", "goal", "result")]
    wf = save(client, "Show", nodes, edges)
    folder = client.app.state.settings.data_dir / "storage" / wf["slug"] / "st"
    folder.mkdir(parents=True)
    (folder / "a.png").write_bytes(_png())
    run = start(client, wf["slug"])
    wait_status(client, run["id"], "completed", "failed")
    return wf["slug"], run


def _messages(client, slug, media, until="snapshot"):
    token = client.app.state.tv_tokens.issue(slug)[0]
    out = []
    with client.websocket_connect(f"/ws/tv?tv={token}&media={media}", headers={"Authorization": ""}) as ws:
        while True:
            m = json.loads(_recv(ws, 10.0))
            if m["type"] == "keepalive":
                continue
            out.append(m)
            if m["type"] == until:
                return out


def test_inline_sends_one_jpeg_before_the_snapshot_that_refers_to_it(client):
    slug, _ = _display_run(client, [{"storage": "st", "path": "a.png"}, {"storage": "st", "path": "a.png"}])
    msgs = _messages(client, slug, "inline")
    media = [m for m in msgs if m["type"] == "media"]
    assert len(media) == 1 and media[0]["key"] == "storage:st:a.png" and media[0]["mime"] == "image/jpeg"
    assert Image.open(io.BytesIO(base64.b64decode(media[0]["data"]))).format == "JPEG"
    assert msgs.index(media[0]) < [m["type"] for m in msgs].index("snapshot")


def test_url_mode_and_unknown_mode_send_no_media(client):
    slug, _ = _display_run(client, {"storage": "st", "path": "a.png"})
    for mode in ("url", "bogus"):
        assert not [m for m in _messages(client, slug, mode) if m["type"] == "media"]


def test_a_file_the_owner_route_would_refuse_sends_nothing(client):
    slug, _ = _display_run(client, {"storage": "st", "path": "missing.png"})
    assert not [m for m in _messages(client, slug, "inline") if m["type"] == "media"]


def _hand(client, slug, path, data):
    body = {"path": path, "content_b64": base64.b64encode(data).decode()}
    r = client.post(f"/api/workflows/{slug}/files", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_handed_files_inline_small_text_thumbnail_images_omit_big_text(client):
    wf = save(client, "Flow", [], [])
    slug = wf["slug"]
    token = client.app.state.tv_tokens.issue(slug)[0]
    with client.websocket_connect(f"/ws/tv?tv={token}&media=inline", headers={"Authorization": ""}) as ws:
        while json.loads(_recv(ws, 10.0))["type"] != "camera":  # the camera follows the snapshot
            pass
        small = _hand(client, slug, "n.md", b"# hi")
        image = _hand(client, slug, "p.png", _png())
        big = _hand(client, slug, "big.md", b"x" * 60_000)
        got = []
        while len([m for m in got if m["type"] == "file_handed"]) < 3:
            m = json.loads(_recv(ws, 10.0))
            if m["type"] != "keepalive":
                got.append(m)
    media = {m["key"]: m for m in got if m["type"] == "media"}
    assert set(media) == {f"file:{small['id']}", f"file:{image['id']}"}  # the 60 KB file has no data
    assert base64.b64decode(media[f"file:{small['id']}"]["data"]) == b"# hi"
    assert media[f"file:{small['id']}"]["mime"].startswith("text/markdown")
    assert media[f"file:{image['id']}"]["mime"] == "image/jpeg"
    order = [m.get("key") or m["file"]["id"] for m in got]
    for entry in (small, image):  # each media precedes the file_handed that names it
        assert order.index(f"file:{entry['id']}") < order.index(entry["id"])
    assert big["id"] in order
