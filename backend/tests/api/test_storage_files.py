"""Files of a Storage folder that are not plain readable ones, as the code of a run can leave them there."""
import io
import os
import shutil
import subprocess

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
    before = len(os.listdir("/proc/self/fd"))
    for _ in range(50):
        client.get(f"{URL}/files/h.txt")
        client.get(f"{URL}/files/h.txt", headers={"Range": "bytes=99-"})
        client.get(f"{URL}/thumbs/h.txt")
        client.get(f"{URL}/files")
        client.get(f"{URL}/files/none.txt")
        client.delete(f"{URL}/files/none.txt")
    assert len(os.listdir("/proc/self/fd")) <= before
