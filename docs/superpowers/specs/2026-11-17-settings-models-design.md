# Settings window and Models tab

Status: design, 2026-11-17. Piece 1 of 3. Piece 2 adds prices for paid services that are not LLM calls, in `config/external-resources.yaml`. Piece 3 adds one budget per workflow that covers every run and the Operator. Each piece has its own spec and PR.

## Why

Pricing a model today means hand-editing `config/models.yaml` and restarting the backend. Part 3, the OpenCode key proxy, made that matter. With a cap set, an OpenCode Start refuses a model that has no price, and the owner's first try with a DeepInfra Nemotron model hit that refusal. The owner found editing YAML "very user unfriendly". They want to manage the models TeamAI can use from the dashboard, with prices for input, cache write, cache read and output.

The same list later feeds piece 3's budget. That budget can only count what has a price, so this piece is where prices start.

## Goals

- **A Settings window.** It opens from a new `Settings` button in the top bar and has tabs. `Models` is the first tab. Telegram, GitHub, Routine and Codespaces move in as the next tabs, and their four top-bar buttons go away. The owner said: "once the buttons are gone from the navbar is perfect".
- **The Models tab, grouped by provider.**
  - Add, edit and delete providers. A provider has a name, a kind, an address and a key.
  - Add, edit and delete models under each provider. A model has its id and four prices per 1M tokens: input, cache write, cache read and output.
  - Changes apply at once, with no restart.
- **Keys pasted in the window.** They are write-only, the same as the Codespaces token. A key already in `.env` keeps working, and the tab shows where each key comes from.
- **Two files.**
  - `config/models.yaml` stays committed. It is the shared list, and it goes to GitHub with the owner's edits.
  - `config/local-models.yaml` is gitignored. It holds entries for this machine only.
  - TeamAI reads both files and shows one list. A delete removes the entry from its file, so it stays deleted.
- **Model details where a model is chosen.**
  - On the Operator node and on every LLM node, choosing a model shows its details: provider, where its key comes from, and its prices. The prices can be edited in place.
  - A model with no price shows a warning.
- **Cache prices are used.** Where a provider reports cached tokens, the OpenCode key proxy and the run cost count them at the cache prices, not at the full input price.

## Non-goals

- **The workflow budget (piece 3).** This piece keeps Part 3's `Cap per Start ($)` exactly as it is. The owner wants LLM nodes to hide unpriced models while the budget applies. Since the budget will apply to every run, that hiding belongs to piece 3, and is not built here.
- **Prices for paid services that are not LLM calls (piece 2).** Examples are image edit, video render and RunPod pods.
- **An installer.** Later, an install creates `config/models.yaml` only when it does not exist. There is no installer today, so this piece writes nothing that depends on one.
- **Fetching prices or model lists from providers.** The owner types prices in.
- **Redesigning the four dialogs.** Each tab keeps its dialog's fields and behaviour. Only the frame changes.

## Anti-goals

These would make it a failure even if it worked:

- **A key is ever readable back.** That covers the browser, an API response, a log, either YAML file, the repo, or anything the `harness-operator` user can read.
- **The Models tab silently loses a hand-written entry or comment** in either YAML file in a way the owner would notice: an entry they did not touch vanishes or changes. Comments may be lost; see "Writing the files".
- **An edit that breaks a running workflow or a running Operator.** Example: deleting a provider while a run uses it crashes the backend, instead of that run's next call failing with a clear message.
- **The shared file picks up a private address without a word.** The repo is public. A local or LAN provider must default to `config/local-models.yaml`.

## Constraints

- **Ports and tests.** Backend 7440, Vite 7441. Run tests only through `scripts/test.sh` and `scripts/test-web.sh`.
- **Public repo.** No hosts, IPs, local paths, emails or secrets in commits. The example entries shipped in `config/models.yaml` use public provider addresses only.
- **Keys.**
  - Keys pasted in the window go to `~/.config/harness/provider-keys/<provider>`, the settings `tokens_dir`, with mode 0600. They are written with `app.tokens._write_secret`, like `ClaudeTokenStore`.
  - They never go in argv, logs, the repo, either YAML file, or any file the `harness-operator` user can read.
- **Owner only.** Every Settings and Models endpoint that reads or writes requires the owner (`require_owner`). The existing `GET /api/models` stays readable as it is today, but it gains no key material.
- **Test isolation.** No real provider calls and no paid calls in tests.

## How it works (decided)

### Settings window

- **Opening and closing.** A `Settings` button at the right of the top bar opens one window. The window is a modal dialog, styled like the existing dialogs, with tabs along its top. Closing it returns to the canvas.
- **Tab order.** `Models`, `Telegram`, `GitHub`, `Routine`, `Codespaces`. Each of the last four tabs hosts the body of its existing dialog component unchanged: same fields, same Save behaviour, same token hiding. Their top-bar buttons are removed.
- **Remembering the tab.** The last tab opened is remembered per browser. Use `localStorage`, wrapped in try/catch.
- **Phone.** On a phone-width screen, the window is full screen and the tabs scroll sideways. The top-bar picker check (#25) must still fit.

### Models tab

- **Layout.** It follows the owner-approved mockup, eyeball preview #136. A filter box and a `+ Provider` button sit on top. Below them is one collapsible group per provider.
- **Group header.** Each header shows:
  - the provider's name and address;
  - a key chip: `key saved here`, `key from .env`, `no key`, or `no key needed` for a provider at a local address;
  - a count of models with no price;
  - a `this machine only` badge when the provider lives in the local file;
  - an `Edit` button.
- **Provider editor.**
  - **Fields:** name, kind (`OpenAI-compatible` or `Anthropic`), address, and API key.
  - **The key field** is a password input. After Save it only shows that a key is set. To replace the key, paste a new one. A `Remove key` action deletes the saved key; a key in `.env` is not affected.
  - **`this machine only` switch.** It chooses which file the provider is saved in.
  - **`Delete provider`** asks for confirmation. When the provider still has models, the confirmation names how many will go with it.
  - **Renaming.** The name cannot change once saved. To rename, delete and add again.
- **Models table.**
  - **Columns:** model id, input, cache write, cache read, output, and actions.
  - **Units:** prices are USD per 1M tokens. An empty price cell means "no such price".
  - **Unpriced row:** a model with neither an input nor an output price shows the warning `no price — a capped Start is refused`, with an `Add price` action.
  - **Row actions:** edit in place, delete with no extra confirmation, and a `this machine only` switch per model.
  - **`+ Model`** adds a row under that provider.
  - **Model ids are as the provider names them**, for example `nvidia/NVIDIA-Nemotron-3-Ultra-550B-A55B` under `deepinfra`. The `provider/` prefix is never typed.
  - **An id typed with its own provider's prefix** (`deepinfra/x` under `deepinfra`) is saved without it.
  - **An existing prefixed entry in a file** is shown and matched without the prefix. It is rewritten without the prefix the next time that file is saved.
  - Uniqueness is checked on the unprefixed id.
- **Validation.**
  - A price is a finite number, 0 or more, or empty. A mistyped price shows an inline message and is not saved, the same as the cap field.
  - Within one file, a provider name and a model id under one provider are unique.
  - An address must be `http://` or `https://`.
- **Invisible providers.** The `fake` provider and its models are test fixtures and are not shown.

### Model details on the nodes

- **Operator node.** When the `Model` field holds a known `provider/id`, a details box shows below it. The box shows:
  - the provider;
  - where the key comes from;
  - the four prices;
  - an `Edit` link, which turns the prices into inputs with a `Save price` button and an `open in Settings` link.
- **Unpriced model.** The box becomes the warning from mockup #136: "No price for this model. With a cap set, Start is refused until it has one." The price inputs are shown open.
- **LLM nodes.** The LLM node's provider/model fields show the same details box and the same warning.
- **Locked while running.** Editing prices from a node is allowed only while that node's Operator is stopped. For an LLM node, it is allowed only while no run of the workflow is live. The frontend's run store already knows whether the workflow's attached run is live. Settings itself is always editable.
- **One list.** The box reads the same list as the Models tab. A save from either place shows in the other.

### Two files and how they combine

- **`config/models.yaml`.** It is committed. Its format today is `providers:` (a map) and `models:` (a list). Two optional model fields are added: `cache_write_per_m` and `cache_read_per_m`.
- **`config/local-models.yaml`.**
  - It is listed in `.gitignore` and has the same format.
  - It is created on the first save of a local entry. A missing file is the same as an empty one.
- **Combining the two.**
  - A provider is taken whole from the local file if it is there, otherwise from the shared file.
  - A model is keyed by provider and id. A local entry replaces a shared one with the same key.
  - A local model may sit under a shared provider.
  - The tab marks each entry with the file it came from.
- **Defaults for the `this machine only` switch.**
  - **A new provider** defaults to on when its address host is `localhost`, a loopback address, a private address (10/8, 172.16/12, 192.168/16, fc00::/7), or ends in `.local`, `.lan` or `.internal`. Otherwise it defaults to off.
  - **A new model** defaults to its provider's file.
  - The owner can flip the switch either way. A provider at a private address saved to the shared file shows a short note: "This file is committed to a public repo."
- **Moving an entry between files.** Flipping the switch moves the entry, with no copy left behind. Moves only ever go toward the private side automatically:
  - **A provider moved to local** takes all of its models with it.
  - **A provider moved to shared** goes alone. Its local models stay local, so a private model id never lands in the public file unless the owner moves that model itself.
- **Deleting.** A delete removes the entry from the file it lives in. Deleting a local entry that shadowed a shared one makes the shared one visible again, and the tab says so.

### Writing the files

- **Who writes.** Only the backend writes the files, and only through the Models API. Each save rewrites the whole file atomically: write a temp file, then rename.
- **Comments.** The writer keeps entry order. Comments in `config/models.yaml` may be lost on the first save from the tab. The spec accepts this. The builder may use a round-trip YAML library such as `ruamel.yaml` to keep them; see "Left to the builder".
- **Edits made by hand while the backend runs.**
  - Before each save, the backend re-reads the file from disk.
  - "Changed" means the file's content hash differs from the hash taken at the backend's last read. A touch, for example by a git checkout, that leaves the content the same is not a change.
  - If the file changed on disk since the backend last read it, the save is refused with "config/models.yaml changed on disk; reload Settings". The owner's hand edit is never overwritten.
  - A `Reload` action in the tab re-reads both files.
- **A bad file at startup.** If either file fails to parse at startup, the backend still starts with what it could read. The Models tab shows the parse error, and saves to that file are refused until it is fixed by hand.

### Local providers (one rule everywhere)

- **The rule.** A provider is **local** when its address host is:
  - `localhost`, or a loopback address;
  - a private address (10/8, 172.16/12, 192.168/16, fc00::/7);
  - a name ending in `.local`, `.lan` or `.internal`.
- **One predicate, every use.** One shared function answers it, and every place below uses it. Today `operator_models` checks only `localhost` and `127.0.0.1`, and the OpenCode launch treats "no `api_key_env`" as local. Both move to this function.
- **What depends on it:**
  - **Where a new entry is saved.** It sets the default of the `this machine only` switch.
  - **The `no key needed` chip.** A local provider needs no key.
  - **OpenCode's route.** A local provider is reached directly, and is not proxied or capped: a server on your own machine or network costs nothing per token. Every non-local provider goes through the key proxy and needs a key, saved or from `.env`. With no key, Start is refused with "add a key for <provider> in Settings → Models".
  - **The Operator model list** (`/api/operator/models`). It offers models whose provider is local or has a key, saved or from `.env`.
- **The cap guarantee.** Without this rule, a provider added in the tab, which has no `api_key_env`, would be taken for a local server and skip the cap.

### Keys

- **Where a key comes from.** A provider's key comes from the first of:
  1. a key saved in the window (`tokens_dir/provider-keys/<name>`);
  2. `.env` under the provider's `api_key_env`.
- **Providers without `api_key_env`.** A provider added in the tab gets no `api_key_env`, so only a saved key works for it. The `api_key_env` field stays in the file format for `.env` users. The provider editor shows it read-only when it is present.
- **One resolver.** Both the run path (`app/providers/registry.get_provider`) and the key proxy (`app/operator/proxy/credentials`) resolve keys through the same source. The source reports `saved`, `env` or `none`, and never the value, to anything except the request it authenticates.
- **Saving or removing a key** takes effect for the next request.
  - The resolver reads the saved key file, or `.env`, on each lookup. Both are tiny local files.
  - The provider cache in `registry.py` is dropped for that provider, so a cached client never holds a stale key.

### Applying changes at once

- **The running backend holds one catalog.** Every consumer reads it through one shared holder, so a save swaps it for all of them at once. The consumers are the runner, the key proxy, OpenCode's launch and `/api/operator/models`.
- **In-flight work.** Runs already in flight finish with the provider object they already hold.
- **A running OpenCode Operator keeps its grant,** with its provider, model and price, until Stop. A price edit applies at the next Start. The tab says so when an Operator is running.
- **Deleting a provider or model that a workflow names.** It is allowed. The run keeps going and the model's cost is counted as $0; the node's details say so ("Not in Settings → Models: its cost is counted as $0.").

### Cache prices

- **Usage gains two counts.** `Usage` gets `cache_write_tokens` and `cache_read_tokens`, both defaulting to 0.
- **Where the counts come from.**
  - The Anthropic provider fills them from `cache_creation_input_tokens` and `cache_read_input_tokens`.
  - The OpenAI-compatible provider fills `cache_read_tokens` from `prompt_tokens_details.cached_tokens` when present, and subtracts it from input so it is not counted twice.
  - The proxy's usage parser does the same for each format.
- **Cost.**
  - Cost = input × input price + output × output price + cache write × cache write price + cache read × cache read price.
  - A missing cache price falls back to the input price, which is today's behaviour, so nothing is undercounted.
- **Matching a price.** `Catalog.cost` matches by provider and id, not by id alone: the same id can exist under two providers.
  - `NodeContext.usage` in `engine/runner.py` takes the provider name as well. Every caller passes it; `llm_call` already knows its provider.
  - The four token counts also pass through it.
- **The guide.** Its sentence "cached input is counted at the full input price" changes to say this happens only when a cache price is empty.

### API (shape decided, names left to the builder)

All of these require the owner, unless noted:

- **Read the list.** It gives the combined list, with each entry's source file and each provider's key state (`saved`, `env`, `none`, `not needed`). It never gives a key.
- **Providers.** Create, update and delete a provider, with a target file.
- **Models.** Create, update and delete a model, with a target file. Move an entry between files.
- **Keys.** Set and remove a provider's saved key. The request body carries the key, and the response does not.
- **Reload.** Re-read both files from disk.
- **`GET /api/models`** keeps its current response shape for the LLM nodes and adds the two cache prices. It stays as it is today: not owner-only, with no key state.

## Delivery

One PR for this piece, as with Parts 1-3. The plan may order its tasks freely: for example cache pricing, then the store and the key resolver, then the API, then the UI. Each task is committed as the plan says.

## Left to the builder

- **The YAML writer.** Either plain `yaml.safe_dump`, which loses comments, or `ruamel.yaml` round-trip, which keeps them. Prefer round-trip if it adds no install pain.
- **Which tab component the four dialogs become,** and how their open/close props adapt. Behaviour must not change, and their existing tests must keep passing.
- **Endpoint names and payload field names.**
- **How the details box shares code** between the Operator node and the LLM node fields.
- **Whether filtering also matches provider names.**

## Calls I made (the owner has not ruled on these)

- **Tab order after Models:** Telegram, GitHub, Routine, Codespaces, the current top-bar order.
- **Provider names can't be renamed.** A rename would have to rewrite every workflow that names the provider.
- **The `this machine only` default rule,** using local, loopback or private addresses, and the public-repo note.
- **A local entry replaces a shared one with the same name or id.**
- **A saved key wins over `.env`.**
- **A price edit doesn't change a running Operator's grant.** It applies at the next Start.
- **Node editing is locked while running; Settings is not.**
- **A model delete needs no confirmation,** but a provider delete with models does.
- **"Unpriced" means neither an input nor an output price,** the same rule the proxy uses today.
- **One "local" rule for everything.** Local means localhost, loopback, a private address, or a `.local`, `.lan` or `.internal` name. A local provider is reached directly and not capped; every other provider needs a key and goes through the proxy. So a LAN model server is free and uncapped.
- **Moving a provider to shared leaves its local models local.**
- **A provider prefix typed in a model id is stripped.**
- **Comments in `config/models.yaml` may be lost on the first save,** unless the builder keeps them cheaply.
