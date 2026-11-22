"""Each box agent as a Claude Code subagent file, which the Operator's session finds under
`.claude/agents/` (recursively; new files are picked up mid-session, rewritten ones are not). Its only tools are an inline stdio MCP server,
`harness_box`, holding a token bound to one workflow and one box. Box agents exist only for a
Claude Code Operator, and only while it runs."""

import hashlib
import json
import logging
import os
import re
import shutil
import time
from collections.abc import Callable
from pathlib import Path

from app.config import REPO, Settings
from app.engine.boxes import GROUP_TYPE, SEP, InnerGraph, box_agents
from app.agents.profiles import CLAUDE_TOOLS
from app.engine.graph import BoxAgent, Node, Workflow
from app.operator import files

log = logging.getLogger(__name__)

AGENTS_DIR = REPO / ".claude" / "agents" / "teamai"
SERVER = "harness_box"
NAME_MAX = 64
# Claude Code sees a new agent file "within a few seconds" (docs, sub-agents): a box wake waits
# this long after its box's definition was written, or it names a type the session lacks yet.
SETTLE_S = 10.0


def agent_name(slug: str, box: str, version: str = "") -> str:
    """`box-<slug>-<box path, dots as dashes>` in Claude Code's alphabet (lowercase letters,
    digits, single hyphens), cut to fit, then always `-` and a hash of the workflow and box:
    every Operator loads every workflow's files, so no two box agents may share a name. With a
    `version`, that follows as one more `-<version>` (see `version_of`)."""
    digest = hashlib.sha256((slug + "\0" + box).encode()).hexdigest()[:6]
    tail = digest + ("-" + version if version else "")
    name = re.sub(r"[^a-z0-9-]+", "-", ("box-" + slug + "-" + box.replace(SEP, "-")).lower())
    name = re.sub(r"-{2,}", "-", name).strip("-")
    return name[:NAME_MAX - len(tail) - 1].rstrip("-") + "-" + tail


def version_of(text: str) -> str:
    """A hash of a definition. A running Claude Code session keeps the agent it loaded under a
    name even after the file is rewritten, but picks up a new file: so the name the session sees
    carries this, and any change to a definition arrives as a new agent type."""
    return hashlib.sha256(text.encode()).hexdigest()[:6]


def tool_line(server: str, profile) -> str:
    """The `tools:` value: the server's MCP wildcard (the spike: only the wildcard is accepted for
    MCP tools), then the profile's Claude Code built-ins, sorted."""
    builtin = sorted({t for name in profile.tools for t in CLAUDE_TOOLS[name]})
    return ", ".join([f"mcp__{server}__*", *builtin])


def _line(text: str) -> str:
    """One line: a title's newlines never reach the prompt as structure."""
    return " ".join(text.split())


def render(slug: str, box: str, title: str, agent: BoxAgent, profile, *, api_url: str, python: Path,
           token_file: Path, version: str = "") -> str:
    """The file text. Each frontmatter value is a JSON scalar or flow collection (valid YAML) on
    one line, so nothing in a title can end the frontmatter or add a key. The token stays in
    `token_file`: the definition file is world-readable."""
    title = _line(title) or box
    server = {
        "type": "stdio",
        "command": str(python),
        "args": ["-P", "-m", "app.operator.mcp_server"],
        # -P keeps the session's cwd off sys.path, so PYTHONPATH finds the backend package.
        "env": {"HARNESS_API": api_url, "HARNESS_SLUG": slug, "HARNESS_AGENT": "box",
                "HARNESS_TOKEN_FILE": str(token_file), "PYTHONPATH": str(files.BACKEND)},
    }
    front = {
        "name": agent_name(slug, box, version),
        "description": f"Looks after box {title} ({box}) of workflow {slug}. "
                       "The Operator hands it wakes about this box.",
        "tools": tool_line(SERVER, profile),
        "model": "inherit",
        "mcpServers": [{SERVER: server}],
    }
    head = "\n".join(f"{k}: {json.dumps(v)}" for k, v in front.items())
    actions = ", ".join(profile.actions) or "none"
    preamble = (
        f'You look after box "{title}" ({box}) of workflow "{slug}" in the Harness canvas, under the '
        f'permission profile "{profile.name}". Your tools reach only this box: its runs, its logs, and '
        f"the actions the profile allows ({actions}). The harness checks every action against the "
        "profile. Anything else, report back to the Operator, who proposes it to the owner."
    )
    body = preamble
    if agent.instructions.strip():
        body += "\n\nThe owner's instructions for this box:\n\n" + agent.instructions
    return f"---\n{head}\n---\n\n{body}\n"


def _title(wf: Workflow, path: str) -> str:
    """The box node's title, else its id."""
    fallback = path.rsplit(SEP, 1)[-1]
    ids = path.split(SEP)
    nodes: list[Node] = wf.nodes
    for depth, nid in enumerate(ids):
        node = next((n for n in nodes if n.id == nid), None)
        if node is None:
            return fallback
        if depth == len(ids) - 1:
            return node.title or fallback
        if node.type != GROUP_TYPE:  # only groups are opened
            return fallback
        try:
            nodes = InnerGraph.model_validate(node.config).nodes
        except ValueError:
            return fallback
    return fallback


class BoxAgentFiles:
    """The definition files under `agents_dir/<slug>/` and their tokens under
    `<operator dir>/<slug>/agents/`. `running(slug)` tells whether the slug's Operator runs with
    the Claude Code agent; `lock(slug)` is the lock Start and Stop hold."""

    def __init__(self, settings: Settings, tokens, profiles, operator_root: Path,
                 running: Callable[[str], bool], lock: Callable, agents_dir: Path | None = None):
        self.settings = settings
        self.tokens = tokens
        self.profiles = profiles
        self.operator_root = operator_root
        self.running = running
        self.lock = lock
        self._agents_dir = agents_dir
        self._names: dict[tuple[str, str], str] = {}  # (slug, box) -> the name its file was written under
        self._written: dict[tuple[str, str], float] = {}  # (slug, box) -> when its current file was written
        self.clock: Callable[[], float] = time.monotonic

    def settle_in(self, slug: str, box: str) -> float:
        """Seconds until the session lists the box's current agent type (0: it does, or none)."""
        at = self._written.get((slug, box))
        return 0.0 if at is None else max(0.0, SETTLE_S - (self.clock() - at))

    def name(self, slug: str, box: str) -> str:
        """The agent type a wake hands work to: the versioned name of the file written last."""
        return self._names.get((slug, box)) or agent_name(slug, box)

    @property
    def agents_dir(self) -> Path:
        return self._agents_dir or AGENTS_DIR

    def _tokens_dir(self, slug: str) -> Path:
        return self.operator_root / slug / "agents"

    async def sync(self, slug: str, wf: Workflow | None) -> None:
        """Brings the files of `slug` in line with `wf` while its Claude Code Operator runs;
        otherwise does nothing. `wf=None` removes them all, running or not."""
        async with self.lock(slug):
            if wf is None:
                self.remove(slug)
                return
            if not self.running(slug):
                return
            plan = await self._plan(slug, wf)
            if self.running(slug):  # it may have ended during the profile reads
                self._apply(slug, plan)

    async def write(self, slug: str, wf: Workflow | None) -> None:
        """As sync, unconditionally: at the Operator's launch (under Start's lock), before the
        session exists."""
        self._apply(slug, await self._plan(slug, wf) if wf is not None else {})

    async def _plan(self, slug: str, wf: Workflow) -> dict[str, tuple[str, str, BoxAgent, object]]:
        """name -> (box, title, agent, profile) of each box agent whose profile exists."""
        plan: dict[str, tuple[str, str, BoxAgent, object]] = {}
        for box, agent in sorted(box_agents(wf).items()):
            profile = await self.profiles.get(agent.profile)
            if profile is None:
                log.warning("box agent %s of %s: profile %s does not exist", box, slug, agent.profile)
                continue
            name = agent_name(slug, box)
            if name in plan:
                log.warning("box agent %s of %s: its name %s is taken by box %s", box, slug, name, plan[name][0])
                continue
            plan[name] = (box, _title(wf, box), agent, profile)
        return plan

    def _apply(self, slug: str, plan: dict) -> None:
        """No awaits: a stop cannot interleave with the writes. Tokens are filed under the stable
        `agent_name`, definitions under the versioned one.

        Nothing is deleted here, only revoked: while the session runs, Claude Code resumes an agent
        by its type's name, and an agent whose file is gone resumes without its box tools and with
        the session's own (bug ticket 36). A kept file keeps the agent on `harness_box`, where the
        harness checks each call against the profile as stored then and refuses a revoked token.
        `remove` deletes them all when the Operator stops."""
        folder = self.agents_dir / slug
        tdir = self._tokens_dir(slug)
        held = set(self.tokens.box_paths(slug))
        wanted_boxes = {box for box, *_ in plan.values()}
        for box in held - wanted_boxes:
            self.tokens.revoke_box(slug, box)
        api_url = f"http://127.0.0.1:{self.settings.port}"
        python = files.python(self.settings)
        perm = files.file_mode(self.settings)
        for key in [k for k in self._names if k[0] == slug]:
            del self._names[key]
        for name, (box, title, agent, profile) in plan.items():
            token_file = tdir / f"{name}.token"
            try:
                if box not in held or not token_file.is_file():
                    # A token survives a sync: a box agent at work keeps its server's token.
                    files.write_private_text(token_file, self.tokens.issue_box(slug, box), perm)
            except ValueError as exc:  # a box path the token store refuses
                log.warning("box agent %s of %s not written: %s", box, slug, exc)
                continue
            args = (slug, box, title, agent, profile)
            kw = {"api_url": api_url, "python": python, "token_file": token_file}
            version = version_of(render(*args, **kw))
            versioned = agent_name(slug, box, version)
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / f"{versioned}.md"
            if not target.is_file():  # the same definition is left alone: its name and file stand
                tmp = folder / f".{versioned}.tmp"
                files.write_private_text(tmp, render(*args, **kw, version=version), 0o644)  # no secret in it
                os.replace(tmp, target)  # whole, for the session's hot reload
                self._written[(slug, box)] = self.clock()
            self._names[(slug, box)] = versioned

    def remove(self, slug: str) -> None:
        self.tokens.revoke_boxes(slug)
        for key in [k for k in self._names if k[0] == slug]:
            del self._names[key]
        for key in [k for k in self._written if k[0] == slug]:
            del self._written[key]
        for d in (self.agents_dir / slug, self._tokens_dir(slug)):
            if d.is_dir() and not d.is_symlink():
                shutil.rmtree(d, ignore_errors=True)

    def clear_all(self) -> None:
        """At boot: no box agent outlives the backend."""
        self.tokens.revoke_all_boxes()
        self._names.clear()
        self._written.clear()
        if self.agents_dir.is_dir():
            shutil.rmtree(self.agents_dir, ignore_errors=True)
        for d in self.operator_root.glob("*/agents"):
            if d.is_dir() and not d.is_symlink():
                shutil.rmtree(d, ignore_errors=True)
