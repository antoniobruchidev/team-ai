from fastapi import APIRouter, Depends, HTTPException, Request, Response
from app.api.identity import Principal, require_owner
from app.github.service import EXPOSED

router = APIRouter()


@router.get("/build/routine")
async def routine_status(request: Request, _: Principal = Depends(require_owner)) -> dict:
    return request.app.state.routine.status()


@router.put("/build/routine")
async def set_routine(request: Request, _: Principal = Depends(require_owner)) -> dict:
    if (await request.app.state.github.status())["exposed"]:
        raise HTTPException(409, EXPOSED)
    # Parsed by hand: FastAPI's own 422 would echo the submitted token back in `input`.
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or not isinstance(body.get("routine_id"), str) or not isinstance(body.get("token"), str):
        raise HTTPException(422, "routine_id and token are required strings")
    try:
        return request.app.state.routine.configure(body["routine_id"], body["token"])
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@router.delete("/build/routine", status_code=204)
async def forget_routine(request: Request, _: Principal = Depends(require_owner)) -> Response:
    request.app.state.routine.forget()
    return Response(status_code=204)
