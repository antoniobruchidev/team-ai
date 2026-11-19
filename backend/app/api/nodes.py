from dataclasses import asdict

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ValidationError

router = APIRouter()


class PortsRequest(BaseModel):
    config: dict = {}


@router.get("/nodes")
def list_nodes(request: Request) -> list[dict]:
    state = request.app.state
    return state.registry.export(getattr(state, "service_catalog", None))


@router.post("/nodes/{type_name}/ports")
def node_ports(type_name: str, body: PortsRequest, request: Request) -> dict:
    registry = request.app.state.registry
    try:
        inputs, outputs = registry.ports_for(type_name, body.config)
    except KeyError:
        raise HTTPException(404, f"unknown node type: {type_name}")
    except ValidationError as exc:
        raise HTTPException(422, exc.errors(include_url=False, include_context=False))
    return {"inputs": [asdict(p) for p in inputs], "outputs": [asdict(p) for p in outputs]}
