# Agentic Harness Canvas — Design

Date: 2026-10-25
Status: draft, awaiting owner approval

## 1. Intent

A desktop-style web app with a ComfyUI-like node canvas for building and running
agentic workflows. The owner's pain is authoring and iterating on multi-step LLM
pipelines: prompts, code blocks, and glue end up spread over many files and
windows. The canvas becomes the single place where a workflow lives. Clicking a
node opens its details for fast editing; running the graph shows, on the same
canvas, what each node is doing and what it produced.

The tool is domain-agnostic. The same app draws a research pipeline, a trading
bot, or a health-research brief. What differs is the graph the user draws.

## 2. Goals

- One canvas per workflow holding every prompt, model choice, code block, and
  wire. No external files needed to understand or edit a workflow.
- Fast edit-run-inspect loop: change one node, re-run it with its last inputs,
  see the output in place.
- Real control flow: cycles, loops with stop conditions, conditions, agents that
  iterate until done.
- Many node families, cheap to add more. A new node type is one Python file.
- Model choice per node across hosted providers and the local GPU, so
  benchmarking is "duplicate node, change model, run both, evaluate".
- Runs are observable and controllable: live node status, per-iteration
  timeline, log, outputs, cost; stop, step, and re-run from a node.

## 3. Non-goals (for this stage)

- Multi-user, auth, hosting. Single user, local machine, localhost only.
- Sandboxing code execution. Python and shell nodes run directly on the owner's
  machine. Sandboxing is an explicit follow-up stage.
- The Goal node planning or building the graph on its own. The user draws the
  route; the engine executes it.
- Mobile layout. Desktop browser only.
- A marketplace or hot-reload of community nodes.

## 4. Anti-goals

- A graph that looks right but hides state: if the user cannot tell which node
  is running, what it received, and what it produced, the tool has failed.
- Prompt editing that sends the user back to files. Every prompt is edited in
  the inspector.
- A DAG-only engine that has to be rewritten when loops arrive. Cycles are
  first-class from day one.

## 5. Core concepts

### Workflow
A JSON document: a Goal, a set of nodes, a set of edges, canvas positions, and
metadata. Stored as a file under `workflows/` in the repo so it is diffable and
portable.

### Goal
The root of every workflow and the only mandatory node. Holds:
- `objective`: plain-language statement of what the run should achieve.
- `criteria`: a list of success criteria (free text, optionally with a target
  score).
- `context`: optional background text.

The Goal is injected as shared context into every Inference, Agent, and
Evaluate node (opt-out per node). Judge nodes score against the Goal's criteria
by default. The run's final status is "goal reached" or "goal not reached",
decided by whichever node is wired to the Goal's `result` input (typically a
judge or loop node); if nothing is wired, the run status is just
"completed" or "failed".

### Node
An instance of a node type with:
- `id`, `type`, `title`, `position`
- `config`: type-specific settings (prompt, model, code, URL, ...)
- typed input and output ports declared by the node type

### Edge
Connects an output port to an input port. Edges carry typed values. Cycles are
allowed; see "Execution model".

### Run
One execution of a workflow. Has a status, a start/end time, a list of node
events (started, streamed chunk, finished, failed, iteration N), each node's
inputs and outputs per iteration, token counts and cost. Persisted in SQLite.

## 6. Execution model

The engine is an event-driven scheduler, not a topological sort:

1. A node becomes ready when every connected **required** input port has a value
   from the current wave. Optional ports may be empty.
2. Ready nodes run concurrently (asyncio), bounded by a per-run concurrency
   limit (default 4).
3. When a node finishes it publishes values on its output ports; downstream
   nodes re-evaluate readiness.
4. **Cycles**: a node's inputs are per-iteration. A Loop node emits on its
   `retry` port, which feeds back upstream; the upstream node runs again with
   the new values. Each node tracks its iteration count. A run-wide
   `max_iterations_per_node` (default 20) and the Loop node's own `max`
   prevent infinite loops.
5. **Agent nodes** loop internally (tool-call loop) and emit once when done or
   when their own `max_steps` is hit. Internal steps still produce events so
   the timeline shows them.
6. **Human input** nodes pause the run, raise a "waiting for input" event, and
   resume when the UI submits a value.
7. **Stop** cancels in-flight tasks and marks the run stopped. **Step** runs
   until the next node finishes, then pauses. **Run from here** re-runs one
   node with its last recorded inputs and optionally continues downstream.
8. Values flowing on edges are JSON-serializable. Large values (documents,
   file contents) are stored once in the run store and passed by reference;
   the inspector shows them in full.

## 7. Node families and the initial node set

Each node type is a Python class registered in a node registry. It declares
its family, ports, and a Pydantic config schema. The frontend renders the
node card and inspector form from the schema; custom React bodies are optional
and only for nodes that need them (prompt editors, code editors).

Initial set (the owner called this "and many more", so the registry is the
product, not this list):

| Family | Nodes |
|---|---|
| Goal | Goal (one per workflow) |
| Context | Text, File loader, Web fetch, Memory store (key/value persisted per workflow), Workflow input |
| Inference | LLM call, Agent (tools + loop), Structured extract (JSON schema output), Embed |
| Classify & Rank | Classifier (labels via LLM), Router (by label → N outputs), Ranker (LLM pairwise/listwise), Top-K filter |
| Code | Python, Shell, JSON transform (jq-like / Python expression) |
| External | HTTP request, MCP tool, Webhook out |
| Control flow | Condition, Loop/Until, Merge, Parallel map, Human input |
| Evaluate | LLM judge (rubric from Goal criteria or custom), Rubric score (deterministic checks), Compare A/B, Report |

Agent tools: an Agent node has a `tools` input port. Any Code, External, or
Inference node can be wired into it; the engine exposes those nodes to the
agent as callable tools (name, description, JSON schema from the node's
input ports). This is how "an agent with search and python" is drawn.

## 8. Prompts and templating

Prompts are Jinja2 templates. Every input port is available by name
(`{{documents}}`), plus `{{goal}}` (objective, criteria, context). The
inspector shows available variables next to the editor and previews the
rendered prompt with the node's last inputs.

## 9. Models and providers

One provider interface: `complete(messages, tools?, schema?, stream=True)`
returning streamed text, tool calls, usage, and cost.

Providers at launch:
- Anthropic (native SDK)
- OpenAI (native SDK)
- OpenAI-compatible with a custom base URL: covers DeepInfra, Together,
  OpenRouter, and any local server (vLLM, llama.cpp, Ollama)
- Local in-process: transformers on the ROCm torch wheel, loaded lazily,
  one model resident at a time, unloaded on request. Second-stage; the
  OpenAI-compatible route covers local models from day one if the owner runs
  a local server.

Keys come from a `.env` in the repo root (gitignored). Model lists per
provider are a static catalog in `config/models.yaml`, editable by the user,
with price per million tokens so cost is shown live. An inference node stores
provider + model + params.

Builder's call: the model catalog is static rather than fetched, so no key is
needed to render the UI.

## 10. Architecture

```
backend/   Python 3.13, FastAPI, asyncio
  app/engine/     scheduler, run state, events
  app/nodes/      registry + one module per node type
  app/providers/  anthropic, openai, openai_compat, local_transformers
  app/store/      workflows (JSON files), runs (SQLite via sqlite3/aiosqlite)
  app/api/        REST: workflows, runs, node registry, models
                  WS:   /ws/runs/{id} streams run events
frontend/  Vite, React 18, TypeScript
  React Flow (@xyflow/react) canvas, zustand store, Monaco editors
  node cards + inspector rendered from the registry schema (JSON Schema → form)
workflows/ saved workflow JSON files
config/    models.yaml
docs/
```

- The backend serves the built frontend in production; in dev, Vite proxies
  `/api` and `/ws` to the backend.
- Backend port: 7440 (port 8000 is taken on the owner's machine). Vite dev
  port: 5173.
- Python env: a venv on pyenv 3.13.13, dependencies in `pyproject.toml`.
  The local transformers provider needs the ROCm torch wheel; it is an
  optional extra, not a base dependency, so the app runs without it.

## 11. UI

Layout approved by the owner via eyeball preview #1 (2026-10-25):

- **Top bar**: workflow name, saved state, run status chip (run id, elapsed,
  nodes done), Run / Step / Stop, runs dropdown, settings.
- **Left**: node library grouped by family with search; drag onto canvas or
  double-click canvas to search.
- **Center**: React Flow canvas. Node card shows family color, title, type,
  a one-line summary of config (model, source count), typed ports, running /
  done / failed state, and a collapsed output preview. Edges animate while
  carrying a value. Loop-back edges are visually distinct. Minimap, zoom, fit,
  auto-layout.
- **Right**: inspector for the selected node. Tabs: Config, Last output,
  History, Notes. Config is the schema form; prompts and code open in Monaco.
  Footer shows last run time, tokens, cost, and "Run this node" / "Duplicate".
  Docked by default; an overlay mode exists but is a later nicety.
- **Bottom**: run panel. Tabs: Timeline (per node, per iteration, status,
  duration, cost), Log, Outputs, Cost. Collapsible to one status line.
- The Goal node is pinned at the top-left of a new workflow and cannot be
  deleted.

## 12. Persistence

- `workflows/<slug>.json`: the graph. Saved on every change (debounced) with
  an explicit "saved" indicator. Includes a schema version.
- `data/runs.sqlite`: runs, node events, inputs/outputs (large values in a
  blob table), usage and cost.
- Memory store node data: a `memory` table in the same SQLite keyed by
  workflow and key.

## 13. Node plugin contract (what the builder implements first)

```python
class NodeType:
    family: str                     # "inference"
    name: str                       # "llm_call"
    title: str                      # "LLM call"
    inputs: list[Port]              # Port(name, type, required, many)
    outputs: list[Port]
    Config: type[BaseModel]         # pydantic; drives the inspector form
    async def run(self, ctx: RunContext, inputs: dict, config: Config) -> dict
```

`ctx` gives: goal, provider access, event emitter (log, stream chunk,
progress), run store (read previous outputs, memory), cancellation token,
iteration number. The registry exports every type as JSON
(ports + config JSON Schema + ui hints) to the frontend.

## 14. Stages

1. **Skeleton**: backend with registry, engine, run store, WS events; frontend
   canvas with library, inspector form from schema, run panel. Nodes: Goal,
   Text, LLM call (Anthropic + OpenAI-compatible), Python, Condition, Loop,
   Human input. Save/load workflows. Run, stop, re-run node.
2. **Breadth**: remaining node families, Agent with tools, judge/evaluate,
   model catalog with cost, OpenAI native, Monaco editors, auto-layout.
3. **Local GPU**: in-process transformers provider on ROCm, model load/unload
   UI, benchmark helpers (duplicate-with-model, compare, report).
4. **Follow-ups** (not designed here): sandboxing code nodes, inspector
   overlay mode, exporting a workflow as a standalone script.

## 15. Left to the builder

- Exact React Flow custom-node implementation and styling tokens (the mockup
  sets the look: dark theme, family colors, compact cards).
- JSON Schema → form rendering library choice.
- Auto-layout algorithm (dagre or elk).
- Error presentation details (node failure badge, retry button).
- Test strategy details: the engine (scheduler, cycles, cancellation) and
  node contract must be unit-tested; UI is verified via eyeball tasks.

## 16. Decisions made by Claude, not the owner

- Stack: FastAPI + React Flow + Monaco + SQLite + JSON workflow files.
- Jinja2 for prompts.
- Static model catalog with prices.
- Backend port 7440.
- Agent tools = wired nodes exposed as tools.
- Goal injection as shared context with per-node opt-out.
- Concurrency and iteration caps and their defaults.
