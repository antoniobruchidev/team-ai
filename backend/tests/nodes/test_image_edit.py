"""The paid image edit node: priced on the card, one submission per approval. Every provider
call is a respx mock with assert_all_mocked=True: no test reaches the network or spends money."""

import base64
import json

import httpx
import pytest
import respx

from app.nodes.base import NodeError, StorageMount
from app.nodes.builtin.image_edit import IMAGES_API, ImageEdit
from app.nolinks import Folder
from app.providers.base import Usage
from app.providers.catalog import ModelInfo
from app.store.secrets import SecretStore
from media_catalog import UsageRecorder, media_catalog

BASE = "https://frames.test/f/"
PNG = b"\x89PNG\r\n\x1a\n" + b"edited"


class Ctx(UsageRecorder):
    def __init__(self, mounts, catalog=None):
        super().__init__(catalog or media_catalog())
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


# ---------------------------------------------------------------- prices from the model catalog


async def test_image_edit_price_from_catalog(ctx, dirs):
    ctx.catalog = media_catalog(ModelInfo(id="black-forest-labs/FLUX.1-kontext-pro", provider="together",
                                          per_image=0.05))
    n, c = ImageEdit(), cfg()
    q = await n.quote(ctx, {"spec": spec()}, c)
    assert q.cost_usd == pytest.approx(0.05)
    assert any("$0.050 per call" in line for line in q.lines)
    with respx.mock(assert_all_mocked=True) as m:
        ok_response(m)
        out = await n.run(ctx, {"spec": spec()}, c)
    assert out["cost"] == pytest.approx(0.05)
    assert ctx.cost == pytest.approx(0.05)


async def test_image_edit_config_price_overrides(ctx, dirs):
    n, c = ImageEdit(), cfg(price_per_image=0.2)
    q = await n.quote(ctx, {"spec": spec()}, c)
    assert q.cost_usd == pytest.approx(0.2)
    with respx.mock(assert_all_mocked=True) as m:
        ok_response(m)
        out = await n.run(ctx, {"spec": spec()}, c)
    assert out["cost"] == pytest.approx(0.2)
    assert ctx.cost == pytest.approx(0.2)  # the run counts what the card showed


async def test_image_edit_unpriced_refused(ctx, dirs):
    ctx.catalog = media_catalog(drop=("black-forest-labs/FLUX.1-kontext-pro",))
    with respx.mock(assert_all_mocked=True):  # any request would fail the test
        with pytest.raises(NodeError, match="model black-forest-labs/FLUX.1-kontext-pro: no known price; "
                                            "set price_per_image in the config"):
            await ImageEdit().quote(ctx, {"spec": spec()}, cfg())
    assert ctx.usages == []
    assert list(dirs["hosted"].iterdir()) == []


async def test_image_edit_free_model_runs_at_zero(ctx, dirs):
    ctx.catalog = media_catalog(ModelInfo(id="black-forest-labs/FLUX.1-kontext-pro", provider="together", free=True))
    q = await ImageEdit().quote(ctx, {"spec": spec()}, cfg())
    assert q.cost_usd == 0


async def test_image_edit_free_model_with_zeroed_prices_runs_at_zero(ctx, dirs):
    ctx.catalog = media_catalog(ModelInfo(id="black-forest-labs/FLUX.1-kontext-pro", provider="together", free=True,
                                          per_image=0, per_input_image=0))
    assert ctx.catalog.find("together", "black-forest-labs/FLUX.1-kontext-pro").media is True
    q = await ImageEdit().quote(ctx, {"spec": spec()}, cfg())
    assert q.cost_usd == 0


# ---------------------------------------------------------------- DeepInfra nano-banana-2

DEEPINFRA_API = "https://api.deepinfra.com/v1/inference/google/nano-banana-2"


def png_of(size, color=(10, 20, 30)):
    """PNG magic + an IHDR of this size + the colour as a payload: enough for the node, no decoder needed."""
    ihdr = size[0].to_bytes(4, "big") + size[1].to_bytes(4, "big") + bytes(5)
    return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + ihdr + bytes(color)


def real_png(size, color=(10, 20, 30)):
    import io

    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture
def di(dirs):
    ImageEdit.secrets.set("DEEPINFRA_TOKEN", "tok-di-456")
    (dirs["frames"] / "last.png").write_bytes(png_of((1280, 720)))
    (dirs["frames"] / "placard.png").write_bytes(png_of((200, 100), (200, 0, 0)))
    (dirs["frames"] / "back.png").write_bytes(png_of((200, 100), (0, 200, 0)))


def di_cfg(**over):
    return ImageEdit.Config(provider="deepinfra", hosted_base_url=BASE, **over)


def di_spec(**over):
    return spec(**over)


def di_ok(respx_mock, size=(1392, 752)):
    data = png_of(size)
    return respx_mock.post(DEEPINFRA_API).mock(return_value=httpx.Response(
        200, json={"images": ["data:image/png;base64," + base64.b64encode(data).decode()]}))


# in_schema of GeminiProImageIn, copied from DeepInfra's model record (2026-11-01)
PUBLISHED_IN_SCHEMA = {"prompt", "image", "aspect_ratio", "seed", "webhook"}


async def test_deepinfra_quote_prices_the_input_image_too(ctx, di):
    with respx.mock(assert_all_mocked=True):
        q = await ImageEdit().quote(ctx, {"spec": di_spec()}, di_cfg())
    assert q.cost_usd == pytest.approx(0.134)  # 1K output ($0.067) + one input image (1120 tokens, $0.067)
    assert any("input image" in line for line in q.lines)


async def test_image_edit_reports_usage_on_success(ctx, dirs, di):
    n, c = ImageEdit(), di_cfg()
    await n.quote(ctx, {"spec": di_spec()}, c)
    assert ctx.usages == []  # the card is free
    with respx.mock(assert_all_mocked=True) as m:
        di_ok(m, size=(1280, 720))
        await n.run(ctx, {"spec": di_spec()}, c)
    assert ctx.usages == [(Usage(images=1, input_images=1), "google/nano-banana-2", "deepinfra")]
    assert ctx.cost == pytest.approx(0.067 * 2)


async def test_deepinfra_run_sends_the_source_inline_as_a_data_url(ctx, dirs, di):
    n, c = ImageEdit(), di_cfg(aspect_ratio="16:9")
    await n.quote(ctx, {"spec": di_spec()}, c)
    with respx.mock(assert_all_mocked=True) as m:  # no hosted-URL fetch is mocked: none may happen
        post = m.post(DEEPINFRA_API).mock(return_value=httpx.Response(
            200, json={"images": ["data:image/png;base64," + base64.b64encode(png_of((1280, 720))).decode()]}))
        out = await n.run(ctx, {"spec": di_spec()}, c)
    sent = json.loads(post.calls[0].request.content)
    assert set(sent) <= PUBLISHED_IN_SCHEMA
    assert sent["prompt"] == "add a placard on the floor" and sent["aspect_ratio"] == "16:9"
    assert sent["image"] == "data:image/png;base64," + base64.b64encode(png_of((1280, 720))).decode()
    assert list(dirs["hosted"].iterdir()) == []
    assert post.calls[0].request.headers["authorization"] == "Bearer tok-di-456"
    path = out["image"]["path"]
    assert path.startswith("stills/end.") and path != "stills/end.png"
    assert (dirs["frames"] / path).read_bytes() == png_of((1280, 720))
    assert out["cost"] == pytest.approx(0.134)


async def test_deepinfra_body_with_a_key_outside_the_schema_fails_closed(ctx, di, monkeypatch):
    from app.nodes.builtin import image_edit
    monkeypatch.setitem(image_edit.DEEPINFRA_IN_SCHEMA, image_edit.DEEPINFRA_MODEL, frozenset({"prompt"}))
    with respx.mock(assert_all_mocked=True):
        with pytest.raises(NodeError, match="in_schema"):
            await ImageEdit().quote(ctx, {"spec": di_spec()}, di_cfg())


async def test_deepinfra_result_is_sized_to_the_source_frame(ctx, dirs, di):
    pytest.importorskip("PIL")
    from PIL import Image
    (dirs["frames"] / "last.png").write_bytes(real_png((1280, 720)))
    n, c = ImageEdit(), di_cfg()
    await n.quote(ctx, {"spec": di_spec()}, c)
    with respx.mock(assert_all_mocked=True) as m:
        m.post(DEEPINFRA_API).mock(return_value=httpx.Response(200, json={"images": [
            base64.b64encode(real_png((1392, 752))).decode()]}))
        out = await n.run(ctx, {"spec": di_spec()}, c)
    with Image.open(dirs["frames"] / out["image"]["path"]) as img:
        assert img.size == (1280, 720)


def test_a_source_that_is_no_usual_picture_is_refused_when_the_result_is_sized(dirs, monkeypatch):
    pytest.importorskip("PIL")
    from PIL import EpsImagePlugin
    started = []
    monkeypatch.setattr(EpsImagePlugin, "Ghostscript", lambda *a, **kw: started.append(a))
    (dirs["frames"] / "a.jpg").write_bytes(b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 64 64\n%%EndComments\nshowpage\n%%EOF\n")
    with Folder(dirs["frames"]) as frames, pytest.raises(NodeError, match="could not be sized"):
        ImageEdit._fit(real_png((10, 10)), frames, "a.jpg")
    assert not started


async def test_deepinfra_redo_gets_a_new_name(ctx, dirs, di):
    n, c = ImageEdit(), di_cfg()
    paths = []
    for color in ((1, 2, 3), (4, 5, 6)):
        await n.quote(ctx, {"spec": di_spec()}, c)
        with respx.mock(assert_all_mocked=True) as m:
            m.post(DEEPINFRA_API).mock(return_value=httpx.Response(200, json={"images": [
                base64.b64encode(png_of((1280, 720), color)).decode()]}))
            paths.append((await n.run(ctx, {"spec": di_spec()}, c))["image"]["path"])
    assert paths[0] != paths[1]
    assert all((dirs["frames"] / p).exists() for p in paths)


async def test_deepinfra_needs_its_own_secret(ctx, di, tmp_path, monkeypatch):
    monkeypatch.setattr(ImageEdit, "secrets", SecretStore(tmp_path / "empty.json"))
    with pytest.raises(NodeError, match="DEEPINFRA_TOKEN"):
        await ImageEdit().quote(ctx, {"spec": di_spec()}, di_cfg())


@pytest.mark.parametrize("make_cfg", [di_cfg, cfg])
async def test_refs_are_rejected_before_any_paid_call(ctx, di, make_cfg):
    with respx.mock(assert_all_mocked=True):  # any request would fail the test
        with pytest.raises(NodeError, match="refs are not supported"):
            await ImageEdit().quote(ctx, {"spec": spec(refs=["placard.png"])}, make_cfg())


async def test_failed_sizing_keeps_the_paid_raw_result(ctx, dirs, di, monkeypatch):
    def boom(data, *_):
        raise ImportError("No module named 'PIL'")
    monkeypatch.setattr(ImageEdit, "_fit", staticmethod(boom))
    n, c = ImageEdit(), di_cfg()
    await n.quote(ctx, {"spec": di_spec()}, c)
    with respx.mock(assert_all_mocked=True) as m:
        di_ok(m)
        with pytest.raises(NodeError, match="raw result is saved"):
            await n.run(ctx, {"spec": di_spec()}, c)
    assert list((dirs["frames"] / "stills").glob("end.raw.*.png"))


@pytest.mark.parametrize("reply", [
    httpx.ReadTimeout("slow"),
    httpx.Response(500, text="oops"),
    httpx.Response(200, text="not json"),
])
async def test_image_edit_maybe_billed_counts_the_quoted_price(ctx, dirs, reply):
    n, c = ImageEdit(), cfg()
    await n.quote(ctx, {"spec": spec()}, c)
    with respx.mock(assert_all_mocked=True) as m:
        m.get(url__startswith=BASE).mock(return_value=httpx.Response(206))
        route = m.post(IMAGES_API)
        route.mock(side_effect=reply) if isinstance(reply, Exception) else route.mock(return_value=reply)
        with pytest.raises(NodeError, match="may have been billed"):
            await n.run(ctx, {"spec": spec()}, c)
    assert ctx.usages == [(Usage(images=1, input_images=1, reported_cost=0.04),
                           "black-forest-labs/FLUX.1-kontext-pro", "together")]
    assert ctx.cost == pytest.approx(0.04)


async def test_image_edit_refused_counts_nothing(ctx, dirs):
    n, c = ImageEdit(), cfg()
    await n.quote(ctx, {"spec": spec()}, c)
    with respx.mock(assert_all_mocked=True) as m:
        m.get(url__startswith=BASE).mock(return_value=httpx.Response(206))
        m.post(IMAGES_API).mock(return_value=httpx.Response(400, text="bad"))
        with pytest.raises(NodeError, match="not billed"):
            await n.run(ctx, {"spec": spec()}, c)
    assert ctx.usages == []
