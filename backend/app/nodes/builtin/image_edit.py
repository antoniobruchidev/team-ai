"""Image edit: one paid still per approval, edited from a frame with a text instruction (Together FLUX Kontext).

Money rules, the same as video_render's:
- `quote` is free: it reads files, never the network, never writes or hosts.
- `run` only does what its own quote, in this run, put on the approved card (a fingerprint
  of spec, config, files and price); anything else fails before a byte leaves.
- The one submission is never retried; an unclear outcome is reported, not resubmitted.
- A redo of the same output path keeps the earlier still as `<name>.takeN.png`.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import httpx
from pydantic import BaseModel, Field, field_validator

from app.nodes.base import NodeError, NodeType, Port, Quote, StorageMount
from app.nodes.builtin.video_render import _content_name, _frame, _inside, _regular
from app.render import hosting
from app.render.providers import Ambiguous, Rejected, SpecError, _submit
from app.store.secrets import SecretStore

IMAGES_API = "https://api.together.xyz/v1/images/generations"
SECRET = "TOGETHER_API_KEY"
# USD per image, from Together's published list. Unverified against the live price page:
# the price card shows the number used, and `price_per_image` in the config overrides it.
PRICES = {
    "black-forest-labs/FLUX.1-kontext-pro": 0.04,
    "black-forest-labs/FLUX.1-kontext-max": 0.08,
    "black-forest-labs/FLUX.1-kontext-dev": 0.025,
}
SPEC_KEYS = {"image", "instruction", "out"}
SUBMIT_TIMEOUT_S = 180.0
MAX_INSTRUCTION = 2000
PLACEHOLDER = "https://placeholder.invalid/frame.png"
_QUOTED = "image_edit:quoted"
_PNG = b"\x89PNG\r\n\x1a\n"


class ImageEditConfig(BaseModel):
    model: str = "black-forest-labs/FLUX.1-kontext-pro"
    price_per_image: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    hosted_base_url: str = "https://antoniobruchidev.mooo.info/f/"

    @field_validator("hosted_base_url")
    @classmethod
    def _https(cls, v: str) -> str:
        if not v.startswith("https://") or any(c.isspace() for c in v):
            raise ValueError("hosted_base_url must be an https:// URL")
        return v

    @field_validator("model")
    @classmethod
    def _model(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("model must not be empty")
        return v.strip()

    def price(self) -> float | None:
        return self.price_per_image if self.price_per_image is not None else PRICES.get(self.model)


@dataclass
class _Prep:
    spec: dict
    source: Path
    source_name: str  # sha256 hex + suffix: what gets hosted
    out: Path
    out_rel: str
    price: float
    mounts: dict[str, StorageMount]
    lines: list[str] = field(default_factory=list)

    def fingerprint(self, config: ImageEditConfig) -> str:
        return json.dumps({"spec": self.spec, "config": config.model_dump(mode="json"), "cost": self.price,
                           "lines": list(self.lines), "source": self.source_name,
                           "replaces": os.path.lexists(self.out)}, sort_keys=True, default=str)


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
    for key in sorted(SPEC_KEYS):
        if not isinstance(value.get(key), str) or not value[key].strip():
            raise NodeError(f"spec: {key} is required and must be text")
    if len(value["instruction"]) > MAX_INSTRUCTION:
        raise NodeError(f"spec: instruction is longer than {MAX_INSTRUCTION} characters")
    return {k: value[k] for k in SPEC_KEYS}


def _out_path(root: Path, value: str) -> Path:
    """The output file: a new or existing regular .png inside the folder, never through a link."""
    p = PurePosixPath(value)
    if p.is_absolute() or "\\" in value or ".." in p.parts or "\x00" in value or "://" in value:
        raise NodeError(f"spec.out: {value!r} must be a relative path inside the folder (no '..', not absolute)")
    if p.suffix.lower() != ".png":
        raise NodeError(f"spec.out: {value!r} must end in .png")
    real_root = Path(os.path.realpath(root))
    dest = real_root / value
    parent = Path(os.path.realpath(dest.parent))
    if not _inside(real_root, parent):
        raise NodeError(f"spec.out: {value!r} leads outside the folder")
    dest = parent / dest.name
    if os.path.lexists(dest) and not _regular(dest):
        raise NodeError(f"spec.out: {value!r} exists and is not a regular file")
    return dest


class ImageEdit(NodeType):
    family = "media"
    name = "image_edit"
    title = "Image edit"
    description = (
        "Edits one still from a Storage folder with a text instruction (Together FLUX Kontext) and writes "
        "the result as a PNG into the same folder. Every image costs money and needs its own approval on "
        "the price card. Wire the `image` output into a Display to review it before any video render. "
        "Spec: {image, instruction, out}. One source image per call; a redo of `out` keeps the old still "
        "as a numbered take."
    )
    Config = ImageEditConfig
    inputs = [Port("spec", "json"), Port("frames", "storage"), Port("hosted", "storage")]
    outputs = [Port("image", "json"), Port("cost", "number"), Port("summary", "text")]
    ui = {"color": "#e0736b"}
    spends_money = True
    secrets: SecretStore | None = None
    client_factory: Callable[[], httpx.AsyncClient] | None = None

    def effect(self, config):
        return "write"

    def network(self, config):
        return (True, False)

    def secret_names(self) -> list[str]:
        return [SECRET]

    def input_descriptions(self) -> dict[str, str]:
        return {"spec": "{image: path in the frames folder, instruction: what to change, out: new .png path "
                        "in the frames folder}"}

    # ------------------------------------------------------------ free checks

    def _token(self) -> str:
        store = type(self).secrets
        if store is None:
            raise NodeError("secrets are not available")
        value = store.get_many([SECRET]).get(SECRET)
        if not isinstance(value, str) or not value.strip():
            raise NodeError(f"secret {SECRET} is not set")
        return value

    def _mounts(self, ctx, config) -> dict[str, StorageMount]:
        mounts = {m.port: m for m in ctx.storage_mounts(self, config)}
        for port in ("frames", "hosted"):
            if port not in mounts:
                raise NodeError(f"storage {port}: not mounted")
            if not mounts[port].writable:
                raise NodeError(f"storage {port}: must be read-write")
        hosted = Path(os.path.realpath(mounts["hosted"].host))
        frames = Path(os.path.realpath(mounts["frames"].host))
        if _inside(hosted, frames) or _inside(frames, hosted):
            raise NodeError("storage hosted: the public folder overlaps the frames folder")
        return mounts

    def _prepare(self, ctx, inputs: dict, config: ImageEditConfig) -> _Prep:
        """Every free check and the price. Reads only: no network, no writes."""
        self._token()
        if type(self).client_factory is None:
            raise NodeError("the network client is not available")
        price = config.price()
        if price is None:
            raise NodeError(f"model {config.model}: no known price; set price_per_image in the config")
        mounts = self._mounts(ctx, config)
        spec = _parse_spec(inputs.get("spec"))
        frames = mounts["frames"].host
        try:
            source = _frame(frames, "image", spec["image"])
        except NodeError as e:
            raise NodeError(str(e).replace("payload.image", "spec.image")) from None
        out = _out_path(frames, spec["out"])
        if out == source:
            raise NodeError("spec.out: must differ from spec.image; an edit never overwrites its source")
        lines = [f"{config.model}", f"1 image at ${price:.3f}", f"edits {spec['image']} -> {spec['out']}",
                 f"frames: {frames}", f"hosted: {mounts['hosted'].host}"]
        if os.path.lexists(out):
            lines.append("the existing still at out is kept as a numbered take")
        return _Prep(spec, source, _content_name(source), out, spec["out"], price, mounts, lines)

    async def quote(self, ctx, inputs, config) -> Quote:
        prep = self._prepare(ctx, inputs, config)
        ctx.run_state()[_QUOTED] = prep.fingerprint(config)
        return Quote(prep.price, tuple(prep.lines))

    # ------------------------------------------------------------ the run

    async def run(self, ctx, inputs, config):
        quoted = ctx.run_state().pop(_QUOTED, None)
        try:
            prep = self._prepare(ctx, inputs, config)
        except NodeError as e:
            raise NodeError(f"{e}; nothing was sent") from None
        if quoted is None:
            raise NodeError("no quote for this run's card; nothing was sent")
        if quoted != prep.fingerprint(config):
            raise NodeError("the spec, config or files changed since the approved card; nothing was sent")
        token = self._token()
        hosted = prep.mounts["hosted"].host
        async with type(self).client_factory() as client:
            hosting.sweep(hosted, time.time())
            try:
                url = hosting.host(prep.source, hosted, config.hosted_base_url)
            except (ValueError, OSError) as e:
                raise NodeError(f"hosting failed: {e}; nothing was sent") from None
            if url.rsplit("/", 1)[-1] != prep.source_name:
                raise NodeError("the source image changed since the approved card; nothing was sent")
            try:
                await hosting.check_served(url, client)
            except ValueError as e:
                raise NodeError(f"hosted check failed: {e}; nothing was sent") from None
            except httpx.HTTPError as e:
                raise NodeError(f"hosted check failed: {url} did not serve ({type(e).__name__}); "
                                "nothing was sent") from None
            payload = {"model": config.model, "prompt": prep.spec["instruction"], "image_url": url,
                       "n": 1, "response_format": "base64", "output_format": "png"}
            try:
                body = await _submit(client, IMAGES_API, token, payload, SUBMIT_TIMEOUT_S)  # once, never retried
            except Rejected as e:
                raise NodeError(f"Together refused the request: {e.detail}; not billed") from None
            except (Ambiguous, SpecError) as e:
                detail = e.detail if isinstance(e, Ambiguous) else str(e)
                raise NodeError(f"the request may have been billed ({detail}); it is not resubmitted") from None
            except Exception as e:  # noqa: BLE001 - after sending, anything unexpected may be billed
                raise NodeError(f"the request may have been billed (unexpected {type(e).__name__}); "
                                "it is not resubmitted") from None
        data = self._decode(body)
        self._write(prep.out, data)
        mount = prep.mounts["frames"]
        brief = " ".join(prep.spec["instruction"].split())[:200]
        return {
            "image": {"storage": mount.storage_id, "path": prep.out_rel},
            "cost": prep.price,
            "summary": f"**{prep.out_rel}**: {brief}\n\nedited from `{prep.spec['image']}`, "
                       f"${prep.price:.3f} estimate, billed",
        }

    @staticmethod
    def _decode(body: dict) -> bytes:
        items = body.get("data")
        b64 = items[0].get("b64_json") if isinstance(items, list) and items and isinstance(items[0], dict) else None
        try:
            data = base64.b64decode(b64, validate=True) if isinstance(b64, str) else b""
        except binascii.Error:
            data = b""
        if not data.startswith(_PNG):
            raise NodeError("the request was billed but the response held no PNG image; nothing was written "
                            "and it is not resubmitted")
        return data

    @staticmethod
    def _write(out: Path, data: bytes) -> None:
        out.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=out.parent, prefix=hosting.TMP_PREFIX, suffix=".png")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.chmod(tmp, 0o644)
            if os.path.lexists(out):
                k = 1
                while os.path.lexists(out.with_name(f"{out.stem}.take{k}.png")):
                    k += 1
                os.rename(out, out.with_name(f"{out.stem}.take{k}.png"))
            os.replace(tmp, out)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
