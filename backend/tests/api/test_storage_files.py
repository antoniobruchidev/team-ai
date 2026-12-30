"""Files of a Storage folder that are not plain readable ones, as the code of a run can leave them there."""
import io
import os
import shutil
import subprocess
import sys

import pytest
from PIL import Image
from runs_helpers import save

URL = "/api/workflows/flow/storage/st"


@pytest.fixture
def root(client):
    save(client, "Flow", [{"id": "st", "type": "storage", "config": {}}], [])
    folder = client.app.state.settings.data_dir / "storage/flow/st"
    folder.mkdir(parents=True)
    return folder


def test_a_video_that_is_a_playlist_shows_no_other_file(client, root, tmp_path):
    if shutil.which("ffmpeg") is None:
        pytest.skip("no ffmpeg")
    out = tmp_path / "private.ts"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=64x64:d=3", "-c:v", "mpeg2video", "-f",
                    "mpegts", str(out)], check=True)
    hls = "#EXTM3U\n#EXT-X-TARGETDURATION:3\n#EXTINF:3,\n{}\n#EXT-X-ENDLIST\n"
    for text in (hls.format(out), hls.format(f"file://{out}"), f"ffconcat version 1.0\nfile {out}\n"):
        for name in ("a.mp4", "a.webm"):
            (root / name).write_text(text)
            r = client.get(f"{URL}/thumbs/{name}")
            if r.status_code == 200:
                red, green, _ = Image.open(io.BytesIO(r.content)).convert("RGB").getpixel((5, 5))
                assert not (red > 200 and green < 60), (name, text)


def test_a_pipe_is_no_file_and_nobody_waits_for_it(client, root):
    os.mkfifo(root / "p.png")
    for kind in ("files", "thumbs"):
        assert client.get(f"{URL}/{kind}/p.png").status_code == 404
    assert client.delete(f"{URL}/files/p.png").status_code == 404


def test_requests_leave_no_file_open(client, root):
    (root / "h.txt").write_text("hello world")
    assert client.get(f"{URL}/files/h.txt", headers={"Range": "bytes=6-"}).content == b"world"
    before = len(os.listdir("/dev/fd"))
    for _ in range(50):
        client.get(f"{URL}/files/h.txt")
        client.get(f"{URL}/files/h.txt", headers={"Range": "bytes=99-"})
        client.get(f"{URL}/thumbs/h.txt")
        client.get(f"{URL}/files")
        client.get(f"{URL}/files/none.txt")
        client.delete(f"{URL}/files/none.txt")
    assert len(os.listdir("/dev/fd")) <= before


@pytest.mark.parametrize("folder, file, status", [
    pytest.param(0o300, 0o644, 204, marks=pytest.mark.skipif(sys.platform == "darwin", reason="a Mac cannot open such a folder")),
    (0o700, 0o000, 204), (0o700, 0o200, 204),  # deleting takes no right to read
    (0o500, 0o644, 403), (0o600, 0o644, 403), (0o000, 0o644, 403)])
def test_delete_works_without_the_right_to_read_or_says_why_not(client, root, folder, file, status):
    at = root / "d/x"
    at.parent.mkdir()
    at.write_text("x")
    at.chmod(file)
    at.parent.chmod(folder)
    try:
        r = client.delete(f"{URL}/files/d/x")
    finally:
        at.parent.chmod(0o700)
    assert r.status_code == status and at.exists() == (status == 403)
    if status == 403:
        assert "permissions" in r.json()["detail"]


EPS = b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 64 64\n%%EndComments\n1 0 0 setrgbcolor 0 0 64 64 rectfill\nshowpage\n%%EOF\n"


def _pixel(r):
    return Image.open(io.BytesIO(r.content)).convert("RGB").getpixel((40, 40))


@pytest.mark.parametrize("name", ["a.png", "a.jpg", "a.webp", "a.tiff"])
def test_a_postscript_file_under_the_name_of_an_image_starts_no_ghostscript(client, root, monkeypatch, name):
    from PIL import EpsImagePlugin
    started = []
    monkeypatch.setattr(EpsImagePlugin, "Ghostscript", lambda *a, **kw: started.append(a) or Image.new("RGB", (64, 64), "red").im)
    (root / name).write_bytes(EPS)
    assert client.get(f"{URL}/thumbs/{name}").status_code == 200  # the icon
    assert not started


@pytest.mark.parametrize("kind", ["PNG", "JPEG", "MPO", "GIF", "WEBP", "BMP", "TIFF", "AVIF", "ICO"])
def test_every_normal_image_has_its_preview(client, root, kind):
    """MPO is what many phones write as .jpg. The content counts, not the name."""
    red = Image.new("RGB", (256, 256), (220, 20, 20))
    more = {"save_all": True, "append_images": [red]} if kind == "MPO" else {}
    red.save(root / "a.png", kind, **more)
    red, green, _ = _pixel(client.get(f"{URL}/thumbs/a.png"))
    assert red > 200 and green < 60


VIDEOS = {  # name: how ffmpeg makes it
    "a.mp4": ["-c:v", "mpeg4"], "a.mov": ["-c:v", "mpeg4"], "a.m4v": ["-c:v", "mpeg4", "-f", "mp4"],
    "a.mkv": ["-c:v", "mpeg4"], "a.webm": ["-c:v", "libvpx"], "a.avi": ["-c:v", "mpeg4"],
    "a.mpg": ["-c:v", "mpeg2video"], "a.mpeg": ["-c:v", "mpeg1video"], "ts.mpg": ["-c:v", "mpeg2video", "-f", "mpegts"],
    "raw.mpg": ["-c:v", "mpeg2video", "-f", "mpeg2video"], "raw.m4v": ["-c:v", "mpeg4", "-f", "m4v"]}


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="no ffmpeg")
@pytest.mark.parametrize("name", VIDEOS)
def test_every_normal_video_has_its_preview(client, root, name):
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=320x240:d=2:r=25", "-pix_fmt", "yuv420p",
                    *VIDEOS[name], str(root / name)], check=True)
    red, green, _ = _pixel(client.get(f"{URL}/thumbs/{name}"))
    assert red > 200 and green < 60


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="no ffmpeg")
def test_ffmpeg_reads_only_the_formats_of_videos(client, root):
    """No playlist, no script, no list of files, whatever they could reach: here a format that is none of the usual."""
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=320x240:d=2", "-f", "yuv4mpegpipe", "-pix_fmt",
                    "yuv420p", str(root / "b.mp4")], check=True)
    red, green, _ = _pixel(client.get(f"{URL}/thumbs/b.mp4"))
    assert not (red > 200 and green < 60)
