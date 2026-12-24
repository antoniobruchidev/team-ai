"""The paid video render node: priced on the card, one submission per approval, it2v's ledger.

Every provider call is a respx mock with assert_all_mocked=True: no test reaches the network
or spends money.
"""

import asyncio
import hashlib
import json
import os
from pathlib import Path

import httpx
import pytest
import respx
from pydantic import BaseModel

from sandbox_fake import _keys
from app.config import Settings
from app.engine import runner as runner_mod
from app.engine.codegate import CodeGate
from app.engine.graph import Edge, Node, Workflow
from app.engine.runner import RunManager
from app.nodes.base import NodeError, NodeType, Port, StorageMount
from app.nodes.builtin import register_builtin
from app.nodes.builtin import video_render as vr
from app.nodes.builtin.video_render import VideoRender
from app.nodes.registry import Registry
from app.nolinks import Folder
from app.providers.base import Usage
from app.providers.catalog import Catalog, ModelInfo
from app.render import ledger
from app.render.providers import SEEDANCE_API, WAN_API
from app.store.runs import RunStore
from app.store.secrets import SecretStore
from media_catalog import UsageRecorder, media_catalog
from tests.engine.test_tool_edges import (  # noqa: F401
    FakeEscalations, _call, _done, _finished, _requested, provider,
)

BASE = "https://frames.test/f/"
JOB = "job-1"
JOB_URL = f"{SEEDANCE_API}/{JOB}"
CDN = "https://cdn.test/v.mp4"
WAN_CDN = "https://cdn.test/w.mp4"
FRAME = b"\x89PNG frame bytes"


# ---------------------------------------------------------------- fixtures


class Ctx(UsageRecorder):
    """A RunContext stand-in: one per run, so run_state lasts for one run."""

    def __init__(self, mounts, catalog=None):
        super().__init__(catalog or media_catalog())
        self.run_id = "r1"
        self.node_id = "render"
        self.iteration = 0
        self.goal = None
        self.logs: list[str] = []
        self._mounts = mounts
        self._state: dict = {}

    def log(self, msg, level="info"):
        self.logs.append(msg)

    def cancelled(self):
        return False

    def run_state(self):
        return self._state

    def storage_mounts(self, node_type, config):
        return list(self._mounts)


@pytest.fixture
def dirs(tmp_path):
    d = {name: tmp_path / name for name in ("runs", "clips", "frames", "hosted")}
    for p in d.values():
        p.mkdir()
    (d["frames"] / "a.png").write_bytes(FRAME)
    return d


@pytest.fixture
def mounts(dirs):
    return [
        StorageMount(port, path, f"/storage/{port}", port != "frames", 10 * 1024 ** 3, "folder",
                     storage_id=f"s-{port}")
        for port, path in dirs.items()
    ]


@pytest.fixture
def store(tmp_path):
    s = SecretStore(tmp_path / "secrets.json")
    s.set("TOGETHER_API_KEY", "tok-together-123")
    s.set("DEEPINFRA_TOKEN", "tok-deepinfra-456")
    return s


@pytest.fixture(autouse=True)
def wired(monkeypatch, store):
    monkeypatch.setattr(VideoRender, "secrets", store)
    monkeypatch.setattr(VideoRender, "client_factory", httpx.AsyncClient)
    monkeypatch.setattr(vr, "DOWNLOAD_BACKOFF_S", 0.0)


def sd_spec(**over):
    spec = {
        "id": "001-cat", "brief": "a cat walks", "chain_from": None, "notes": "first take",
        "payload": {
            "model": "ByteDance/Seedance-2.5", "prompt": "a cat walks", "resolution": "720p",
            "seconds": "4", "media": {"frame_images": [{"input_image": "a.png"}]},
        },
    }
    spec.update(over)
    return spec


def wan_spec(**over):
    spec = {
        "id": "001-cat", "brief": "a cat walks", "chain_from": None, "notes": "",
        "payload": {"prompt": "a cat walks", "first_frame": "a.png", "duration": 5,
                    "resolution": "720P", "seed": 7},
    }
    spec.update(over)
    return spec


def cfg(provider="seedance", **over):
    return VideoRender.Config(**{"provider": provider, "hosted_base_url": BASE, "poll_every_s": 0,
                                 "poll_limit_s": 5, **over})


def node():
    return VideoRender()


def served(respx_mock, status=206):
    return respx_mock.get(url__startswith=BASE).mock(return_value=httpx.Response(status))


def seedance_ok(respx_mock, body=b"MP4-NEW"):
    post = respx_mock.post(SEEDANCE_API).mock(
        return_value=httpx.Response(200, json={"id": JOB, "status": "queued"}))
    poll = respx_mock.get(JOB_URL).mock(return_value=httpx.Response(
        200, json={"id": JOB, "status": "completed", "outputs": {"video_url": CDN}}))
    cdn = respx_mock.get(CDN).mock(return_value=httpx.Response(200, content=body))
    return post, poll, cdn


def wan_ok(respx_mock, cost=0.5, body=b"WAN-MP4"):
    post = respx_mock.post(WAN_API).mock(return_value=httpx.Response(200, json={
        "video_url": WAN_CDN, "request_id": "req-9", "inference_status": {"cost": cost}}))
    cdn = respx_mock.get(WAN_CDN).mock(return_value=httpx.Response(200, content=body))
    return post, cdn


async def quote_and_run(mounts, spec, config):
    ctx = Ctx(mounts)
    n = node()
    q = await n.quote(ctx, {"spec": spec}, config)
    out = await n.run(ctx, {"spec": spec}, config)
    return q, out


def result(dirs, run_id="001-cat"):
    return ledger.read_result(Folder(dirs["runs"]), run_id)


# ---------------------------------------------------------------- the type


def test_type_declares_money_network_and_secrets():
    n = node()
    c = cfg()
    assert n.name == "video_render" and n.family == "media" and n.title == "Video render"
    assert n.spends_money is True
    assert n.effect(c) == "write"
    assert n.network(c) == (True, False)
    assert n.secret_names() == ["TOGETHER_API_KEY", "DEEPINFRA_TOKEN"]
    ins, outs = n.ports(c)
    assert [(p.name, p.type) for p in ins] == [
        ("spec", "json"), ("runs", "storage"), ("clips", "storage"), ("frames", "storage"),
        ("hosted", "storage")]
    assert [(p.name, p.type) for p in outs] == [
        ("result", "json"), ("clip", "json"), ("cost", "number"), ("summary", "text")]
    d = VideoRender.Config(provider="wan")
    assert d.hosted_base_url == "https://antoniobruchidev.mooo.info/f/"
    assert d.poll_every_s == 15 and d.poll_limit_s == 3600


# ---------------------------------------------------------------- quote


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_quote_prices_seedance_and_wan(respx_mock, mounts, dirs):
    ctx = Ctx(mounts)
    q = await node().quote(ctx, {"spec": sd_spec()}, cfg())
    assert q.cost_usd == pytest.approx(0.996)
    assert any("seedance" in line and "ByteDance/Seedance-2.5" in line for line in q.lines)
    ctx = Ctx(mounts)
    q = await node().quote(ctx, {"spec": wan_spec()}, cfg("wan"))
    assert q.cost_usd == pytest.approx(0.5)
    assert any("wan" in line and "Wan2.7" in line for line in q.lines)
    # free: nothing on the network, nothing written, nothing hosted
    assert respx_mock.calls.call_count == 0
    assert list(dirs["runs"].iterdir()) == [] and list(dirs["hosted"].iterdir()) == []


def _bad_frames(dirs, tmp_path):
    outside = tmp_path / "secret.png"
    outside.write_bytes(b"not for the world")
    (dirs["frames"] / "link.png").symlink_to(outside)
    (dirs["frames"] / "notes.txt").write_text("x")
    (dirs["frames"] / "sub").mkdir()
    return ["https://evil.test/a.png", "http://evil.test/a.png", "../a.png", "sub/../../a.png",
            str(dirs["frames"] / "a.png"), "link.png", "notes.txt", "missing.png", "data:image/png;base64,AA"]


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_quote_refuses_url_or_escaping_frame(respx_mock, mounts, dirs, tmp_path):
    field = "media.frame_images[0].input_image"
    for bad in _bad_frames(dirs, tmp_path):
        spec = sd_spec()
        spec["payload"]["media"]["frame_images"][0]["input_image"] = bad
        with pytest.raises(NodeError) as e:
            await node().quote(Ctx(mounts), {"spec": spec}, cfg())
        assert field in str(e.value), (bad, str(e.value))
    for bad in ("https://evil.test/a.png", "../a.png"):
        spec = wan_spec()
        spec["payload"]["first_frame"] = bad
        with pytest.raises(NodeError, match="first_frame"):
            await node().quote(Ctx(mounts), {"spec": spec}, cfg("wan"))
    # an operator-supplied first_clip is refused: the node adds it from chain_from
    spec = wan_spec()
    del spec["payload"]["first_frame"]
    spec["payload"]["first_clip"] = "a.png"
    with pytest.raises(NodeError, match="first_clip"):
        await node().quote(Ctx(mounts), {"spec": spec}, cfg("wan"))
    assert respx_mock.calls.call_count == 0
    assert list(dirs["runs"].iterdir()) == [] and list(dirs["hosted"].iterdir()) == []


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_quote_refuses_bad_spec_shapes(respx_mock, mounts):
    for spec, match in [
        ({**sd_spec(), "extra": 1}, "extra"),
        ({k: v for k, v in sd_spec().items() if k != "brief"}, "brief"),
        (sd_spec(id="1-cat"), "run id"),
        (sd_spec(payload={**sd_spec()["payload"], "seconds": "3"}), "between 4 and 30"),
        (sd_spec(chain_from="000-a"), "chain"),
        ("not json", "spec"),
    ]:
        with pytest.raises(NodeError, match=match):
            await node().quote(Ctx(mounts), {"spec": spec}, cfg())


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_quote_warns_respend_on_success(respx_mock, mounts, dirs):
    ledger.write_spec(Folder(dirs["runs"]), sd_spec())
    ledger.write_result(Folder(dirs["runs"]), "001-cat", {"ok": True, "billed": True, "status": "completed"})
    q = await node().quote(Ctx(mounts), {"spec": sd_spec()}, cfg())
    assert q.cost_usd == pytest.approx(0.996)
    assert "re-spends on a run that already succeeded" in q.lines


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_missing_secret_fails_before_card(respx_mock, mounts, dirs, store):
    store.delete("TOGETHER_API_KEY")
    with pytest.raises(NodeError, match="TOGETHER_API_KEY"):
        await node().quote(Ctx(mounts), {"spec": sd_spec()}, cfg())
    # Wan needs only its own secret
    q = await node().quote(Ctx(mounts), {"spec": wan_spec()}, cfg("wan"))
    assert q.cost_usd == pytest.approx(0.5)
    store.delete("DEEPINFRA_TOKEN")
    with pytest.raises(NodeError, match="DEEPINFRA_TOKEN"):
        await node().quote(Ctx(mounts), {"spec": wan_spec()}, cfg("wan"))
    assert respx_mock.calls.call_count == 0


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_run_without_its_quote_sends_nothing(respx_mock, mounts, dirs):
    with pytest.raises(NodeError, match="quote"):
        await node().run(Ctx(mounts), {"spec": sd_spec()}, cfg())
    assert respx_mock.calls.call_count == 0
    assert list(dirs["hosted"].iterdir()) == []


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_spec_changed_after_quote_sends_nothing(respx_mock, mounts, dirs):
    ctx = Ctx(mounts)
    await node().quote(ctx, {"spec": sd_spec()}, cfg())
    changed = sd_spec(payload={**sd_spec()["payload"], "seconds": "30"})
    with pytest.raises(NodeError, match="card"):
        await node().run(ctx, {"spec": changed}, cfg())
    assert respx_mock.calls.call_count == 0


# ---------------------------------------------------------------- the card, through the engine


class _Cfg(BaseModel):
    pass


class SpecSource(NodeType):
    family = "test"
    name = "spec_source"
    title = "Spec"
    outputs = [Port("spec", "json"), Port("files", "storage")]
    Config = _Cfg

    async def run(self, ctx, inputs, config):
        return {"spec": sd_spec(), "files": {"storage": "x"}}


@pytest.fixture
async def manager(tmp_path, monkeypatch, mounts):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    registry = Registry()
    register_builtin(registry)
    registry.register(SpecSource())
    m = RunManager(registry, s, Catalog(Settings().models_yaml), _keys())
    gate = CodeGate()
    await gate.load(s)
    m.code_gate = gate
    m.escalations = FakeEscalations()
    monkeypatch.setattr(runner_mod.NodeContext, "storage_mounts", lambda self, nt, c: list(mounts))
    yield m
    await m.shutdown()
    await s.close()


def _render_wf():
    edges = [Edge(id="e-spec", source="src", source_port="spec", target="render", target_port="spec"),
             Edge(id="e-goal", source="render", source_port="cost", target="goal", target_port="result")]
    edges += [Edge(id=f"e-{p}", source="src", source_port="files", target="render", target_port=p)
              for p in ("runs", "clips", "frames", "hosted")]
    return Workflow(
        name="Render", slug="render",
        nodes=[
            Node(id="goal", type="goal", config={"objective": "o"}),
            Node(id="src", type="spec_source"),
            Node(id="render", type="video_render", title="Render",
                 config={"provider": "seedance", "hosted_base_url": BASE, "poll_every_s": 0}),
        ],
        edges=edges,
    )


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_rejected_card_sends_nothing(respx_mock, manager, dirs):
    record = await manager.start(_render_wf())
    req = await _requested(manager, record.id)
    assert req.payload["quote"]["cost_usd"] == pytest.approx(0.996)
    await manager.decide_write(record.id, req.payload["approval_id"], False, "too long", "canvas")
    run, events = await _finished(manager, record.id)
    [failed] = [e for e in events if e.type == "node_failed" and e.node_id == "render"]
    assert failed.payload == {"error": "write rejected: too long"}
    assert respx_mock.calls.call_count == 0
    assert list(dirs["runs"].iterdir()) == []
    assert list(dirs["hosted"].iterdir()) == []
    assert list(dirs["clips"].iterdir()) == []


# ---------------------------------------------------------------- one approval, one submission


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_one_approval_one_submit(respx_mock, mounts, dirs):
    served(respx_mock)
    post, poll, cdn = seedance_ok(respx_mock)
    q, out = await quote_and_run(mounts, sd_spec(), cfg())
    assert post.call_count == 1
    sent = json.loads(post.calls.last.request.content)
    assert sent["media"]["frame_images"][0]["input_image"] == BASE + hashlib.sha256(FRAME).hexdigest() + ".png"
    assert post.calls.last.request.headers["authorization"] == "Bearer tok-together-123"
    r = result(dirs)
    assert r["ok"] is True and r["billed"] is True and r["status"] == "completed"
    assert r["job_id"] == JOB and r["video_url"] == CDN
    assert r["local_path"] == "assets/clips/001-cat.mp4"
    assert r["cost_estimate"] == pytest.approx(0.996) and r["cost_reported"] is None
    assert r["seconds"] == 4 and r["duration"] == 4 and r["resolution"] == "720p"
    assert "hosted_url" not in r
    assert (dirs["clips"] / "001-cat.mp4").read_bytes() == b"MP4-NEW"
    assert ledger.read_spec(Folder(dirs["runs"]), "001-cat") == sd_spec()
    assert out["result"] == r
    assert out["clip"] == {"storage": "s-clips", "path": "001-cat.mp4"}
    assert out["cost"] == pytest.approx(0.996)
    assert "tok-together-123" not in json.dumps(r) + json.dumps(out)
    summary = out["summary"]
    assert summary.startswith("**001-cat**: a cat walks")
    assert "ok: yes, billed: yes" in summary and "4 s at 720p" in summary
    assert "$0.996 estimate" in summary and "`001-cat.mp4`" in summary
    assert "http" not in summary
    assert not list(dirs["clips"].glob(".tmp-*"))


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_ambiguous_submit_is_unknown_and_not_resubmitted(respx_mock, mounts, dirs):
    served(respx_mock)
    post = respx_mock.post(SEEDANCE_API).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(NodeError, match="billed"):
        await quote_and_run(mounts, sd_spec(), cfg())
    assert post.call_count == 1
    r = result(dirs)
    assert r["ok"] is False and r["billed"] == "unknown" and r["status"] == "ambiguous"
    assert "tok-together-123" not in json.dumps(r)
    # the next card warns and is a full-price new submission, never a silent resume
    q = await node().quote(Ctx(mounts), {"spec": sd_spec()}, cfg())
    assert q.cost_usd == pytest.approx(0.996)
    assert any("may already be billed" in line for line in q.lines)


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_rejected_submit_is_not_billed(respx_mock, mounts, dirs):
    served(respx_mock)
    post = respx_mock.post(SEEDANCE_API).mock(return_value=httpx.Response(400, text="bad prompt"))
    with pytest.raises(NodeError, match="refused"):
        await quote_and_run(mounts, sd_spec(), cfg())
    assert post.call_count == 1
    r = result(dirs)
    assert r["billed"] is False and r["status"] == "rejected" and "bad prompt" in r["error"]


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_poll_failure_retries_poll_never_submit(respx_mock, mounts, dirs):
    served(respx_mock)
    post, poll, cdn = seedance_ok(respx_mock)
    poll.mock(side_effect=[
        httpx.Response(500), httpx.Response(500),
        httpx.Response(200, json={"id": JOB, "status": "completed", "outputs": {"video_url": CDN}}),
    ])
    await quote_and_run(mounts, sd_spec(), cfg())
    assert post.call_count == 1 and poll.call_count == 3
    assert result(dirs)["ok"] is True


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_poll_limit_leaves_result_submitted(respx_mock, mounts, dirs):
    served(respx_mock)
    post, poll, cdn = seedance_ok(respx_mock)
    poll.mock(return_value=httpx.Response(500))
    with pytest.raises(NodeError, match="submitted"):
        await quote_and_run(mounts, sd_spec(), cfg(poll_limit_s=0))
    assert post.call_count == 1
    r = result(dirs)
    assert r["status"] == "submitted" and r["job_id"] == JOB


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_stopped_mid_render_leaves_provisional_then_resume_polls_without_submit(
    respx_mock, mounts, dirs
):
    served(respx_mock)
    post, poll, cdn = seedance_ok(respx_mock)
    poll.mock(return_value=httpx.Response(200, json={"id": JOB, "status": "in_progress"}))
    ctx = Ctx(mounts)
    n = node()
    await n.quote(ctx, {"spec": sd_spec()}, cfg(poll_limit_s=60))
    task = asyncio.create_task(n.run(ctx, {"spec": sd_spec()}, cfg(poll_limit_s=60)))
    for _ in range(500):
        if poll.call_count >= 1:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    r = result(dirs)
    assert r["status"] == "submitted" and r["job_id"] == JOB and r["ok"] is False
    # the next run with the same spec: a free card, polls and downloads, never submits
    poll.mock(return_value=httpx.Response(
        200, json={"id": JOB, "status": "completed", "outputs": {"video_url": CDN}}))
    q, out = await quote_and_run(mounts, sd_spec(), cfg())
    assert q.cost_usd == 0.0
    assert f"resumes job {JOB}: no new charge" in q.lines
    assert post.call_count == 1
    assert out["result"]["ok"] is True and out["result"]["job_id"] == JOB
    assert (dirs["clips"] / "001-cat.mp4").read_bytes() == b"MP4-NEW"


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_wan_provisional_written_before_request(respx_mock, mounts, dirs):
    served(respx_mock)
    seen = []

    def on_post(request):
        seen.append(result(dirs))
        return httpx.Response(200, json={"video_url": WAN_CDN, "request_id": "req-9",
                                         "inference_status": {"cost": 0.5}})

    post = respx_mock.post(WAN_API).mock(side_effect=on_post)
    respx_mock.get(WAN_CDN).mock(return_value=httpx.Response(200, content=b"WAN-MP4"))
    await quote_and_run(mounts, wan_spec(), cfg("wan"))
    assert post.call_count == 1
    [before] = seen
    assert before["status"] == "submitting" and before["billed"] == "unknown" and before["ok"] is False
    assert before["cost_estimate"] == pytest.approx(0.5)
    assert ledger.read_spec(Folder(dirs["runs"]), "001-cat") is not None
    assert post.calls.last.request.headers["authorization"] == "Bearer tok-deepinfra-456"
    r = result(dirs)
    assert r["ok"] is True and r["duration"] == 5 and r["resolution"] == "720P"
    assert r["job_id"] == "req-9"


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_frame_gone_after_approval_spends_nothing(respx_mock, mounts, dirs):
    (dirs["frames"] / "b.png").write_bytes(b"last frame")
    spec = sd_spec()
    spec["payload"]["media"]["frame_images"] = [
        {"input_image": "a.png", "frame": "first"}, {"input_image": "b.png", "frame": "last"}]
    ctx = Ctx(mounts)
    n = node()
    q = await n.quote(ctx, {"spec": spec}, cfg())
    assert q.cost_usd == pytest.approx(0.996)
    (dirs["frames"] / "b.png").unlink()  # the second frame, between the card and the approval
    with pytest.raises(NodeError, match="b.png"):
        await n.run(ctx, {"spec": spec}, cfg())
    assert respx_mock.calls.call_count == 0
    assert list(dirs["hosted"].iterdir()) == []  # not even the first frame was published
    r = result(dirs)
    assert r["ok"] is False and r["billed"] is False
    assert ledger.read_spec(Folder(dirs["runs"]), "001-cat") is None


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_unserved_hosted_url_spends_nothing(respx_mock, mounts, dirs):
    check = served(respx_mock, status=404)
    post = respx_mock.post(SEEDANCE_API).mock(return_value=httpx.Response(200, json={"id": JOB}))
    url = BASE + hashlib.sha256(FRAME).hexdigest() + ".png"
    with pytest.raises(NodeError) as e:
        await quote_and_run(mounts, sd_spec(), cfg())
    assert url in str(e.value)
    assert check.call_count == 1 and post.call_count == 0
    r = result(dirs)
    assert r["ok"] is False and r["billed"] is False and url in r["error"]


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_unreachable_hosted_url_spends_nothing(respx_mock, mounts, dirs):
    respx_mock.get(url__startswith=BASE).mock(side_effect=httpx.ConnectError("hairpin"))
    post = respx_mock.post(SEEDANCE_API).mock(return_value=httpx.Response(200, json={"id": JOB}))
    with pytest.raises(NodeError, match="did not serve"):
        await quote_and_run(mounts, sd_spec(), cfg())
    assert post.call_count == 0 and result(dirs)["billed"] is False


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_download_failure_then_resume_downloads_without_submit(respx_mock, mounts, dirs):
    served(respx_mock)
    post, poll, cdn = seedance_ok(respx_mock)
    cdn.mock(return_value=httpx.Response(500))
    with pytest.raises(NodeError, match="download"):
        await quote_and_run(mounts, sd_spec(), cfg())
    r = result(dirs)
    assert r["ok"] is False and r["billed"] is True
    assert r["job_id"] == JOB and r["video_url"] == CDN
    assert not (dirs["clips"] / "001-cat.mp4").exists()
    assert not list(dirs["clips"].glob(".tmp-*"))
    polls = poll.call_count
    cdn.mock(return_value=httpx.Response(200, content=b"MP4-LATE"))
    q, out = await quote_and_run(mounts, sd_spec(), cfg())
    assert q.cost_usd == 0.0 and f"resumes job {JOB}: no new charge" in q.lines
    assert post.call_count == 1 and poll.call_count == polls
    r = result(dirs)
    assert r["ok"] is True and r["billed"] is True and r.get("error") is None
    assert (dirs["clips"] / "001-cat.mp4").read_bytes() == b"MP4-LATE"


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_reported_cost_recorded_beside_estimate(respx_mock, mounts, dirs):
    served(respx_mock)
    wan_ok(respx_mock, cost=0.47)
    _, out = await quote_and_run(mounts, wan_spec(), cfg("wan"))
    r = result(dirs)
    assert r["cost_estimate"] == pytest.approx(0.5)
    assert r["cost_reported"] == pytest.approx(0.47)
    assert out["cost"] == pytest.approx(0.5)


# ---------------------------------------------------------------- prices from the model catalog


async def _quote_and_run_in(ctx, spec, config):
    n = node()
    q = await n.quote(ctx, {"spec": spec}, config)
    return q, await n.run(ctx, {"spec": spec}, config)


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_video_estimate_from_catalog_on_the_card(respx_mock, mounts, dirs):
    ctx = Ctx(mounts, media_catalog(ModelInfo(id="ByteDance/Seedance-2.5", provider="together",
                                              per_second={"720p": 0.3})))
    q = await node().quote(ctx, {"spec": sd_spec()}, cfg())
    assert q.cost_usd == pytest.approx(1.2)
    assert respx_mock.calls.call_count == 0


@pytest.mark.parametrize("provider, spec, model", [
    ("seedance", sd_spec, "ByteDance/Seedance-2.5"),
    ("wan", wan_spec, "Wan-AI/Wan2.7-I2V"),
])
@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_video_unpriced_refused_before_submit(respx_mock, mounts, dirs, provider, spec, model):
    ctx = Ctx(mounts, media_catalog(drop=(model,)))
    with pytest.raises(NodeError, match=f"^no known price for {model}; add one in Settings → Models$"):
        await node().quote(ctx, {"spec": spec()}, cfg(provider))
    with pytest.raises(NodeError, match=f"no known price for {model}; add one in Settings → Models"):
        await node().run(ctx, {"spec": spec()}, cfg(provider))
    assert respx_mock.calls.call_count == 0
    assert list(dirs["hosted"].iterdir()) == []
    assert ctx.usages == []


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_video_free_model_quotes_zero(respx_mock, mounts, dirs):
    ctx = Ctx(mounts, media_catalog(ModelInfo(id="ByteDance/Seedance-2.5", provider="together", free=True)))
    q = await node().quote(ctx, {"spec": sd_spec()}, cfg())
    assert q.cost_usd == 0
    assert respx_mock.calls.call_count == 0


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_video_reported_cost_recorded(respx_mock, mounts, dirs):
    served(respx_mock)
    wan_ok(respx_mock, cost=0.47)
    ctx = Ctx(mounts)
    await _quote_and_run_in(ctx, wan_spec(), cfg("wan"))
    assert ctx.usages == [(Usage(seconds=5, resolution="720P", reported_cost=0.47), "Wan-AI/Wan2.7-I2V", "deepinfra")]
    assert ctx.cost == pytest.approx(0.47)


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_video_seedance_success_counts_the_catalog_price(respx_mock, mounts, dirs):
    served(respx_mock)
    seedance_ok(respx_mock)
    ctx = Ctx(mounts)
    await _quote_and_run_in(ctx, sd_spec(), cfg())
    assert ctx.usages == [(Usage(seconds=4, resolution="720p"), "ByteDance/Seedance-2.5", "together")]
    assert ctx.cost == pytest.approx(0.996)


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_video_ambiguous_records_estimate(respx_mock, mounts, dirs):
    served(respx_mock)
    respx_mock.post(SEEDANCE_API).mock(side_effect=httpx.ReadTimeout("slow"))
    ctx = Ctx(mounts)
    with pytest.raises(NodeError, match="billed"):
        await _quote_and_run_in(ctx, sd_spec(), cfg())
    assert ctx.usages == [(Usage(seconds=4, resolution="720p", reported_cost=0.996),
                           "ByteDance/Seedance-2.5", "together")]
    assert ctx.cost == pytest.approx(0.996)


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_video_resumed_download_is_not_counted_twice(respx_mock, mounts, dirs):
    served(respx_mock)
    _, _, cdn = seedance_ok(respx_mock)
    cdn.mock(return_value=httpx.Response(500))
    first = Ctx(mounts)
    with pytest.raises(NodeError, match="download"):
        await _quote_and_run_in(first, sd_spec(), cfg())
    assert first.cost == pytest.approx(0.996)  # billed once the job completed, counted then
    cdn.mock(return_value=httpx.Response(200, content=b"MP4"))
    second = Ctx(mounts)
    await _quote_and_run_in(second, sd_spec(), cfg())
    assert second.usages == []  # the resumed download is no new charge


def _predecessor(dirs, clip=b"CLIP-1"):
    ledger.write_spec(Folder(dirs["runs"]), wan_spec())
    ledger.write_result(Folder(dirs["runs"]), "001-cat", {"ok": True, "billed": True, "duration": 5})
    (dirs["clips"] / "001-cat.mp4").write_bytes(clip)


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_chain_hosts_local_clip_as_first_clip(respx_mock, mounts, dirs):
    _predecessor(dirs)
    served(respx_mock)
    post, cdn = wan_ok(respx_mock, cost=0.8)
    spec = wan_spec(id="002-cat-on", chain_from="001-cat",
                    payload={"prompt": "the cat goes on", "duration": 8, "seed": 3})
    q, out = await quote_and_run(mounts, spec, cfg("wan"))
    assert q.cost_usd == pytest.approx(0.8)
    name = hashlib.sha256(b"CLIP-1").hexdigest() + ".mp4"
    sent = json.loads(post.calls.last.request.content)
    assert sent["first_clip"] == BASE + name and "first_frame" not in sent
    assert (dirs["hosted"] / name).read_bytes() == b"CLIP-1"
    r = result(dirs, "002-cat-on")
    assert r["hosted_url"] == BASE + name and r["ok"] is True
    assert out["result"]["hosted_name"] == name
    # the spec on disk is the operator's, with no URL written into it
    assert "first_clip" not in ledger.read_spec(Folder(dirs["runs"]), "002-cat-on")["payload"]


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_chain_refuses_bad_predecessor(respx_mock, mounts, dirs):
    _predecessor(dirs)
    short = wan_spec(id="002-cat-on", chain_from="001-cat", payload={"prompt": "on", "duration": 5})
    with pytest.raises(NodeError, match="longer"):
        await node().quote(Ctx(mounts), {"spec": short}, cfg("wan"))
    (dirs["clips"] / "001-cat.mp4").unlink()
    ok = wan_spec(id="002-cat-on", chain_from="001-cat", payload={"prompt": "on", "duration": 8})
    with pytest.raises(NodeError, match="clip"):
        await node().quote(Ctx(mounts), {"spec": ok}, cfg("wan"))
    assert respx_mock.calls.call_count == 0


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_redo_archives_result_and_renames_clip(respx_mock, mounts, dirs):
    served(respx_mock)
    post, poll, cdn = seedance_ok(respx_mock, body=b"TAKE-ONE")
    await quote_and_run(mounts, sd_spec(), cfg())
    cdn.mock(return_value=httpx.Response(200, content=b"TAKE-TWO"))
    q, _ = await quote_and_run(mounts, sd_spec(), cfg())
    assert "re-spends on a run that already succeeded" in q.lines and q.cost_usd == pytest.approx(0.996)
    assert post.call_count == 2
    lines = (dirs["runs"] / "001-cat.attempts.jsonl").read_text().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["ok"] is True
    assert (dirs["clips"] / "001-cat.take1.mp4").read_bytes() == b"TAKE-ONE"
    assert (dirs["clips"] / "001-cat.mp4").read_bytes() == b"TAKE-TWO"


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_seed_written_back_into_spec(respx_mock, mounts, dirs):
    served(respx_mock)
    post, cdn = wan_ok(respx_mock)
    spec = wan_spec()
    del spec["payload"]["seed"]
    await quote_and_run(mounts, spec, cfg("wan"))
    stored = ledger.read_spec(Folder(dirs["runs"]), "001-cat")
    seed = stored["payload"]["seed"]
    assert isinstance(seed, int) and 0 <= seed <= 2147483647
    assert json.loads(post.calls.last.request.content)["seed"] == seed
    assert "seed" not in spec["payload"]  # the input is not mutated


# ---------------------------------------------------------------- hardening


def _snapshot(folder):
    return {p.name: (p.is_symlink(), p.read_bytes() if p.is_file() and not p.is_symlink() else None)
            for p in sorted(folder.iterdir())}


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_planted_result_symlink_fails_quote_before_card(respx_mock, mounts, dirs, tmp_path):
    target = tmp_path / "secrets.json"
    target.write_text('{"TOGETHER_API_KEY": "x"}')
    (dirs["runs"] / "001-cat.result.json").symlink_to(target)
    with pytest.raises(NodeError, match="regular file"):
        await node().quote(Ctx(mounts), {"spec": sd_spec()}, cfg())
    assert target.read_text() == '{"TOGETHER_API_KEY": "x"}'
    assert respx_mock.calls.call_count == 0


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_ledger_change_after_quote_sends_nothing_and_writes_nothing(respx_mock, mounts, dirs):
    ctx = Ctx(mounts)
    n = node()
    await n.quote(ctx, {"spec": sd_spec()}, cfg())
    # still a full-price submission, but not the ledger the card saw
    ledger.write_result(Folder(dirs["runs"]), "001-cat", {"ok": False, "billed": False, "status": "failed"})
    before = _snapshot(dirs["runs"])
    with pytest.raises(NodeError, match="card"):
        await n.run(ctx, {"spec": sd_spec()}, cfg())
    assert respx_mock.calls.call_count == 0
    assert _snapshot(dirs["runs"]) == before
    assert list(dirs["hosted"].iterdir()) == []


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_frame_bytes_changed_after_quote_sends_nothing(respx_mock, mounts, dirs):
    ctx = Ctx(mounts)
    n = node()
    await n.quote(ctx, {"spec": sd_spec()}, cfg())
    (dirs["frames"] / "a.png").write_bytes(b"another picture")
    with pytest.raises(NodeError, match="card"):
        await n.run(ctx, {"spec": sd_spec()}, cfg())
    assert respx_mock.calls.call_count == 0 and list(dirs["hosted"].iterdir()) == []


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_hosted_folder_overlapping_a_private_one_is_refused(respx_mock, dirs, tmp_path):
    (dirs["clips"] / "pub").mkdir()
    (dirs["hosted"] / "runs").mkdir()
    for overlap in [{"hosted": dirs["frames"]}, {"hosted": dirs["clips"] / "pub"},
                    {"runs": dirs["hosted"] / "runs"}, {"hosted": dirs["runs"]}]:
        paths = {**dirs, **overlap}
        ms = [StorageMount(p, paths[p], f"/storage/{p}", p != "frames", 1, "folder", storage_id=p)
              for p in ("runs", "clips", "frames", "hosted")]
        with pytest.raises(NodeError, match="overlaps"):
            await node().quote(Ctx(ms), {"spec": sd_spec()}, cfg())
    assert respx_mock.calls.call_count == 0


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_quote_lines_show_the_folders(respx_mock, mounts, dirs):
    q = await node().quote(Ctx(mounts), {"spec": sd_spec()}, cfg())
    for port in ("frames", "runs", "clips", "hosted"):
        assert f"{port}: {dirs[port]}" in q.lines


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_download_refuses_a_redirect_off_https(respx_mock, mounts, dirs):
    served(respx_mock)
    post, poll, cdn = seedance_ok(respx_mock)
    cdn.mock(return_value=httpx.Response(302, headers={"location": "http://cdn.test/plain.mp4"}))
    plain = respx_mock.get("http://cdn.test/plain.mp4").mock(return_value=httpx.Response(200, content=b"x"))
    with pytest.raises(NodeError, match="download"):
        await quote_and_run(mounts, sd_spec(), cfg())
    assert plain.call_count == 0 and post.call_count == 1
    r = result(dirs)
    assert r["status"] == "download_failed" and r["billed"] is True and "https" in r["error"]
    assert not (dirs["clips"] / "001-cat.mp4").exists()


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_download_follows_https_redirects(respx_mock, mounts, dirs):
    served(respx_mock)
    post, poll, cdn = seedance_ok(respx_mock)
    cdn.mock(return_value=httpx.Response(302, headers={"location": "/signed/v.mp4"}))
    respx_mock.get("https://cdn.test/signed/v.mp4").mock(return_value=httpx.Response(200, content=b"SIGNED"))
    await quote_and_run(mounts, sd_spec(), cfg())
    assert (dirs["clips"] / "001-cat.mp4").read_bytes() == b"SIGNED"


@pytest.mark.parametrize("kept", [
    {"ok": True, "billed": True, "status": "completed", "duration": 4},
    {"ok": False, "billed": "unknown", "status": "ambiguous", "cost_estimate": 0.996},
])
@pytest.mark.parametrize("failure", ["frame_gone", "unserved"])
@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_free_failure_keeps_an_existing_result(respx_mock, mounts, dirs, kept, failure):
    ledger.write_spec(Folder(dirs["runs"]), sd_spec())
    ledger.write_result(Folder(dirs["runs"]), "001-cat", kept)
    served(respx_mock, status=404)
    post = respx_mock.post(SEEDANCE_API).mock(return_value=httpx.Response(200, json={"id": JOB}))
    ctx = Ctx(mounts)
    n = node()
    await n.quote(ctx, {"spec": sd_spec()}, cfg())
    if failure == "frame_gone":
        (dirs["frames"] / "a.png").unlink()
    before = _snapshot(dirs["runs"])
    with pytest.raises(NodeError, match="nothing was sent"):
        await n.run(ctx, {"spec": sd_spec()}, cfg())
    assert post.call_count == 0
    assert _snapshot(dirs["runs"]) == before
    assert result(dirs) == kept


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_id_clash_after_quote_writes_no_result(respx_mock, mounts, dirs):
    ctx = Ctx(mounts)
    n = node()
    await n.quote(ctx, {"spec": sd_spec()}, cfg())
    ledger.write_spec(Folder(dirs["runs"]), sd_spec(id="001-dog"))  # number 001 is now taken
    with pytest.raises(NodeError, match="001"):
        await n.run(ctx, {"spec": sd_spec()}, cfg())
    assert sorted(p.name for p in dirs["runs"].iterdir()) == ["001-dog.json"]
    assert respx_mock.calls.call_count == 0


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_approved_card_submits_once_through_the_engine(respx_mock, manager, dirs):
    served(respx_mock)
    post, poll, cdn = seedance_ok(respx_mock)
    record = await manager.start(_render_wf())
    req = await _requested(manager, record.id)
    assert post.call_count == 0  # nothing leaves before the yes
    await manager.decide_write(record.id, req.payload["approval_id"], True, None, "canvas")
    run, events = await _finished(manager, record.id)
    assert run.status == "completed", [e.payload for e in events if e.type == "node_failed"]
    assert post.call_count == 1
    r = result(dirs)
    assert r["ok"] is True and r["billed"] is True and r["job_id"] == JOB
    assert (dirs["clips"] / "001-cat.mp4").read_bytes() == b"MP4-NEW"


# ---------------------------------------------------------------- final review wave


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_summary_carries_reported_cost(respx_mock, mounts, dirs):
    served(respx_mock)
    wan_ok(respx_mock, cost=0.47)
    _, out = await quote_and_run(mounts, wan_spec(), cfg("wan"))
    assert "$0.500 estimate, $0.470 reported" in out["summary"] and "5 s at 720P" in out["summary"]
    assert "http" not in out["summary"] and "tok-" not in out["summary"]


@pytest.mark.parametrize("resp,kept", [
    (dict(json={"status": "queued", "ref": "Q-77"}), "Q-77"),
    (dict(text="<html>job J-9 tok-together-123</html>"), "J-9"),
])
@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_unexpected_2xx_body_is_kept_in_the_result(respx_mock, mounts, dirs, resp, kept):
    served(respx_mock)
    post = respx_mock.post(SEEDANCE_API).mock(return_value=httpx.Response(200, **resp))
    with pytest.raises(NodeError, match="billed"):
        await quote_and_run(mounts, sd_spec(), cfg())
    assert post.call_count == 1
    r = result(dirs)
    assert r["billed"] == "unknown" and r["status"] == "ambiguous"
    assert kept in r["error"] and "tok-together-123" not in json.dumps(r)


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_wan_2xx_without_video_url_keeps_the_body(respx_mock, mounts, dirs):
    served(respx_mock)
    respx_mock.post(WAN_API).mock(return_value=httpx.Response(200, json={"request_id": "req-55"}))
    with pytest.raises(NodeError, match="billed"):
        await quote_and_run(mounts, wan_spec(), cfg("wan"))
    r = result(dirs)
    assert r["billed"] == "unknown" and "req-55" in r["error"]


@pytest.mark.parametrize("refusal", ["rejected", "spec_error"])
@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_refused_respend_restores_the_earlier_success(respx_mock, mounts, dirs, monkeypatch, refusal):
    served(respx_mock)
    post, poll, cdn = seedance_ok(respx_mock, body=b"GOOD-TAKE")
    spec = sd_spec(id="017-door")
    await quote_and_run(mounts, spec, cfg())
    good = result(dirs, "017-door")
    assert good["ok"] is True
    good_spec = ledger.read_spec(Folder(dirs["runs"]), "017-door")
    if refusal == "rejected":
        post.mock(return_value=httpx.Response(422, text="content policy"))
    else:
        from app.render.providers import SEEDANCE

        async def refuse(payload, token, client):
            raise vr.SpecError("too long for the provider")
        monkeypatch.setattr(SEEDANCE, "submit", refuse)
    with pytest.raises(NodeError):
        await quote_and_run(mounts, spec, cfg())
    assert result(dirs, "017-door") == good
    assert ledger.read_spec(Folder(dirs["runs"]), "017-door") == good_spec
    lines = [json.loads(x) for x in (dirs["runs"] / "017-door.attempts.jsonl").read_text().splitlines()]
    assert lines[0] == good  # the archive line stays
    assert lines[1]["status"] == "rejected" and lines[1]["billed"] is False
    assert (dirs["clips"] / "017-door.mp4").read_bytes() == b"GOOD-TAKE"
    q = await node().quote(Ctx(mounts), {"spec": spec}, cfg())
    assert "re-spends on a run that already succeeded" in q.lines
    chained = wan_spec(id="018-door-on", chain_from="017-door", payload={"prompt": "on", "duration": 8})
    q = await node().quote(Ctx(mounts), {"spec": chained}, cfg("wan"))
    assert q.cost_usd == pytest.approx(0.8)


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_seedance_job_id_is_logged_before_it_is_written(respx_mock, mounts, dirs, monkeypatch):
    served(respx_mock)
    seedance_ok(respx_mock)
    seen = []
    real = ledger.update_result

    def spy(runs, run_id, fields):
        if fields.get("status") == "submitted":
            seen.append(list(ctx.logs))
        return real(runs, run_id, fields)

    monkeypatch.setattr(vr.ledger, "update_result", spy)
    ctx = Ctx(mounts)
    n = node()
    await n.quote(ctx, {"spec": sd_spec()}, cfg())
    await n.run(ctx, {"spec": sd_spec()}, cfg())
    [logs] = seen
    assert any(JOB in m for m in logs)


def _display_wf():
    wf = _render_wf()
    nodes = [*wf.nodes, Node(id="show", type="display", title="Take")]
    edges = [*wf.edges,
             Edge(id="e-sum", source="render", source_port="summary", target="show", target_port="markdown"),
             Edge(id="e-clip", source="render", source_port="clip", target="show", target_port="clip")]
    return wf.model_copy(update={"nodes": nodes, "edges": edges})


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_display_wired_from_summary_and_clip_waits_for_the_render(respx_mock, manager, dirs):
    served(respx_mock)
    seedance_ok(respx_mock)
    record = await manager.start(_display_wf())
    req = await _requested(manager, record.id)
    events = await manager.run_store.events(record.id)
    assert not any(e.node_id == "show" for e in events)  # the card waits; so does the Display
    await manager.decide_write(record.id, req.payload["approval_id"], True, None, "canvas")
    run, events = await _finished(manager, record.id)
    assert run.status == "completed", [e.payload for e in events if e.type == "node_failed"]
    order = [(e.type, e.node_id) for e in events]
    assert order.index(("node_finished", "render")) < order.index(("node_started", "show"))
    [started] = [e for e in events if e.type == "node_started" and e.node_id == "show"]
    shown = json.dumps(started.payload)
    assert "001-cat" in shown and "s-clips" in shown


class AfterFiles(NodeType):
    """Text that fires only once the storage source has, so tool inputs are held."""
    family = "test"
    name = "after_files"
    title = "After"
    inputs = [Port("files", "storage")]
    outputs = [Port("text", "text")]
    Config = _Cfg

    async def run(self, ctx, inputs, config):
        return {"text": "render it"}


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_called_as_a_tool_asks_the_same_card_and_rejection_sends_nothing(
    respx_mock, manager, dirs, provider  # noqa: F811
):
    manager.registry.register(AfterFiles())
    p = provider(_done("", [_call("c1", "render", spec=sd_spec())]), _done("could not"))
    edges = [Edge(id="e-after", source="src", source_port="files", target="after", target_port="files"),
             Edge(id="e-in", source="after", source_port="text", target="llm", target_port="input"),
             Edge(id="e-goal", source="llm", source_port="text", target="goal", target_port="result"),
             Edge(id="t", kind="tool", source="render", source_port="tool", target="llm", target_port="tools")]
    edges += [Edge(id=f"e-{port}", source="src", source_port="files", target="render", target_port=port)
              for port in ("runs", "clips", "frames", "hosted")]
    wf = Workflow(name="Render", slug="render", nodes=[
        Node(id="goal", type="goal", config={"objective": "o"}),
        Node(id="src", type="spec_source"),
        Node(id="after", type="after_files"),
        Node(id="llm", type="llm_call", config={"provider": "fake", "include_goal": False}),
        Node(id="render", type="video_render", title="Render",
             config={"provider": "seedance", "hosted_base_url": BASE, "poll_every_s": 0}),
    ], edges=edges)
    record = await manager.start(wf)
    req = await _requested(manager, record.id)
    assert req.node_id == "render"
    assert req.payload["quote"]["cost_usd"] == pytest.approx(0.996)
    [page] = manager.escalations.opened
    assert "(called by" in page["text"] and "Price: $1.00 (estimate)" in page["text"]
    await manager.decide_write(record.id, req.payload["approval_id"], False, "not now", "canvas")
    run, events = await _finished(manager, record.id)
    assert run.goal_result == "could not"
    [tool_msg] = [m for m in p.reqs[1].messages if m.role == "tool"]
    assert "not now" in tool_msg.content and tool_msg.is_error
    assert respx_mock.calls.call_count == 0
    assert list(dirs["runs"].iterdir()) == [] and list(dirs["hosted"].iterdir()) == []


@respx.mock(assert_all_mocked=True, assert_all_called=False)
async def test_video_failed_job_records_estimate(respx_mock, mounts, dirs):
    served(respx_mock)
    respx_mock.post(SEEDANCE_API).mock(return_value=httpx.Response(200, json={"id": JOB, "status": "queued"}))
    respx_mock.get(JOB_URL).mock(return_value=httpx.Response(
        200, json={"id": JOB, "status": "failed", "error": "moderation"}))
    ctx = Ctx(mounts)
    with pytest.raises(NodeError, match="failed"):
        await _quote_and_run_in(ctx, sd_spec(), cfg())
    assert result(dirs)["billed"] == "unknown"
    assert ctx.usages == [(Usage(seconds=4, resolution="720p", reported_cost=0.996),
                           "ByteDance/Seedance-2.5", "together")]
