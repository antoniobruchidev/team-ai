from fastapi import FastAPI

from app.api import models, nodes, workflows
from app.config import Settings, get_settings
from app.nodes.registry import Registry
from app.providers.catalog import Catalog
from app.store.workflows import WorkflowStore


def create_app(settings: Settings | None = None) -> FastAPI:
    app = FastAPI(title="Harness Canvas")
    app.state.settings = settings or get_settings()
    app.state.registry = Registry()
    app.state.workflow_store = WorkflowStore(app.state.settings.workflows_dir)
    app.state.catalog = Catalog(app.state.settings.models_yaml)
    for module in (workflows, nodes, models):
        app.include_router(module.router, prefix="/api")

    @app.get("/healthz")
    def healthz() -> dict[str, bool]:
        return {"ok": True}

    return app


app = create_app()
