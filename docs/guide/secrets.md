# Secrets

TeamAI is a ComfyUI-style canvas for agentic workflows. Library nodes (reusable code nodes) often need credentials. This page explains how those secrets are stored and handed to nodes.

A library node declares secret names (`GITHUB_TOKEN`). The node's sidebar shows one field per name, write-only: once set it shows `set` and `Replace`, never the value. A node with an unset secret says so on its card, and a run of it fails until you set it.

- **Storage:** `~/.config/harness/secrets.json` (mode 600), outside the repo and `data/`. Workflows hold names only, so Export and the Operator's `get_workflow` carry none.
- **Shared by name:** setting `GITHUB_TOKEN` once serves every node and workflow that declares it.
- **Scoped to the node:** a run hands a node only the secrets it declares.
- **Masking:** the node's logs, outputs and errors are masked (`***`) before they are stored or shown, each line of a multi-line value too. Values under 4 characters are not masked. Masking does not stop code that deliberately encodes a value; your approval is what covers that.
- **The Operator:** it never sees a value, but with the Operator running as your OS user it could read the file from disk. The secret fields say so. Run the Operator as its own OS user (see the Operator page) to put the file out of its reach.
