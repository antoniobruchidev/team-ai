"""A package answers its own agent steps: on the server there is no Operator, so each step that waits
is given to a model, through the API, with the tools its profile allows."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from app.agents.profiles import Profile
from app.engine.runner import RunNotLive
from app.library.tester import MAX_INPUT_BYTES
from app.nodes.base import NodeError
from app.nodes.builtin.agent_step import AgentStepConfig, check_answer
from app.package.agent_loop import AgentDone, AgentTool, ToolFailed, run_agent
from app.package.agent_tools import profile_tools
from app.providers.base import ProviderError, ToolSpec
from app.providers.registry import get_provider
from app.store.runs import deref

if TYPE_CHECKING:
    from app.package.engine import Engine

log = logging.getLogger(__name__)

RULE = "Answer only with answer_step."
NO_ANSWER = "the package's agent gave no valid answer for {path}"
STEP_TIMEOUT_S = 30 * 60  # one step's whole agent run


def _single_name(name: str) -> bool:
    return isinstance(name, str) and name not in ("", ".", "..") and ".." not in name \
        and "/" not in name and "\0" not in name


def scratch_folder(data_dir: Path, run_id: str, path: str) -> Path:
    """`data/scratch/<run_id>/<step path>`. NodeError unless both are single safe names and the folder
    lands inside data/scratch (links resolved)."""
    if not (_single_name(run_id) and _single_name(path)):
        raise NodeError(f"no scratch folder for run {run_id!r}, step {path!r}: not a plain name")
    root = (data_dir / "scratch").resolve()
    folder = root / run_id / path
    if not folder.resolve().is_relative_to(root):
        raise NodeError(f"the scratch folder of step {path} would be outside {root}")
    return folder


async def prune_scratch(data_dir: Path, store) -> None:
    """Remove the scratch folder of every run runs.sqlite no longer holds. The folders are listed before
    the runs are read, so a run started meanwhile, folder and all, is among those read. Never raises for
    the files: a folder that cannot be listed or removed is logged."""
    root = data_dir / "scratch"
    try:
        names = await asyncio.to_thread(lambda: [e.name for e in os.scandir(root)])
    except FileNotFoundError:
        return
    except OSError:
        log.exception("the scratch folders in %s cannot be listed", root)
        return
    gone = set(names) - await store.run_ids()
    if gone:
        await asyncio.to_thread(_remove, root, sorted(gone))


def _remove(root: Path, names: list[str]) -> None:
    for name in names:
        path = root / name
        try:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)  # never follows a link out
            else:
                path.unlink()
        except FileNotFoundError:
            log.debug("the scratch of run %s was already gone", name)
        except OSError:
            log.exception("the scratch of run %s was not removed", name)


def read_profiles(archive: Path) -> dict[str, Profile]:
    """profiles.json, as the package froze it; {} when there is none."""
    try:
        data = json.loads((archive / "profiles.json").read_text())
    except FileNotFoundError:
        return {}
    return {name: Profile.model_validate(p) for name, p in data.items()}


def _answer_schema(output: str, schema: dict | None) -> dict:
    answer = {"type": "string"} if output == "text" else (schema or {})
    return {"type": "object", "properties": {"answer": answer}, "required": ["answer"]}


class StepAgents:
    """Handles `on_agent_step_waiting`: each waiting step is answered by a task of its own, cancelled
    when its run ends or the engine closes."""

    def __init__(self, engine: Engine, profiles: dict[str, Profile] | None = None) -> None:
        self.engine = engine
        self.profiles = read_profiles(engine.archive) if profiles is None else profiles
        self._tasks: dict[tuple[str, str], asyncio.Task] = {}

    async def on_agent_step_waiting(self, live, event) -> None:
        key = (live.run_id, event.node_id)
        if key in self._tasks:
            return
        task = asyncio.create_task(self._answer(live.run_id, event.node_id))
        self._tasks[key] = task
        task.add_done_callback(lambda _: self._tasks.pop(key, None))

    def run_finished(self, run_id: str) -> None:
        for (rid, _), task in list(self._tasks.items()):
            if rid == run_id:
                task.cancel()

    async def close(self) -> None:
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _fail(self, run_id: str, path: str, reason: str) -> None:
        """Report, then stop the run: its end cancels this task, so the report goes first."""
        if not self.engine.manager.is_live(run_id):
            return  # it ended another way: nothing to report here
        await self.engine.report_failure(run_id, path, reason)
        try:
            await self.engine.manager.stop(run_id, reason)
        except RunNotLive:
            pass

    async def _answer(self, run_id: str, path: str) -> None:
        try:
            await self._run(run_id, path)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a step the agent cannot do stops its run, never the engine
            log.exception("run %s: the agent of step %s failed", run_id, path)
            await self._fail(run_id, path, f"the package's agent failed for {path}: {exc}")

    async def _run(self, run_id: str, path: str) -> None:
        engine, manager = self.engine, self.engine.manager
        try:
            request = manager.agent_request(run_id, path)
        except (RunNotLive, KeyError):
            return  # answered or ended before the task began
        agents = engine.package.agents
        if agents is None:
            await self._fail(run_id, path, f"agents is not set in {engine.home.settings_path}: step {path} has no agent")
            return
        profile = self.profiles.get(request.get("profile") or "")
        if profile is None:
            await self._fail(run_id, path, f"profile {request.get('profile')} is not in the package")
            return
        provider_cfg = manager.catalog.providers.get(agents.provider)
        if provider_cfg is None:
            await self._fail(run_id, path, f"provider {agents.provider} is not in the package's catalog")
            return
        try:
            provider = get_provider(agents.provider, manager.catalog, engine.keys)
        except ProviderError as exc:
            await self._fail(run_id, path, f"the package's agent cannot start for {path}: {exc}")
            return

        scratch = scratch_folder(engine.home.data_dir, run_id, path)
        tools, server_tools = profile_tools(profile, scratch, provider_kind=provider_cfg.kind)
        if any(t.spec.name == "list_files" for t in tools):
            await asyncio.to_thread(scratch.mkdir, parents=True, exist_ok=True)
        output, schema = request.get("output", "text"), request.get("schema")
        config = AgentStepConfig(output=output, schema=schema)
        answered = False

        async def answer_step(args: dict) -> str:
            nonlocal answered
            if "answer" not in args:
                raise ToolFailed("answer_step needs an answer")
            value = args["answer"]
            if len(json.dumps(value, default=str)) > MAX_INPUT_BYTES:
                raise ToolFailed(f"an answer is at most {MAX_INPUT_BYTES // 1024} KB as JSON")
            reason = check_answer(config, value)
            if reason is not None:
                raise ToolFailed(reason)
            try:
                await manager.answer_agent(run_id, path, value)
            except (RunNotLive, KeyError):
                pass  # the run ended, or the step was answered another way: nothing left to do
            answered = True
            raise AgentDone(value)

        tools.append(AgentTool(ToolSpec(
            name="answer_step",
            description=("Give the step its output: a string for a text output, a JSON value fitting the "
                         "schema for a json output. A wrong answer comes back with the reason."),
            input_schema=_answer_schema(output, schema)), answer_step))

        store = engine.run_store
        inputs = {name: await store.get_blob(run_id, v["$blob"]) if deref(v) else v
                  for name, v in (request.get("inputs") or {}).items()}
        system = "\n\n".join(p for p in (request.get("instructions") or "", RULE) if p)
        try:
            async with asyncio.timeout(STEP_TIMEOUT_S):
                await run_agent(provider, agents.model, system, json.dumps(inputs, default=str, ensure_ascii=False),
                                tools, max_rounds=agents.max_rounds, max_tokens=agents.max_tokens,
                                server_tools=server_tools)
        except TimeoutError:
            if not answered:
                await self._fail(run_id, path, NO_ANSWER.format(path=path) + f" in {STEP_TIMEOUT_S / 60:g} min")
            return
        if not answered:
            await self._fail(run_id, path, NO_ANSWER.format(path=path))

