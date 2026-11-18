from fastapi import APIRouter, Request

router = APIRouter()


@router.get("/models")
def list_models(request: Request) -> dict:
    catalog = request.app.state.catalog
    return {
        "providers": [p.model_dump() for p in catalog.providers.values()],
        "models": [{**m.model_dump(), "media": m.media} for m in catalog.models],
    }
