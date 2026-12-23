"""Video render: one paid clip per approval, through Seedance (Together) or Wan (DeepInfra).

Money rules (the design's anti-goal, "spending money without my explicit approval"):
- `quote` is free: it reads files and the ledger, never the network, never writes or hosts.
- `run` only does what its own quote, in this run, put on the approved card (a fingerprint
  of spec, config and mode); anything else fails before a byte leaves.
- The provisional result is written before the one submission; a submission is never retried.
- A resume (a known job id, or a clip still to download) polls and downloads only.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import secrets as _random
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urljoin
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field, field_validator

from app import nolinks
from app.nodes.base import NodeError, NodeType, Port, Quote, StorageMount
from app.providers.base import Usage
from app.render import hosting, ledger
from app.render.providers import PROVIDERS, SEEDANCE, WAN, Ambiguous, Provider, Rejected, SpecError
from app.store.secrets import SecretStore

SPEC_KEYS = {"id", "brief", "payload", "chain_from", "notes"}
FRAME_TYPES = {".png", ".jpg", ".jpeg", ".webp"}
PLACEHOLDER = "https://placeholder.invalid/"
SEED_LIMIT = 2147483648
DOWNLOAD_TRIES = 3
DOWNLOAD_BACKOFF_S = 5.0
DOWNLOAD_TIMEOUT_S = 600.0
DOWNLOAD_MAX_BYTES = 4 * 1024 ** 3
DOWNLOAD_MAX_HOPS = 3
_QUOTED = "video_render:quoted"


class VideoRenderConfig(BaseModel):
    provider: Literal["seedance", "wan"]
    hosted_base_url: str = "https://antoniobruchidev.mooo.info/f/"
    poll_every_s: float = Field(default=15, ge=0, allow_inf_nan=False)
    poll_limit_s: float = Field(default=3600, ge=0, allow_inf_nan=False)

    @field_validator("hosted_base_url")
    @classmethod
    def _https(cls, v: str) -> str:
        if not v.startswith("https://") or any(c.isspace() for c in v):
            raise ValueError("hosted_base_url must be an https:// URL")
        return v


@dataclass
class _Prep:
    spec: dict
    run_id: str
    provider: Provider
    frames: list[tuple[str, Path]]  # (payload field, real path inside the frames folder)
    chain_from: str | None
    pred_clip: Path | None
    estimate: float
    seconds: int
    resolution: str
    model: str
    mode: str  # "submit" | "poll" | "download"
    existing: dict | None
    mounts: dict[str, StorageMount]
    lines: list[str] = field(default_factory=list)
    frame_names: dict[str, str] = field(default_factory=dict)  # field -> sha256 hex + suffix
    clip_name: str | None = None

    @property
    def cost(self) -> float:
        return 0.0 if self.mode != "submit" else self.estimate

    def fingerprint(self, config: VideoRenderConfig) -> str:
        """What the card showed and what the run will act on: any difference fails the run."""
        ex = self.existing or {}
        return json.dumps({
            "spec": self.spec, "config": config.model_dump(mode="json"), "mode": self.mode,
            "cost": self.cost, "lines": list(self.lines),
            "existing": [ex.get("ok"), ex.get("billed"), ex.get("status"), ex.get("job_id")]
            if self.existing is not None else None,
            "frames": self.frame_names, "clip": self.clip_name,
        }, sort_keys=True, default=str)


class _DownloadError(Exception):
    pass


def _inside(root: Path, path: Path) -> bool:
    return path == root or root in path.parents


def _regular(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _frame(frames_root: Path, name: str, value: Any) -> Path:
    """A frame field's value as a real file inside the frames folder, or NodeError naming it."""
    where = f"payload.{name}"
    if not isinstance(value, str) or not value:
        raise NodeError(f"{where}: must name a file in the frames folder")
    low = value.lower()
    if "://" in value or low.startswith(("http:", "https:", "data:", "file:")):
        raise NodeError(f"{where}: {value[:80]!r} is a URL; name a file in the frames folder instead")
    p = PurePosixPath(value)
    if p.is_absolute() or "\\" in value or ".." in p.parts or "\x00" in value:
        raise NodeError(f"{where}: {value!r} must be a relative path inside the frames folder (no '..', not absolute)")
    if p.suffix.lower() not in FRAME_TYPES:
        raise NodeError(f"{where}: {value!r} is not a hostable frame type ({', '.join(sorted(FRAME_TYPES))})")
    root = Path(os.path.realpath(frames_root))
    real = Path(os.path.realpath(root / value))
    if not _inside(root, real) or real == root:
        raise NodeError(f"{where}: {value!r} leads outside the frames folder")
    if real.suffix.lower() not in FRAME_TYPES:
        raise NodeError(f"{where}: {value!r} is not a hostable frame type")
    if not _regular(real):
        raise NodeError(f"{where}: {value!r} does not exist in the frames folder")
    return real


def _content_name(path: Path) -> str:
    """sha256 hex + suffix of a regular file, read without following a link."""
    try:
        f = nolinks.open_file(path)
    except OSError as e:
        raise NodeError(f"{path.name} cannot be read ({e.strerror})") from None
    h = hashlib.sha256()
    with f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest() + path.suffix.lower()


def keep_take(folder: int, stem: str, suffix: str) -> None:
    """Rename `<stem><suffix>` in an open folder to its next free `.takeN` name."""
    k = 1
    while nolinks.look(f"{stem}.take{k}{suffix}", folder) is not None:
        k += 1
    os.rename(f"{stem}{suffix}", f"{stem}.take{k}{suffix}", src_dir_fd=folder, dst_dir_fd=folder)


def _clip(clips_root: Path, run_id: str) -> Path:
    root = Path(os.path.realpath(clips_root))
    real = Path(os.path.realpath(root / f"{run_id}.mp4"))
    if not _inside(root, real) or not _regular(real):
        raise NodeError(f"chain_from: the clip {run_id}.mp4 is not in the clips folder")
    return real


def _parse_spec(value: Any) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise NodeError("spec: not valid JSON") from None
    if not isinstance(value, dict):
        raise NodeError("spec: must be a JSON object")
    extra = set(value) - SPEC_KEYS
    if extra:
        raise NodeError(f"spec: unknown field(s) {sorted(extra)}")
    for key in ("id", "brief", "payload"):
        if key not in value:
            raise NodeError(f"spec: {key} is required")
    if not isinstance(value["brief"], str) or not value["brief"].strip():
        raise NodeError("spec: brief must be a non-empty line")
    if not isinstance(value["payload"], dict):
        raise NodeError("spec: payload must be an object")
    if value.get("chain_from") is not None and not isinstance(value["chain_from"], str):
        raise NodeError("spec: chain_from must be a run id or null")
    if value.get("notes") is not None and not isinstance(value["notes"], str):
        raise NodeError("spec: notes must be text")
    return copy.deepcopy(value)


def _same_payload(stored: Any, incoming: dict, provider: Provider) -> bool:
    if stored == incoming:
        return True
    # A Wan spec without a seed had one drawn and written back; it is the same request.
    if provider is WAN and isinstance(stored, dict) and "seed" not in incoming and "seed" in stored:
        return {k: v for k, v in stored.items() if k != "seed"} == incoming
    return False


def _summary(prep: _Prep, entry: dict) -> str:
    """One markdown block for a Display: no URLs, no secrets."""
    brief = " ".join(str(prep.spec.get("brief", "")).split())[:200]
    yes = {True: "yes", False: "no"}
    ok, billed = entry.get("ok"), entry.get("billed")
    cost = f"${prep.estimate:.3f} estimate"
    reported = entry.get("cost_reported")
    if isinstance(reported, (int, float)) and not isinstance(reported, bool):
        cost += f", ${reported:.3f} reported"
    return (f"**{prep.run_id}**: {brief}\n\n"
            f"ok: {yes.get(ok, str(ok))}, billed: {yes.get(billed, str(billed))}, "
            f"{prep.seconds} s at {prep.resolution}, {cost}, clip `{prep.run_id}.mp4`")


class VideoRender(NodeType):
    family = "media"
    name = "video_render"
    title = "Video render"
    description = ("Renders one video clip through Seedance (Together) or Wan (DeepInfra); "
                   "every submission costs money and needs its own approval")
    Config = VideoRenderConfig
    inputs = [Port("spec", "json"), Port("runs", "storage"), Port("clips", "storage"),
              Port("frames", "storage"), Port("hosted", "storage")]
    outputs = [Port("result", "json"), Port("clip", "json"), Port("cost", "number"), Port("summary", "text")]
    ui = {"color": "#e0736b"}
    spends_money = True
    secrets: SecretStore | None = None
    client_factory: Callable[[], httpx.AsyncClient] | None = None

    def effect(self, config):
        return "write"

    def network(self, config):
        return (True, False)

    def secret_names(self) -> list[str]:
        return ["TOGETHER_API_KEY", "DEEPINFRA_TOKEN"]

    def input_descriptions(self) -> dict[str, str]:
        return {"spec": "the run spec: id, brief, payload, optional chain_from and notes"}

    # ------------------------------------------------------------ free checks

    def _token(self, provider: Provider) -> str:
        store = type(self).secrets
        if store is None:
            raise NodeError("secrets are not available")
        value = store.get_many([provider.secret]).get(provider.secret)
        if not isinstance(value, str) or not value.strip():
            raise NodeError(f"secret {provider.secret} is not set")
        return value

    def _mounts(self, ctx, config) -> dict[str, StorageMount]:
        mounts = {m.port: m for m in ctx.storage_mounts(self, config)}
        for port in ("runs", "clips", "frames", "hosted"):
            if port not in mounts:
                raise NodeError(f"storage {port}: not mounted")
        for port in ("runs", "clips", "hosted"):
            if not mounts[port].writable:
                raise NodeError(f"storage {port}: must be read-write")
        # The hosted folder is public: it must not be, hold or sit inside a private one.
        hosted = Path(os.path.realpath(mounts["hosted"].host))
        for port in ("runs", "clips", "frames"):
            other = Path(os.path.realpath(mounts[port].host))
            if _inside(hosted, other) or _inside(other, hosted):
                raise NodeError(f"storage hosted: the public folder overlaps the {port} folder")
        return mounts

    def _prepare(self, ctx, inputs: dict, config: VideoRenderConfig) -> _Prep:
        """Every free check, the price and the mode. Reads only: no network, no writes."""
        provider = PROVIDERS[config.provider]
        self._token(provider)
        if type(self).client_factory is None:
            raise NodeError("the network client is not available")
        mounts = self._mounts(ctx, config)
        runs = mounts["runs"].host
        spec = _parse_spec(inputs.get("spec"))
        run_id = spec["id"]
        payload = spec["payload"]
        chain_from = spec.get("chain_from")
        try:
            ledger.check_id(runs, run_id)
        except ledger.LedgerError as e:
            raise NodeError(str(e)) from None
        if "first_clip" in payload:
            raise NodeError("payload.first_clip: must not be set; the node hosts the chain_from clip as first_clip")
        if chain_from is not None and provider is not WAN:
            raise NodeError(f"chain_from: {provider.name} cannot chain; only wan takes a first_clip")
        if chain_from == run_id:
            raise NodeError("chain_from: a run cannot chain from itself")
        frames = [(name, _frame(mounts["frames"].host, name, value))
                  for name, value in provider.frame_fields(payload)]
        frame_names = {name: _content_name(real) for name, real in frames}
        try:
            sent = provider.with_urls(payload, {
                name: f"{PLACEHOLDER}{i}{real.suffix.lower()}" for i, (name, real) in enumerate(frames)})
            if chain_from is not None:
                sent["first_clip"] = f"{PLACEHOLDER}clip.mp4"
            provider.validate(sent)
            estimate = provider.estimate(sent, ctx.catalog)
            seconds = provider.seconds(sent)
            resolution = provider.resolution(sent)
        except SpecError as e:
            raise NodeError(f"spec: {e}") from None
        model = provider.model(sent)
        if estimate is None:
            raise NodeError(f"no known price for {model}; add one in Settings → Models")
        pred_clip = None
        if chain_from is not None:
            try:
                ledger.predecessor(runs, chain_from, seconds)
            except ledger.LedgerError as e:
                raise NodeError(f"chain_from: {e}") from None
            pred_clip = _clip(mounts["clips"].host, chain_from)
        clip_name = _content_name(pred_clip) if pred_clip is not None else None
        try:
            existing = ledger.read_result(runs, run_id)
            stored = ledger.read_spec(runs, run_id)
        except ledger.LedgerError as e:
            raise NodeError(str(e)) from None
        lines = [f"{provider.name}: {model}", f"{seconds} s at {resolution}"]
        lines += [f"{port}: {mounts[port].host}" for port in ("frames", "runs", "clips", "hosted")]
        if chain_from is not None:
            lines.append(f"chains from {chain_from}: its local clip is hosted as first_clip")
        mode = "submit"
        if existing is not None:
            status, job = existing.get("status"), existing.get("job_id")
            same = (stored is not None and _same_payload(stored.get("payload"), payload, provider)
                    and stored.get("chain_from") == chain_from)
            if existing.get("ok") is True:
                lines.append("re-spends on a run that already succeeded")
            elif same and status == "submitted" and provider is SEEDANCE and isinstance(job, str) and job:
                mode = "poll"
            elif (same and status in ("downloading", "download_failed")
                  and isinstance(existing.get("video_url"), str) and existing["video_url"]):
                mode = "download"
            if mode != "submit":
                lines.append(f"resumes job {job}: no new charge" if job else "resumes the download: no new charge")
            elif existing.get("ok") is not True and existing.get("billed") is not False:
                lines.append(f"an earlier attempt for this id ({status}) may already be billed; "
                             "this submits a new request")
        return _Prep(spec, run_id, provider, frames, chain_from, pred_clip, estimate, seconds,
                     resolution, model, mode, existing, mounts, lines, frame_names, clip_name)

    async def quote(self, ctx, inputs, config) -> Quote:
        prep = self._prepare(ctx, inputs, config)
        ctx.run_state()[_QUOTED] = prep.fingerprint(config)
        return Quote(prep.cost, tuple(prep.lines))

    # ------------------------------------------------------------ the run

    @staticmethod
    def _count(ctx, prep: _Prep, reported: float | None) -> None:
        """Add the billed clip to the run's usage: the provider's own cost when it gave one."""
        ctx.usage(Usage(seconds=prep.seconds, resolution=prep.resolution, reported_cost=reported),
                  prep.model, prep.provider.catalog_provider)

    def _unspent(self, mounts: dict[str, StorageMount] | None, spec: Any, msg: str) -> NodeError:
        """Record a failure from before anything was sent (billed: false), unless the ledger
        already holds a success or a possibly billed attempt, which it keeps."""
        try:
            run_id = spec.get("id") if isinstance(spec, dict) else json.loads(spec).get("id")
            runs = mounts["runs"].host
            ledger.check_id(runs, run_id)  # an id that would clash or is malformed: write nothing
            current = ledger.read_result(runs, run_id)
            if current is None or (current.get("ok") is not True and current.get("billed") is False):
                ledger.write_result(runs, run_id, {"ok": False, "status": "failed", "billed": False,
                                                   "error": msg})
        except Exception:  # noqa: BLE001 - nothing was spent; the error below says why
            pass
        return NodeError(msg)

    async def run(self, ctx, inputs, config):
        quoted = ctx.run_state().pop(_QUOTED, None)
        mounts = None
        try:
            mounts = self._mounts(ctx, config)
            prep = self._prepare(ctx, inputs, config)
        except NodeError as e:
            raise self._unspent(mounts, inputs.get("spec"), f"{e}; nothing was sent") from None
        if quoted is None:
            raise NodeError("no quote for this run's card; nothing was sent")
        if quoted != prep.fingerprint(config):  # leaves the ledger exactly as the card saw it
            raise NodeError("the spec, config, files or ledger changed since the approved card; "
                            "nothing was sent")
        token = self._token(prep.provider)
        async with type(self).client_factory() as client:
            if prep.mode == "submit":
                await self._submit(ctx, prep, config, token, client)
            elif prep.mode == "poll":
                await self._poll(ctx, prep, config, token, client)
            return await self._finish(prep, client)

    async def _submit(self, ctx, prep: _Prep, config, token: str, client: httpx.AsyncClient) -> None:
        runs, hosted = prep.mounts["runs"].host, prep.mounts["hosted"].host
        hosting.sweep(hosted, time.time())
        urls: dict[str, str] = {}
        clip_url = None
        try:
            for name, real in prep.frames:
                urls[name] = hosting.host(real, hosted, config.hosted_base_url)
            if prep.pred_clip is not None:
                clip_url = hosting.host(prep.pred_clip, hosted, config.hosted_base_url)
        except (ValueError, OSError) as e:
            raise self._unspent(prep.mounts, prep.spec, f"hosting failed: {e}; nothing was sent") from None
        hosted_names = {name: url.rsplit("/", 1)[-1] for name, url in urls.items()}
        if hosted_names != prep.frame_names or (
                clip_url is not None and clip_url.rsplit("/", 1)[-1] != prep.clip_name):
            raise self._unspent(prep.mounts, prep.spec,
                                "a frame or clip changed since the approved card; nothing was sent")
        for url in [*urls.values(), *([clip_url] if clip_url else [])]:
            try:
                await hosting.check_served(url, client)
            except ValueError as e:
                raise self._unspent(prep.mounts, prep.spec, f"hosted check failed: {e}; nothing was sent") from None
            except httpx.HTTPError as e:
                raise self._unspent(prep.mounts, prep.spec,
                                    f"hosted check failed: {url} did not serve ({type(e).__name__}); "
                                    "nothing was sent") from None
        spec = copy.deepcopy(prep.spec)
        if prep.provider is WAN and "seed" not in spec["payload"]:
            spec["payload"]["seed"] = _random.randbelow(SEED_LIMIT)
        try:
            sent = prep.provider.with_urls(spec["payload"], urls)
            if clip_url is not None:
                sent["first_clip"] = clip_url
            prep.provider.validate(sent)
        except SpecError as e:
            raise self._unspent(prep.mounts, prep.spec, f"spec: {e}; nothing was sent") from None
        previous_spec = ledger.read_spec(runs, prep.run_id)
        previous = ledger.read_result(runs, prep.run_id)
        ledger.write_spec(runs, spec)
        provisional = {"ok": False, "status": "submitting", "billed": "unknown", "cost_estimate": prep.estimate}
        if clip_url is not None:
            provisional["hosted_url"] = clip_url
        ledger.write_result(runs, prep.run_id, provisional)  # before the request leaves
        try:
            out = await prep.provider.submit(sent, token, client)  # exactly once, never retried
        except Rejected as e:
            ledger.update_result(runs, prep.run_id, {"billed": False, "status": "rejected", "error": e.detail})
            self._restore(runs, prep.run_id, previous, previous_spec)
            raise NodeError(f"{prep.provider.name} refused the request: {e.detail}") from None
        except SpecError as e:
            ledger.update_result(runs, prep.run_id, {"billed": False, "status": "rejected", "error": str(e)})
            self._restore(runs, prep.run_id, previous, previous_spec)
            raise NodeError(f"spec: {e}; nothing was sent") from None
        except Ambiguous as e:
            self._count(ctx, prep, prep.estimate)  # may be billed: never under-count the run
            ledger.update_result(runs, prep.run_id, {"billed": "unknown", "status": "ambiguous", "error": e.detail})
            raise NodeError(f"the submission may have been billed ({e.detail}); it is not resubmitted") from None
        except Exception as e:  # noqa: BLE001 - after sending, anything unexpected may be billed
            detail = f"unexpected {type(e).__name__}"
            self._count(ctx, prep, prep.estimate)
            ledger.update_result(runs, prep.run_id, {"billed": "unknown", "status": "ambiguous", "error": detail})
            raise NodeError(f"the submission may have been billed ({detail}); it is not resubmitted") from None
        if prep.provider is SEEDANCE:
            ctx.log(f"job {out.job_id} accepted")  # first, so the id survives a failing write
            ledger.update_result(runs, prep.run_id, {"status": "submitted", "job_id": out.job_id})
            prep.existing = ledger.read_result(runs, prep.run_id)
            await self._poll(ctx, prep, config, token, client)
        else:
            self._count(ctx, prep, out.cost_reported)  # Wan answers with the clip: billed now
            ledger.update_result(runs, prep.run_id, {
                "status": "downloading", "billed": True, "job_id": out.job_id,
                "video_url": out.video_url, "cost_reported": out.cost_reported,
            })
            prep.existing = ledger.read_result(runs, prep.run_id)

    @staticmethod
    def _restore(runs: Path, run_id: str, previous: dict | None, previous_spec: dict | None) -> None:
        """A refused re-spend cost nothing: an earlier success becomes the current entry again
        (the refused attempt and the archive line stay in .attempts.jsonl)."""
        if previous is None or previous.get("ok") is not True:
            return
        ledger.write_result(runs, run_id, previous)
        if previous_spec is not None:
            ledger.write_spec(runs, previous_spec)

    async def _poll(self, ctx, prep: _Prep, config, token: str, client: httpx.AsyncClient) -> None:
        """Poll a Seedance job until done. Polls cost nothing and may retry; never submits."""
        runs = prep.mounts["runs"].host
        job = prep.existing["job_id"]
        loop = asyncio.get_running_loop()
        deadline = loop.time() + config.poll_limit_s
        while True:
            try:
                out = await prep.provider.poll(job, token, client)
            except (Ambiguous, SpecError) as e:
                ctx.log(f"poll of job {job} failed ({e}); polling again", "warning")
            else:
                if out.status == "completed" and out.video_url:
                    self._count(ctx, prep, out.cost_reported)  # the job is done: billed now
                    break
                if out.status in ("failed", "cancelled", "canceled", "error"):
                    self._count(ctx, prep, prep.estimate)  # billed unknown: never under-count the run
                    ledger.update_result(runs, prep.run_id, {
                        "status": "failed", "billed": "unknown", "error": out.error or f"job {out.status}"})
                    raise NodeError(f"job {job} {out.status}: {out.error or 'no reason given'}; not resubmitted")
            if loop.time() >= deadline:
                raise NodeError(f"job {job} not done after {config.poll_limit_s:g} s; the result stays "
                                "submitted and a later run resumes polling without a new charge")
            await asyncio.sleep(config.poll_every_s)
        ledger.update_result(runs, prep.run_id, {
            "status": "downloading", "billed": True, "job_id": job, "video_url": out.video_url,
            "cost_reported": out.cost_reported,
        })
        prep.existing = ledger.read_result(runs, prep.run_id)

    async def _finish(self, prep: _Prep, client: httpx.AsyncClient) -> dict:
        runs, clips = prep.mounts["runs"].host, prep.mounts["clips"].host
        current = prep.existing or {}
        url = current.get("video_url")
        try:
            await self._download(url, clips, prep.run_id, client)
        except _DownloadError as e:
            ledger.update_result(runs, prep.run_id, {
                "ok": False, "billed": True, "status": "download_failed", "error": f"download failed: {e}"})
            raise NodeError(f"the clip download failed ({e}); the job is billed and a later run "
                            "resumes the download without a new charge") from None
        final = {
            "ok": True, "billed": True, "status": "completed", "video_url": url,
            "job_id": current.get("job_id"), "local_path": f"assets/clips/{prep.run_id}.mp4",
            "cost_estimate": prep.estimate, "cost_reported": current.get("cost_reported"),
            "resolution": prep.resolution,
        }
        if prep.provider is SEEDANCE:
            final["seconds"] = prep.seconds
        final["duration"] = prep.seconds
        if "error" in current:
            final["error"] = None
        ledger.update_result(runs, prep.run_id, final)
        entry = ledger.read_result(runs, prep.run_id)
        out = dict(entry)
        if isinstance(entry.get("hosted_url"), str):
            out["hosted_name"] = entry["hosted_url"].rsplit("/", 1)[-1]
        return {
            "result": out,
            "clip": {"storage": prep.mounts["clips"].storage_id, "path": f"{prep.run_id}.mp4"},
            "cost": prep.estimate,
            "summary": _summary(prep, entry),
        }

    async def _download(self, url: Any, clips: Path, run_id: str, client: httpx.AsyncClient) -> None:
        """Fetch the clip to a temp name, then rename any existing clip to a take and move it in."""
        if not isinstance(url, str) or not url.startswith("https://"):
            raise _DownloadError("the provider's video_url is not an https URL")
        last = "no attempt"
        for attempt in range(DOWNLOAD_TRIES):
            if attempt:
                await asyncio.sleep(DOWNLOAD_BACKOFF_S * attempt)
            with nolinks.folder(clips) as folder:
                f, tmp = nolinks.new_file(folder, hosting.TMP_PREFIX, ".mp4")
                try:
                    with f:
                        size = await self._fetch(url, f, client)
                        os.fchmod(f.fileno(), 0o644)
                    if size == 0:
                        raise _DownloadError("the clip was empty")
                    self._archive_clip(folder, run_id)
                    os.replace(tmp, f"{run_id}.mp4", src_dir_fd=folder, dst_dir_fd=folder)
                    return
                except (_DownloadError, httpx.HTTPError, OSError) as e:
                    nolinks.drop(tmp, folder)
                    last = str(e) if isinstance(e, _DownloadError) else type(e).__name__
                except BaseException:
                    nolinks.drop(tmp, folder)
                    raise
        raise _DownloadError(last)

    @staticmethod
    async def _fetch(url: str, f, client: httpx.AsyncClient) -> int:
        """GET url into f, following at most DOWNLOAD_MAX_HOPS redirects, each one https."""
        for _hop in range(DOWNLOAD_MAX_HOPS + 1):
            if not url.startswith("https://"):
                raise _DownloadError("a redirect left https; refused")
            async with client.stream("GET", url, follow_redirects=False, timeout=DOWNLOAD_TIMEOUT_S) as r:
                if r.status_code in (301, 302, 303, 307, 308):
                    location = r.headers.get("location")
                    if not location:
                        raise _DownloadError(f"HTTP {r.status_code} without a location")
                    url = urljoin(url, location)
                    continue
                if r.status_code != 200:
                    raise _DownloadError(f"HTTP {r.status_code}")
                size = 0
                async for chunk in r.aiter_bytes():
                    size += len(chunk)
                    if size > DOWNLOAD_MAX_BYTES:
                        raise _DownloadError("the clip is larger than 4 GB")
                    f.write(chunk)
                return size
        raise _DownloadError(f"more than {DOWNLOAD_MAX_HOPS} redirects")

    @staticmethod
    def _archive_clip(clips: int, run_id: str) -> None:
        if nolinks.look(f"{run_id}.mp4", clips) is not None:
            keep_take(clips, run_id, ".mp4")
