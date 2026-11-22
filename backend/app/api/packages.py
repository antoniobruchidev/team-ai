from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.api.identity import Principal, principal, require_owner, require_write
from app.packager.build import PackageRefused, archive_path, build_package

router = APIRouter()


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
