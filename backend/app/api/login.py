import hmac

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.api.identity import OWNER_COOKIE

router = APIRouter()


@router.get("/login", include_in_schema=False)
def login(request: Request, token: str = "") -> RedirectResponse:
    if not token or not hmac.compare_digest(token.encode(), request.app.state.tokens.owner_token().encode()):
        raise HTTPException(status_code=403, detail="bad token")
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(OWNER_COOKIE, token, httponly=True, samesite="lax", path="/")
    return response
