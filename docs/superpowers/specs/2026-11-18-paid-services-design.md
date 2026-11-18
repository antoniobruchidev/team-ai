# Prices for paid services (piece 2 of 3)

Piece 1 (merged, PR #16) put LLM prices in Settings → Models. Piece 2 does the
same for every other paid service a node can call. Piece 3 will add one budget
per workflow, replacing the OpenCode per-Start cap, and needs every cost a run
makes to be counted first.

## Why

Workflows can reach any paid web service: GPU hours on RunPod, a PDF parser at
$x per 1000 pages, a task API at $y per task. TeamAI cannot list those services
in advance, and today their cost never reaches the run total. Library nodes
the Operator builds have no way to say they spend money, and image edit and
video render keep their prices in code.

## Goals

1. **A `Services` tab** in Settings, after `Models`. It lists paid services.
   Services can be added, edited and deleted. Each one has a price, and a key
   that is pasted write-only.
2. **Two ways a service charges**, and only these two for now:
   - `hour`: a price per hour of use (RunPod).
   - `unit`: a price per *N* units of a named unit, for example
     `$1.50 per 1000 page`, `$0.02 per 1 task`, `$0.004 per 1 call`.

   A service that charges any other way is a TeamAI code change. The Operator
   files a ticket for it; it does not force the service into the wrong kind.
3. **Any node can say it uses paid services.** A library node's spec lists the
   service ids it pays for. Built-in nodes can do the same in code.
4. **Nodes report quantities, TeamAI prices them.** At run time the node
   reports how much it used (1.5 hours, 340 pages). TeamAI multiplies by the
   price in Settings, adds the cost to the node and to the run total, and
   records the quantities. Node code never states a cost.
5. **Image and video generation models are priced as models.** The Models tab
   gains two optional prices per model, `per image` and `per second` (of
   video). Image edit and video render take their prices from there instead of
   from code, and their cost reaches the run total.
6. **The Operator can do this well.** The Operator skill and the guide tell it
   how to declare services, report quantities, and what to do when a service
   is missing or charges in an unsupported way.

## Non-goals

- Enforcing any limit. Budgets are piece 3. The OpenCode per-Start cap is
  unchanged.
- Fetching prices from the services, or reading a bill back from them.
- Currencies other than USD.
- Pricing the Sandbox, Codespaces or Routine runs. Each of these could become
  a service later, but none is in this piece.

## Anti-goals

- **Prices or keys that node code controls.** Prices come only from the owner
  (Settings, or an approved proposal). Node code reports quantities. Keys
  reach code only the way library secrets do today, and only for the services
  the node declares.
- **Keys in the repo, in the yaml files, in logs or in argv.**
- **A silent $0.** A node whose service has no price, or reports for a
  service it did not declare, says so on the node and in the run. It is never
  quietly free.

## The files

These follow piece 1's pattern and reuse its `CatalogStore` mechanics: atomic
writes, a lock, SHA-256 drift refusal ("`<file>` changed on disk; reload
Settings"), and local entries shadowing shared ones.

- **`config/external-resources.yaml`** (shared, committed) and
  **`config/local-external-resources.yaml`** (gitignored). Each holds a
  `services:` map:

  ```yaml
  services:
    runpod-gpu:
      title: RunPod GPU pod
      charge: hour          # hour | unit
      price: 0.69           # USD per hour
      key: RUNPOD_API_KEY   # optional: the secret name the key is stored under
    pdf-parse:
      title: PDF parsing
      charge: unit
      unit: page            # free word, singular
      per: 1000             # price is for this many units; default 1
      price: 1.50
      key: PDFPARSE_API_KEY
  ```

- **Validation (422 in the API):**
  - The id is a slug (`[a-z0-9][a-z0-9-]*`).
  - `charge` is one of the two kinds.
  - `price` is ≥ 0, or absent (that means unpriced).
  - `unit` is required for `unit` and refused for `hour`.
  - `per` is an integer ≥ 1.
  - `key` matches the existing `SECRET_NAME` rule.
- **Which file.** A service added from the Services tab defaults to the local
  file ("this machine only"). It is moved to shared only on purpose, because
  the shared file is in a public repo. The canvas's inline price input writes
  to the file the service already lives in. A definition from an approved
  proposal goes to the local file.
- **Shared and local.** The shared file ships empty apart from a comment
  showing the format. My call: an example service in the public repo would
  just look like a recommendation.

## Keys

A service's key is a named secret in the existing `SecretStore`
(`~/.config/harness/secrets.json`, mode 600). That is the same store, and the
same naming, that library nodes already use.

- **In the Services tab**, each service with a `key` shows its state (`set` or
  `not set`) and a write-only field to paste or replace the key, plus `Forget`.
  The value is never returned by the API or echoed in an error. The key body
  is parsed by hand, as piece 1 does for provider keys.
- **The node side:** a node that declares a service receives that service's
  `key` secret as though it had declared the name itself. It reads it as
  `secrets["PDFPARSE_API_KEY"]`, and it is masked in logs and outputs. A
  missing key fails the run of that node with
  `add a key for <service> in Settings → Services`.
- **One store.** Setting the same name from a node's sidebar or from the
  Services tab sets the same secret.
- **Deleting a service** asks whether to forget its key too. It forgets it only
  if no other service names the same key. My call: a library node may still
  declare the name directly, so the confirm says so.

## Declaring services on a node

- **Library nodes.** `LibrarySpec` gains `services: list[str]` (service ids).
  The proposal's approval card lists each one with its price ("PDF parsing,
  $1.50 per 1000 page"). A version that adds or changes services is a new
  version, approved like any other change.
- **A service missing from Settings at proposal time.** The proposal may carry
  the service's definition (title, charge, unit, per, price, key name). The
  approval card shows it as **new service**. Approving the node writes the
  definition to `config/local-external-resources.yaml`, but only if that id
  does not exist yet; it never overwrites. The owner can edit the price
  afterwards in Settings. My call: the Operator cannot edit Settings, and
  this keeps "the Operator creates nodes properly" possible without a
  round-trip.
- **A `new_services` id that already exists.** The card shows the existing
  definition next to the proposed one, under the line
  `exists already; the node will use the existing price`. Approving does not
  change the file. My call: it doesn't block, because the owner's price is the
  one that counts.
- **Built-in nodes.** `NodeType` gains `services: ClassVar[tuple[str, ...]]`
  for built-ins that call a priced service. `spends_money` becomes true
  whenever a node declares services, and the palette marks it as today.
- **Nodes on the canvas.** A node with services shows each one under its
  config: the title, price and key state, like `ModelDetails` does for models.
  An unpriced service shows the warning
  `No price for this service. Its use is counted as $0 until it has one.`,
  with an inline price input and `open in Settings`.

## Reporting use at run time

- **Library code** calls `spend("pdf-parse", 340)` (the quantity is in the
  service's unit, or in hours for `hour`). The function is in the code
  namespace next to `inputs`, `config` and `secrets`. It writes a new stdout
  line type, `SPEND {"service": ..., "quantity": ...}`, alongside `LOG` and
  `RESULT`. `spend` may be called many times; the quantities add up.
- **The engine** gets a new `RunContext.spend(service, quantity)`, which
  built-in nodes call directly. The runner prices each report:
  `quantity × price / per`, or `hours × price` for `hour`. It adds the cost to
  the same per-node and per-run totals that LLM usage feeds (`live.usage`,
  `runs.cost`, the `usage` event), so the run panel's cost tab and the node
  cost show it with no new screens.
- **Recorded per node run:** `usage_json` gains
  `services: {id: {quantity, cost}}`. The cost tab's per-node table shows the
  service lines under the node.
- **Refused reports.** The report is not priced, the node's log says why, and
  the run panel shows a warning on the node in these cases:
  - a service the node did not declare;
  - a negative quantity, a non-finite one, or one that is not a number;
  - a malformed `SPEND` line.

  The node itself does not fail. My call, as in piece 1's R10: losing a
  finished paid result to a bookkeeping error costs more than the warning.
- **An unpriced or deleted service:** the quantity is recorded and the cost
  counts as $0, and the node says so, as in piece 1.

## Image and video models

**The fields.** `ModelInfo` gains optional media prices, all in USD:

- `per_image`: per output image, at the model's default size.
- `per_input_image`: an extra charge per input image (DeepInfra charges one).
- `per_second`: per second of video. It is either a number, or a map keyed by
  resolution label, as the provider spells it (`{"480p": 0.115, "720p": 0.249}`),
  because video providers price by resolution.

My call: one model entry with a resolution map keeps the model picker short.
Size-dependent image prices (nano-banana 512/1K/2K/4K) use the default size,
and `price_per_image` in the node config still overrides. The Models tab shows
the media prices in a second row under the model, only when the model has one
or is being edited. `ModelDetails` lists them, and the API's `ModelBody` gains
the three fields.

**Usage carries media.** `Usage` gains `images`, `input_images`, `seconds`,
`resolution` and `reported_cost`. `Catalog.cost` adds
`images × per_image + input_images × per_input_image + seconds × per_second[resolution]`.
When `reported_cost` is set, it is used instead of the priced number. Built-in
nodes report through the existing `RunContext.usage(usage, model, provider)`,
so a model charge lands in the same `usage_json` and totals as token usage.
`reported_cost` is only reachable from built-in Python. Library code has no
way to state a cost, because `SPEND` carries quantities only.

**Image edit.** Its hard-coded `PRICES` and `DEEPINFRA_INPUT_IMAGE_PRICES`
move into `config/models.yaml`. It prices from the catalog, and the `Quote`
on its approval card uses the same number. On success it reports the images
it produced and the input images it sent.

**Video render.**

- **The estimate** uses the model's `per_second` for the chosen resolution.
- **On success** it reports the seconds and resolution. It also reports the
  provider's own cost as `reported_cost` when the provider returns one (Wan
  does). My call: a reported cost is the better number, and it comes from the
  service, not from node code.
- **On the `Ambiguous` path** ("the job may be billed"), the estimate is
  recorded. My call: piece 3's budget must not under-count.
- **Its `SEEDANCE_PRICE` and `WAN_PRICE` tables** move into
  `config/models.yaml`.

**No price.** Image edit and video render keep refusing to run when they have
no price, as they do today ("no known price; set price_per_image"). My call:
they spend real money on every run, and refusing is the stricter behaviour
that piece 3 will want everywhere. Library services with no price count as $0
with a warning, because the Operator may have built the node before the owner
set the price.

## Settings API

- **Routes:** `/api/settings/services`, owner-only, mirroring
  `/api/settings/models`:
  - `GET` (the list, with each service's source file and key state);
  - `POST /reload`;
  - `PUT` and `DELETE /services/{id}`, where `PUT` takes a `create` flag (a
    create never overwrites) and a `file` (`shared` or `local`);
  - `POST /move`;
  - `PUT` and `DELETE /services/{id}/key`.
- **Errors:** drift returns 409 and validation returns 422, as in piece 1.

## Operator guidance

Update `.claude/skills/operator/SKILL.md` ("Building what the goal needs") and
`docs/guide/node-library.md`:

- declare `services` for every paid call the node makes, and use `spend()` for
  what was used;
- put a missing service's definition in the proposal, with the price taken
  from the service's public pricing and the source named in `why`;
- if the service charges in a way neither kind fits, propose nothing for it
  and file a ticket describing the charge.

`propose_node` gains `services` and `new_services`.

## Docs

- A new guide page, `docs/guide/services.md`.
- Update `docs/guide/secrets.md` (keys set from Settings → Services),
  `docs/guide/costs.md` if it exists (otherwise the run panel's page), and
  CLAUDE.md "Current work".

## Left to the builder

- The Services tab layout. It should feel like the Models tab: a table, inline
  edit, and the same chips and buttons.
- How `spend` batches reports: per call or summed at the end, as long as a
  node that crashes after reporting still records what it reported.
- Whether `CatalogStore` is generalised or a sibling store shares its helpers.
