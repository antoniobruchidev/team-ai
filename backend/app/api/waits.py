from fastapi import APIRouter, Depends, Request

from app.api.identity import require_owner

router = APIRouter()


@router.get("/workflows/{slug}/waits", dependencies=[Depends(require_owner)])
async def owner_waits(slug: str, request: Request) -> dict:
    """The nodes of this workflow's live runs that wait for the owner. A gone workflow lists none."""
    return {"waits": request.app.state.run_manager.owner_waits(slug)}
