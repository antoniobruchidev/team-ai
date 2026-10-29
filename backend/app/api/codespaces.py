from fastapi import APIRouter, Depends, HTTPException, Request, Response
from app.api.identity import Principal, require_owner
from app.codespaces.service import CodespaceError
from app.github.service import EXPOSED, GitHubError, _clean_token

router = APIRouter()


def _config(request: Request) -> dict:
    s = request.app.state
    return {
        "claude_token": s.claude_token.configured(),
        "separate_github_token": s.codespaces.token_status()["separate"],
    }


@router.get("/codespaces/config")
async def get_config(request: Request, _: Principal = Depends(require_owner)) -> dict:
    return _config(request)


@router.put("/codespaces/config")
async def put_config(request: Request, _: Principal = Depends(require_owner)) -> dict:
    if (await request.app.state.github.status())["exposed"]:
        raise HTTPException(409, EXPOSED)
    # Parsed by hand: FastAPI's own 422 would echo the submitted token back in `input`.
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or any(
        k in body and not isinstance(body[k], str) for k in ("claude_token", "github_token")
    ):
        raise HTTPException(422, "claude_token and github_token must be strings")
    state = request.app.state
    try:
        # Validate both before writing either, so a 422 leaves nothing saved.
        if "claude_token" in body:
            _clean_token(body["claude_token"])
        if "github_token" in body:
            _clean_token(body["github_token"])
        if "claude_token" in body:
            state.claude_token.configure(body["claude_token"])
        if "github_token" in body:
            state.codespaces.configure_token(body["github_token"])
    except (GitHubError, CodespaceError) as exc:
        raise HTTPException(422, str(exc))
    return _config(request)


@router.delete("/codespaces/config/claude_token", status_code=204)
async def forget_claude_token(request: Request, _: Principal = Depends(require_owner)) -> Response:
    request.app.state.claude_token.forget()
    return Response(status_code=204)


@router.delete("/codespaces/config/github_token", status_code=204)
async def forget_github_token(request: Request, _: Principal = Depends(require_owner)) -> Response:
    request.app.state.codespaces.forget_token()
    return Response(status_code=204)
