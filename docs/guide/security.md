# Security

TeamAI is a ComfyUI-style canvas for agentic workflows, built for one owner running on their own machine. This page states the trust model.

## Code nodes are not sandboxed

The Python node and library nodes run their code in an unsandboxed, killable subprocess with your user's permissions; only run workflows you trust. Approval is the only gate: once you approve Operator-written code (or a package, whose install step also runs as you), it runs as you and can read the owner token and your files. Sandboxing is planned but not built. Read what you approve.

## Expressions

Condition and Loop expressions are evaluated with Python `eval` behind a builtin whitelist and are NOT sandboxed, so they carry the same trust level as the Python node. Guard rule expressions are evaluated like Condition expressions.

## Authentication

Nothing is served to a browser or a script without a token, on localhost too. The owner token lives at `~/.config/harness/owner_token` (mode 600, outside the repo). A phone uses a separate remote token that is the owner but never accepts Operator tokens.

## The Operator

By default the Operator (a resident Claude Code session) runs as your OS user. Running it as its own OS user keeps its own session away from your token, workflows and secrets, but code it adds and you approve still runs as you. Use `monitor` mode while away: every write is refused. See the Operator page.

## Related pages

Approvals describes what must be approved before code or writes run; Secrets describes credential storage and masking.
