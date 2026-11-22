from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ValidationError

from app.agents.profiles import ACTIONS, TOOLS, Profile, agent_step_uses, box_agent_uses, sync_profile_users
from app.api.identity import Principal, require_owner
from app.api.workflows import sync_box_files

router = APIRouter()


class ProfileBody(BaseModel):
    actions: list[str]
    tools: list[str] = []


@router.get("/agent-profiles")
async def list_profiles(request: Request):
    profiles = await request.app.state.profiles.list()
    return {"profiles": [p.model_dump() for p in profiles], "actions": list(ACTIONS), "tools": list(TOOLS)}


@router.put("/agent-profiles/{name}")
async def put_profile(name: str, body: ProfileBody, request: Request, _: Principal = Depends(require_owner)):
    try:
        profile = Profile(name=name, actions=body.actions, tools=body.tools)
    except ValidationError as e:
        raise HTTPException(422, "; ".join(err["msg"] for err in e.errors()))
    async with request.app.state.profiles.lock:
        await request.app.state.profiles.put(profile)
    # Every workflow whose box agents or agent steps use it gets their files rewritten (a running
    # Claude Code Operator's only: sync is a no-op otherwise).
    state = request.app.state
    await sync_profile_users(state.workflow_store, name, lambda slug, wf: sync_box_files(state, slug, wf),
                             state.registry)
    return profile.model_dump()


@router.delete("/agent-profiles/{name}")
async def delete_profile(name: str, request: Request, _: Principal = Depends(require_owner)):
    profiles = request.app.state.profiles
    async with profiles.lock:  # no approved box agent takes it up between the check and the delete
        for slug, node_id in box_agent_uses(request.app.state.workflow_store, name):
            raise HTTPException(409, f"profile {name} is used by box {node_id} of {slug}")
        for slug, path in agent_step_uses(request.app.state.workflow_store, name, request.app.state.registry):
            raise HTTPException(409, f"profile {name} is used by agent step {path} of {slug}")
        await profiles.delete(name)
    return {"deleted": name}
