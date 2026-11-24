import secrets

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ValidationError, field_validator

from app.agents.profiles import NAME_RE
from app.api.identity import Principal, principal, require_owner
from app.deployer.proposals import hook_destinations, paste_hint, used_by, users
from app.webhooks import webhook_input_problem

router = APIRouter()


class WebhookName(BaseModel):
    name: str

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not NAME_RE.match(v):
            raise ValueError("a webhook name is a lowercase letter then up to 23 lowercase letters, digits or dashes")
        return v


class WebhookBody(BaseModel):
    slug: str
    enabled: bool = True


async def _row(state, row: dict) -> dict:
    return {**row, "posts": await state.run_store.webhook_posts(row["name"])}


@router.get("/webhooks")
async def list_webhooks(request: Request, p: Principal = Depends(principal)):
    state = request.app.state
    rows = await state.run_store.webhooks_list(p.slug if p.kind == "operator" else None)
    return {"webhooks": [await _row(state, r) for r in rows]}


@router.put("/webhooks/{name}")
async def put_webhook(name: str, body: WebhookBody, request: Request, _: Principal = Depends(require_owner)):
    try:
        WebhookName(name=name)
    except ValidationError as e:
        raise HTTPException(422, "; ".join(err["msg"] for err in e.errors()))
    state = request.app.state
    try:
        wf = state.workflow_store.load(body.slug)
    except FileNotFoundError:
        raise HTTPException(404, "workflow not found")
    existing = await state.run_store.webhook_get(name)
    switching_off = not body.enabled and existing is not None and existing["slug"] == wf.slug
    if not switching_off and (problem := webhook_input_problem(wf)):  # switching off always works
        raise HTTPException(400, problem)
    async with state.webhooks_lock:
        created = await state.run_store.webhook_get(name) is None
        await state.run_store.webhook_put(name, wf.slug, body.enabled)
        secret = None
        if created:
            secret = secrets.token_urlsafe(32)
            state.webhook_secrets.set(name, secret)
        row = await state.run_store.webhook_get(name)
    out = await _row(state, row)
    if secret is not None:
        out["secret"] = secret
    return out


@router.post("/webhooks/{name}/rotate")
async def rotate_webhook(name: str, request: Request, _: Principal = Depends(require_owner)):
    state = request.app.state
    async with state.webhooks_lock:
        if await state.run_store.webhook_get(name) is None:
            raise HTTPException(404, "webhook not found")
        # a deployed package posting here keeps the old secret valid until a push sends it the new one
        held_by = await users(state, webhook=name)
        secret = state.webhook_secrets.rotate(name, held_by)
    # A destination is tied to the webhook by its address only, so its secret is the owner's to
    # change: the answer names where to paste the new one.
    dests: set[str] = set()
    for row in await state.run_store.deployments_list():
        if f"{row['server']}/{row['slug']}" in held_by:
            dests |= set(await hook_destinations(state, row, [name]))
    return {"secret": secret, "held_by": held_by, "destinations": sorted(dests), "hint": paste_hint(dests)}


@router.delete("/webhooks/{name}")
async def delete_webhook(name: str, request: Request, _: Principal = Depends(require_owner)):
    state = request.app.state
    async with state.webhooks_lock:
        if (who := await used_by(state, webhook=name)) is not None:
            raise HTTPException(409, f"used by the deployed package {who}")
        await state.run_store.webhook_delete(name)
        state.webhook_secrets.delete(name)
    return {"deleted": name}
