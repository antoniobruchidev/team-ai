# TeamAI overview

TeamAI is a ComfyUI-style canvas for building and running agentic workflows. You wire goal, text, LLM, Python, condition, loop, guard, display and human-input nodes into a graph and watch runs execute live, node by node.

## Who it is for

TeamAI is for one owner running agent workflows on their own machine. It is not a hosted multi-user service. The owner signs in with a token, and the same UI can be reached from a phone over Tailscale, with Telegram pages for approvals and escalations.

## How it is built

- **Backend:** a FastAPI application with an asyncio dataflow engine (`backend/app/engine/`). Cycles and loops are first-class in the engine. It listens on port 7440 and also serves the built UI in production.
- **Frontend:** a Vite + React canvas built on React Flow (`@xyflow/react`), with Monaco for code editing, xterm.js for the Operator's terminal pane and zustand for state. In development it runs on port 7441.
- **The Operator:** every workflow has one Operator node, a resident Claude Code session that owns the graph. It changes the graph through MCP tools (the `harness` MCP server), and the canvas follows live.
- **Workflows as JSON:** a workflow is one JSON document (goal, nodes, edges, positions). Shipped examples live in `workflows/` in the repo; your own copies save automatically into `data/workflows/`.
- **Providers:** LLM nodes can use Anthropic, OpenAI-compatible hosts (OpenAI, DeepInfra, Together, OpenRouter) or a built-in `fake` provider that needs no keys.
- **Nodes:** built-in node types live in `backend/app/nodes/builtin/`, one file each. A node library adds reusable code nodes with versions, secrets and pinned packages.

## Safety model in brief

Code the Operator writes runs only after the owner approves it, and nodes that write to the outside world ask for approval on every run. Python and library nodes run in a sandbox with limits, a private view of the disk and no network unless approved; it shares the kernel, so only run workflows you trust. See the security and approvals pages.

## Guide pages

- Setup and run: install, run, sign in, tests, production.
- Phone access: reach the UI from a phone through Tailscale.
- Phone voice: talk to the Operator by voice from the phone.
- The Operator: the resident Claude Code session, modes, and running it as its own OS user.
- Telegram: the bot, pairing, pages and escalation.
- Node library: library nodes, Guard, Display, tools for LLM nodes, adding a node type.
- Tickets: how the Operator reports needed changes and how they reach Claude.
- Approvals, Secrets, Security.
- Example workflow: `example-loop`.
- Why TeamAI exists: why it was started and what went wrong along the way.

Planned work (more node kinds such as classify, rank and evaluate, an OpenAI native provider, and a local GPU provider) is not yet part of the product.
