import math
from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, field_validator

from app.api.identity import Principal, require_owner, require_same_slug
from app.engine.paid import paid_nodes, unpriced

router = APIRouter()


class LimitsRequest(BaseModel):
    budget_usd: float | None = None
    ceiling_usd: float | None = None

    @field_validator("budget_usd", "ceiling_usd")
    @classmethod
    def _amount(cls, v: float | None) -> float | None:
        if v is not None and (not math.isfinite(v) or v < 0):
            raise ValueError("a limit must be a finite number, 0 or more")
        return v


def ceiling_problem(budget_usd: float | None, ceiling_usd: float | None) -> str | None:
    """Why this pair is refused, else None; the PUT route and a limits proposal share it."""
    if budget_usd is not None and ceiling_usd is not None and ceiling_usd <= budget_usd:
        return "the ceiling must be higher than the budget"
    return None


async def _limits(slug: str, request: Request) -> dict:
    state = request.app.state
    try:
        wf = state.workflow_store.load(slug)
    except FileNotFoundError:
        raise HTTPException(404, "workflow not found")
    settings = await state.run_store.get_workflow_settings(slug)
    return {
        "budget_usd": settings["budget_usd"],
        "ceiling_usd": settings["ceiling_usd"],
        "paid_nodes": paid_nodes(wf, state.registry, state.catalog, state.service_catalog),
        "unpriced": [asdict(u) for u in unpriced(wf, state.registry, state.catalog, state.service_catalog)],
    }


@router.get("/workflows/{slug}/limits", dependencies=[Depends(require_same_slug())])
async def get_limits(slug: str, request: Request) -> dict:
    return await _limits(slug, request)


@router.put("/workflows/{slug}/limits")
async def put_limits(
    slug: str, body: LimitsRequest, request: Request, p: Principal = Depends(require_owner)
) -> dict:
    problem = ceiling_problem(body.budget_usd, body.ceiling_usd)
    if problem:
        raise HTTPException(422, problem)
    out = await _limits(slug, request)  # 404 before anything is stored
    await request.app.state.run_store.set_limits(slug, body.budget_usd, body.ceiling_usd, p.kind)
    out["budget_usd"], out["ceiling_usd"] = body.budget_usd, body.ceiling_usd
    run_limits = getattr(request.app.state, "run_limits", None)
    if run_limits is not None:
        await run_limits.limits_changed(slug)
    return out
