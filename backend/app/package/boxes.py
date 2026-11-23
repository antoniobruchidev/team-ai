"""Box agents in a package: a node fails inside a box that has an agent, and the package runs that
agent through the model API so it can look at the box and re-run a step. It only looks after the box:
whatever it does (or fails to do), the run goes on as it would."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import TYPE_CHECKING, Any

from app.engine.boxes import SEP, box_agents
from app.engine.events import RunEvent
from app.package.agent_loop import AgentDone, AgentTool, ToolFailed, run_agent
from app.package.agent_tools import profile_tools
from app.package.steps import scratch_folder
from app.providers.base import ProviderError, ToolSpec
from app.providers.registry import get_provider

if TYPE_CHECKING:
    from app.agents.profiles import Profile
    from app.package.engine import Engine

log = logging.getLogger(__name__)

RULE = "Look at the box with get_box and get_run. Finish with done, giving a short summary of what you found and did."
BOX_TIMEOUT_S = 30 * 60  # one box agent's whole run
VALUE_MAX = 300  # characters of any string value get_box shows
SUMMARY_MAX = 2000
MAX_RERUNS = 3  # reruns one agent may start
NO_SUMMARY = "the agent ended without a summary"
_OBJECT = {"type": "object", "properties": {}}


def nearest_box(agents: dict, node: str) -> str | None:
    """The deepest box with an agent that holds `node` (dotted path ids), else None."""
    inside = [path for path in agents if node.startswith(path + SEP)]
    return max(inside, key=len, default=None)


def clip(value: Any) -> Any:
    """`value` with every string cut to VALUE_MAX characters, at any depth."""
    if isinstance(value, str):
        return value if len(value) <= VALUE_MAX else value[:VALUE_MAX] + f"… ({len(value)} characters)"
    if isinstance(value, dict):
        return {k: clip(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clip(v) for v in value]
    return value


def _in_box(box: str, node: str) -> bool:
    return node == box or node.startswith(box + SEP)


class BoxAgents:
    """Handles `on_node_failed`: each failure in a box with an agent gets a task, one per (run, box),
    cancelled when the engine closes."""

    def __init__(self, engine: Engine, profiles: dict[str, Profile]) -> None:
        self.engine = engine
        self.profiles = profiles
        self._tasks: dict[tuple[str, str], asyncio.Task] = {}
        self._mine: set[str] = set()  # runs the agents started: a failure in one is not given an agent
        self._closed = False

    def started(self, run_id: str) -> bool:
        """True for a run a box agent started: its failure is reported in the agent's summary instead."""
        return run_id in self._mine

    def prune(self, kept: set[str]) -> None:
        """Forget the agents' runs that the store no longer holds."""
        self._mine &= kept

    async def on_node_failed(self, live, event) -> None:
        node = event.node_id
        if self._closed or node is None or live.run_id in self._mine:
            return
        agents = box_agents(self.engine.workflow)
        box = nearest_box(agents, node)
        if box is None:
            return
        key = (live.run_id, box)
        if key in self._tasks:
            return
        error = event.payload.get("error")
        task = asyncio.create_task(self._look_after(live.run_id, box, node, error))
        self._tasks[key] = task
        task.add_done_callback(lambda _: self._tasks.pop(key, None))

    async def close(self) -> None:
        self._closed = True
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _finish(self, run_id: str, box: str, summary: str, reruns: list[str]) -> None:
        await self.engine.run_store.append(RunEvent(
            seq=0, run_id=run_id, ts=time.time(), type="box_agent_done",
            payload={"box": box, "summary": summary, "reruns": reruns}))

    async def _look_after(self, run_id: str, box: str, node: str, error: Any) -> None:
        reruns: list[str] = []
        try:
            summary = await self._run(run_id, box, node, error, reruns)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a box agent that cannot work never stops the run or the engine
            log.exception("run %s: the agent of box %s failed", run_id, box)
            summary = f"the agent failed: {exc}"
        try:
            if reruns:
                statuses = [f"{rid} ({(await self.engine.run_store.get_run(rid)).status})" for rid in reruns]
                summary = f"{summary}\nreruns: {', '.join(statuses)}"
            await self._finish(run_id, box, summary, reruns)
        except Exception:  # noqa: BLE001
            log.exception("run %s: the summary of box %s was not recorded", run_id, box)

    async def _run(self, run_id: str, box: str, node: str, error: Any, reruns: list[str]) -> str:
        engine, manager = self.engine, self.engine.manager
        agents = engine.package.agents
        if agents is None:
            return f"agents is not set in {engine.home.settings_path}: the box agent did not run"
        agent = box_agents(engine.workflow)[box]
        profile = self.profiles.get(agent.profile)
        if profile is None:
            return f"profile {agent.profile} is not in the package: the box agent did not run"
        provider_cfg = manager.catalog.providers.get(agents.provider)
        if provider_cfg is None:
            return f"provider {agents.provider} is not in the package's catalog: the box agent did not run"
        try:
            provider = get_provider(agents.provider, manager.catalog, engine.keys)
        except ProviderError as exc:
            return f"the box agent cannot start: {exc}"

        scratch = scratch_folder(engine.home.data_dir, run_id, box)
        tools, server_tools = profile_tools(profile, scratch, provider_kind=provider_cfg.kind)
        if any(t.spec.name == "list_files" for t in tools):
            await asyncio.to_thread(scratch.mkdir, parents=True, exist_ok=True)
        tools += self._tools(run_id, box, profile, reruns)

        system = "\n\n".join(p for p in (agent.instructions, RULE) if p)
        prompt = json.dumps({"box": box, "node": node, "error": error, "run_id": run_id},
                            default=str, ensure_ascii=False)
        try:
            async with asyncio.timeout(BOX_TIMEOUT_S):
                value = await run_agent(provider, agents.model, system, prompt, tools,
                                        max_rounds=agents.max_rounds, max_tokens=agents.max_tokens,
                                        server_tools=server_tools)
        except TimeoutError:
            return f"timed out after {BOX_TIMEOUT_S / 60:g} min"
        except ProviderError as exc:
            return f"the agent failed: {exc}"
        return str(value)[:SUMMARY_MAX] if value else NO_SUMMARY

    def _tools(self, run_id: str, box: str, profile: Profile, reruns: list[str]) -> list[AgentTool]:
        engine, manager, store = self.engine, self.engine.manager, self.engine.run_store

        async def get_box(args: dict) -> str:
            record = await store.get_run(run_id)
            last: dict[str, dict] = {}
            for e in await store.events(run_id):
                if e.node_id is not None and _in_box(box, e.node_id):
                    last[e.node_id] = {"type": e.type, "iteration": e.iteration, "payload": e.payload}
            nodes = [{"id": n["id"], "type": n["type"], "title": n.get("title", ""),
                      "last_event": last.get(n["id"])}
                     for n in record.workflow_snapshot.get("nodes", []) if _in_box(box, n["id"])]
            return json.dumps(clip({"box": box, "nodes": nodes}), default=str, ensure_ascii=False)

        async def get_run(args: dict) -> str:
            rid = args.get("run_id")
            if rid != run_id and rid not in reruns:
                raise ToolFailed(f"run {rid} is not this run or one you started")
            record = await store.get_run(rid)
            failed = [{"node": e.node_id, "error": e.payload.get("error")}
                      for e in await store.events(rid) if e.type == "node_failed"]
            return json.dumps(clip({"run_id": rid, "status": record.status, "stop_reason": record.stop_reason,
                                    "failures": failed}), default=str, ensure_ascii=False)

        async def rerun_step(args: dict) -> str:
            node = args.get("node")
            if not isinstance(node, str) or not _in_box(box, node):
                raise ToolFailed(f"node {node} is not in box {box}")
            if len(reruns) >= MAX_RERUNS:
                raise ToolFailed(f"this agent has used its {MAX_RERUNS} reruns")
            if reruns and manager.is_live(reruns[-1]):
                raise ToolFailed(f"wait for run {reruns[-1]} to end (get_run)")
            try:
                record = await manager.start(engine.workflow, from_node=node, parent_run_id=run_id,
                                             continue_downstream=False)
            except ValueError as exc:
                raise ToolFailed(f"the step cannot be run again: {exc}") from None
            self._mine.add(record.id)
            reruns.append(record.id)
            return record.id

        async def done(args: dict) -> str:
            raise AgentDone(str(args.get("summary") or ""))

        tools = [
            AgentTool(ToolSpec(name="get_box", description=(
                "The box's nodes (id, type, title) and the last event of each in this run. Values are cut "
                f"to {VALUE_MAX} characters."), input_schema=_OBJECT), get_box),
            AgentTool(ToolSpec(name="get_run", description=(
                "The status and the failures of this run, or of a run you started with rerun_step."),
                input_schema={"type": "object", "properties": {"run_id": {"type": "string"}},
                              "required": ["run_id"]}), get_run),
            AgentTool(ToolSpec(name="done", description="End your work with a short summary.", input_schema={
                "type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]}), done),
        ]
        if "rerun_step" in profile.actions:
            tools.append(AgentTool(ToolSpec(name="rerun_step", description=(
                "Run one node of the box again on the inputs it had in this run, and nothing after it. "
                "Answers the new run's id."), input_schema={
                "type": "object", "properties": {"node": {"type": "string"}}, "required": ["node"]}), rerun_step))
        return tools
