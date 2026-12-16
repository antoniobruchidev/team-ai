import re

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, field_validator

from app.api.identity import Principal, require_owner
from app.store.workflows import WorkflowStore

router = APIRouter()

EXPO_TOKEN = re.compile(r"^Expo(nent)?PushToken\[[A-Za-z0-9_-]{1,190}\]$")


class TokenBody(BaseModel):
    token: str


class NewToken(TokenBody):
    @field_validator("token")
    @classmethod
    def _expo(cls, v: str) -> str:
        if not EXPO_TOKEN.match(v):
            raise ValueError("not an Expo push token")
        return v


class NotifyBody(BaseModel):
    on: bool


@router.post("/push/tokens", status_code=204)
async def register_token(body: NewToken, request: Request, p: Principal = Depends(require_owner)) -> Response:
    await request.app.state.run_store.push_token_add(body.token, p.device)
    return Response(status_code=204)


@router.post("/push/tokens/remove", status_code=204, dependencies=[Depends(require_owner)])
async def remove_token(body: TokenBody, request: Request) -> Response:
    await request.app.state.run_store.push_token_remove(body.token)
    return Response(status_code=204)


@router.get("/push/notify", dependencies=[Depends(require_owner)])
async def notify_list(request: Request) -> dict:
    return {"on": await request.app.state.run_store.notify_phone_slugs()}


@router.put("/workflows/{slug}/notify", dependencies=[Depends(require_owner)])
async def set_notify(slug: str, body: NotifyBody, request: Request) -> dict:
    store: WorkflowStore = request.app.state.workflow_store
    try:
        store.load(slug)
    except FileNotFoundError:
        raise HTTPException(404, "workflow not found")
    await request.app.state.run_store.set_notify_phone(slug, body.on, "owner")
    return {"on": body.on}
