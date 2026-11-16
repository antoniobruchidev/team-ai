# OpenCode Key Proxy Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An OpenCode Operator never holds a real provider key. Its provider points at a proxy in
the backend that checks a per-Start token, pins the model, counts spend against a per-workflow cap,
and attaches the real credential.

**Architecture:**
- **The listener.** At boot the backend starts a second HTTP listener bound to `127.0.0.1` on its
  own port, a small Starlette app run by a second `uvicorn.Server` in the same event loop.
- **Grants.** Each OpenCode Start registers a *grant* with a random token: slug, provider, model,
  prices, cap, and spend so far. OpenCode's config gets the proxy's URL as the provider's base URL,
  and the token as its API key.
- **The proxy itself.** It allowlists the endpoints it can price, checks the grant, swaps in the real
  credential from a pluggable *credential source*, streams the answer back unchanged, and adds the
  usage it reads to the grant's spend.

**Tech Stack:** Python 3.13, Starlette, uvicorn, and httpx (all installed already), pytest with
`httpx.MockTransport`, React + Vitest, bash.

**Spec:** `docs/superpowers/specs/2026-11-16-codex-operator-design.md`, section "Part 3: the key
proxy for OpenCode".

**Branch:** `feat/opencode-key-proxy`, from `main` after Part 2 is merged. Worktree
`/media/dev/team-ai-codex`.

## Global Constraints

- Tests run only through `scripts/test.sh` / `scripts/test-web.sh`.
- Commit after every task with the message the task gives, ending with
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- The repo is public, and nothing secret goes in a commit. No paid call in any test.
- **Key and token handling:**
  - The real key never reaches the OpenCode server process: not its environment, its config, its
    argv or its files.
  - Neither the key nor the token is ever logged, echoed in an error body, or returned.
- **The listener:** binds `127.0.0.1` only, `operator_proxy_port: int = 0` (0: any free port, chosen
  at boot). A connection from any other address is refused before the token is read.
  *(Ruling on the spec's "builder's call": a dedicated loopback listener, not a route on the main
  app, because the main app may sit behind a local reverse proxy for the phone, where every
  client looks like loopback.)*
- **Paths:** `http://127.0.0.1:<port>/p/<provider>/<rest>` is forwarded to
  `<upstream base>/<rest>`. The upstream base is:
  - the provider's `base_url` in `config/models.yaml`;
  - `https://api.anthropic.com/v1` for `kind: anthropic` without one.
- **Allowlist,** where `<rest>` is relative to the upstream base:
  - `anthropic`: `POST messages`, `GET models`;
  - `openai_compat`: `POST chat/completions`, `POST responses`, `GET models`;
  - anything else: 403 `not allowed through the Operator proxy`.
- **Checks,** in order, each a 403 with a JSON body `{"error": {"type": "harness_proxy", "message": <text>}}`:
  1. unknown token: `unknown or expired Operator token`;
  2. provider not the grant's: `this Operator may only use provider <p>`;
  3. model not the grant's: `this Operator may only use model <m>`;
  4. cap reached: `spending cap of $<cap with 2 decimals> for this Start reached: Stop and Start again to reset.`
  - 403, never 429, so OpenCode does not retry.
- **The credential header:** `x-api-key: <key>` for `anthropic`, `Authorization: Bearer <key>` for
  `openai_compat`. The incoming `Authorization` and `x-api-key` headers are dropped.
- **The cap setting:**
  - `workflow_settings.operator_cap_usd REAL` defaults to `5.0`; NULL means no cap.
  - The API field is `cap_usd: float | None`, must be ≥ 0, and defaults to 5.0.
  - The UI label is `Cap per Start ($)`, and the field shows only for OpenCode.
- **A model with no price,** with a cap set: `input_per_m` and `output_per_m` both 0, or the model
  not in the catalog. Start refuses (409) with
  `add a price for this model in config/models.yaml, or clear the cap.`
- **A provider without `api_key_env`** (`local`) is not proxied: OpenCode reaches it directly, as
  today, with no cap.
- **Usage with no numbers** in a response: charge `ceil(len(request body bytes) / 4)` input tokens
  plus the request's `max_tokens` (or `max_output_tokens`) output tokens. If neither field is in
  the request, mark the grant blocked, and every later request gets the cap message. It fails
  closed.

## Review Focus

1. **The client disconnects mid-stream** (the owner Stops while a reply streams). The upstream
   response is closed, and the usage seen so far is still added. Pinned in Task 2
   (`test_client_disconnect_mid_stream_closes_upstream`).
2. **A Stop while a request is in flight,** after which the token is used again by a new request.
   It gets "unknown or expired". Pinned in Task 2 (`test_revoked_token_refused`).
3. **An upstream error** (401 from a bad key, 500, a timeout). It is passed through with its status
   and body, the key is not echoed, and nothing is counted. Pinned in Task 2
   (`test_upstream_error_passes_through_uncounted`).
4. **Two OpenCode workflows at once.** Each grant counts only its own spend. Pinned in Task 2
   (`test_grants_count_separately`).
5. **Responses API streaming,** where usage arrives only in `response.completed`. It must be
   counted. Pinned in Task 1 (`test_responses_stream_usage`).

---

### Task 1: Credential source and usage parsing

**Files:**
- Create:
  - `backend/app/operator/proxy/__init__.py`
  - `backend/app/operator/proxy/credentials.py`
  - `backend/app/operator/proxy/usage.py`
- Test:
  - `backend/tests/operator/test_proxy_credentials.py`
  - `backend/tests/operator/test_proxy_usage.py`
- Fixtures: `backend/tests/operator/fixtures/proxy/` holds one non-streamed body and one SSE stream
  for each of Anthropic messages, OpenAI chat completions, and OpenAI responses. Write them by hand
  from each provider's documented format, with usage numbers chosen by the test. They are not
  recordings, since that would need a paid call.

**Interfaces:**
- Produces:
  - `class CredentialSource(Protocol): async def header(self, provider: str) -> tuple[str, str]`:
    the header name and value.
  - `class EnvKeySource(CredentialSource)`:
    - `__init__(self, catalog: Catalog, env_file: Path)`;
    - it reads `.env` fresh on each `header` call, by the provider's `api_key_env`;
    - a missing or blank key raises `ProviderKeyError("set <NAME> in .env")`, reusing the class in
      `opencode_config.py`.
  - `@dataclass Usage: input_tokens: int; output_tokens: int`
  - `usage_from_body(kind: str, path: str, body: bytes) -> Usage | None`, for a non-streamed JSON
    response.
  - `class StreamUsage`, created with `(kind: str, path: str)`:
    - `feed(chunk: bytes) -> bytes`: returns the bytes to pass on to the client;
    - `result() -> Usage | None`.
    - It parses SSE across chunk boundaries and reads usage from:
      - Anthropic: `message_start.message.usage.input_tokens` (plus `cache_creation_input_tokens` and
        `cache_read_input_tokens`, counted as input), and the last `message_delta.usage.output_tokens`;
      - chat completions: a chunk whose `usage` is set;
      - responses: `response.completed` → `response.usage`.
    - With `strip_usage_chunk=True` (chat completions only), the usage-only chunk (empty `choices`
      with `usage` set) is dropped from the output.
  - `cost(usage: Usage, input_per_m: float, output_per_m: float) -> float`

- [ ] **Step 1: Write the failing tests:**
  - **The source:**
    - each header form;
    - the missing-key text;
    - a key changed in `.env` between two calls is read fresh.
  - **Usage:**
    - each fixture, non-streamed and streamed;
    - the stream fed in 7-byte pieces gives the same result;
    - a stripped usage chunk never appears in `feed`'s output, and every other byte does;
    - `test_responses_stream_usage`;
    - a body with no usage returns None.
- [ ] **Step 2: Run them.** Expected: FAIL (modules missing).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(proxy): credential source and usage parsing for the Operator key proxy`

### Task 2: Grants and the proxy listener

**Files:**
- Create:
  - `backend/app/operator/proxy/grants.py`
  - `backend/app/operator/proxy/server.py`
- Modify:
  - `backend/app/main.py`: start the listener in `lifespan`, keep it at `app.state.proxy`, stop it
    on shutdown
  - `backend/app/config.py` (`operator_proxy_port`)
- Test: `backend/tests/operator/test_proxy_server.py`

**Interfaces:**
- Consumes: Task 1.
- Produces:
  - `@dataclass Grant`, with fields `slug`, `provider`, `kind`, `upstream`, `model`, `input_per_m`,
    `output_per_m`, `cap_usd: float | None`, `spent: float = 0.0`, `blocked: bool = False`.
  - `class Grants`:
    - `issue(grant: Grant) -> str`: the token, from `secrets.token_urlsafe(32)`;
    - `revoke(token: str) -> None`: idempotent;
    - `get(token: str) -> Grant | None`.
  - `class ProxyServer`:
    - `__init__(self, grants: Grants, source: CredentialSource, transport: httpx.AsyncBaseTransport | None = None)`;
    - `async start(port: int) -> None`;
    - `url: str`, which is `http://127.0.0.1:<bound port>`;
    - `async stop()`;
    - `app`: the Starlette app, for tests.
  - Behaviour per request:
    1. Loopback check.
    2. Allowlist check.
    3. The token: read from `x-api-key` for `anthropic`, from `Authorization: Bearer` for
       `openai_compat`. The Global Constraints checks follow.
    4. For chat completions with `"stream": true` and no `stream_options.include_usage`: add it and
       strip the usage chunk on the way back.
    5. Forward with the credential header, streaming both ways.
    6. Add `cost(...)` to `grant.spent` once the response ends, also on client disconnect.
    7. Log the slug, path, status and cost only.
  - `app.state.proxy` is a `(Grants, ProxyServer)` pair, exposed as `app.state.proxy_grants` and
    `app.state.proxy_server`.

- [ ] **Step 1: Write the failing tests.** Use `ProxyServer(...).app` through `httpx.ASGITransport`
  with a client address set, and a `MockTransport` upstream that records each request:
  - `test_non_loopback_client_refused_before_token_check`: the upstream gets no request, and the
    body names no token.
  - `test_unlisted_endpoint_refused`: `POST embeddings` → 403 with the allowlist text.
  - `test_unknown_token_refused`, `test_revoked_token_refused`.
  - `test_wrong_provider_refused`, `test_wrong_model_refused`.
  - `test_real_key_reaches_upstream_and_token_never_does`: the upstream sees `x-api-key: <real>` and
    no token anywhere in its headers or body.
  - `test_stream_passes_through_and_counts`: Anthropic SSE fixture; the client receives the same
    bytes, and `grant.spent` equals the fixture's cost.
  - `test_chat_stream_usage_injected_and_stripped`: the upstream body has
    `stream_options.include_usage: true`, and the client's bytes have no usage chunk.
  - `test_cap_reached_refuses_next_request`: cap 0.01 with a fixture costing 0.02; the first
    request is answered and the second gets the cap text with `$0.01`.
  - `test_missing_usage_charges_estimate`, `test_missing_usage_and_max_tokens_blocks`.
  - `test_upstream_error_passes_through_uncounted`: 401 with a body containing the real key's last
    four characters must not reach the client unchanged. Pass through only the status and a body
    with any occurrence of the key replaced by `***`.
  - `test_client_disconnect_mid_stream_closes_upstream`.
  - `test_grants_count_separately`.
  - `test_no_secret_in_logs`: with `caplog` at DEBUG, neither the key nor the token appears.
  - `test_listener_binds_loopback`: after `start(0)`, the bound address is `127.0.0.1`.
- [ ] **Step 2: Run them.** Expected: FAIL (modules missing).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the backend suite.** Expected: all pass, and the app boots in the existing API
  tests with the listener up.
- [ ] **Step 5: Commit** `feat(proxy): loopback key proxy with per-Start grants, model pin, allowlist and spend cap`

### Task 3: The cap setting, and the OpenCode adapter through the proxy

**Files:**
- Modify:
  - `backend/app/store/runs.py`: the `operator_cap_usd` column, migrated like `operator_model`; it
    is returned by `get_workflow_settings`, and `set_operator_agent` gains `cap_usd`
  - `backend/app/api/operator.py`: `AgentRequest.cap_usd: float | None = Field(5.0, ge=0)`, and the
    status payload gains `cap_usd`
  - `backend/app/operator/agents/base.py`: `LaunchContext.cap_usd: float | None = None` and
    `LaunchContext.proxy: Any = None`, which carries `(Grants, ProxyServer)`
  - `backend/app/operator/service.py`: fill both fields from the workflow settings and
    `app.state`; pass the proxy into the service at construction in `main.py`
  - `backend/app/operator/agents/opencode_config.py`
  - `backend/app/operator/agents/opencode.py`
- Test:
  - `backend/tests/store/test_operator_settings.py`
  - `backend/tests/operator/test_opencode_config.py`
  - `backend/tests/api/test_operator_opencode_api.py`

**Interfaces:**
- Consumes: Task 2's `Grants` and `ProxyServer.url`.
- Produces:
  - `opencode_config.config(...)` gains `proxy_url: str | None` and `proxy_token: str | None`.
    - When both are set, the chosen provider's entry gets `settings.baseURL = <proxy_url>/p/<provider>`
      (plus `/v1` when it is the default Anthropic base, matching the upstream base) and
      `settings.apiKey = <proxy_token>`. Its `env` list is empty.
    - Built-in providers (`openai`, `anthropic`, `openrouter`) get an entry too. Today they have
      none, so this is new.
    - **To verify at the first live check:** that OpenCode 2.3.0 honours `settings.apiKey` for a
      built-in provider. If it does not, the token goes in the server's environment under the
      provider's `api_key_env` name instead, and the setup script keeps that name in `env_keep`.
      The real key still never reaches the server.
  - In `OpenCodeAgent.launch`, for a provider with an `api_key_env`:
    1. Check the price first. With a cap set and no price, it raises
       `ProviderKeyError(<no-price text>)`, which maps to 409.
    2. Check the key exists through `EnvKeySource.header`, so Start still refuses with
       "set X in .env" when it is missing.
    3. Issue a grant.
    4. Pass the proxy URL and token into the config. The real key is never added to `server_env` or
       `server_names`.
  - `close` and a failed launch revoke the grant.
  - `provider_key` goes, along with its callers.

- [ ] **Step 1: Write the failing tests:**
  - `test_cap_column_defaults_to_5_and_accepts_null`.
  - `test_put_agent_rejects_negative_cap`: 422.
  - `test_config_points_provider_at_proxy`, for `openai/gpt-5.4-mini` and `deepinfra/<model>`:
    `baseURL` and `apiKey` are set, and no `env` names a key.
  - `test_opencode_server_env_has_no_provider_key`: the fake OpenCode logs its environment names
    and the config. Neither contains the `.env` key value, and the config's `apiKey` equals a live
    grant's token.
  - `test_start_refuses_unpriced_model_with_cap`: the model has 0 prices, so 409 with the no-price
    text. With `cap_usd` null, it starts.
  - `test_stop_revokes_the_grant`: after Stop, `grants.get(token)` is None.
  - `test_local_provider_not_proxied`: `local/x` gets no grant and no `apiKey`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the backend suite.** Expected: all pass. Replace any existing OpenCode test that
  asserted the key in the server's environment with its inverse.
- [ ] **Step 5: Commit** `feat(operator): OpenCode reaches its provider through the key proxy, with a per-workflow cap`

### Task 4: Setup script drops the key names from `env_keep`

**Files:**
- Modify: `scripts/setup-operator-user.sh`
- Test: `backend/tests/operator/test_setup_script.py`

- [ ] **Step 1: Write the failing test** `test_env_keep_has_no_provider_keys`: the `--print-sudoers
  --opencode X` output's `env_keep` line is exactly
  `"OPENCODE_PASSWORD OPENCODE_CONFIG_CONTENT XDG_CONFIG_HOME XDG_DATA_HOME XDG_STATE_HOME XDG_CACHE_HOME"`.
  It names no `api_key_env` from `config/models.yaml`.
- [ ] **Step 2: Run it.** Expected: FAIL.
- [ ] **Step 3: Implement.** Remove the `keys` sed and the header comment about provider keys.
  - **If Task 3's live check found `apiKey` ignored:** keep the names, and turn this task's test
    into the inverse.
  - **Either way:** the token is not a secret worth more than its grant.
- [ ] **Step 4: Run the setup-script tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(setup): OpenCode no longer keeps provider keys through sudo`

### Task 5: The cap field in the Operator node

**Files:**
- Modify:
  - `frontend/src/types.ts` (status `cap_usd: number | null`)
  - `frontend/src/api/client.ts` (`setOperatorAgent` sends `cap_usd`)
  - `frontend/src/store/operator.ts` (`setAgent(slug, agent, model, capUsd)`, and `KEY_NOTE`
    replaced)
  - `frontend/src/components/nodes/OperatorBody.tsx`
- Test: the Operator node's test file

**Interfaces:**
- Produces:
  - **The field:** a number input labelled `Cap per Start ($)`, shown only when the agent is
    OpenCode. It is disabled while running, `min=0`, `step=0.5`, and empty means null. It saves on
    Enter and on blur, like Model.
  - **The note:** `KEY_NOTE` becomes
    `This Operator can spend up to its cap per Start through the harness. Set a spending cap at the provider too.`
    It shows when the agent is OpenCode.
  - **Passing the cap through:** every `setAgent` call passes the current cap, so changing the agent
    or the model keeps it.

- [ ] **Step 1: Write the failing tests:**
  - the field shows for OpenCode and not for Claude Code or Codex;
  - typing `2.5` + Enter calls `setOperatorAgent(slug, 'opencode', model, 2.5)`;
  - clearing it sends `null`;
  - it is disabled while running;
  - the new note text shows.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `scripts/test-web.sh`.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(ui): per-Start spending cap for an OpenCode Operator`

### Task 6: Guide and follow-ups

**Files:**
- Modify:
  - `docs/guide/operator.md`
  - `docs/superpowers/followups.md`

- [ ] **Step 1: Guide.** Rewrite the OpenCode key paragraph:
  - The Operator never holds the key. It holds a token for one Start, one model, and up to its cap.
  - While it runs it can still spend through that token, up to the cap. Keep a cap at the provider
    too.
  - Explain the cap field, the no-price refusal, and the allowlist (no embeddings, images or
    files).
  - Say how to re-run the setup script so it drops the provider keys from sudo.
- [ ] **Step 2: Follow-ups.**
  - Close the "credential proxy" entry.
  - Add "federated credential source", pointing at the spec's "Federation, next".
- [ ] **Step 3: Commit** `docs(operator): the key proxy and the per-Start cap`

### After the last task

File eyeball checks after the commit, with `checkout=/media/dev/team-ai-codex`, feature
`opencode-key-proxy`, path `/?workflow=example-loop`. They apply after merge, `npm run build`, a
backend restart and a setup-script re-run:
1. An OpenCode Operator with `openai/gpt-5.4-mini` starts and answers a wake through the proxy.
2. With `Cap per Start ($)` at `0.01`, a few turns end in the pane showing `spending cap of $0.01 for this Start reached`.
3. While it runs, `sudo -u harness-operator grep -l "<last 6 characters of the key>" /proc/*/environ`
   finds nothing. This is a probe the owner runs in a terminal; the key fragment is the owner's, and
   it never goes into the check's text.
4. The cap field shows for OpenCode only, and it is disabled while running.
