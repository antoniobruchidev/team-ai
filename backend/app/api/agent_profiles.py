from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ValidationError

from app.agents.profiles import ACTIONS, Profile, box_agent_uses
from app.api.identity import Principal, require_owner

router = APIRouter()


class ProfileBody(BaseModel):
    actions: list[str]


@router.get("/agent-profiles")
async def list_profiles(request: Request):
    profiles = await request.app.state.profiles.list()
    return {"profiles": [p.model_dump() for p in profiles], "actions": list(ACTIONS)}


@router.put("/agent-profiles/{name}")
async def put_profile(name: str, body: ProfileBody, request: Request, _: Principal = Depends(require_owner)):
    try:
        profile = Profile(name=name, actions=body.actions)
    except ValidationError as e:
        raise HTTPException(422, "; ".join(err["msg"] for err in e.errors()))
    await request.app.state.profiles.put(profile)
    return profile.model_dump()


@router.delete("/agent-profiles/{name}")
async def delete_profile(name: str, request: Request, _: Principal = Depends(require_owner)):
    for slug, node_id in box_agent_uses(request.app.state.workflow_store, name):
        raise HTTPException(409, f"profile {name} is used by box {node_id} of {slug}")
    await request.app.state.profiles.delete(name)
    return {"deleted": name}
