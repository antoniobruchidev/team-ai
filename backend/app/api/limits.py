import math
from typing import Self

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, field_validator, model_validator

from app.api.identity import Principal, require_owner, require_same_slug
from app.engine.paid import paid_nodes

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

    @model_validator(mode="after")
    def _order(self) -> Self:
        if self.budget_usd is not None and self.ceiling_usd is not None and self.ceiling_usd <= self.budget_usd:
            raise ValueError("the ceiling must be higher than the budget")
        return self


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
    }


@router.get("/workflows/{slug}/limits", dependencies=[Depends(require_same_slug())])
async def get_limits(slug: str, request: Request) -> dict:
    return await _limits(slug, request)


@router.put("/workflows/{slug}/limits")
async def put_limits(
    slug: str, body: LimitsRequest, request: Request, p: Principal = Depends(require_owner)
) -> dict:
    out = await _limits(slug, request)  # 404 before anything is stored
    await request.app.state.run_store.set_limits(slug, body.budget_usd, body.ceiling_usd, p.kind)
    out["budget_usd"], out["ceiling_usd"] = body.budget_usd, body.ceiling_usd
    run_limits = getattr(request.app.state, "run_limits", None)
    if run_limits is not None:
        run_limits.limits_changed(slug)
    return out
