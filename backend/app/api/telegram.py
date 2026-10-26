from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from app.api.identity import Principal, require_owner

router = APIRouter()


class BotToken(BaseModel):
    bot_token: str


@router.get("/telegram")
async def get_status(request: Request, p: Principal = Depends(require_owner)) -> dict:
    return request.app.state.telegram.status()


@router.put("/telegram")
async def configure(body: BotToken, request: Request, p: Principal = Depends(require_owner)) -> dict:
    try:
        return await request.app.state.telegram.configure(body.bot_token.strip())
    except ValueError as e:
        raise HTTPException(400, {"error": "telegram_rejected", "message": str(e)})


@router.delete("/telegram", status_code=204)
async def forget(request: Request, p: Principal = Depends(require_owner)) -> Response:
    await request.app.state.telegram.forget()
    return Response(status_code=204)
