import copy
import json

import httpx
import pytest
import respx

from app.render import providers as P
from app.providers.catalog import ModelInfo
from app.render.providers import (
    PROVIDERS, SEEDANCE, WAN, Ambiguous, Rejected, SpecError,
)
from media_catalog import media_catalog

TOKEN = "sk-secret-123"


def sd(**over):
    p = {"model": "ByteDance/Seedance-2.5", "prompt": "a cat", "resolution": "720p",
         "seconds": "4", "media": {"frame_images": [{"input_image": "https://h/a.png"}]}}
    p.update(over)
    return p


def wan(**over):
    p = {"prompt": "a cat", "first_frame": "https://h/a.png"}
    p.update(over)
    return p


SD_BAD = [
    (dict(model="other"), "model"),
    (dict(prompt=""), "prompt"),
    (dict(resolution="1080p"), "resolution"),
    (dict(seconds=4), "integer string"),
    (dict(seconds="4.5"), "integer string"),
    (dict(seconds="04"), "integer string"),
    (dict(seconds="3"), "between 4 and 30"),
    (dict(seconds="31"), "between 4 and 30"),
    (dict(media={}), "frame_images"),
    (dict(media={"frame_images": []}), "1 or 2"),
    (dict(media={"frame_images": [{"input_image": "x"}] * 3}), "1 or 2"),
    (dict(media={"frame_images": [{"input_image": ""}]}), "input_image"),
    (dict(media={"frame_images": [{"input_image": "data:" + "a" * 61440}]}), "61440"),
    (dict(extra=1), "unknown field"),
]

WAN_BAD = [
    (dict(prompt=""), "prompt is required"),
    (dict(prompt="x" * 5001), "5000"),
    (dict(negative_prompt="x" * 501), "500"),
    (dict(duration=1), "between 2 and 15"),
    (dict(duration=16), "between 2 and 15"),
    (dict(duration=True), "between 2 and 15"),
    (dict(duration="5"), "between 2 and 15"),
    (dict(resolution="480P"), "resolution"),
    (dict(seed=-1), "seed"),
    (dict(seed=2147483648), "seed"),
    (dict(prompt_extend="no"), "prompt_extend"),
    (dict(watermark=1), "watermark"),
    (dict(first_clip="https://h/c.mp4"), "exactly one"),
    (dict(first_frame="data:" + "a" * 61440), "61440"),
    (dict(extra=1), "unknown field"),
]


@pytest.mark.parametrize("over,msg", SD_BAD)
def test_seedance_validation(over, msg):
    with pytest.raises(SpecError, match=msg):
        SEEDANCE.validate(sd(**over))


@pytest.mark.parametrize("over,msg", WAN_BAD)
def test_wan_validation(over, msg):
    with pytest.raises(SpecError, match=msg):
        WAN.validate(wan(**over))


def test_wan_needs_a_start():
    p = wan()
    del p["first_frame"]
    with pytest.raises(SpecError, match="exactly one"):
        WAN.validate(p)


def test_valid_specs_and_boundaries():
    SEEDANCE.validate(sd(seconds="30"))
    WAN.validate(wan(duration=15, seed=2147483647, negative_prompt="x" * 500))
    p = wan(first_clip="https://h/c.mp4")
    del p["first_frame"]
    WAN.validate(p)


CAT = media_catalog()


def test_estimates():
    assert SEEDANCE.estimate(sd(), CAT) == pytest.approx(0.996)
    assert SEEDANCE.estimate(sd(resolution="480p", seconds="10"), CAT) == pytest.approx(1.15)
    assert WAN.estimate(wan(resolution="720P", duration=5), CAT) == pytest.approx(0.5)
    assert WAN.estimate(wan(resolution="1080P", duration=10), CAT) == pytest.approx(1.5)
    assert WAN.estimate(wan(), CAT) == pytest.approx(0.5)  # defaults


def test_video_estimate_from_catalog():
    cat = media_catalog(
        ModelInfo(id="ByteDance/Seedance-2.5", provider="together", per_second={"480p": 0.2, "720p": 0.3}),
        ModelInfo(id="Wan-AI/Wan2.7-I2V", provider="deepinfra", per_second=0.12),
    )
    assert SEEDANCE.estimate(sd(), cat) == pytest.approx(1.2)
    assert SEEDANCE.estimate(sd(resolution="480p", seconds="10"), cat) == pytest.approx(2.0)
    assert WAN.estimate(wan(resolution="1080P", duration=10), cat) == pytest.approx(1.2)  # one flat price
    assert (SEEDANCE.catalog_provider, SEEDANCE.model(sd())) == ("together", "ByteDance/Seedance-2.5")
    assert (WAN.catalog_provider, WAN.model(wan())) == ("deepinfra", "Wan-AI/Wan2.7-I2V")


def test_video_estimate_without_a_price_is_none():
    assert SEEDANCE.estimate(sd(), media_catalog(drop=("ByteDance/Seedance-2.5",))) is None
    only_480 = media_catalog(ModelInfo(id="ByteDance/Seedance-2.5", provider="together",
                                       per_second={"480p": 0.115}))
    assert SEEDANCE.estimate(sd(), only_480) is None  # 720p has no price
    assert SEEDANCE.estimate(sd(resolution="480p"), only_480) == pytest.approx(0.46)
    assert WAN.estimate(wan(), media_catalog(drop=("Wan-AI/Wan2.7-I2V",))) is None


def test_registry():
    assert PROVIDERS == {"seedance": SEEDANCE, "wan": WAN}
    assert (SEEDANCE.secret, WAN.secret) == ("TOGETHER_API_KEY", "DEEPINFRA_TOKEN")


def test_with_urls_replaces_only_frame_fields():
    p = sd(media={"frame_images": [{"input_image": "a.png", "frame": 0}, {"input_image": "b.png"}]})
    before = copy.deepcopy(p)
    assert SEEDANCE.frame_fields(p) == [
        ("media.frame_images[0].input_image", "a.png"), ("media.frame_images[1].input_image", "b.png")]
    out = SEEDANCE.with_urls(p, {"media.frame_images[1].input_image": "https://h/b"})
    assert p == before
    assert out["media"]["frame_images"][1]["input_image"] == "https://h/b"
    assert out["media"]["frame_images"][0] == {"input_image": "a.png", "frame": 0}
    assert out["prompt"] == p["prompt"]
    with pytest.raises(SpecError):
        SEEDANCE.with_urls(p, {"prompt": "evil"})
    w = wan(last_frame="l.png")
    assert WAN.frame_fields(w) == [("first_frame", "https://h/a.png"), ("last_frame", "l.png")]
    out = WAN.with_urls(w, {"last_frame": "https://h/l"})
    assert out == {**w, "last_frame": "https://h/l"}
    with pytest.raises(SpecError):
        WAN.with_urls(w, {"prompt": "evil"})


# ------------------------------------------------------------ network

CASES = [(SEEDANCE, P.SEEDANCE_API, sd), (WAN, P.WAN_API, wan)]


@pytest.fixture
def mock():
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as m:
        yield m


@pytest.mark.parametrize("prov,url,make", CASES)
@pytest.mark.parametrize("status", [400, 401, 402, 422, 429])
async def test_4xx_is_rejected(mock, prov, url, make, status):
    route = mock.post(url).respond(status, text=f"nope, echoed {TOKEN}")
    async with httpx.AsyncClient() as c:
        with pytest.raises(Rejected) as ei:
            await prov.submit(make(), TOKEN, c)
    assert route.call_count == 1
    assert TOKEN not in ei.value.detail and TOKEN not in str(ei.value)


@pytest.mark.parametrize("prov,url,make", CASES)
@pytest.mark.parametrize("fail", [
    httpx.Response(500, text=f"boom {TOKEN}"), httpx.Response(503),
    httpx.ReadTimeout("t"), httpx.ConnectTimeout("t"),
    httpx.ReadError("r"), httpx.RemoteProtocolError("p"), httpx.ConnectError("c"),
])
async def test_5xx_and_timeout_are_ambiguous_and_never_retried(mock, prov, url, make, fail):
    route = mock.post(url)
    route.side_effect = fail
    async with httpx.AsyncClient() as c:
        with pytest.raises(Ambiguous) as ei:
            await prov.submit(make(), TOKEN, c)
    assert route.call_count == 1
    assert TOKEN not in ei.value.detail and TOKEN not in str(ei.value)
    assert "Authorization" not in ei.value.detail and "Bearer" not in ei.value.detail


@pytest.mark.parametrize("prov,url,make,body", [
    (SEEDANCE, P.SEEDANCE_API, sd, {"status": "queued"}),  # no id
    (WAN, P.WAN_API, wan, {"request_id": "r"}),  # no video_url
    (WAN, P.WAN_API, wan, None),  # not json
])
async def test_malformed_success_is_ambiguous(mock, prov, url, make, body):
    if body:
        mock.post(url).respond(200, json=body)
    else:
        mock.post(url).respond(200, text="<html>")
    async with httpx.AsyncClient() as c:
        with pytest.raises(Ambiguous):
            await prov.submit(make(), TOKEN, c)


@pytest.mark.parametrize("prov,url,make", CASES)
async def test_invalid_spec_sends_nothing(mock, prov, url, make):
    route = mock.post(url)
    async with httpx.AsyncClient() as c:
        with pytest.raises(SpecError):
            await prov.submit(make(prompt=""), TOKEN, c)
    assert route.call_count == 0


@pytest.mark.parametrize("prov,url,make", CASES)
async def test_blank_token_sends_nothing(mock, prov, url, make):
    route = mock.post(url)
    async with httpx.AsyncClient() as c:
        with pytest.raises(Rejected):
            await prov.submit(make(), "  ", c)
    assert route.call_count == 0


async def test_wan_submit_success_sends_defaults_and_auth(mock):
    route = mock.post(P.WAN_API).respond(200, json={
        "video_url": "https://signed/v.mp4", "request_id": "r1", "inference_status": {"cost": 0.5}})
    async with httpx.AsyncClient() as c:
        out = await WAN.submit(wan(), TOKEN, c)
    assert out == P.Outcome("https://signed/v.mp4", "r1", 0.5, "completed", None)
    req = route.calls[0].request
    assert req.headers["authorization"] == f"Bearer {TOKEN}"
    assert json.loads(req.content) == {
        "prompt": "a cat", "first_frame": "https://h/a.png",
        "duration": 5, "resolution": "720P", "prompt_extend": False, "watermark": False}


async def test_wan_poll_not_implemented():
    async with httpx.AsyncClient() as c:
        with pytest.raises(NotImplementedError):
            await WAN.poll("x", TOKEN, c)


async def test_seedance_submit_returns_job(mock):
    route = mock.post(P.SEEDANCE_API).respond(200, json={"id": "job_1", "status": "queued"})
    async with httpx.AsyncClient() as c:
        out = await SEEDANCE.submit(sd(), TOKEN, c)
    assert (out.job_id, out.status, out.video_url) == ("job_1", "queued", None)
    assert json.loads(route.calls[0].request.content) == sd()


async def test_poll_returns_completed_outcome(mock):
    mock.get(f"{P.SEEDANCE_API}/job_1").respond(
        200, json={"id": "job_1", "status": "completed", "outputs": {"video_url": "https://v/x.mp4"}})
    async with httpx.AsyncClient() as c:
        out = await SEEDANCE.poll("job_1", TOKEN, c)
    assert out == P.Outcome("https://v/x.mp4", "job_1", None, "completed", None)


async def test_poll_failed_and_never_rejected(mock):
    mock.get(f"{P.SEEDANCE_API}/j").respond(200, json={"status": "failed", "error": "bad"})
    mock.get(f"{P.SEEDANCE_API}/k").respond(404)
    mock.get(f"{P.SEEDANCE_API}/t").mock(side_effect=httpx.ReadTimeout("t"))
    async with httpx.AsyncClient() as c:
        out = await SEEDANCE.poll("j", TOKEN, c)
        assert (out.status, out.error, out.job_id) == ("failed", "bad", "j")
        for jid in ("k", "t"):
            with pytest.raises(Ambiguous):
                await SEEDANCE.poll(jid, TOKEN, c)
        with pytest.raises(SpecError):
            await SEEDANCE.poll("../x", TOKEN, c)


def test_estimate_never_keyerrors():
    with pytest.raises(SpecError):
        WAN.estimate(wan(resolution="480P"), CAT)
    bad = sd()
    del bad["resolution"]
    with pytest.raises(SpecError):
        SEEDANCE.estimate(bad, CAT)
    with pytest.raises(SpecError):
        SEEDANCE.estimate(sd(resolution="480P"), CAT)


async def test_poll_blank_token_sends_nothing(mock):
    route = mock.get(f"{P.SEEDANCE_API}/j")
    async with httpx.AsyncClient() as c:
        with pytest.raises(SpecError):
            await SEEDANCE.poll("j", " ", c)
    assert route.call_count == 0


def test_wan_chain_payload():
    p = {"prompt": "a cat", "first_clip": "clip.mp4", "duration": 8}
    WAN.validate(p)
    assert WAN.frame_fields(p) == [("first_clip", "clip.mp4")]
    out = WAN.with_urls(p, {"first_clip": "https://h/c.mp4"})
    assert out["first_clip"] == "https://h/c.mp4" and "first_frame" not in out
    WAN.validate(out)
    with pytest.raises(SpecError, match="exactly one"):
        WAN.validate({**out, "first_frame": "https://h/a.png"})


@pytest.mark.parametrize("prov,url,make,resp,kept", [
    (SEEDANCE, P.SEEDANCE_API, sd, dict(json={"status": "queued", "ref": f"Q-77 {TOKEN}"}), "Q-77"),
    (WAN, P.WAN_API, wan, dict(json={"request_id": "req-55", "note": f"Bearer {TOKEN}"}), "req-55"),
    (SEEDANCE, P.SEEDANCE_API, sd, dict(text=f"<html>job J-9 {TOKEN}</html>"), "J-9"),
    (WAN, P.WAN_API, wan, dict(text=f"<html>req R-3 {TOKEN}</html>"), "R-3"),
    (WAN, P.WAN_API, wan, dict(json=["req-L1", TOKEN]), "req-L1"),
    (SEEDANCE, P.SEEDANCE_API, sd, dict(text="x" * 5000 + "TAIL"), "xxxx"),
])
async def test_unexpected_2xx_keeps_a_redacted_capped_body(mock, prov, url, make, resp, kept):
    mock.post(url).respond(200, **resp)
    async with httpx.AsyncClient() as c:
        with pytest.raises(Ambiguous) as ei:
            await prov.submit(make(), TOKEN, c)
    detail = ei.value.detail
    assert kept in detail
    assert TOKEN not in detail and TOKEN not in str(ei.value)
    body = detail.split("body: ", 1)[1]
    assert len(body) <= 1000 and "TAIL" not in detail
