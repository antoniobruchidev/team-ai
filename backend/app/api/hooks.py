"""POST /hooks/<name>: a signed post starts the webhook's workflow. Mounted without the token
dependency: the HMAC signature over the raw body is the route's only identity."""

import hmac
import json
import time

from fastapi import APIRouter, HTTPException, Request

from app.api.runs import StartRequest, launch_run
from app.nodes.builtin.webhook_input import TYPE, given_body
from app.webhooks import WEBHOOK_MAX_BYTES, WEBHOOK_SKEW_S, sign, webhook_input_problem

router = APIRouter()

TOO_BIG = "a webhook body is at most 256 KB"
BAD_SIGNATURE = "bad signature"


async def _read_capped(request: Request) -> bytes | None:
    """The raw body, or None once it passes WEBHOOK_MAX_BYTES; never reads more than one byte past."""
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk[: WEBHOOK_MAX_BYTES + 1 - len(raw)]
        if len(raw) > WEBHOOK_MAX_BYTES:
            return None
    return bytes(raw)


def _not_json(constant: str):
    raise ValueError(f"{constant} is not JSON")


def _signed(secret: str | None, request: Request, raw: bytes) -> bool:
    timestamp = request.headers.get("x-teamai-timestamp")
    signature = request.headers.get("x-teamai-signature")
    if secret is None or timestamp is None or signature is None:
        return False
    if not (timestamp.isascii() and timestamp.isdigit()) or len(timestamp) > 12:
        return False
    if abs(time.time() - int(timestamp)) > WEBHOOK_SKEW_S:
        return False
    # header values arrive latin-1 decoded: compare bytes, so any value compares without raising
    return hmac.compare_digest(sign(secret, timestamp, raw).encode(), signature.encode("latin-1"))


@router.post("/hooks/{name}", status_code=202)
async def post_hook(name: str, request: Request) -> dict:
    state = request.app.state
    store = state.run_store
    hook = await store.webhook_get(name)
    if hook is None:
        raise HTTPException(404, "no such webhook")  # not logged: there is no webhook to log it on

    async def refuse(status: int, detail: str):
        await store.webhook_post_add(name, status, detail, None)
        raise HTTPException(status, detail)

    raw = await _read_capped(request)
    if raw is None:
        await refuse(413, TOO_BIG)
    if not _signed(state.webhook_secrets.get(name), request, raw):
        await refuse(401, BAD_SIGNATURE)
    if not hook["enabled"]:
        await refuse(403, "webhook is off")
    try:
        value = json.loads(raw, parse_constant=_not_json)
    except ValueError:  # bad UTF-8 and NaN/Infinity included
        await refuse(400, "the body is not JSON")
    slug = hook["slug"]
    try:
        wf = state.workflow_store.load(slug)
    except FileNotFoundError:
        await refuse(404, "workflow not found")
    problem = webhook_input_problem(wf)
    if problem is not None:
        await refuse(409, problem)
    try:
        record = await launch_run(request, slug, StartRequest(), types={TYPE: given_body(value)})
    except HTTPException as exc:  # launch_run's own refusals: issues, serving, a vanished workflow
        detail = exc.detail if isinstance(exc.detail, str) else "the workflow does not validate"
        await store.webhook_post_add(name, exc.status_code, detail, None)
        raise
    await store.webhook_post_add(name, 202, "started", record.id)
    return {"run_id": record.id}
