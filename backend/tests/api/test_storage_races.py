"""A run swaps a folder in its own Storage for a link, again and again, while the owner uses the page or a node of the
backend works there: nothing outside may be read, listed, written or deleted. TEAMAI_ATTACK_TRIES: how many tries."""
import io
import os
import subprocess
import sys
import warnings

import pytest
from PIL import Image
from runs_helpers import save

from app.nodes.builtin.image_edit import ImageEdit, _out_path
from app.nodes.builtin.video_render import _content_name, _frame
from app.nodes.base import NodeError
from app.nodes.subprocess_runner import tree_size
from app.render import hosting, ledger

TRIES = int(os.environ.get("TEAMAI_ATTACK_TRIES", 150))
URL = "/api/workflows/flow/storage/st"
ST = {"id": "st", "type": "storage", "config": {}}
SWAP = r'''
import ctypes, sys, time
at, link = (a.encode() for a in sys.argv[1:])
libc = ctypes.CDLL(None)
print("go", flush=True)
end = time.time() + 600
while time.time() < end:  # both exchange two names in one step
    if sys.platform == "darwin":
        libc.renamex_np(at, link, 2)
    else:
        libc.renameat2(-100, at, -100, link, 2)
'''


def _png(color) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (32, 32), color).save(out, "PNG")
    return out.getvalue()


OWN, SECRET = _png((0, 200, 0)), _png((200, 0, 0))


@pytest.fixture
def attack(client, tmp_path):
    """(client, the Storage's folder, a folder outside). `a` in the Storage is a folder, or a link to the outside one."""
    save(client, "Flow", [ST], [])
    root, victim = client.app.state.settings.data_dir.resolve() / "storage/flow/st", tmp_path.resolve() / "victim"
    (root / "a").mkdir(parents=True)
    victim.mkdir()
    for folder, data in ((root / "a", OWN), (victim, SECRET)):
        (folder / "key.png").write_bytes(data)
    (victim / "outside-name.txt").write_text("x" * 100_000)
    (root / "l").symlink_to(victim)
    p = subprocess.Popen([sys.executable, "-I", "-c", SWAP, root / "a", root / "l"], stdout=subprocess.PIPE)
    assert p.stdout.readline() == b"go\n"
    yield client, root, victim
    p.kill()
    p.wait()
    p.stdout.close()


def _refill(root):
    """The file again in the Storage's own folder, whichever name that has now."""
    for name in ("a", "l"):
        try:
            fd = os.open(root / name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            continue
        try:
            with open(os.open("key.png", os.O_CREAT | os.O_WRONLY, dir_fd=fd), "wb") as f:
                f.write(OWN)
        finally:
            os.close(fd)


def test_delete_removes_nothing_outside(attack):
    client, root, victim = attack
    done = 0
    for n in range(TRIES):
        _refill(root)
        done += client.delete(f"{URL}/files/a/key.png").status_code == 204
        assert (victim / "key.png").exists(), f"a file outside was deleted at try {n + 1}"
    warnings.warn(f"{done} of {TRIES} deleted, in the storage")


def test_download_serves_nothing_outside(attack):
    client, _, _ = attack
    got = {OWN: 0, SECRET: 0}
    for _ in range(TRIES):
        r = client.get(f"{URL}/files/a/key.png")
        if r.status_code == 200:
            got[r.content] += 1
        else:
            assert r.status_code == 404
    warnings.warn(f"of {TRIES}: own {got[OWN]}, outside {got[SECRET]}")
    assert not got[SECRET] and got[OWN]


def test_a_thumbnail_shows_nothing_outside(attack):
    client, _, _ = attack
    own = outside = 0
    for _ in range(TRIES):
        r = client.get(f"{URL}/thumbs/a/key.png")
        if r.status_code == 200:
            red, green, _ = Image.open(io.BytesIO(r.content)).getpixel((5, 5))
            own, outside = own + (green > red), outside + (red > green)
    warnings.warn(f"of {TRIES}: own {own}, outside {outside}")
    assert own and not outside


def test_the_list_and_the_size_hold_nothing_outside(attack):
    client, root, _ = attack
    names = size = 0
    for _ in range(TRIES):
        names += "outside-name" in client.get(f"{URL}/files").text
        size += tree_size(root) > 50_000
    warnings.warn(f"of {TRIES}: names from outside {names}, sizes from outside {size}")
    assert not names and not size


def test_deleting_the_folder_of_a_deleted_workflow_removes_nothing_outside(attack):
    client, root, victim = attack
    assert client.delete("/api/workflows/flow").status_code in (200, 204)
    try:
        client.delete("/api/storage/leftover/flow/st")
    except OSError:
        pass  # the swaps can make it stop halfway
    assert sorted(p.name for p in victim.iterdir()) == ["key.png", "outside-name.txt"]


def test_a_node_reads_and_publishes_no_image_from_outside(attack, tmp_path):
    _, root, _ = attack
    public = tmp_path.resolve() / "public"
    public.mkdir()
    secret = hosting.hosted_name(tmp_path.resolve() / "victim/key.png")
    seen = done = 0
    for _ in range(TRIES * 5):
        try:
            frame = _frame(root, "image", "a/key.png")
            seen += _content_name(frame) == secret
            hosting.host(frame, public, "https://x.test")
            done += 1
        except (NodeError, ValueError):
            pass
    warnings.warn(f"of {TRIES * 5}: hosted {done}, fingerprints of the outside file {seen}")
    assert done and not seen and not (public / secret).exists()


def test_a_node_writes_no_image_outside(attack):
    _, root, victim = attack
    done = 0
    for _ in range(TRIES * 5):
        try:
            ImageEdit._write(_out_path(root, "a/new.png"), OWN)
            done += 1
        except (NodeError, OSError):
            pass
    warnings.warn(f"of {TRIES * 5}: written {done}")
    assert done and sorted(p.name for p in victim.iterdir()) == ["key.png", "outside-name.txt"]


def test_the_ledger_and_the_public_folder_stay_where_they_are(attack):
    """A Storage may be a folder inside one that another run writes in: `a` is then the whole mount."""
    _, root, victim = attack
    for n in range(TRIES * 2):
        for step in (lambda: ledger.write_result(root / "a", "001-x", {"ok": True}),
                     lambda: ledger.write_result(root / "a", "001-x", {"ok": False}),
                     lambda: hosting.host(victim / "key.png", root / "a", "https://x.test"),
                     lambda: hosting.sweep(root / "a", 1e12),
                     lambda: hosting.unhost(root / "a", "key.png")):
            try:
                step()
            except (ValueError, OSError):
                pass
        assert sorted(p.name for p in victim.iterdir()) == ["key.png", "outside-name.txt"], n


def test_a_link_inside_the_storage_still_opens(client):
    """What a link in a Storage leads to is served as long as it is in there too."""
    save(client, "Flow", [ST], [])
    root = client.app.state.settings.data_dir / "storage/flow/st"
    (root / "runs/3").mkdir(parents=True)
    (root / "runs/3/a.png").write_bytes(OWN)
    (root / "latest").symlink_to("runs/3")
    (root / "last.png").symlink_to(root / "runs/3/a.png")
    for path in ("latest/a.png", "last.png"):
        assert client.get(f"{URL}/files/{path}").content == OWN
        assert client.get(f"{URL}/thumbs/{path}").status_code == 200
    assert client.delete(f"{URL}/files/latest/a.png").status_code == 204 and not (root / "runs/3/a.png").exists()


def test_a_data_folder_that_is_a_link_still_works(client, tmp_path):
    save(client, "Flow", [ST], [])
    data = client.app.state.settings.data_dir
    (tmp_path / "disk").mkdir()
    if (data / "storage").exists():
        (data / "storage").rename(tmp_path / "old")
    (data / "storage").symlink_to(tmp_path / "disk")
    assert client.post(f"{URL}/files", files={"file": ("a.txt", b"hello")}).status_code == 200
    assert client.get(f"{URL}/files/a.txt").content == b"hello"
    assert client.get(f"{URL}/files").json()["total"] == 1
    assert client.delete(f"{URL}/files/a.txt").status_code == 204
    client.delete("/api/workflows/flow")
    (tmp_path / "disk/flow/st/b").write_text("12345")
    assert client.get("/api/storage/leftover").json() == [{"slug": "flow", "node_id": "st", "size": 5}]
    assert client.delete("/api/storage/leftover/flow/st").status_code == 204


def test_a_video_whose_index_comes_last_gives_a_frame(client):
    """ffmpeg gets the open file, not a path, and must still be able to seek in it."""
    import shutil
    if shutil.which("ffmpeg") is None:
        pytest.skip("no ffmpeg")
    save(client, "Flow", [ST], [])
    root = client.app.state.settings.data_dir / "storage/flow/st"
    root.mkdir(parents=True)
    for name, seconds in (("long.mp4", "3"), ("short.mp4", "0.2")):  # short: the second look, from the start
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=red:s=320x240:d={seconds}", "-pix_fmt",
                        "yuv420p", str(root / name)], check=True)
        r = client.get(f"{URL}/thumbs/{name}")
        red, green, blue = Image.open(io.BytesIO(r.content)).getpixel((100, 100))
        assert red > 200 and green < 60 and blue < 60, name
