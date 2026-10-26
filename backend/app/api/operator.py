from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from app.api.identity import Principal, require_owner, require_same_slug

router = APIRouter()


class ModeRequest(BaseModel):
    mode: Literal["edit", "monitor"]


def _view(settings: dict) -> dict:
    return {"mode": settings["operator_mode"], "wake_on_run_end": settings["wake_on_run_end"]}


@router.get("/workflows/{slug}/operator", dependencies=[Depends(require_same_slug())])
async def get_operator(slug: str, request: Request) -> dict:
    return _view(await request.app.state.run_store.get_workflow_settings(slug))


@router.put("/workflows/{slug}/operator/mode")
async def set_mode(
    slug: str, body: ModeRequest, request: Request, p: Principal = Depends(require_owner)
) -> dict:
    store = request.app.state.run_store
    await store.set_operator_mode(slug, body.mode, p.kind)
    return _view(await store.get_workflow_settings(slug))
