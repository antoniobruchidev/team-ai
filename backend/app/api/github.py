from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from app.api.identity import Principal, require_owner
from app.github.service import EXPOSED, GitHubError

router = APIRouter()


class GitHubSettings(BaseModel):
    token: str | None = None  # omit to change only the default
    default_auth: Literal["subscription", "api"]


@router.get("/github")
async def get_status(request: Request, p: Principal = Depends(require_owner)) -> dict:
    return await request.app.state.github.status()


@router.put("/github")
async def configure(body: GitHubSettings, request: Request, p: Principal = Depends(require_owner)) -> dict:
    svc = request.app.state.github
    try:
        if body.token is not None and body.token.strip():
            if (await svc.status())["exposed"]:
                raise HTTPException(409, EXPOSED)
            return await svc.configure(body.token.strip(), body.default_auth)
        return await svc.set_default_auth(body.default_auth)
    except GitHubError as e:
        raise HTTPException(400, {"error": "github_rejected", "message": str(e)})


@router.delete("/github", status_code=204)
async def forget(request: Request, p: Principal = Depends(require_owner)) -> Response:
    await request.app.state.github.forget()
    return Response(status_code=204)
