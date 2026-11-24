from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, field_validator

from app.agents.profiles import NAME_RE
from app.api.identity import Principal, principal, require_owner, require_write
from app.packager.build import PackageRefused, archive_path, build_package
from app.packager.health import InstanceExists, delete_instance, make_instance

router = APIRouter()


class InstanceBody(BaseModel):
    name: str
    slug: str
    version: int

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not NAME_RE.fullmatch(v):
            raise ValueError("an instance name is a lowercase letter then up to 23 lowercase letters, digits or dashes")
        return v


# The instance routes come before /packages/{slug}, which would take "instances" for a workflow.
@router.post("/packages/instances", status_code=201)
async def create_instance(body: InstanceBody, request: Request, p: Principal = Depends(require_owner)) -> dict:
    state = request.app.state
    if await state.run_store.package_get(body.slug, body.version) is None:
        raise HTTPException(404, "no such package")
    try:
        secret = await make_instance(state, body.name, body.slug, body.version)
    except InstanceExists:
        raise HTTPException(409, "an instance with this name exists")
    return {**await state.run_store.package_instance_get(body.name), "secret": secret}


@router.get("/packages/instances")
async def list_instances(request: Request, p: Principal = Depends(principal)) -> list[dict]:
    rows = await request.app.state.run_store.package_instances_list()
    if p.kind != "owner":  # an Operator sees its own workflow's instances only
        rows = [r for r in rows if r["slug"] == p.slug]
    return rows


@router.delete("/packages/instances/{name}")
async def remove_instance(name: str, request: Request, p: Principal = Depends(require_owner)) -> dict:
    if not await delete_instance(request.app.state, name):
        raise HTTPException(404, "no such package instance")
    return {"deleted": name}


class BuildRequest(BaseModel):
    webhook: str | None = None


@router.post("/packages/{slug}", status_code=201)
async def build(
    slug: str, request: Request, body: BuildRequest | None = None, p: Principal = Depends(require_write()),
) -> dict:
    try:
        record = await build_package(request.app.state, slug, webhook=body.webhook if body else None)
    except FileNotFoundError:
        raise HTTPException(404, "no such workflow")
    except PackageRefused as exc:
        raise HTTPException(422, {"problems": exc.problems})
    except ValueError as exc:
        raise HTTPException(422, {"problems": [str(exc)]})
    return record.model_dump(mode="json")


@router.get("/packages")
async def list_packages(request: Request, slug: str | None = None, p: Principal = Depends(principal)) -> list[dict]:
    if p.kind == "operator":
        if slug is not None and slug != p.slug:
            raise HTTPException(403, "operator token is bound to another workflow")
        slug = p.slug
    return await request.app.state.run_store.packages_list(slug)


@router.get("/packages/{slug}/{version}/archive")
async def download(slug: str, version: int, request: Request, p: Principal = Depends(require_owner)):
    state = request.app.state
    if await state.run_store.package_get(slug, version) is None:
        raise HTTPException(404, "no such package")
    path = archive_path(state.settings.data_dir, slug, version)
    if not path.is_file():
        raise HTTPException(404, "the archive file is gone")
    return FileResponse(path, media_type="application/gzip", filename=f"{slug}-v{version}.tar.gz")
