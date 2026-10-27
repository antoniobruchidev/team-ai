import logging
import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.api.identity import OWNER_COOKIE

router = APIRouter()

_TOKEN_IN_URL = re.compile(r"(token=)[^&\s\"]*")


class HideUrlTokens(logging.Filter):
    """Masks `token=` in the URLs uvicorn logs (the sign-in link, WebSocket query tokens)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                _TOKEN_IN_URL.sub(r"\1***", a) if isinstance(a, str) else a for a in record.args
            )
        return True


def hide_url_tokens() -> None:
    for name in ("uvicorn.access", "uvicorn.error"):
        logger = logging.getLogger(name)
        if not any(isinstance(f, HideUrlTokens) for f in logger.filters):
            logger.addFilter(HideUrlTokens())


@router.get("/login", include_in_schema=False)
def login(request: Request, token: str = "") -> RedirectResponse:
    principal = request.app.state.tokens.resolve(token)
    if principal is None or principal.kind != "owner":
        raise HTTPException(status_code=403, detail="bad token")
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(OWNER_COOKIE, token, httponly=True, samesite="lax", path="/")
    return response
