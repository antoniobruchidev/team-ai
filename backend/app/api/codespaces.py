from fastapi import APIRouter, Depends, HTTPException, Request, Response
from app.api.identity import Principal, require_owner
from app.codespaces.old_token import close_notice, notice_due
from app.codespaces.service import CodespaceError

router = APIRouter()


def _config(request: Request) -> dict:
    return {"separate_github_token": request.app.state.codespaces.token_status()["separate"]}


@router.get("/codespaces/config")
async def get_config(request: Request, _: Principal = Depends(require_owner)) -> dict:
    return _config(request)


@router.put("/codespaces/config")
async def put_config(request: Request, _: Principal = Depends(require_owner)) -> dict:
    # Parsed by hand: FastAPI's own 422 would echo the submitted token back in `input`.
    try:
        body = await request.json()
    except ValueError:
        body = None
    if isinstance(body, dict) and "claude_token" in body:  # a page left open from 0.4.0 or older
        raise HTTPException(422, "TeamAI no longer keeps a Claude token")
    if not isinstance(body, dict) or not isinstance(body.get("github_token", ""), str):
        raise HTTPException(422, "github_token must be a string")
    try:
        if "github_token" in body:
            request.app.state.codespaces.configure_token(body["github_token"])
    except CodespaceError as exc:
        raise HTTPException(422, str(exc))
    return _config(request)


@router.delete("/codespaces/config/github_token", status_code=204)
async def forget_github_token(request: Request, _: Principal = Depends(require_owner)) -> Response:
    request.app.state.codespaces.forget_token()
    return Response(status_code=204)


@router.get("/codespaces/token-notice")
async def token_notice(request: Request, _: Principal = Depends(require_owner)) -> dict:
    return {"due": notice_due(request.app.state.settings)}


@router.delete("/codespaces/token-notice", status_code=204)
async def close_token_notice(request: Request, _: Principal = Depends(require_owner)) -> Response:
    close_notice(request.app.state.settings)
    return Response(status_code=204)
