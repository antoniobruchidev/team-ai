"""Paid video providers: Seedance (Together) and Wan (DeepInfra).

Money safety rules enforced here, at the lowest layer:
- submit validates the payload itself and sends exactly one request, never retried.
- HTTP 4xx -> Rejected (refused, no job).  Everything else that is not a clean,
  well-formed 2xx -> Ambiguous (the provider may have accepted and billed).
- Secrets and headers never reach logs, exception text or `.detail`.

Prices come from the model catalog (Settings → Models), never from this module: `estimate`
is None when the catalog has no per-second price for the model at the chosen resolution.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

import httpx

if TYPE_CHECKING:
    from app.providers.catalog import Catalog

SEEDANCE_API = "https://api.together.xyz/v2/videos"
SEEDANCE_MODEL = "ByteDance/Seedance-2.5"
WAN_MODEL = "Wan-AI/Wan2.7-I2V"
WAN_API = "https://api.deepinfra.com/v1/inference/" + WAN_MODEL
SEEDANCE_RESOLUTIONS = frozenset({"480p", "720p"})
WAN_RESOLUTIONS = frozenset({"720P", "1080P"})
WAN_TIMEOUT_S = 900.0
SEEDANCE_TIMEOUT_S = 60.0
POLL_TIMEOUT_S = 30.0
INLINE_IMAGE_MAX = 61_440
_DETAIL_MAX = 500
_BODY_MAX = 1000  # a 2xx body kept in Ambiguous.detail: the paid response must not be lost
_JOB_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}")


class SpecError(ValueError):
    """The payload is invalid; nothing was sent."""


class Ambiguous(Exception):
    """The request may have been accepted (and billed)."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


class Rejected(Exception):
    """The provider refused the request before any job existed."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


@dataclass
class Outcome:
    video_url: str | None
    job_id: str | None
    cost_reported: float | None
    status: str
    error: str | None


class Provider(Protocol):
    name: str
    secret: str
    catalog_provider: str  # the provider name its model has in the model catalog

    def frame_fields(self, payload: dict) -> list[tuple[str, str]]: ...
    def with_urls(self, payload: dict, urls: dict[str, str]) -> dict: ...
    def validate(self, payload: dict) -> None: ...
    def model(self, payload: dict) -> str: ...
    def resolution(self, payload: dict) -> str: ...
    def estimate(self, payload: dict, catalog: Catalog) -> float | None: ...
    def seconds(self, payload: dict) -> int: ...
    async def submit(self, payload: dict, token: str, client: httpx.AsyncClient) -> Outcome: ...
    async def poll(self, job_id: str, token: str, client: httpx.AsyncClient) -> Outcome: ...


# ---------------------------------------------------------------- helpers


def _redact(text: str, token: str, limit: int = _DETAIL_MAX) -> str:
    if token:
        text = text.replace(token, "[redacted]")
    text = re.sub(r"(?i)(bearer|authorization:?)\s+\S+", r"\1 [redacted]", text)
    return text[:limit]


def _body(body: Any, token: str) -> str:
    """A redacted, size-capped copy of a response body for the ledger."""
    text = body if isinstance(body, str) else json.dumps(body, default=str)
    return _redact(text, token, _BODY_MAX)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _need(cond: bool, msg: str) -> None:
    if not cond:
        raise SpecError(msg)


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _estimate(provider: Provider, payload: dict, catalog: Catalog) -> float | None:
    """Seconds x the catalog's per-second price at the payload's resolution; None when unpriced."""
    secs = provider.seconds(payload)  # validates first: bad resolution -> SpecError
    info = catalog.find(provider.catalog_provider, provider.model(payload))
    if info is not None and info.free:  # marked free in Settings → Models
        return 0.0
    price = info.per_second_for(provider.resolution(payload)) if info is not None else 0
    return round(price * secs, 6) if price else None


def _check_token(token: str) -> None:
    if not isinstance(token, str) or not token.strip():
        raise Rejected("missing API token")  # nothing sent, so safe to call a refusal


def _replace_paths(payload: dict, fields: list[tuple[str, str]], urls: dict[str, str]) -> dict:
    known = {p for p, _ in fields}
    unknown = set(urls) - known
    _need(not unknown, f"unknown frame field(s): {sorted(unknown)}")
    out = copy.deepcopy(payload)
    for path, url in urls.items():
        _set_path(out, path, url)
    return out


_TOKEN = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)|\[(\d+)\]")


def _set_path(obj: Any, path: str, value: str) -> None:
    keys: list[str | int] = [m.group(1) or int(m.group(2)) for m in _TOKEN.finditer(path)]
    for k in keys[:-1]:
        obj = obj[k]
    obj[keys[-1]] = value


async def _send(client: httpx.AsyncClient, method: str, url: str, token: str,
                *, json: dict | None, timeout: float) -> httpx.Response:
    """One request, no retry. Transport failures surface as httpx errors."""
    return await client.request(method, url, headers=_headers(token), json=json, timeout=timeout)


def _json(resp: httpx.Response, token: str = "") -> dict:
    try:
        body = resp.json()
    except ValueError:
        raise Ambiguous(f"HTTP {resp.status_code}: response was not JSON; body: {_body(resp.text, token)}") from None
    if not isinstance(body, dict):
        raise Ambiguous(f"HTTP {resp.status_code}: unexpected response shape; body: {_body(resp.text, token)}")
    return body


async def _submit(client, url, token, payload, timeout) -> dict:
    _check_token(token)
    try:
        resp = await _send(client, "POST", url, token, json=payload, timeout=timeout)
    except httpx.TimeoutException as e:
        raise Ambiguous(f"timeout ({type(e).__name__}); the job may exist and be billed") from None
    except httpx.TransportError as e:
        raise Ambiguous(f"transport error ({type(e).__name__}); the job may exist and be billed") from None
    if 400 <= resp.status_code < 500:
        raise Rejected(f"HTTP {resp.status_code}: {_redact(resp.text, token)}")
    if not 200 <= resp.status_code < 300:
        raise Ambiguous(f"HTTP {resp.status_code}: {_redact(resp.text, token)}")
    return _json(resp, token)


# ---------------------------------------------------------------- Seedance


class _Seedance:
    name = "seedance"
    secret = "TOGETHER_API_KEY"
    catalog_provider = "together"
    _keys = {"model", "prompt", "resolution", "seconds", "media"}

    def _frames(self, payload: dict) -> list:
        media = payload.get("media")
        frames = media.get("frame_images") if isinstance(media, dict) else None
        return frames if isinstance(frames, list) else []

    def frame_fields(self, payload: dict) -> list[tuple[str, str]]:
        return [
            (f"media.frame_images[{i}].input_image", f["input_image"])
            for i, f in enumerate(self._frames(payload))
            if isinstance(f, dict) and isinstance(f.get("input_image"), str)
        ]

    def with_urls(self, payload: dict, urls: dict[str, str]) -> dict:
        return _replace_paths(payload, self.frame_fields(payload), urls)

    def validate(self, payload: dict) -> None:
        _need(isinstance(payload, dict), "payload must be an object")
        extra = set(payload) - self._keys
        _need(not extra, f"unknown field(s): {sorted(extra)}")
        _need(payload.get("model") == SEEDANCE_MODEL, f"model must be {SEEDANCE_MODEL}")
        p = payload.get("prompt")
        _need(isinstance(p, str) and p.strip() != "", "prompt is required")
        _need(payload.get("resolution") in SEEDANCE_RESOLUTIONS, "resolution must be 480p or 720p")
        s = payload.get("seconds")
        _need(isinstance(s, str) and re.fullmatch(r"[1-9][0-9]{0,2}", s) is not None,
              "seconds must be an integer string")
        _need(4 <= int(s) <= 30, "seconds must be between 4 and 30")
        media = payload.get("media")
        _need(isinstance(media, dict) and set(media) <= {"frame_images"}, "media.frame_images is required")
        frames = media.get("frame_images")
        _need(isinstance(frames, list) and 1 <= len(frames) <= 2,
              "media.frame_images needs 1 or 2 frames")
        for f in frames:
            _need(isinstance(f, dict) and set(f) <= {"input_image", "frame"},
                  "frame_images entries need input_image (and optional frame)")
            img = f.get("input_image")
            _need(isinstance(img, str) and img != "", "frame input_image must be a non-empty string")
            _need(not img.startswith("data:") or len(img) <= INLINE_IMAGE_MAX,
                  "inline image exceeds 61440 characters")

    def seconds(self, payload: dict) -> int:
        self.validate(payload)
        return int(payload["seconds"])

    def model(self, payload: dict) -> str:
        return SEEDANCE_MODEL

    def resolution(self, payload: dict) -> str:
        return payload["resolution"]

    def estimate(self, payload: dict, catalog: Catalog) -> float | None:
        return _estimate(self, payload, catalog)

    def _outcome(self, body: dict) -> Outcome:
        status = body.get("status")
        outputs = body.get("outputs")
        url = outputs.get("video_url") if isinstance(outputs, dict) else None
        err = body.get("error")
        return Outcome(
            video_url=url if isinstance(url, str) else None,
            job_id=body.get("id") if isinstance(body.get("id"), str) else None,
            cost_reported=None,
            status=status if isinstance(status, str) else "unknown",
            error=str(err)[:_DETAIL_MAX] if err else None,
        )

    async def submit(self, payload: dict, token: str, client: httpx.AsyncClient) -> Outcome:
        self.validate(payload)
        body = await _submit(client, SEEDANCE_API, token, payload, SEEDANCE_TIMEOUT_S)
        out = self._outcome(body)
        if out.job_id is None:
            raise Ambiguous("accepted response carried no job id; the job may exist and be billed; "
                            f"body: {_body(body, token)}")
        return out

    async def poll(self, job_id: str, token: str, client: httpx.AsyncClient) -> Outcome:
        _need(isinstance(token, str) and token.strip() != "", "missing API token")
        _need(isinstance(job_id, str) and _JOB_ID.fullmatch(job_id) is not None, "invalid job id")
        try:
            resp = await _send(client, "GET", f"{SEEDANCE_API}/{job_id}", token,
                               json=None, timeout=POLL_TIMEOUT_S)
        except httpx.HTTPError as e:
            raise Ambiguous(f"poll failed ({type(e).__name__})") from None
        if resp.status_code != 200:
            raise Ambiguous(f"poll HTTP {resp.status_code}: {_redact(resp.text, token)}")
        out = self._outcome(_json(resp, token))
        if out.job_id is None:
            out.job_id = job_id
        return out


# ---------------------------------------------------------------- Wan

WAN_DEFAULTS: dict[str, Any] = {
    "duration": 5, "resolution": "720P", "prompt_extend": False, "watermark": False,
}


def build_payload(payload: dict) -> dict:
    """The request body Wan is sent: the spec with defaults applied."""
    return {**WAN_DEFAULTS, **payload}


class _Wan:
    name = "wan"
    secret = "DEEPINFRA_TOKEN"
    catalog_provider = "deepinfra"
    _keys = {"prompt", "negative_prompt", "first_frame", "last_frame", "first_clip", "duration",
             "resolution", "seed", "prompt_extend", "watermark"}

    def frame_fields(self, payload: dict) -> list[tuple[str, str]]:
        return [(k, payload[k]) for k in ("first_frame", "last_frame", "first_clip")
                if isinstance(payload.get(k), str)]

    def with_urls(self, payload: dict, urls: dict[str, str]) -> dict:
        return _replace_paths(payload, self.frame_fields(payload), urls)

    def validate(self, payload: dict) -> None:
        _need(isinstance(payload, dict), "payload must be an object")
        extra = set(payload) - self._keys
        _need(not extra, f"unknown field(s): {sorted(extra)}")
        body = build_payload(payload)
        p = body.get("prompt")
        _need(isinstance(p, str) and p.strip() != "", "prompt is required")
        _need(len(p) <= 5000, "prompt must be at most 5000 characters")
        n = body.get("negative_prompt")
        if n is not None:
            _need(isinstance(n, str) and len(n) <= 500, "negative_prompt must be at most 500 characters")
        _need(_is_int(body["duration"]) and 2 <= body["duration"] <= 15,
              "duration must be an integer between 2 and 15")
        _need(body["resolution"] in WAN_RESOLUTIONS, "resolution must be 720P or 1080P")
        _need(isinstance(body["prompt_extend"], bool), "prompt_extend must be a boolean")
        _need(isinstance(body["watermark"], bool), "watermark must be a boolean")
        if "seed" in body:
            _need(_is_int(body["seed"]) and 0 <= body["seed"] <= 2147483647,
                  "seed must be an integer between 0 and 2147483647")
        has_f, has_c = "first_frame" in body, "first_clip" in body
        _need(has_f != has_c, "exactly one of first_frame / first_clip is required")
        for k in ("first_frame", "last_frame", "first_clip"):
            if k in body:
                v = body[k]
                _need(isinstance(v, str) and v != "", f"{k} must be a non-empty string")
                _need(not v.startswith("data:") or len(v) <= INLINE_IMAGE_MAX,
                      f"{k}: inline image exceeds 61440 characters")

    def seconds(self, payload: dict) -> int:
        self.validate(payload)
        return build_payload(payload)["duration"]

    def model(self, payload: dict) -> str:
        return WAN_MODEL

    def resolution(self, payload: dict) -> str:
        return build_payload(payload)["resolution"]

    def estimate(self, payload: dict, catalog: Catalog) -> float | None:
        return _estimate(self, payload, catalog)

    async def submit(self, payload: dict, token: str, client: httpx.AsyncClient) -> Outcome:
        self.validate(payload)
        body = await _submit(client, WAN_API, token, build_payload(payload), WAN_TIMEOUT_S)
        url = body.get("video_url")
        if not isinstance(url, str) or not url:
            raise Ambiguous("accepted response carried no video_url; the job may be billed; "
                            f"body: {_body(body, token)}")
        status = body.get("inference_status")
        cost = status.get("cost") if isinstance(status, dict) else None
        rid = body.get("request_id")
        return Outcome(
            status="completed", video_url=url,
            job_id=rid if isinstance(rid, str) else None,
            cost_reported=float(cost) if _is_num(cost) else None, error=None,
        )

    async def poll(self, job_id: str, token: str, client: httpx.AsyncClient) -> Outcome:
        raise NotImplementedError("Wan is synchronous; there is nothing to poll")


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


SEEDANCE: Provider = _Seedance()
WAN: Provider = _Wan()
PROVIDERS: dict[str, Provider] = {"seedance": SEEDANCE, "wan": WAN}
