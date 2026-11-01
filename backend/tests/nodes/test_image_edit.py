"""The paid image edit node: priced on the card, one submission per approval. Every provider
call is a respx mock with assert_all_mocked=True: no test reaches the network or spends money."""

import base64
import json

import httpx
import pytest
import respx

from app.nodes.base import NodeError, StorageMount
from app.nodes.builtin.image_edit import IMAGES_API, ImageEdit
from app.store.secrets import SecretStore

BASE = "https://frames.test/f/"
PNG = b"\x89PNG\r\n\x1a\n" + b"edited"


class Ctx:
    def __init__(self, mounts):
        self._mounts = mounts
        self._state: dict = {}
        self.logs: list[str] = []

    def log(self, msg, level="info"):
        self.logs.append(msg)

    def run_state(self):
        return self._state

    def storage_mounts(self, node_type, config):
        return list(self._mounts)


@pytest.fixture
def dirs(tmp_path):
    d = {name: tmp_path / name for name in ("frames", "hosted")}
    for p in d.values():
        p.mkdir()
    (d["frames"] / "last.png").write_bytes(b"\x89PNG\r\n\x1a\nsource")
    return d


@pytest.fixture
def ctx(dirs):
    return Ctx([StorageMount(port, path, f"/storage/{port}", True, 10 * 1024 ** 3, "folder",
                             storage_id=f"s-{port}") for port, path in dirs.items()])


@pytest.fixture(autouse=True)
def wired(monkeypatch, tmp_path):
    store = SecretStore(tmp_path / "secrets.json")
    store.set("TOGETHER_API_KEY", "tok-together-123")
    monkeypatch.setattr(ImageEdit, "secrets", store)
    monkeypatch.setattr(ImageEdit, "client_factory", httpx.AsyncClient)


def spec(**over):
    s = {"image": "last.png", "instruction": "add a placard on the floor", "out": "stills/end.png"}
    s.update(over)
    return s


def cfg(**over):
    return ImageEdit.Config(hosted_base_url=BASE, **over)


def ok_response(respx_mock, data=PNG):
    respx_mock.get(url__startswith=BASE).mock(return_value=httpx.Response(206))
    return respx_mock.post(IMAGES_API).mock(return_value=httpx.Response(
        200, json={"data": [{"b64_json": base64.b64encode(data).decode()}]}))


async def test_quote_is_free_and_priced(ctx, dirs):
    with respx.mock(assert_all_mocked=True):  # any request would fail the test
        q = await ImageEdit().quote(ctx, {"spec": spec()}, cfg())
    assert q.cost_usd == 0.04
    assert not (dirs["frames"] / "stills").exists()
    assert list(dirs["hosted"].iterdir()) == []


async def test_run_writes_png_and_outputs_ref(ctx, dirs):
    n, c = ImageEdit(), cfg()
    await n.quote(ctx, {"spec": spec()}, c)
    with respx.mock(assert_all_mocked=True) as m:
        post = ok_response(m)
        out = await n.run(ctx, {"spec": spec()}, c)
    assert out["image"] == {"storage": "s-frames", "path": "stills/end.png"}
    assert out["cost"] == 0.04
    assert (dirs["frames"] / "stills" / "end.png").read_bytes() == PNG
    sent = json.loads(post.calls[0].request.content)
    assert sent["prompt"] == "add a placard on the floor"
    assert sent["image_url"].startswith(BASE)
    assert post.calls[0].request.headers["authorization"] == "Bearer tok-together-123"


async def test_redo_keeps_earlier_still_as_take(ctx, dirs):
    n, c = ImageEdit(), cfg()
    for data in (b"\x89PNG\r\n\x1a\none", PNG):
        await n.quote(ctx, {"spec": spec()}, c)
        with respx.mock(assert_all_mocked=True) as m:
            ok_response(m, data)
            await n.run(ctx, {"spec": spec()}, c)
    d = dirs["frames"] / "stills"
    assert (d / "end.png").read_bytes() == PNG
    assert (d / "end.take1.png").read_bytes().endswith(b"one")


async def test_run_without_quote_sends_nothing(ctx):
    with respx.mock(assert_all_mocked=True):
        with pytest.raises(NodeError, match="no quote"):
            await ImageEdit().run(ctx, {"spec": spec()}, cfg())


async def test_run_after_spec_change_sends_nothing(ctx):
    n, c = ImageEdit(), cfg()
    await n.quote(ctx, {"spec": spec()}, c)
    with respx.mock(assert_all_mocked=True):
        with pytest.raises(NodeError, match="changed since the approved card"):
            await n.run(ctx, {"spec": spec(instruction="something else")}, c)


async def test_provider_refusal_is_not_billed_and_writes_nothing(ctx, dirs):
    n, c = ImageEdit(), cfg()
    await n.quote(ctx, {"spec": spec()}, c)
    with respx.mock(assert_all_mocked=True) as m:
        m.get(url__startswith=BASE).mock(return_value=httpx.Response(206))
        m.post(IMAGES_API).mock(return_value=httpx.Response(400, text="bad"))
        with pytest.raises(NodeError, match="not billed"):
            await n.run(ctx, {"spec": spec()}, c)
    assert not (dirs["frames"] / "stills").exists()


async def test_server_error_is_not_retried(ctx):
    n, c = ImageEdit(), cfg()
    await n.quote(ctx, {"spec": spec()}, c)
    with respx.mock(assert_all_mocked=True) as m:
        m.get(url__startswith=BASE).mock(return_value=httpx.Response(206))
        post = m.post(IMAGES_API).mock(return_value=httpx.Response(500, text="boom"))
        with pytest.raises(NodeError, match="may have been billed"):
            await n.run(ctx, {"spec": spec()}, c)
    assert post.call_count == 1


async def test_non_png_response_writes_nothing(ctx, dirs):
    n, c = ImageEdit(), cfg()
    await n.quote(ctx, {"spec": spec()}, c)
    with respx.mock(assert_all_mocked=True) as m:
        ok_response(m, b"not a png")
        with pytest.raises(NodeError, match="no PNG"):
            await n.run(ctx, {"spec": spec()}, c)
    assert not (dirs["frames"] / "stills").exists()


@pytest.mark.parametrize("over,match", [
    ({"image": "../x.png"}, "no '..'"),
    ({"image": "missing.png"}, "does not exist"),
    ({"out": "../x.png"}, "no '..'"),
    ({"out": "/abs.png"}, "relative"),
    ({"out": "x.jpg"}, r"\.png"),
    ({"out": "last.png"}, "differ"),
    ({"instruction": " "}, "instruction"),
])
async def test_bad_spec_fails_the_quote(ctx, over, match):
    with pytest.raises(NodeError, match=match):
        await ImageEdit().quote(ctx, {"spec": spec(**over)}, cfg())


async def test_unknown_model_needs_a_price(ctx):
    with pytest.raises(NodeError, match="price_per_image"):
        await ImageEdit().quote(ctx, {"spec": spec()}, cfg(model="some/other"))
    q = await ImageEdit().quote(ctx, {"spec": spec()}, cfg(model="some/other", price_per_image=0.1))
    assert q.cost_usd == 0.1
