from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.identity import Principal, principal, require_owner, require_write
from app.library.node_tests import TestRequest
from app.library.tester import TestError

router = APIRouter()


@router.post("/workflows/{slug}/tests", status_code=201)
async def submit(
    slug: str, body: TestRequest, request: Request, p: Principal = Depends(require_write()),
) -> dict:
    try:
        return await request.app.state.tester.submit(slug, body)
    except TestError as exc:
        raise HTTPException(400, str(exc))


@router.get("/tests")
async def waiting_tests(request: Request, status: str = "", p: Principal = Depends(principal)) -> list[dict]:
    """The tests waiting for the owner, in every workflow (an operator sees its own workflow's)."""
    if status != "waiting":
        raise HTTPException(400, "only status=waiting can be listed")
    rows = await request.app.state.run_store.test_waiting()
    if p.kind == "operator":
        rows = [r for r in rows if r["workflow_slug"] == p.slug]
    tester = request.app.state.tester
    # The approval page's local-service lines, which the canvas card does not rebuild from the spec.
    return [{**r, "overlaps": tester.overlaps(r["body"]),
             "storage_reads": tester.storage_reads(r["workflow_slug"], r["body"])} for r in rows]


@router.get("/workflows/{slug}/tests")
async def list_tests(slug: str, request: Request, p: Principal = Depends(principal)) -> list[dict]:
    if p.kind == "operator" and p.slug != slug:
        raise HTTPException(403, "operator token is bound to another workflow")
    return await request.app.state.run_store.test_list(slug)


async def _row(request: Request, id: int) -> dict:
    try:
        return await request.app.state.tester.get(id)
    except TestError:
        raise HTTPException(404, "no such test")


@router.get("/tests/{id}")
async def get_test(id: int, request: Request, p: Principal = Depends(principal)) -> dict:
    row = await _row(request, id)
    if p.kind == "operator" and p.slug != row["workflow_slug"]:
        raise HTTPException(403, "operator token is bound to another workflow")
    return row


async def _decide(request: Request, id: int, approved: bool) -> dict:
    await _row(request, id)  # 404 for an unknown id
    if not await request.app.state.tester.decide(id, approved, "canvas"):
        raise HTTPException(409, "the test is not waiting for you")
    return await _row(request, id)


@router.post("/tests/{id}/approve")
async def approve(id: int, request: Request, p: Principal = Depends(require_owner)) -> dict:
    return await _decide(request, id, True)


@router.post("/tests/{id}/reject")
async def reject(id: int, request: Request, p: Principal = Depends(require_owner)) -> dict:
    return await _decide(request, id, False)
