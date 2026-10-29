from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from app.api.identity import Principal, require_owner
from app.github.service import EXPOSED

router = APIRouter()


class RoutineBody(BaseModel):
    routine_id: str
    token: str


@router.get("/build/routine")
async def routine_status(request: Request, _: Principal = Depends(require_owner)) -> dict:
    return request.app.state.routine.status()


@router.put("/build/routine")
async def set_routine(body: RoutineBody, request: Request, _: Principal = Depends(require_owner)) -> dict:
    if (await request.app.state.github.status())["exposed"]:
        raise HTTPException(409, EXPOSED)
    try:
        return request.app.state.routine.configure(body.routine_id, body.token)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@router.delete("/build/routine", status_code=204)
async def forget_routine(request: Request, _: Principal = Depends(require_owner)) -> Response:
    request.app.state.routine.forget()
    return Response(status_code=204)
