"""The agent step's API: what a step token can reach, and only for its own step.

A step token is the token store's box token for the step's path: an operator principal with `box`
set, which `principal()` refuses everywhere but under /api/agent, and which the box routes refuse
because no box agent sits at that path. Every call reloads the stored workflow and the step's
profile, and reads the step's instructions and inputs from the live run: a step the owner removed,
or a profile the owner deleted, takes effect on the next call."""

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ValidationError

from app.agents.definitions import make_step_scratch, step_title
from app.agents.profiles import Profile
from app.api.agent import _own_run
from app.api.identity import Principal, principal
from app.engine.boxes import agent_steps
from app.engine.graph import Node
from app.engine.runner import RunNotLive
from app.library.tester import MAX_INPUT_BYTES
from app.nodes.builtin.agent_step import AgentStepConfig, check_answer
from app.store.runs import deref

log = logging.getLogger(__name__)

router = APIRouter()

NO_STEP = "this step has no agent now"


@dataclass(frozen=True)
class StepAgent:
    p: Principal
    node: Node
    config: AgentStepConfig
    profile: Profile


async def step_of(request: Request, p: Principal = Depends(principal)) -> StepAgent:
    """The caller's step, as the stored workflow holds it now, with its profile as stored now."""
    if p.box is None:
        raise HTTPException(403, "agent steps only")
    try:
        wf = request.app.state.workflow_store.load(p.slug)
    except (OSError, ValueError):
        raise HTTPException(403, NO_STEP)  # no workflow, so no step and no agent
    node = agent_steps(wf, request.app.state.registry).get(p.box)
    if node is None:
        raise HTTPException(403, NO_STEP)
    try:
        config = AgentStepConfig.model_validate(node.config)
    except ValidationError:
        raise HTTPException(403, NO_STEP)
    profile = await request.app.state.profiles.get(config.profile)
    if profile is None:
        raise HTTPException(403, f"profile {config.profile} does not exist")
    return StepAgent(p=p, node=node, config=config, profile=profile)


def _not_waiting(step: StepAgent, run_id: str) -> HTTPException:
    return HTTPException(404, f"step {step.p.box} is not waiting in run {run_id}")


async def _was_answered(request: Request, run_id: str, path: str) -> bool:
    """Whether the step's latest wait in the run was answered (its events say so)."""
    last = None
    for e in await request.app.state.run_store.events(run_id):
        if e.node_id == path and e.type in ("agent_step_waiting", "agent_step_answered"):
            last = e.type
    return last == "agent_step_answered"


@router.get("/agent/step/{run_id}")
async def get_step(run_id: str, request: Request, step: StepAgent = Depends(step_of)) -> dict:
    """The step's instructions, inputs (blob-held values read back), output kind and schema, as the
    live run holds them; `scratch` is its folder when the profile has `files`, else null."""
    await _own_run(request, step.p, run_id)
    try:
        req = request.app.state.run_manager.agent_request(run_id, step.p.box)
    except (RunNotLive, KeyError):
        raise _not_waiting(step, run_id)
    store = request.app.state.run_store
    inputs = {name: await store.get_blob(run_id, v["$blob"]) if deref(v) else v
              for name, v in (req.get("inputs") or {}).items()}
    scratch = None
    if "files" in step.profile.tools:  # made here too, in case making it when the step began failed
        try:
            folder = await asyncio.to_thread(make_step_scratch, request.app.state.operator.work_dir(step.p.slug),
                                             run_id, step.p.box)
        except OSError as exc:
            raise HTTPException(500, f"the scratch folder could not be made: {exc.strerror or exc}")
        scratch = str(folder)
    return {"run_id": run_id, "step": step.p.box, "title": step_title(step.node, step.p.box),
            "instructions": req["instructions"], "inputs": inputs, "output": req["output"],
            "schema": req["schema"], "scratch": scratch}


class AnswerRequest(BaseModel):
    answer: Any


@router.post("/agent/step/{run_id}/answer")
async def answer_step(run_id: str, body: AnswerRequest, request: Request,
                      step: StepAgent = Depends(step_of)) -> dict:
    """The step's output. An answer that does not fit its output is a 422 saying why, so the agent
    can fix it; a second answer is a 409 and the first one stands."""
    await _own_run(request, step.p, run_id)
    if len(json.dumps(body.answer)) > MAX_INPUT_BYTES:  # an answer is a value as large as an input may be
        raise HTTPException(413, f"an answer is at most {MAX_INPUT_BYTES // 1024} KB as JSON")
    manager = request.app.state.run_manager
    path = step.p.box
    try:
        req = manager.agent_request(run_id, path)
    except (RunNotLive, KeyError):
        if await _was_answered(request, run_id, path):
            raise HTTPException(409, "already answered")
        raise _not_waiting(step, run_id)
    reason = check_answer(AgentStepConfig(output=req["output"], schema=req["schema"]), body.answer)
    if reason is not None:
        raise HTTPException(422, reason)
    try:
        await manager.answer_agent(run_id, path, body.answer)
    except KeyError:  # the wait is still open but its answer is in: another call answered first
        raise HTTPException(409, "already answered")
    except RunNotLive:
        if await _was_answered(request, run_id, path):
            raise HTTPException(409, "already answered")
        raise _not_waiting(step, run_id)
    try:
        await request.app.state.wake.close_step(run_id, path, "answered")
    except Exception:  # noqa: BLE001 - the answer is in; the run's end closes the wake anyway
        log.exception("run %s: wake of answered step %s not closed", run_id, path)
    return {}
