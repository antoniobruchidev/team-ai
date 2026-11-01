"""Image edit: one paid still per approval, edited from a frame with a text instruction.

Providers: Together FLUX Kontext (one source image) or nano-banana-2 on DeepInfra (the source frame plus
1-3 reference images). The DeepInfra result is cropped/resized to the source frame's size and its file
name carries a content hash, so a pinned frame never mismatches and a cached URL never shows a stale still.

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
import hashlib
import io
import json
import os
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field, field_validator

from app.nodes.base import NodeError, NodeType, Port, Quote, StorageMount
from app.nodes.builtin.video_render import _content_name, _frame, _inside, _regular
from app.render import hosting
from app.render.providers import Ambiguous, Rejected, SpecError, _submit
from app.store.secrets import SecretStore

IMAGES_API = "https://api.together.xyz/v1/images/generations"
SECRET = "TOGETHER_API_KEY"
DEEPINFRA_SECRET = "DEEPINFRA_TOKEN"
KONTEXT_PRO = "black-forest-labs/FLUX.1-kontext-pro"
# UNVERIFIED against DeepInfra's docs (they were not reachable when this was written): the model id, the
# endpoint shape and the price come from the owner's notes on earlier runs (~$0.07 a call). `model`,
# `api_url` and `price_per_image` in the config override all three without a code change.
DEEPINFRA_MODEL = "google/nano-banana-2"
DEEPINFRA_API = "https://api.deepinfra.com/v1/inference/"
MAX_REFS = 3
# USD per image, from Together's published list. Unverified against the live price page:
# the price card shows the number used, and `price_per_image` in the config overrides it.
PRICES = {
    KONTEXT_PRO: 0.04,
    "black-forest-labs/FLUX.1-kontext-max": 0.08,
    "black-forest-labs/FLUX.1-kontext-dev": 0.025,
    DEEPINFRA_MODEL: 0.07,
}
SPEC_KEYS = {"image", "instruction", "out"}
SUBMIT_TIMEOUT_S = 180.0
MAX_INSTRUCTION = 2000
PLACEHOLDER = "https://placeholder.invalid/frame.png"
_QUOTED = "image_edit:quoted"
_PNG = b"\x89PNG\r\n\x1a\n"


class ImageEditConfig(BaseModel):
    provider: Literal["together", "deepinfra"] = "together"
    model: str | None = None  # default: Kontext pro on together, nano-banana-2 on deepinfra
    api_url: str | None = None
    # DeepInfra's name for the image list in the request body. UNVERIFIED (docs unreachable); a wrong name
    # is silently dropped by the provider and the result is text-to-image, so check it on DeepInfra's API page.
    image_field: str = Field(default="image_urls", min_length=1)
    unique_out: bool | None = None  # size to the source and hash the file name; default: on for deepinfra
    price_per_image: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    hosted_base_url: str = "https://antoniobruchidev.mooo.info/f/"

    @field_validator("hosted_base_url", "api_url")
    @classmethod
    def _https(cls, v: str | None) -> str | None:
        if v is not None and (not v.startswith("https://") or any(c.isspace() for c in v)):
            raise ValueError("must be an https:// URL")
        return v

    @field_validator("model")
    @classmethod
    def _model(cls, v: str | None) -> str | None:
        if v is None:
            return None
        if not v.strip():
            raise ValueError("model must not be empty")
        return v.strip()

    @property
    def resolved_model(self) -> str:
        return self.model or (DEEPINFRA_MODEL if self.provider == "deepinfra" else KONTEXT_PRO)

    @property
    def endpoint(self) -> str:
        if self.api_url:
            return self.api_url
        return IMAGES_API if self.provider == "together" else DEEPINFRA_API + self.resolved_model

    @property
    def secret(self) -> str:
        return SECRET if self.provider == "together" else DEEPINFRA_SECRET

    @property
    def unique(self) -> bool:
        return self.unique_out if self.unique_out is not None else self.provider == "deepinfra"

    def price(self) -> float | None:
        return self.price_per_image if self.price_per_image is not None else PRICES.get(self.resolved_model)


@dataclass
class _Prep:
    spec: dict
    source: Path
    source_name: str  # sha256 hex + suffix: what gets hosted
    refs: list[tuple[Path, str]]  # reference images and their hosted names
    out: Path
    out_rel: str
    price: float
    mounts: dict[str, StorageMount]
    lines: list[str] = field(default_factory=list)

    def fingerprint(self, config: ImageEditConfig) -> str:
        return json.dumps({"spec": self.spec, "config": config.model_dump(mode="json"), "cost": self.price,
                           "lines": list(self.lines), "source": self.source_name,
                           "refs": [n for _, n in self.refs],
                           "replaces": os.path.lexists(self.out)}, sort_keys=True, default=str)


def _parse_spec(value: Any, config: ImageEditConfig) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise NodeError("spec: not valid JSON") from None
    if not isinstance(value, dict):
        raise NodeError("spec: must be a JSON object")
    extra = set(value) - SPEC_KEYS - {"refs"}
    if extra:
        raise NodeError(f"spec: unknown field(s) {sorted(extra)}")
    for key in sorted(SPEC_KEYS):
        if not isinstance(value.get(key), str) or not value[key].strip():
            raise NodeError(f"spec: {key} is required and must be text")
    if len(value["instruction"]) > MAX_INSTRUCTION:
        raise NodeError(f"spec: instruction is longer than {MAX_INSTRUCTION} characters")
    spec = {k: value[k] for k in SPEC_KEYS}
    if "refs" in value:
        refs = value["refs"]
        if (not isinstance(refs, list) or not 1 <= len(refs) <= MAX_REFS
                or not all(isinstance(r, str) and r.strip() for r in refs)):
            raise NodeError(f"spec: refs must be a list of 1 to {MAX_REFS} paths in the frames folder")
        if len(set(refs)) != len(refs) or value["image"] in refs:
            raise NodeError("spec: refs must be distinct and differ from spec.image")
        if config.provider != "deepinfra":
            raise NodeError("spec: refs need provider deepinfra; Together Kontext takes one image")
        spec["refs"] = list(refs)
    return spec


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


def _first_image(body: dict) -> str | None:
    """The first image in a provider body: OpenAI-style `data` items or a DeepInfra-style `images` list.
    Either base64, a data: URL or an https URL."""
    items = body.get("data")
    if isinstance(items, list) and items and isinstance(items[0], dict):
        v = items[0].get("b64_json") or items[0].get("url")
        return v if isinstance(v, str) else None
    images = body.get("images")
    if isinstance(images, list) and images and isinstance(images[0], str):
        return images[0]
    return None


def _png_size(head: bytes) -> tuple[int, int] | None:
    """(width, height) from a PNG's IHDR, or None when the bytes are not a PNG."""
    if not head.startswith(_PNG) or len(head) < 24 or head[12:16] != b"IHDR":
        return None
    return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")


class ImageEdit(NodeType):
    family = "media"
    name = "image_edit"
    title = "Image edit"
    description = (
        "Edits one still from a Storage folder with a text instruction and writes the result as a PNG into "
        "the same folder. Config `provider`: together (FLUX Kontext, one image) or deepinfra (nano-banana-2: "
        "the source plus 1-3 reference images, result sized to the source frame, file name carries a content "
        "hash). Every image costs money and needs its own approval on the price card. Wire the `image` "
        "output into a Display to review it before any video render. Spec: {image, instruction, out, refs?}. "
        "A redo of a fixed `out` keeps the old still as a numbered take."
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
        return [SECRET, DEEPINFRA_SECRET]

    def input_descriptions(self) -> dict[str, str]:
        return {"spec": "{image: path in the frames folder, instruction: what to change, out: new .png path "
                        "in the frames folder, refs: optional 1-3 more paths in the frames folder "
                        "(provider deepinfra only)}"}

    # ------------------------------------------------------------ free checks

    def _token(self, secret: str) -> str:
        store = type(self).secrets
        if store is None:
            raise NodeError("secrets are not available")
        value = store.get_many([secret]).get(secret)
        if not isinstance(value, str) or not value.strip():
            raise NodeError(f"secret {secret} is not set")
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
        self._token(config.secret)
        if type(self).client_factory is None:
            raise NodeError("the network client is not available")
        price = config.price()
        if price is None:
            raise NodeError(f"model {config.resolved_model}: no known price; set price_per_image in the config")
        mounts = self._mounts(ctx, config)
        spec = _parse_spec(inputs.get("spec"), config)
        frames = mounts["frames"].host
        try:
            source = _frame(frames, "image", spec["image"])
        except NodeError as e:
            raise NodeError(str(e).replace("payload.image", "spec.image")) from None
        out = _out_path(frames, spec["out"])
        if out == source:
            raise NodeError("spec.out: must differ from spec.image; an edit never overwrites its source")
        refs: list[tuple[Path, str]] = []
        for r in spec.get("refs", []):
            try:
                path = _frame(frames, "refs", r)
            except NodeError as e:
                raise NodeError(str(e).replace("payload.refs", "spec.refs")) from None
            if path == source or path == out or any(path == q for q, _ in refs):
                raise NodeError(f"spec.refs: {r!r} repeats the source, the output or another reference")
            refs.append((path, _content_name(path)))
        lines = [f"{config.provider}: {config.resolved_model}", f"1 image at ${price:.3f}",
                 f"edits {spec['image']} -> {spec['out']}"]
        if refs:
            lines.append(f"references: {', '.join(spec['refs'])}")
        if config.unique:
            lines.append("sized to the source frame; a content hash is added to the file name")
        lines += [f"frames: {frames}", f"hosted: {mounts['hosted'].host}"]
        if os.path.lexists(out) and not config.unique:
            lines.append("the existing still at out is kept as a numbered take")
        return _Prep(spec, source, _content_name(source), refs, out, spec["out"], price, mounts, lines)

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
        token = self._token(config.secret)
        hosted = prep.mounts["hosted"].host
        who = "Together" if config.provider == "together" else "DeepInfra"
        async with type(self).client_factory() as client:
            hosting.sweep(hosted, time.time())
            urls = []
            for path, name in [(prep.source, prep.source_name), *prep.refs]:
                try:
                    url = hosting.host(path, hosted, config.hosted_base_url)
                except (ValueError, OSError) as e:
                    raise NodeError(f"hosting failed: {e}; nothing was sent") from None
                if url.rsplit("/", 1)[-1] != name:
                    raise NodeError(f"{path.name} changed since the approved card; nothing was sent")
                try:
                    await hosting.check_served(url, client)
                except ValueError as e:
                    raise NodeError(f"hosted check failed: {e}; nothing was sent") from None
                except httpx.HTTPError as e:
                    raise NodeError(f"hosted check failed: {url} did not serve ({type(e).__name__}); "
                                    "nothing was sent") from None
                urls.append(url)
            if config.provider == "together":
                payload = {"model": config.resolved_model, "prompt": prep.spec["instruction"],
                           "image_url": urls[0], "n": 1, "response_format": "base64", "output_format": "png"}
            else:
                payload = {"prompt": prep.spec["instruction"], config.image_field: urls}
            try:
                body = await _submit(client, config.endpoint, token, payload, SUBMIT_TIMEOUT_S)  # once, never retried
            except Rejected as e:
                raise NodeError(f"{who} refused the request: {e.detail}; not billed") from None
            except (Ambiguous, SpecError) as e:
                detail = e.detail if isinstance(e, Ambiguous) else str(e)
                raise NodeError(f"the request may have been billed ({detail}); it is not resubmitted") from None
            except Exception as e:  # noqa: BLE001 - after sending, anything unexpected may be billed
                raise NodeError(f"the request may have been billed (unexpected {type(e).__name__}); "
                                "it is not resubmitted") from None
            first = _first_image(body)
            if isinstance(first, str) and first.startswith("https://"):
                try:  # the result is hosted by the provider: fetching it costs nothing more
                    got = await client.get(first)
                    if got.is_success:
                        body = {"data": [{"b64_json": base64.b64encode(got.content).decode()}]}
                except httpx.HTTPError:
                    pass  # falls through to "no PNG"
        data = self._decode(body)
        out, out_rel = prep.out, prep.out_rel
        if config.unique:
            raw = out.with_name(f"{out.stem}.raw.{hashlib.sha256(data).hexdigest()[:8]}.png")
            self._write(raw, data)  # the image is paid for: keep it if sizing fails
            try:
                data = self._fit(data, prep.source)
            except (NodeError, ImportError) as e:
                raise NodeError(f"{e}; the raw result is saved as {raw.name} in the output folder") from None
            raw.unlink(missing_ok=True)
            name = f"{out.stem}.{hashlib.sha256(data).hexdigest()[:8]}.png"
            out = out.with_name(name)
            out_rel = str(PurePosixPath(out_rel).with_name(name))
        self._write(out, data)
        mount = prep.mounts["frames"]
        brief = " ".join(prep.spec["instruction"].split())[:200]
        return {
            "image": {"storage": mount.storage_id, "path": out_rel},
            "cost": prep.price,
            "summary": f"**{out_rel}**: {brief}\n\nedited from `{prep.spec['image']}`, "
                       f"${prep.price:.3f} estimate, billed",
        }

    @staticmethod
    def _fit(data: bytes, source: Path) -> bytes:
        """The result as a PNG of exactly the source frame's size: scaled to cover, centre-cropped."""
        size = _png_size(source.read_bytes()[:32])
        if size is not None and size == _png_size(data[:32]):
            return data  # already the frame's size: no decoding needed
        from PIL import Image, UnidentifiedImageError
        try:
            with Image.open(source) as src:
                size = src.size
            with Image.open(io.BytesIO(data)) as img:
                img = img.convert("RGB")
                scale = max(size[0] / img.width, size[1] / img.height)
                w, h = max(size[0], round(img.width * scale)), max(size[1], round(img.height * scale))
                img = img.resize((w, h), Image.LANCZOS)
                left, top = (w - size[0]) // 2, (h - size[1]) // 2
                buf = io.BytesIO()
                img.crop((left, top, left + size[0], top + size[1])).save(buf, "PNG")
                return buf.getvalue()
        except (UnidentifiedImageError, OSError):
            raise NodeError("the request was billed but the image could not be sized to the source frame; "
                            "nothing was written and it is not resubmitted") from None

    @staticmethod
    def _decode(body: dict) -> bytes:
        b64 = _first_image(body)
        if isinstance(b64, str) and b64.startswith("data:"):
            b64 = b64.partition(",")[2]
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
