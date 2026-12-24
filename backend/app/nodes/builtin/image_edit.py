"""Image edit: one paid still per approval, edited from a frame with a text instruction.

Providers: Together FLUX Kontext or nano-banana-2 on DeepInfra, both with ONE source image. DeepInfra's
native endpoint takes a single image, inline as a data URL in `image` (nothing is hosted); reference images
are rejected before any paid call, because that endpoint would ignore them. The DeepInfra result is cropped/resized to the source frame's size and its file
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
import stat
import time
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field, field_validator

from app.nodes.base import NodeError, NodeType, Port, Quote, StorageMount, opened
from app.nodes.builtin.video_render import _content_name, _frame, keep_take
from app.nolinks import Folder
from app.providers.base import Usage
from app.providers.catalog import Catalog
from app.render import hosting
from app.render.providers import Ambiguous, Rejected, SpecError, _submit
from app.store.secrets import SecretStore

IMAGES_API = "https://api.together.xyz/v1/images/generations"
SECRET = "TOGETHER_API_KEY"
DEEPINFRA_SECRET = "DEEPINFRA_TOKEN"
KONTEXT_PRO = "black-forest-labs/FLUX.1-kontext-pro"
# DeepInfra's published record for the model (GET api.deepinfra.com/models/google/nano-banana-2, 2026-11-01):
# in_schema GeminiProImageIn takes prompt, image (ONE image, base64 or data URL), aspect_ratio, seed, webhook.
# Any other key is silently ignored by the provider, so the body is checked against this list before sending.
DEEPINFRA_MODEL = "google/nano-banana-2"
DEEPINFRA_API = "https://api.deepinfra.com/v1/inference/"
DEEPINFRA_IN_SCHEMA = {
    DEEPINFRA_MODEL: frozenset({"prompt", "image", "aspect_ratio", "seed", "webhook"}),
}
MAX_SOURCE_BYTES = 20 * 1024 * 1024
INPUT_IMAGES = 1  # every call sends exactly one source image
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
    aspect_ratio: str | None = Field(default=None, min_length=1)  # DeepInfra: e.g. "16:9"; default: provider's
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

    def price(self, catalog: Catalog) -> float | None:
        """USD per call. `price_per_image` overrides the whole call; otherwise the model catalog's
        `per_image` (Settings → Models), plus its `per_input_image` for the one source image."""
        if self.price_per_image is not None:
            return self.price_per_image
        info = catalog.find(self.provider, self.resolved_model)
        if info is not None and info.free:  # marked free in Settings → Models
            return 0.0
        if info is None or not info.per_image:
            return None
        return round(info.per_image + INPUT_IMAGES * (info.per_input_image or 0), 6)

    def usage(self, reported_cost: float | None = None) -> Usage:
        """What one call bills; an overriding `price_per_image` is the call's whole cost."""
        cost = reported_cost if reported_cost is not None else self.price_per_image
        return Usage(images=1, input_images=INPUT_IMAGES, reported_cost=cost)


@dataclass
class _Prep:
    spec: dict
    source: str  # its path in the frames folder
    source_name: str  # sha256 hex + suffix: what gets hosted
    out: str  # its path in the frames folder, links resolved
    out_rel: str  # as the spec says it
    replaces: bool  # there is a still at `out` already
    price: float
    mounts: dict[str, StorageMount]
    folders: dict[str, Folder]  # of the mounts, by port: open for the whole work of the node
    lines: list[str] = field(default_factory=list)

    def fingerprint(self, config: ImageEditConfig) -> str:
        return json.dumps({"spec": self.spec, "config": config.model_dump(mode="json"), "cost": self.price,
                           "lines": list(self.lines), "source": self.source_name,
                           "replaces": self.replaces}, sort_keys=True, default=str)


def _parse_spec(value: Any, config: ImageEditConfig) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise NodeError("spec: not valid JSON") from None
    if not isinstance(value, dict):
        raise NodeError("spec: must be a JSON object")
    if "refs" in value:
        raise NodeError(f"spec: refs are not supported by {config.provider}: "
                        + ("Together Kontext takes one image" if config.provider == "together" else
                           "DeepInfra's native endpoint takes one image and would ignore them")
                        + "; nothing was sent")
    extra = set(value) - SPEC_KEYS
    if extra:
        raise NodeError(f"spec: unknown field(s) {sorted(extra)}")
    for key in sorted(SPEC_KEYS):
        if not isinstance(value.get(key), str) or not value[key].strip():
            raise NodeError(f"spec: {key} is required and must be text")
    if len(value["instruction"]) > MAX_INSTRUCTION:
        raise NodeError(f"spec: instruction is longer than {MAX_INSTRUCTION} characters")
    spec = {k: value[k] for k in SPEC_KEYS}
    return spec


def _out_path(frames: Folder, value: str) -> str:
    """The output file's path in the folder: a new or existing regular .png, never through a link that leads out."""
    p = PurePosixPath(value)
    if p.is_absolute() or "\\" in value or ".." in p.parts or "\x00" in value or "://" in value:
        raise NodeError(f"spec.out: {value!r} must be a relative path inside the folder (no '..', not absolute)")
    if p.suffix.lower() != ".png":
        raise NodeError(f"spec.out: {value!r} must end in .png")
    try:
        rel = frames.place(value)
        there = _there(frames, rel)
    except OSError:
        raise NodeError(f"spec.out: {value!r} leads outside the folder") from None
    if there is not None and not stat.S_ISREG(there.st_mode):
        raise NodeError(f"spec.out: {value!r} exists and is not a regular file")
    return rel


def _there(frames: Folder, rel: str) -> os.stat_result | None:
    """What is at a path from Folder.place(), or None."""
    parent, _, name = rel.rpartition("/")
    try:
        with frames.sub(parent) as folder:
            return folder.look(name)
    except FileNotFoundError:
        return None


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
        "one source image sent inline, no reference images, result sized to the source frame, file name carries a content "
        "hash). Every image costs money and needs its own approval on the price card. Wire the `image` "
        "output into a Display to review it before any video render. Spec: {image, instruction, out}. "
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
                        "in the frames folder}"}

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
        needed = ("frames", "hosted") if config.provider == "together" else ("frames",)
        for port in needed:
            if port not in mounts:
                raise NodeError(f"storage {port}: not mounted")
            if not mounts[port].writable:
                raise NodeError(f"storage {port}: must be read-write")
        if config.provider != "together":
            return {"frames": mounts["frames"]}
        hosted, frames = mounts["hosted"].host, mounts["frames"].host
        if hosted.around(frames) or frames.around(hosted):
            raise NodeError("storage hosted: the public folder overlaps the frames folder")
        return mounts

    def _prepare(self, ctx, inputs: dict, config: ImageEditConfig, mounts: dict[str, StorageMount],
                 folders: dict[str, Folder]) -> _Prep:
        """Every free check and the price. Reads only: no network, no writes."""
        self._token(config.secret)
        if type(self).client_factory is None:
            raise NodeError("the network client is not available")
        price = config.price(ctx.catalog)
        if price is None:
            raise NodeError(f"model {config.resolved_model}: no known price; set price_per_image in the config")
        spec = _parse_spec(inputs.get("spec"), config)
        frames = folders["frames"]
        try:
            source = _frame(frames, "image", spec["image"])
        except NodeError as e:
            raise NodeError(str(e).replace("payload.image", "spec.image")) from None
        out = _out_path(frames, spec["out"])
        if out == source:
            raise NodeError("spec.out: must differ from spec.image; an edit never overwrites its source")
        lines = [f"{config.provider}: {config.resolved_model}",
                 f"1 source image, ${price:.3f} per call"
                 + (" (output + 1 input image)" if config.provider == "deepinfra" else ""),
                 f"edits {spec['image']} -> {spec['out']}"]
        if config.unique:
            lines.append("sized to the source frame; a content hash is added to the file name")
        lines.append(f"frames: {frames}")
        if config.provider == "together":
            lines.append(f"hosted: {mounts['hosted'].host}")
        replaces = _there(frames, out) is not None
        if replaces and not config.unique:
            lines.append("the existing still at out is kept as a numbered take")
        return _Prep(spec, source, _content_name(frames, source), out, spec["out"], replaces, price, mounts, folders, lines)

    async def quote(self, ctx, inputs, config) -> Quote:
        mounts = self._mounts(ctx, config)
        with opened(mounts.values()) as folders:
            prep = self._prepare(ctx, inputs, config, mounts, folders)
            if config.provider == "deepinfra":
                self._deepinfra_body(prep, config)  # a doomed body fails here, before anyone approves a price
        ctx.run_state()[_QUOTED] = prep.fingerprint(config)
        return Quote(prep.price, tuple(prep.lines))

    # ------------------------------------------------------------ the run

    async def run(self, ctx, inputs, config):
        quoted = ctx.run_state().pop(_QUOTED, None)
        with ExitStack() as open_folders:
            try:
                mounts = self._mounts(ctx, config)
                folders = open_folders.enter_context(opened(mounts.values()))
            except NodeError as e:
                raise NodeError(f"{e}; nothing was sent") from None
            return await self._run(ctx, inputs, config, quoted, mounts, folders)

    async def _run(self, ctx, inputs, config, quoted, mounts: dict[str, StorageMount], folders: dict[str, Folder]) -> dict:
        frames = folders["frames"]
        try:
            prep = self._prepare(ctx, inputs, config, mounts, folders)
        except NodeError as e:
            raise NodeError(f"{e}; nothing was sent") from None
        if quoted is None:
            raise NodeError("no quote for this run's card; nothing was sent")
        if quoted != prep.fingerprint(config):
            raise NodeError("the spec, config or files changed since the approved card; nothing was sent")
        token = self._token(config.secret)
        who = "Together" if config.provider == "together" else "DeepInfra"
        if config.provider == "deepinfra":
            payload = self._deepinfra_body(prep, config)  # checked against in_schema before any network use
        async with type(self).client_factory() as client:
            if config.provider == "together":
                hosted = folders["hosted"]
                hosting.sweep(hosted, time.time())
                try:
                    url = hosting.host(frames, prep.source, hosted, config.hosted_base_url)
                except (ValueError, OSError) as e:
                    raise NodeError(f"hosting failed: {e}; nothing was sent") from None
                if url.rsplit("/", 1)[-1] != prep.source_name:
                    raise NodeError(f"{PurePosixPath(prep.source).name} changed since the approved card; nothing was sent")
                try:
                    await hosting.check_served(url, client)
                except ValueError as e:
                    raise NodeError(f"hosted check failed: {e}; nothing was sent") from None
                except httpx.HTTPError as e:
                    raise NodeError(f"hosted check failed: {url} did not serve ({type(e).__name__}); "
                                    "nothing was sent") from None
                payload = {"model": config.resolved_model, "prompt": prep.spec["instruction"],
                           "image_url": url, "n": 1, "response_format": "base64", "output_format": "png"}
            try:
                body = await _submit(client, config.endpoint, token, payload, SUBMIT_TIMEOUT_S)  # once, never retried
            except Rejected as e:
                raise NodeError(f"{who} refused the request: {e.detail}; not billed") from None
            except (Ambiguous, SpecError) as e:
                ctx.usage(config.usage(prep.price), config.resolved_model, config.provider)  # may be billed
                detail = e.detail if isinstance(e, Ambiguous) else str(e)
                raise NodeError(f"the request may have been billed ({detail}); it is not resubmitted") from None
            except Exception as e:  # noqa: BLE001 - after sending, anything unexpected may be billed
                ctx.usage(config.usage(prep.price), config.resolved_model, config.provider)
                raise NodeError(f"the request may have been billed (unexpected {type(e).__name__}); "
                                "it is not resubmitted") from None
            ctx.usage(config.usage(), config.resolved_model, config.provider)  # answered: billed
            first = _first_image(body)
            if isinstance(first, str) and first.startswith("https://"):
                try:  # the result is hosted by the provider: fetching it costs nothing more
                    got = await client.get(first)
                    if got.is_success:
                        body = {"data": [{"b64_json": base64.b64encode(got.content).decode()}]}
                except httpx.HTTPError:
                    pass  # falls through to "no PNG"
        data = self._decode(body)
        out, out_rel = PurePosixPath(prep.out), prep.out_rel
        if config.unique:
            raw = out.with_name(f"{out.stem}.raw.{hashlib.sha256(data).hexdigest()[:8]}.png")
            self._write(frames, str(raw), data)  # the image is paid for: keep it if sizing fails
            try:
                data = self._fit(data, frames, prep.source)
            except (NodeError, ImportError) as e:
                raise NodeError(f"{e}; the raw result is saved as {raw.name} in the output folder") from None
            with frames.sub(str(raw.parent)) as folder:
                folder.drop(raw.name)
            name = f"{out.stem}.{hashlib.sha256(data).hexdigest()[:8]}.png"
            out = out.with_name(name)
            out_rel = str(PurePosixPath(out_rel).with_name(name))
        self._write(frames, str(out), data)
        mount = prep.mounts["frames"]
        brief = " ".join(prep.spec["instruction"].split())[:200]
        return {
            "image": {"storage": mount.storage_id, "path": out_rel},
            "cost": prep.price,
            "summary": f"**{out_rel}**: {brief}\n\nedited from `{prep.spec['image']}`, "
                       f"${prep.price:.3f} estimate, billed",
        }

    @staticmethod
    def _deepinfra_body(prep: _Prep, config: ImageEditConfig) -> dict:
        """The native-endpoint body: the one source frame inline as a data URL. Fails closed on any key the
        model's published in_schema does not list (the provider would silently ignore it)."""
        allowed = DEEPINFRA_IN_SCHEMA.get(config.resolved_model, DEEPINFRA_IN_SCHEMA[DEEPINFRA_MODEL])
        try:
            with prep.folders["frames"].open_file(prep.source) as f:
                raw = f.read(MAX_SOURCE_BYTES + 1)
        except OSError as e:
            raise NodeError(f"spec.image: cannot be read ({e.strerror}); nothing was sent") from None
        if len(raw) > MAX_SOURCE_BYTES:
            raise NodeError(f"spec.image: larger than {MAX_SOURCE_BYTES // 1024 // 1024} MB; nothing was sent")
        if not raw.startswith(_PNG):
            raise NodeError("spec.image: must be a PNG; nothing was sent")
        body: dict = {"prompt": prep.spec["instruction"],
                      "image": "data:image/png;base64," + base64.b64encode(raw).decode()}
        if config.aspect_ratio:
            body["aspect_ratio"] = config.aspect_ratio
        unknown = sorted(set(body) - allowed)
        if unknown:
            raise NodeError(f"request key(s) {unknown} are not in {config.resolved_model}'s in_schema; "
                            "nothing was sent")
        return body

    @staticmethod
    def _fit(data: bytes, frames: Folder, source: str) -> bytes:
        """The result as a PNG of exactly the source frame's size: scaled to cover, centre-cropped."""
        try:
            with frames.open_file(source) as f:
                raw = f.read()
        except OSError as e:
            raise NodeError(f"the request was billed but the source frame cannot be read ({e.strerror}); "
                            "it is not resubmitted") from None
        size = _png_size(raw[:32])
        if size is not None and size == _png_size(data[:32]):
            return data  # already the frame's size: no decoding needed
        from PIL import Image, UnidentifiedImageError
        from app.raster import open_image
        try:
            with open_image(io.BytesIO(raw)) as src:
                size = src.size
            with open_image(io.BytesIO(data)) as img:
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
    def _write(frames: Folder, rel: str, data: bytes) -> None:
        out = PurePosixPath(rel)
        with frames.sub(str(out.parent), make=True) as folder:
            f, tmp = folder.new_file(hosting.TMP_PREFIX, ".png")
            try:
                with f:
                    f.write(data)
                    os.fchmod(f.fileno(), 0o644)
                if folder.look(out.name) is not None:
                    keep_take(folder, out.stem, out.suffix)
                folder.rename(tmp, out.name)
            except BaseException:
                folder.drop(tmp)
                raise
