# Settings Window and Models Tab Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the owner manage providers, keys and model prices from a new Settings window, instead of hand-editing `config/models.yaml` and restarting.

**Architecture:**
- **The catalog.** It is built from two YAML files: `config/models.yaml`, which is committed, and `config/local-models.yaml`, which is gitignored. A `CatalogStore` owns both files and writes them atomically. It swaps the one live `Catalog` object in place, so every consumer sees an edit at once.
- **Keys.** A `KeySource` resolves every provider key: a saved key under `tokens_dir/provider-keys/`, then `.env`, then the process environment. The run path, the key proxy and the OpenCode launch all use it.
- **Usage.** It gains cache token counts, which are priced with the new cache prices.
- **The frontend.** A Settings modal with tabs. The Models tab comes first, and the four top-bar dialogs become tabs. A shared `useModels` store feeds the tab, the LLM node fields, and a model details box on the Operator and LLM nodes.

**Tech Stack:** FastAPI, pydantic v2, PyYAML, python-dotenv, React, TypeScript, zustand, vitest.

**Spec:** `docs/superpowers/specs/2026-11-17-settings-models-design.md`

## Global Constraints

- **Running tests.** Tests run only through `scripts/test.sh <path>` (backend) and `scripts/test-web.sh <path>` (frontend), never bare pytest or vitest. The frontend type check is `npx tsc -b` from `frontend/`. `tsc --noEmit -p .` checks no files here.
- **Ports.** Backend 7440, Vite 7441.
- **Public repo.** No hosts, IPs (other than 127.0.0.1 and localhost), local paths, emails or secrets in commits, test fixtures included.
- **Key files.** A saved key goes to `<tokens_dir>/provider-keys/<provider>`, mode 0600, written with `app.tokens._write_secret`.
- **Where a key may appear.** Never in argv, a log line, an API response, either YAML file, the repo, or any file the `harness-operator` user can read. The only exit is the request it authenticates.
- **Owner only.** Every new `/api/settings/...` endpoint depends on `require_owner` (`app/api/identity.py`). `GET /api/models` keeps its current auth and gains no key state.
- **The local rule.** A provider is local when its address host is:
  - `localhost`, or a loopback address;
  - a private address: 10/8, 172.16/12, 192.168/16 or fc00::/7;
  - a name ending in `.local`, `.lan` or `.internal`.

  It is one function, used everywhere.
- **The two files.**
  - **Shared file:** `config/models.yaml`. The **local file** is `config/local-models.yaml`, which goes in `.gitignore`.
  - **Combining them:** a provider is taken whole from the local file when present there. A model is keyed by `(provider, id)`, and a local entry replaces a shared one.
- **Drift message:** `<file> changed on disk; reload Settings`, where `<file>` is `config/models.yaml` or `config/local-models.yaml`.
- **Messages for keys and prices:**
  - **No key** for a non-local provider: `add a key for <provider> in Settings → Models`.
  - **Unpriced model** on a row: `no price — a capped Start is refused`. The warning on a node reads `No price for this model. With a cap set, Start is refused until it has one.`
  - **"Unpriced"** means `input_per_m` and `output_per_m` are both empty or 0.
- **Cache prices.** The optional model fields are `cache_write_per_m` and `cache_read_per_m`, in USD per 1M tokens. A missing cache price falls back to `input_per_m`.
- **The `fake` provider.** It and its models are never shown in the Settings tab. They stay in `GET /api/models` as today.
- **Commits.** Each commit ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- **Tests.** No real provider calls and no paid calls.

## Review Focus

1. **The owner hand-edits `config/models.yaml` while the backend runs, then saves from the tab.** The save is refused with the drift message, and the hand edit survives. *Test:* Task 2, `test_save_refused_when_file_changed_on_disk`.
2. **A provider is added in the tab with a cloud address and a saved key, then used by an OpenCode Operator with a cap.** It goes through the proxy and is capped, not reached directly. *Test:* Task 4, `test_tab_added_cloud_provider_is_proxied`.
3. **A model is deleted while a workflow's LLM node names it.** The next run fails with the existing unknown-model or unknown-provider error, and the backend does not crash. *Test:* Task 2, `test_delete_then_lookup_is_clean`; and Task 3, `test_deleted_provider_unknown_after_swap`.
4. **A key is saved, then replaced, while a run's provider object is cached.** The next request uses the new key. *Test:* Task 3, `test_saved_key_replaces_cached_provider`.
5. **A private address is saved to the shared file.** The tab shows the public-repo note, and the default had put it in the local file. *Test:* Task 8, `shows the public-repo note for a private address in the shared file`.

---

### Task 1: Catalog: cache prices, the local rule, two files, provider-aware cost

**Files:**
- Create: `backend/app/providers/hosts.py`
- Modify: `backend/app/providers/catalog.py`
- Modify: `config/models.yaml`. Add `cache_write_per_m` and `cache_read_per_m` to the three `claude-*` entries: `5.00/0.40`, `2.50/0.20` and `0.125/0.01`.
- Modify: `backend/app/engine/runner.py` (`NodeContext.usage`) and `backend/app/nodes/builtin/llm_call.py` (pass the provider)
- Test: `backend/tests/providers/test_catalog.py` (create, or extend if it exists)

**Interfaces:**
- **Produces, in `hosts.py`:**
  - `is_local_url(url: str | None) -> bool`: false for `None` or an empty string.
- **Produces, in `catalog.py`:**
  - `ModelInfo` gains `cache_write_per_m: float | None = None` and `cache_read_per_m: float | None = None`. `input_per_m` and `output_per_m` stay `float = 0`.
  - `ModelInfo.priced -> bool` (property): true when `input_per_m` or `output_per_m` is non-zero.
  - `ProviderConfig.local -> bool` (property): equals `is_local_url(base_url)`.
  - `Source = Literal["shared", "local"]`.
  - `Catalog(shared: Path, local: Path | None = None)`. The second argument is optional, so existing `Catalog(path)` callers keep working.
  - `Catalog.providers: dict[str, ProviderConfig]` and `Catalog.models: list[ModelInfo]` keep their names. These are the combined view.
  - `Catalog.source_of_provider(name) -> Source` and `Catalog.source_of_model(provider, id) -> Source`.
  - `Catalog.shadowed(provider, id) -> bool`: true when a local model hides a shared one.
  - `Catalog.errors: dict[Source, str]`: a parse error per file. A bad file contributes nothing, and the other file still loads.
  - `Catalog.find(provider: str, model_id: str) -> ModelInfo | None`: accepts the id with or without the `provider/` prefix.
  - `Catalog.cost(provider: str, model_id: str, usage: Usage) -> float`, where `Usage` is `app.providers.base.Usage` after Task 5. Until Task 5, `Usage` has only `input_tokens` and `output_tokens`. Read the cache counts with `getattr(usage, "cache_read_tokens", 0)` and `getattr(usage, "cache_write_tokens", 0)`, so this task needs no Task 5 change.
  - `Catalog.replace_with(other: Catalog) -> None`: copies `other`'s providers, models, sources and errors into `self`, in place.
- **Id normalisation.** Model ids that carry their own provider's prefix are stored and returned without it. `deepinfra/x` under `deepinfra` becomes `x`.

- [ ] **Step 1: Write the failing tests** in `tests/providers/test_catalog.py`, using `tmp_path` YAML files:
  - `test_is_local_url`:
    - true for `http://localhost:8001/v1`, `http://127.0.0.1/v1`, `http://[::1]/v1`, `http://10.1.2.3/v1`, `http://172.20.0.5/v1`, `http://192.168.1.9:8000/v1`, `http://[fd00::1]/v1`, `http://box.lan/v1`, `http://gpu.local/v1` and `http://x.internal/v1`;
    - false for `https://api.deepinfra.com/v1/openai`, `http://172.32.0.1/v1`, `None` and `""`.
  - `test_local_file_overrides_shared`:
    - The shared file has provider `p` (`base_url` A) and model `m` with `input_per_m: 1`. The local file has provider `p` (`base_url` B) and model `m` under `p` with `input_per_m: 2`.
    - `providers["p"].base_url == B`; `find("p","m").input_per_m == 2`; `source_of_model("p","m") == "local"`; `shadowed("p","m") is True`.
  - `test_local_model_under_shared_provider`: the local file has only a model under the shared provider. It appears in `models`, with source `local`.
  - `test_missing_local_file_is_empty`: `Catalog(shared, tmp_path/"nope.yaml")` loads only the shared entries, and `errors == {}`.
  - `test_bad_file_reports_error_and_keeps_other`: the local file holds `"providers: [unclosed"`. Then `"local" in errors` is true and the shared models are present.
  - `test_prefixed_id_is_normalised`: shared model `id: deepinfra/x, provider: deepinfra`. `find("deepinfra","x")` is not None, `find("deepinfra","deepinfra/x")` is the same object, and `models[0].id == "x"`.
  - `test_cost_uses_cache_prices_and_falls_back`: model prices are input 2, output 10, cache_write 2.5, cache_read 0.2. Use a stand-in `SimpleNamespace(input_tokens=1_000_000, output_tokens=1_000_000, cache_write_tokens=1_000_000, cache_read_tokens=1_000_000)`.
    - The cost is `2 + 10 + 2.5 + 0.2`.
    - With both cache prices `None`, it is `2 + 10 + 2 + 2`.
  - `test_cost_matches_provider`: the same id `m` sits under `a` (input 1) and `b` (input 5). `cost("b","m", usage(1M in))` is `5.0`, and `cost("c","m", ...)` is `0.0`.
  - `test_priced`: true with `output_per_m: 1` alone. False with both at 0 or missing.
  - `test_replace_with_swaps_in_place`: `c = Catalog(f1)`, `ref = c`, `c.replace_with(Catalog(f2))`. Then `ref.providers` holds `f2`'s provider names.

- [ ] **Step 2: Run them.** `scripts/test.sh tests/providers/test_catalog.py`. Expected: FAIL (import error or missing attributes).

- [ ] **Step 3: Implement.**
  - `hosts.py`: parse the host with `urllib.parse.urlsplit`, and test it with `ipaddress.ip_address(...).is_loopback`. The private test is membership in the four networks named in Global Constraints. `is_private` alone is too broad, because it includes link-local and documentation ranges.
  - `catalog.py`: keep `yaml.safe_load`. A file that fails to parse, or whose top level is not a mapping, goes to `errors[source]` as a one-line message.

- [ ] **Step 4: Run them again.** `scripts/test.sh tests/providers/test_catalog.py`, then `scripts/test.sh` (the full suite). Expected: the new tests PASS. The full suite may fail where callers use the old `cost(model, in, out)` signature (`engine/runner.py:112`). Fix it by threading the provider through:
  - `NodeContext.usage(tokens_in, tokens_out, model, provider: str)` calls `catalog.cost(provider, model, Usage(input_tokens=tokens_in, output_tokens=tokens_out))`.
  - `llm_call.py:91` passes its provider name.
  - Update any test that calls `ctx.usage` directly.

  Task 5 later changes this signature to take a `Usage`. Then the full suite is green.

- [ ] **Step 5: Commit.** `feat(catalog): two model files, cache prices, one local rule, provider-aware cost`

### Task 2: CatalogStore: atomic writes, drift refusal, mutations

**Files:**
- Create: `backend/app/providers/catalog_store.py`
- Modify: `.gitignore` (add `config/local-models.yaml`)
- Modify: `backend/app/config.py` (add `local_models_yaml: Path = REPO / "config" / "local-models.yaml"`)
- Modify: `backend/app/main.py`: `app.state.catalog_store = CatalogStore(settings.models_yaml, settings.local_models_yaml)`, and `app.state.catalog = app.state.catalog_store.catalog`.
- Test: `backend/tests/providers/test_catalog_store.py`

**Interfaces:**
- **Consumes:** Task 1's `Catalog`, `Source`, `ModelInfo`, `ProviderConfig` and `is_local_url`.
- **Produces, in `catalog_store.py`:**
  - **Errors:**
    - `class DriftError(Exception)`: its message is exactly `config/models.yaml changed on disk; reload Settings`, or the same with `config/local-models.yaml`.
    - `class CatalogEditError(ValueError)`: validation failures, each with a one-line message.
  - **`CatalogStore(shared: Path, local: Path)`.** It has these members:
    - `.catalog: Catalog`, the one live object. It is never rebound, only `replace_with`'d.
    - `reload() -> None`: re-reads both files and resets the hashes.
    - `put_provider(name: str, kind: str, base_url: str | None, file: Source) -> None`: creates or updates. An existing `api_key_env` on that provider is kept.
    - `delete_provider(name: str) -> int`: deletes from the file the provider lives in, together with that file's models under it. Returns the number of models removed.
    - `put_model(provider: str, id: str, prices: dict[str, float | None], file: Source) -> None`. The `prices` keys are `input_per_m`, `output_per_m`, `cache_write_per_m` and `cache_read_per_m`.
    - `delete_model(provider: str, id: str) -> None`: deletes from the file the model lives in.
    - `move_provider(name: str, to: Source) -> None`.
    - `move_model(provider: str, id: str, to: Source) -> None`.
  - **What every mutation does, in order:**
    1. Re-read the target file(s).
    2. Raise `DriftError` if the content's SHA-256 differs from the hash taken at the last read.
    3. Raise `CatalogEditError` if the file has a parse error. The message is `<file> does not parse: fix it by hand, then Reload`.
    4. Validate the change.
    5. Write the file atomically: write a temp file in the same directory, then `os.replace`.
    6. Update the stored hash.
    7. Rebuild the catalog with `catalog.replace_with(Catalog(shared, local))`.
  - **Validation in this task:**
    - `kind` is `openai_compat` or `anthropic`.
    - `base_url` starts with `http://` or `https://`, or is `None` for `anthropic`.
    - A name is `[a-z0-9][a-z0-9_-]*`.
    - Each price is `None`, or a finite float of 0 or more.
    - A model's provider exists in the combined catalog.
    - An id is non-empty after the prefix is stripped.
    - The `fake` kind is refused.
  - **Moves:**
    - `move_provider(..., "local")` moves the provider and all of its models from the shared file.
    - `move_provider(..., "shared")` moves only the provider.
    - Each move is one write per file, shared file first.
  - **Writer format:**
    - `yaml.safe_dump(..., sort_keys=False)`, keeping the existing order of entries.
    - A first line `# Prices are USD per 1M tokens. Edited by Settings → Models; comments are not kept.`
    - A price that is `None` is omitted from the entry.
    - A model id is written without the prefix.
    - An empty local file after a delete is written as `providers: {}\nmodels: []\n`.

- [ ] **Step 1: Write the failing tests:**
  - `test_put_model_writes_and_swaps`: `put_model("deepinfra","nvidia/N",{"input_per_m":0.5,"output_per_m":1.5},"shared")`. The re-parsed file has the model, and the `catalog` object obtained before the call now finds it.
  - `test_save_refused_when_file_changed_on_disk`: after loading, append a comment line to the shared file. `put_model(...)` raises `DriftError` with message `config/models.yaml changed on disk; reload Settings`, and the file still ends with the appended line. After `reload()`, the same `put_model` succeeds.
  - `test_touch_without_change_is_not_drift`: `os.utime` the file. `put_model` succeeds.
  - `test_atomic_write_leaves_no_temp`: after a save, the directory holds only the two YAML files.
  - `test_local_file_created_on_first_local_save`: there is no local file at first. `put_provider("box","openai_compat","http://box.lan/v1","local")` creates it, and the shared file is unchanged byte for byte.
  - `test_move_provider_to_local_takes_models`, `test_move_provider_to_shared_leaves_local_models`.
  - `test_delete_then_lookup_is_clean`: `delete_model("deepinfra","x")`. Then `catalog.find("deepinfra","x") is None`, and `catalog.cost("deepinfra","x",usage) == 0.0`.
  - `test_delete_local_unshadows_shared`: delete a local model that shadowed a shared one. `find` returns the shared one.
  - `test_delete_provider_counts_models`: it returns 2 for a provider with two models in its file.
  - `test_validation_errors`, one parametrized case each:
    - `kind="fake"`;
    - `base_url="ftp://x"`;
    - name `"Bad Name"`;
    - price `-1`;
    - price `float("inf")`;
    - a model under an unknown provider;
    - id `"deepinfra/"`.

    Each raises `CatalogEditError`.
  - `test_unparseable_file_refuses_save`: the shared file is broken. `put_model(..., "shared")` raises `CatalogEditError` naming the file, and `put_model(..., "local")` still works.
  - `test_keeps_api_key_env`: `put_provider("openai", ...)` on a provider whose file has `api_key_env: OPENAI_API_KEY` keeps it.

- [ ] **Step 2: Run them.** `scripts/test.sh tests/providers/test_catalog_store.py`. Expected: FAIL.

- [ ] **Step 3: Implement** `catalog_store.py`, and wire it in `main.py` and `config.py`. Tests that build an app get a `local_models_yaml` under `tmp_path`, set in `tests/conftest.py`'s settings fixture, so no test touches the real config.

- [ ] **Step 4: Run them again.** The same file, then the full suite. Expected: PASS.

- [ ] **Step 5: Commit.** `feat(catalog): CatalogStore writes both model files atomically and refuses a stale save`

### Task 3: KeySource: saved keys, `.env`, one resolver for the run path

**Files:**
- Create: `backend/app/providers/keys.py`
- Modify: `backend/app/providers/registry.py`
- Modify: `backend/app/engine/runner.py`, lines 127 and 313-317: `RunManager` takes `keys: KeySource` in place of `env`. Its `provider()` calls `get_provider(name, catalog, keys)`.
- Modify: `backend/app/main.py`: build `app.state.keys = KeySource(app.state.catalog, settings.tokens_dir / "provider-keys", settings.env_file)`, and pass it to `RunManager`.
- Test: `backend/tests/providers/test_keys.py`, plus any existing tests that build `RunManager(..., env)`, updated to pass a `KeySource`.

**Interfaces:**
- **Produces, in `keys.py`:**
  - `KeyState = Literal["saved", "env", "none", "not_needed"]`.
  - `KeySource(catalog: Catalog, keys_dir: Path, env_file: Path, environ: Mapping[str, str] | None = None)`. `environ` defaults to `os.environ`.
  - `state(provider: str) -> KeyState`. Returns `not_needed` when the provider is local and has no saved key and no env key.
  - `key(provider: str) -> str | None`. The order is: the saved file `keys_dir/<provider>` (stripped), then `.env[api_key_env]`, then `environ[api_key_env]`. The files are read on every call, with no caching.
  - `set_key(provider: str, value: str) -> None`. It strips the value, refuses an empty one or one containing whitespace or newlines with a `ValueError`, writes with `_write_secret`, and calls `registry.forget(provider)`.
  - `remove_key(provider: str) -> None`. It deletes the file if present, then calls `registry.forget(provider)`.
  - `header(provider: str) -> tuple[str, str]`, the same contract as today's `EnvKeySource.header`:
    - `x-api-key` for `anthropic`, otherwise `Authorization: Bearer`;
    - raises `ProviderKeyError("add a key for <provider> in Settings → Models")` when there is no key;
    - raises `ProviderKeyError(f"{provider} is not in config/models.yaml")` for an unknown provider.
- **Produces, in `registry.py`:**
  - `get_provider(name: str, catalog: Catalog, keys: KeySource) -> Provider`. A missing key for a non-local provider raises `ProviderError("missing API key: add a key for <name> in Settings → Models")`.
  - `forget(name: str) -> None`, which drops the provider from `_cache`.
  - `get_provider` also drops a cached provider whose `catalog.providers` entry has changed or gone. Cache by `(name, kind, base_url)`.

- [ ] **Step 1: Write the failing tests:**
  - `test_saved_key_wins_over_env`: `.env` has `DEEPINFRA_API_KEY=envkey`, and a saved file holds `savedkey`. `key("deepinfra") == "savedkey"` and `state == "saved"`. After `remove_key`, `key == "envkey"` and `state == "env"`.
  - `test_environ_fallback`: no file and no `.env` entry, `environ={"DEEPINFRA_API_KEY": "proc"}`. Returns `"proc"`.
  - `test_state_not_needed_for_local`: a provider at `http://box.lan/v1` with no key. `state == "not_needed"`.
  - `test_state_none_for_cloud_without_key`.
  - `test_saved_file_mode_0600`.
  - `test_set_key_rejects_blank_and_multiline`.
  - `test_header_message_without_key`: the message is exactly `add a key for deepinfra in Settings → Models`.
  - `test_saved_key_replaces_cached_provider`:
    1. `get_provider("deepinfra", ...)` with saved key A.
    2. `set_key("deepinfra", "B")`.
    3. `get_provider` again returns a different object, whose stored key is B. Read it through the `OpenAICompatProvider` attribute that holds the key today (`_api_key`).
  - `test_deleted_provider_unknown_after_swap`:
    1. `get_provider("p")` is cached.
    2. The catalog is swapped to one without `p`.
    3. `get_provider("p")` raises `ProviderError("unknown provider: p")`.
  - `test_key_never_in_repr`: `repr(KeySource(...))` and `str(...)` contain no key value.

- [ ] **Step 2: Run them.** `scripts/test.sh tests/providers/test_keys.py`. Expected: FAIL.

- [ ] **Step 3: Implement**, then update every `RunManager(...)` construction in tests:
  - Find them with `grep -rn "RunManager(" backend/tests`.
  - Build `KeySource(catalog, tmp_path/"keys", tmp_path/".env", environ=<the old env mapping>)`.

- [ ] **Step 4: Run them again.** The file, then the full suite. Expected: PASS.

- [ ] **Step 5: Commit.** `feat(keys): one key resolver, saved keys first, then .env`

### Task 4: The Operator side uses the local rule and the KeySource

**Files:**
- Modify: `backend/app/operator/proxy/credentials.py`. Delete `EnvKeySource`. `CredentialSource` stays the protocol, and `KeySource` satisfies it.
- Modify: `backend/app/main.py`. `ProxyServer(app.state.proxy_grants, app.state.keys)`.
- Modify: `backend/app/operator/agents/opencode.py`, lines 109-150, and its constructor. It takes `keys: KeySource`. Find where `OpenCodeAgent(` is built with `grep -rn "OpenCodeAgent(" backend/app`, and pass `app.state.keys` there.
- Modify: `backend/app/api/operator.py` (`operator_models`).
- Test: `backend/tests/operator/test_proxy_credentials.py` (rewrite against `KeySource`), `backend/tests/operator/test_agents.py`, `backend/tests/api/` (wherever `operator/models` is tested; find it with `grep -rn "operator/models" backend/tests`).

**Interfaces:**
- **Consumes:** Task 3's `KeySource.header`, `.key` and `.state`, and Task 1's `ProviderConfig.local` and `Catalog.find`.
- **Changes in `OpenCodeAgent`:**
  - **Launch.**
    - `if cfg.local:` launches direct: no proxy, no cap. This replaces `if not cfg.api_key_env`.
    - Otherwise it calls `await self.keys.header(name)` before issuing a grant. The `ProviderKeyError` propagates with the "add a key" message.
    - `_price` uses `self.catalog.find(name, model_id)` and `.priced`.
    - The `Grant` gains `cache_write_per_m` and `cache_read_per_m`, from the model or `None`. Task 5 makes the proxy use them; in this task they are only carried.
  - **`_base_env`.** It drops every `api_key_env` named in the catalog, the same as today.
- **Changes in `operator_models`.** It lists a model when `prov.kind != "fake"` and the provider is local or `keys.state(name) in ("saved", "env")`.

- [ ] **Step 1: Write the failing tests:**
  - `test_tab_added_cloud_provider_is_proxied`, in `test_agents.py`:
    - The catalog has `put_provider("acme","openai_compat","https://api.acme.example/v1","shared")` with no `api_key_env`, and model `m` with input 1 and output 2. A key is saved with `set_key("acme","k")`. The cap is 5.
    - The launch issues a grant with `provider == "acme"` and `cap_usd == 5`.
    - The OpenCode config's `baseURL` is the proxy's `/p/acme`. The server env and config contain no `"k"`.
  - `test_cloud_provider_without_key_refused`: the same catalog without a saved key. The launch raises `ProviderKeyError("add a key for acme in Settings → Models")`, and no grant remains.
  - `test_lan_provider_is_direct`: provider `box` at `http://box.lan/v1`. The launch issues no grant, and the config's `baseURL` is the box address.
  - `test_operator_models_lists_saved_key_provider`: `acme` with a saved key appears as `acme/m`. Without the key it does not. A `.lan` provider appears without any key.
  - In `test_proxy_credentials.py`, port the existing `EnvKeySource` cases to `KeySource`: the anthropic header, the bearer header, an unknown provider, and a missing key with the new message.

- [ ] **Step 2: Run them.** `scripts/test.sh tests/operator/test_agents.py tests/operator/test_proxy_credentials.py`. Expected: FAIL.

- [ ] **Step 3: Implement.** Then run `grep -rn "EnvKeySource\|set .* in .env" backend/app` and update any message or test still naming the old source. The `"set X in .env"` message is replaced by the "add a key" message everywhere, and the tests asserting it change with it.

- [ ] **Step 4: Run them again.** The touched files, then the full suite. Expected: PASS.

- [ ] **Step 5: Commit.** `feat(operator): a provider added in Settings is proxied and capped; local means a local address`

### Task 5: Cache token counts and cache pricing, in runs and in the proxy

**Files:**
- Modify: `backend/app/providers/base.py` (`Usage`)
- Modify: `backend/app/providers/anthropic_provider.py` (around line 87)
- Modify: `backend/app/providers/openai_compat.py` (around line 90)
- Modify: `backend/app/engine/runner.py`: `NodeContext.usage`, plus every caller (`grep -rn "\.usage(" backend/app`; today only `llm_call.py:91`)
- Modify: `backend/app/nodes/builtin/llm_call.py`
- Modify: `backend/app/operator/proxy/usage.py`, `backend/app/operator/proxy/grants.py`, `backend/app/operator/proxy/server.py` (the cost call, around line 253)
- Modify: `docs/guide/operator.md`: in the cap section, the sentence on cached input
- Test: `backend/tests/providers/` (the existing anthropic and openai stream tests), `backend/tests/engine/` (the usage cost test), `backend/tests/operator/test_proxy_usage.py`, `backend/tests/operator/test_proxy_server.py`

**Interfaces:**
- **`Usage`** in `base.py`: `input_tokens: int = 0`, `output_tokens: int = 0`, `cache_write_tokens: int = 0`, `cache_read_tokens: int = 0`. `input_tokens` is always the uncached input.
- **The two providers:**
  - **Anthropic** fills `cache_write_tokens` from `cache_creation_input_tokens` and `cache_read_tokens` from `cache_read_input_tokens`, each `or 0`. `input_tokens` stays as is: Anthropic reports it uncached already.
  - **OpenAI-compatible:** `cached = usage.prompt_tokens_details.cached_tokens or 0`. Then `input_tokens = prompt_tokens - cached` and `cache_read_tokens = cached`.
- **`NodeContext.usage(usage: Usage, model: str, provider: str) -> None`.**
  - The cost is `catalog.cost(provider, model, usage)`.
  - The run store and the `usage` event keep `tokens_in` and `tokens_out`. `tokens_in` is the sum of input, cache write and cache read, so the totals people see do not drop.
  - `llm_call` passes its provider name.
- **Proxy:**
  - `usage.Usage` gains `cache_write_tokens` and `cache_read_tokens`, with the same rules per format.
  - For `anthropic`, it stops summing the cache counts into `input_tokens`.
  - For `chat`, it reads `prompt_tokens_details.cached_tokens`.
  - For `responses`, it reads `input_tokens_details.cached_tokens`.
  - `cost(usage, grant)` replaces `cost(usage, input_per_m, output_per_m)`. A `None` cache price on the grant falls back to `grant.input_per_m`.
  - The estimate path, used when usage is missing, is unchanged.
- **The guide sentence** becomes: "Cached input is counted at the model's cache prices; a model with no cache price set counts it at the full input price, so the count can run above the provider's bill."

- [ ] **Step 1: Write the failing tests:**
  - `test_anthropic_usage_has_cache_counts`: in the anthropic provider test, a fake final message with `cache_creation_input_tokens=7` and `cache_read_input_tokens=11` gives `Usage(cache_write_tokens=7, cache_read_tokens=11)`.
  - `test_openai_cached_tokens_split`: a stream usage chunk `{"prompt_tokens":100,"completion_tokens":5,"prompt_tokens_details":{"cached_tokens":60}}` gives `input_tokens == 40` and `cache_read_tokens == 60`.
  - `test_run_cost_uses_cache_price`, in the engine usage test: a model with input 2, output 10 and cache_read 0.2, with usage `input_tokens=0, cache_read_tokens=1_000_000`. The recorded cost is `0.2`, and the event's `tokens_in` is `1_000_000`.
  - `test_run_cost_matches_provider`: the same id under two providers at different prices. The cost follows the node's provider.
  - **In `test_proxy_usage.py`:**
    - `test_anthropic_cache_counts_split`: usage `{"input_tokens":10,"cache_creation_input_tokens":20,"cache_read_input_tokens":30,"output_tokens":5}` gives `(10, 5, 20, 30)` for input, output, write and read.
    - `test_chat_cached_tokens`.
    - `test_responses_cached_tokens`.
    - `test_cost_falls_back_to_input_price`.
  - `test_proxy_charges_cache_read_at_cache_price`, in `test_proxy_server.py`: a grant with input 2 and cache_read 0.2, and an upstream returning `cache_read_input_tokens: 1_000_000`. `grant.spent == 0.2`.

- [ ] **Step 2: Run them.** `scripts/test.sh tests/providers tests/engine tests/operator/test_proxy_usage.py tests/operator/test_proxy_server.py`. Expected: FAIL.

- [ ] **Step 3: Implement**, and update the guide sentence.

- [ ] **Step 4: Run them again.** The same command, then the full suite. Expected: PASS.

- [ ] **Step 5: Commit.** `feat(cost): count cached tokens and price them at the model's cache prices`

### Task 6: Settings Models API

**Files:**
- Create: `backend/app/api/settings_models.py` (router), registered in `main.py`'s router loop
- Modify: `backend/app/api/models.py`. The response is unchanged except that each model carries the two cache prices, and `fake` stays listed.
- Test: `backend/tests/api/test_settings_models.py`

**Interfaces:**
- **Consumes:** Task 2's `CatalogStore` methods and errors, and Task 3's `KeySource`.
- **Endpoints.** All are under `/api/settings/models` and depend on `require_owner`.
  - `GET ""` returns `{"providers": [...], "models": [...], "errors": {"shared": str|null, "local": str|null}}`.
    - **Provider fields:** `{name, kind, base_url, api_key_env, source, local, key}`, where `key` is a `KeyState`.
    - **Model fields:** `{provider, id, input_per_m, output_per_m, cache_write_per_m, cache_read_per_m, source, shadows_shared, priced}`.
    - `fake` providers and their models are left out.
  - `PUT /providers/{name}` takes the body `{kind, base_url, file}` and returns the `GET` payload.
  - `DELETE /providers/{name}` returns `{"removed_models": int, ...GET payload}`.
  - `PUT /models/{provider}/{model_id:path}` takes the body `{input_per_m, output_per_m, cache_write_per_m, cache_read_per_m, file}`. Every price may be null.
  - `DELETE /models/{provider}/{model_id:path}`.
  - `POST /move` takes the body `{provider, id: str|null, to}`. `id` null means move the provider.
  - `PUT /providers/{name}/key` takes the body `{key}` and returns the `GET` payload. The response never contains the key.
  - `DELETE /providers/{name}/key`.
  - `POST /reload`.
- **Error mapping:**
  - `DriftError` gives 409 with `{"detail": <its message>}`.
  - `CatalogEditError` and a `ValueError` from `set_key` give 422 with the message.
  - An unknown provider or model on delete gives 404.

- [ ] **Step 1: Write the failing tests**, with the app fixture, an owner client and a non-owner client as other API tests do (copy the pattern from `tests/api/` for codespaces):
  - `test_requires_owner`: each endpoint returns 403 (or the project's non-owner status) for a non-owner principal.
  - `test_get_lists_sources_and_key_states_without_key`:
    - Save a key `sk-secret-123` for a provider, then `GET`.
    - The provider's `key == "saved"`, and `"sk-secret-123"` appears nowhere in `resp.text`.
    - `fake` is absent.
  - `test_put_model_round_trip`: `PUT` a model with input 0.5 and output 1.5. The next `GET` shows it with `priced: true`, and `GET /api/models` shows it with the cache prices as null.
  - `test_drift_is_409`: edit the shared file on disk, then `PUT`. The response is 409 with detail `config/models.yaml changed on disk; reload Settings`. After `POST /reload`, the `PUT` works.
  - `test_validation_is_422`: a negative price.
  - `test_put_key_response_has_no_key` and `test_delete_key_falls_back_to_env`.
  - `test_errors_reported`: a broken local file gives `GET` with `errors.local` non-null and still returns 200.

- [ ] **Step 2: Run them.** `scripts/test.sh tests/api/test_settings_models.py`. Expected: FAIL.

- [ ] **Step 3: Implement.**

- [ ] **Step 4: Run them again.** The file, then the full suite. Expected: PASS.

- [ ] **Step 5: Commit.** `feat(api): Settings endpoints for providers, models, prices and keys`

### Task 7: Frontend models store, and the Settings window with the four dialogs as tabs

**Files:**
- Create: `frontend/src/store/models.ts`
- Create: `frontend/src/components/settings/SettingsWindow.tsx`
- Modify: `frontend/src/api/client.ts` and `frontend/src/types.ts`: the Task 6 endpoints and types
- Modify: `frontend/src/components/fields.tsx`. Replace the module-level `catalog` promise (lines 168-183) with `useModels`.
- Modify: `frontend/src/components/TelegramDialog.tsx`, `GitHubDialog.tsx`, `RoutineDialog.tsx`, `CodespacesDialog.tsx`. Each one's default export becomes a named export `TelegramPanel`, `GitHubPanel`, `RoutinePanel` or `CodespacesPanel` (`{ onClose: () => void }`). It renders the dialog's body without the `hid-dialog` overlay and frame. Fields, Save and token hiding are unchanged. Its Close button calls `onClose`, which closes Settings.
- Modify: `frontend/src/components/TopBar.tsx`. Remove the four buttons and their state. Add one `Settings` button, `aria-haspopup="dialog"`, that opens `SettingsWindow`.
- Modify: `frontend/src/theme.css` (settings window and tab styles)
- Test: `frontend/src/test/SettingsWindow.test.tsx` (create). Update `TelegramDialog.test.tsx`, `GitHubDialog.test.tsx`, `RoutineDialog.test.tsx` and `CodespacesDialog.test.tsx` to render the panels. Keep every assertion about behaviour.

**Interfaces:**
- **Produces, in `store/models.ts`:**
  - `useModels`, a zustand store with `{ data: SettingsModels | null, catalog: ModelsResponse | null, error: string | null, load(): Promise<void>, loadCatalog(): Promise<void>, apply(p: Promise<SettingsModels>): Promise<boolean> }`.
  - `apply` sets `data` on success and refreshes `catalog`. On failure it sets `error` to the response `detail` and returns false.
  - `catalog` is what `GET /api/models` returns. It is what `fields.tsx` reads, so an edit in Settings refreshes the node fields.
- **Produces, in `types.ts`:** `SettingsModels`, `SettingsProvider`, `SettingsModel`, `KeyState` and `ModelSource`, matching Task 6's payload. `ModelInfo` gains `cache_write_per_m` and `cache_read_per_m` (`number | null`).
- **Produces, in `SettingsWindow.tsx`:**
  - `SettingsWindow({ onClose, initialTab? }: { onClose: () => void; initialTab?: SettingsTab })`, where `SettingsTab = 'models' | 'telegram' | 'github' | 'routine' | 'codespaces'`.
  - The tab labels, in order, are `Models`, `Telegram`, `GitHub`, `Routine`, `Codespaces`.
  - The last tab is remembered in `localStorage` key `teamai.settings.tab`, with reads and writes in try/catch.
  - The `Models` tab renders `<ModelsTab />` from Task 8. Until Task 8 lands, render a placeholder `ModelsTab` stub exported from `components/settings/ModelsTab.tsx`, which Task 8 replaces.
  - The window is `role="dialog"`, `aria-modal="true"`, `aria-label="Settings"`, and Escape closes it.
  - At a phone width (the same media query `PhoneView` uses), the window is full screen and the tab row scrolls sideways.

- [ ] **Step 1: Write the failing tests:**
  - In `SettingsWindow.test.tsx`:
    - `opens on Models and lists five tabs in order`;
    - `remembers the last tab`: switch to `GitHub`, unmount, remount, and `GitHub` is selected;
    - `survives localStorage that throws`: stub `getItem` and `setItem` to throw, and it still renders `Models`;
    - `Escape closes`.
  - In the top bar test (find it with `grep -rln "Telegram" frontend/src/test`): `top bar has a Settings button and no Telegram/GitHub/Routine/Codespaces buttons`, and `Settings button opens the window`.
  - In each of the four dialog tests, change the render target to the panel. The existing assertions stay.
  - In a store test: `apply refreshes the catalog the fields read`. Mock `api.models` and the settings call, then call `apply`. `useModels.getState().catalog` holds the new model.

- [ ] **Step 2: Run them.** `scripts/test-web.sh src/test/SettingsWindow.test.tsx` and the four dialog tests. Expected: FAIL.

- [ ] **Step 3: Implement.**

- [ ] **Step 4: Run them again.** The touched tests, then `scripts/test-web.sh` (full), then `cd frontend && npx tsc -b`. Expected: PASS, and tsc is clean.

- [ ] **Step 5: Commit.** `feat(ui): a Settings window with tabs; the four top-bar dialogs move into it`

### Task 8: The Models tab

**Files:**
- Modify: `frontend/src/components/settings/ModelsTab.tsx` (replace the stub)
- Create: `frontend/src/components/settings/ProviderEditor.tsx`, `frontend/src/components/settings/PriceInput.tsx`
- Modify: `frontend/src/theme.css`
- Test: `frontend/src/test/ModelsTab.test.tsx`

**Interfaces:**
- **Consumes:** Task 7's `useModels` and the client methods. Task 1's local rule is mirrored on the client as `isLocalUrl(url: string): boolean` in `frontend/src/components/settings/hosts.ts`, with the same cases as `test_is_local_url`. It is used only to default the switch and to show the note. The server stays the authority.
- **Produces:**
  - **`PriceInput({ value, onCommit, label })`.** It commits on Enter and on blur. Empty commits `null`. It rejects `validity.badInput`, a negative or a non-finite value, showing `Enter a number of dollars per 1M tokens, 0 or more; leave it empty for none.` with `aria-invalid`. It sends nothing on a rejection. The same rule as the cap field, reused by Task 9.
  - **`ModelsTab`.** The layout is mockup #136:
    - **The top row:** a filter box, matching on the model id or provider name case-insensitively, and `+ Provider`.
    - **One collapsible group per provider, in catalog order.** The header shows:
      - the name and the address;
      - a key chip: `key saved here`, `key from .env`, `no key` or `no key needed`;
      - `N without price` when N is more than 0;
      - a `this machine only` badge when the source is `local`;
      - `Edit`.
    - **The models table:**
      - **Columns:** Model id, Input, Cache write, Cache read, Output, and actions.
      - **An unpriced row** shows `no price — a capped Start is refused` and `Add price`.
      - **Row actions:** `Edit` (the row becomes `PriceInput`s with `Save`), `✕` (delete, no confirm), and a `this machine only` switch, which calls move.
      - `+ Model` adds an empty row with an id input.
    - **The footer note:** `USD per 1M tokens. A running Operator keeps its prices until its next Start.`
    - **A shadowing row** shows `replaces the shared entry`.
    - **Shared file errors:** when `errors.shared` is set, a red line `config/models.yaml: <error>`, with a `Reload` button. The same for local.
    - **An API error from `apply`** (409, 422) shows under the toolbar, with a `Reload` button when it is a drift message.
  - **`ProviderEditor`:**
    - **Fields:** Name (read-only once saved), Kind (`OpenAI-compatible` = `openai_compat`, `Anthropic` = `anthropic`), Address, API key (a password input; placeholder `key set (saved here) · paste to replace`, or `key set (from .env)`, or `paste the key`).
    - **`api_key_env`** shown read-only when present.
    - **A `this machine only` switch.** For a new provider it defaults to `isLocalUrl(address)`, recomputed as the address changes until the owner touches the switch.
    - **The public-repo note.** When the switch is off and `isLocalUrl(address)` is true, it shows `This file is committed to a public repo.`
    - **Remove key** shows only when the key state is `saved`.
    - **Delete provider** confirms with `window.confirm`, naming the model count: `Delete <name> and its N models?`.
    - **Save.** It PUTs the provider, then PUTs the key only when the key field is non-empty, then clears the key field.

- [ ] **Step 1: Write the failing tests**, in `ModelsTab.test.tsx`, mocking `api`:
  - `groups models by provider with key chips`.
  - `shows the no-price warning and Add price opens inputs`.
  - `saving prices sends the four prices with null for empty`: the `put model` call args.
  - `a mistyped price is refused`: `badInput` stubbed, as in `OperatorBody.test.tsx`, so no call is sent and the message shows.
  - `new provider at a .lan address defaults to this machine only`.
  - `shows the public-repo note for a private address in the shared file`.
  - `the key field is cleared after save and never prefilled`: after Save the input value is `''`, and no rendered text contains the typed key.
  - `delete provider confirms with the model count`.
  - `a drift error shows Reload`: the `apply` rejection detail is `config/models.yaml changed on disk; reload Settings`. Clicking `Reload` calls the reload API.
  - `filter matches provider name and model id`.
  - `fake provider is not shown`: the server already omits it, so assert the tab renders only what `data` holds.

- [ ] **Step 2: Run them.** `scripts/test-web.sh src/test/ModelsTab.test.tsx`. Expected: FAIL.

- [ ] **Step 3: Implement.**

- [ ] **Step 4: Run them again.** The file, the full web suite, and `npx tsc -b`. Expected: PASS.

- [ ] **Step 5: Commit.** `feat(ui): the Models tab: providers, keys, models and prices`

### Task 9: Model details on the Operator node and LLM nodes

**Files:**
- Create: `frontend/src/components/ModelDetails.tsx`
- Modify: `frontend/src/components/nodes/OperatorBody.tsx` (below the Model row)
- Modify: `frontend/src/components/fields.tsx`. `ModelField` renders `ModelDetails` under the select.
- Test: `frontend/src/test/ModelDetails.test.tsx`, `frontend/src/test/OperatorBody.test.tsx`, `frontend/src/test/SchemaForm.test.tsx`

**Interfaces:**
- **Consumes:** Task 7's `useModels` (`data`, `apply`, `load`), Task 8's `PriceInput`, and Task 7's `SettingsWindow` with `initialTab='models'`.
- **Produces:**
  - **`ModelDetails({ provider, model, locked }: { provider: string; model: string; locked: boolean })`.**
    - It renders nothing when the provider or model is unknown to `useModels.data`. On mount it calls `load()` if `data` is null.
    - **A priced model** shows a card: the provider and its key state in words, the four prices (`—` for null), and `Edit`. `Edit` is hidden when `locked`.
    - **An unpriced model** shows the warning box with the text `No price for this model. With a cap set, Start is refused until it has one.` and four `PriceInput`s. The inputs are disabled when `locked`.
    - `Save price` PUTs the model to its current source file.
    - **`open in Settings`** opens `SettingsWindow` on Models.
  - **On `OperatorBody`.** For OpenCode, split `model` at the first `/` into provider and id. Pass `locked = running`, as used by the cap field.
  - **On `ModelField`.** Pass `provider = props.provider` and `model = value`. `locked = isLive(useRun.getState().status)`, the same `isLive` that `TopBar` uses.

- [ ] **Step 1: Write the failing tests:**
  - `ModelDetails.test.tsx`:
    - `priced model shows four prices and Edit`;
    - `unpriced model shows the warning and price inputs`, with the exact text;
    - `locked hides Edit and disables inputs`;
    - `Save price puts the model to its source file`: a model with `source: 'local'` gives `file: 'local'` in the call;
    - `unknown model renders nothing`.
  - `OperatorBody.test.tsx`: `OpenCode model shows its details below the field`, and `details are locked while running`.
  - `SchemaForm.test.tsx`: `LLM model field shows the model details`.

- [ ] **Step 2: Run them.** The three files with `scripts/test-web.sh`. Expected: FAIL.

- [ ] **Step 3: Implement.**

- [ ] **Step 4: Run them again.** The three files, the full web suite, and `npx tsc -b`. Expected: PASS.

- [ ] **Step 5: Commit.** `feat(ui): model details and the no-price warning on the Operator and LLM nodes`

### Task 10: Guide and follow-ups

**Files:**
- Modify: `docs/guide/operator.md`.
  - The OpenCode section's "The key" bullet: a key is pasted in Settings → Models, or set in `.env`; a saved key wins.
  - The "Suggestions" bullet: models with a key or a local provider.
  - The no-price bullet: add the price in Settings → Models, on the node itself, or clear the cap.
  - The local-provider line: the new local rule.
- Create or modify: the guide page that lists top-bar actions. Find it with `grep -rln "Codespaces\b.*button\|top bar" docs/guide`. Telegram, GitHub, Routine and Codespaces are now tabs in Settings.
- Create: `docs/guide/settings.md`, a short page.
  - **The Models tab:** what each chip means, the two files and the `this machine only` switch, the public-repo note, where saved keys live (`~/.config/harness/provider-keys/`, owner-only), and that comments in `config/models.yaml` are not kept after a save.
  - **The drift message** and Reload.
- Modify: `docs/superpowers/followups.md`.
  - Add, under a "Settings" heading: an installer that creates `config/models.yaml` only when missing; keeping YAML comments (a round-trip writer); and LLM nodes hiding unpriced models, which belongs to the piece 3 budget.
  - Update the CLAUDE.md "Current work" line to: `Settings window and Models tab (PR pending); next: piece 2, prices for other paid services (config/external-resources.yaml), then piece 3, one budget per workflow.`
- Test: none (docs). Grep the guide for stale `set .* in .env` key advice: `grep -rn "in .env" docs/guide`. Each remaining hit must still be true.

- [ ] **Step 1: Write the docs** as above, in the guide's style: plain sentences, bold lead-ins on bullets.
- [ ] **Step 2: Check.** Run `grep -rn "Telegram\|GitHub\|Routine\|Codespaces" docs/guide | grep -i "button\|top bar"`. Every hit describes the Settings tabs.
- [ ] **Step 3: Commit.** `docs: the Settings window and Models tab`
