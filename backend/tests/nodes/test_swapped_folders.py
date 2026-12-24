"""The media nodes at work while a run that may write above their folders puts links in place of them: what was opened
when the quote or the run began is what they use to the end. Every provider call is a respx mock."""
import base64
import ctypes
import hashlib
import os
import sys

import httpx
import pytest
import respx

from app.nodes.base import NodeError, StorageMount
from app.nodes.builtin import video_render as vr
from app.nodes.builtin.image_edit import IMAGES_API, ImageEdit
from app.nodes.builtin.video_render import VideoRender
from app.store.secrets import SecretStore
from test_image_edit import BASE, PNG, Ctx as ImageCtx, cfg as image_cfg, spec as image_spec
from test_video_render import Ctx as VideoCtx, cfg as video_cfg, seedance_ok, sd_spec

libc = ctypes.CDLL(None)
PORTS = ("runs", "clips", "frames", "hosted")
OWN, PRIVATE = b"\x89PNG own", b"\x89PNG private"


class Place:
    """A folder for each port under `top`, and one of the same name with private files under `private`."""

    def __init__(self, tmp):
        self.top, self.private = tmp.resolve() / "top", tmp.resolve() / "private"
        for port in PORTS:
            (self.top / port).mkdir(parents=True)
            (self.private / port).mkdir(parents=True)
            (self.top / f"{port}-link").symlink_to(self.private / port)
        for base, data in ((self.top, OWN), (self.private, PRIVATE)):
            (base / "frames/a.png").write_bytes(data)
        self.before = self.files(self.private)

    def swap(self, *_):
        """Every folder for its link, or back."""
        for port in PORTS:
            a, b = os.fsencode(self.top / port), os.fsencode(self.top / f"{port}-link")  # both exchange two names in one step
            assert (libc.renamex_np(a, b, 2) if sys.platform == "darwin" else libc.renameat2(-100, a, -100, b, 2)) == 0

    def files(self, base):
        return {p.relative_to(base).as_posix(): p.read_bytes() for p in base.rglob("*") if p.is_file()}

    def mounts(self, ports=PORTS):
        return [StorageMount(p, self.top / p, f"/storage/{p}", True, 1024 ** 3, "folder", storage_id=f"s-{p}") for p in ports]


@pytest.fixture
def place(tmp_path, monkeypatch):
    store = SecretStore(tmp_path / "secrets.json")
    store.set("TOGETHER_API_KEY", "tok")
    for node in (ImageEdit, VideoRender):
        monkeypatch.setattr(node, "secrets", store)
        monkeypatch.setattr(node, "client_factory", httpx.AsyncClient)
    monkeypatch.setattr(vr, "DOWNLOAD_BACKOFF_S", 0.0)
    return Place(tmp_path)


def _image(place):
    return ImageEdit(), ImageCtx(place.mounts(("frames", "hosted"))), {"spec": image_spec(image="a.png")}, image_cfg()


def _video(place):
    return VideoRender(), VideoCtx(place.mounts()), {"spec": sd_spec()}, video_cfg()


def _answers(mock, place, swap_at: int):
    """The providers; at request number `swap_at` the folders are swapped."""
    count = 0

    def count_and(response):
        def answer(request):
            nonlocal count
            count += 1
            if count == swap_at:
                place.swap()
            return response
        return answer

    seedance_ok(mock)
    mock.get(url__startswith=BASE).mock(return_value=httpx.Response(206))
    mock.post(IMAGES_API).mock(return_value=httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]}))
    for route in mock.routes:
        route.side_effect = count_and(route.return_value)


@pytest.mark.parametrize("make", [_image, _video])
@pytest.mark.parametrize("swap_at", [1, 2, 3, 4])
async def test_a_swap_during_the_run_changes_nothing(place, make, swap_at):
    node, ctx, inputs, config = make(place)
    await node.quote(ctx, inputs, config)
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as mock:
        _answers(mock, place, swap_at)
        await node.run(ctx, inputs, config)
    if (place.top / "frames").is_symlink():
        place.swap()
    assert place.files(place.private) == place.before
    made = place.files(place.top)
    assert made[f"hosted/{hashlib.sha256(OWN).hexdigest()}.png"] == OWN
    assert ("frames/stills/end.png" if make is _image else "clips/001-cat.mp4") in made


@pytest.mark.parametrize("make", [_image, _video])
async def test_a_swap_before_the_quote_or_the_run_is_refused_and_nothing_is_sent(place, make):
    node, ctx, inputs, config = make(place)
    place.swap()
    with respx.mock(assert_all_mocked=True):
        with pytest.raises(NodeError, match="the folder cannot be opened"):
            await node.quote(ctx, inputs, config)
        place.swap()
        await node.quote(ctx, inputs, config)
        place.swap()
        with pytest.raises(NodeError, match="the folder cannot be opened.*nothing was sent"):
            await node.run(ctx, inputs, config)
    assert place.files(place.private) == place.before


@pytest.mark.parametrize("make", [_image, _video])
async def test_no_descriptor_is_left_open(place, make):
    node, ctx, inputs, config = make(place)
    before = len(os.listdir("/dev/fd"))
    for _ in range(5):
        await node.quote(ctx, inputs, config)
        with respx.mock(assert_all_mocked=True):
            with pytest.raises(Exception):
                await node.run(ctx, inputs, config)
    assert len(os.listdir("/dev/fd")) == before
