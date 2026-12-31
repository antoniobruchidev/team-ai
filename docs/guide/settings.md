# Settings

The `Settings` button at the right of the canvas top bar opens one window with six tabs: `Models`, `Services`, `Telegram`, `GitHub`, `Routine` and `Codespaces`. `Services` is described on the [Paid services](services.md) page. The last four hold what used to be separate top-bar buttons; their fields and behaviour are the same, except that the Codespaces tab no longer asks for a Claude token (see [Telegram](telegram.md), [Tickets](tickets.md) and [Codespaces](codespaces.md)). The window remembers the last tab you used, in this browser. On a phone it fills the screen and the tabs scroll sideways.

## The Models tab

The Models tab is where you manage the providers and models TeamAI can use, and what each costs. A model that makes images or video can also carry a price per image, per input image or per second; it is used by the media nodes and is not offered as a chat model (see [Paid services](services.md)). Changes apply at once, with no restart. A filter box and `+ Provider` sit on top; below them is one group per provider, with its models and their prices in USD per 1M tokens (input, cache write, cache read and output). An empty price means there is no such price.

Each provider's header shows its name and address, and these chips:

- **`key saved here`** means a key was pasted in the window. It is write-only: after Save the window only shows that a key is set. `Remove key` deletes it.
- **`key from .env`** means no key was pasted, but the provider's `api_key_env` is set in `.env`. A saved key wins over `.env`.
- **`no key`** means neither exists. The provider's models are not offered to an OpenCode Operator, and Start with one is refused with "add a key for <provider> in Settings → Models".
- **`no key needed`** means the provider is local (below).
- **`<n> without price`** counts the models with neither an input nor an output price. Such a row shows "no price — a capped Start is refused", with an `Add price` action.
- **`this machine only`** means the entry lives in the local file.

A provider has a name, a kind (`OpenAI-compatible` or `Anthropic`), an address (`http://` or `https://`) and a key. The name cannot change once saved; to rename, delete and add again. `Delete provider` asks first, and says how many models go with it. A model id is as the provider names it, without a `provider/` prefix (one typed with its own provider's prefix is saved without it).

### Local providers

A provider is **local** when its address host is `localhost`, a loopback address, a private address (10/8, 172.16/12, 192.168/16 or fc00::/7), or a name ending in `.local`, `.lan` or `.internal`. A local provider needs no key and is reached directly: an OpenCode Operator does not route it through the key proxy, and the spending cap does not apply to it. Any other provider needs a key and goes through the proxy.

### The two files

- **`config/models.yaml`** is committed to the repo. It is the shared list.
- **`config/local-models.yaml`** is not committed (it is in `.gitignore`). It holds the entries marked `this machine only`, and is created on the first save of one.

TeamAI reads both and shows one list. A provider is taken whole from the local file when it is there; a model in the local file replaces a shared one with the same provider and id. The `this machine only` switch on each provider and model chooses its file. A new provider defaults to on when it is local, otherwise off. Flipping the switch moves the entry. Moving a provider to local takes its models with it; moving a provider to shared leaves its local models local. Deleting a local entry that hid a shared one makes the shared one visible again.

**This repo is public.** Do not put a private address or host in `config/models.yaml`. A local provider saved to the shared file shows "This file is committed to a public repo."

Adding a provider or model whose name already exists is refused, so a new entry never overwrites one. Deleting a provider also deletes its saved key.

A comment in `config/models.yaml` or `config/local-models.yaml` is not kept when you save from the tab; the entries and their order are.

### Saved keys

Keys pasted in the window are stored in `~/.config/harness/provider-keys/`, one file per provider, readable by you only. They are never in either YAML file, the repo, a log, or anything the Operator's OS user can read, and the window cannot show one back.

### Edits made by hand

You can still edit the YAML files by hand while TeamAI runs. If a file changed on disk since TeamAI last read it, a save is refused with "config/models.yaml changed on disk; reload Settings" (or `config/local-models.yaml`), so your edit is never overwritten. Press `Reload` to read both files again. If a file does not parse, TeamAI still starts with what it could read, the tab shows the error with a `Reload` button, and saves to that file are refused until you fix it by hand.

### Model details on the nodes

On an Operator node, and on LLM nodes, choosing a known model shows its provider, where its key comes from and its prices, with an `Edit` link and `Save price` for editing them in place. A model with no price shows "No price for this model. With a cap set, Start is refused until it has one." This editing is allowed only while that node's Operator is stopped, or, for an LLM node, while no run of the workflow is live. Settings itself is always editable. A running OpenCode Operator keeps its prices until its next Start.

## The Devices tab

Lists the browsers and phones that reach TeamAI over the network, and gates them. A device that has not been allowed yet is listed first, with a name field and `Allow` and `Deny`; until you choose, it sees "Waiting for the owner". Allowed devices follow with their name and when they were last seen, marked `returned after silence` when they came back after ten minutes away, with `Rename` and `Forget`. `Forget` cuts a device off at once; it must be allowed again to return.

`Connect phone` shows a QR code and a link that pair a phone with no Allow step ("Works once, for 10 minutes."). `Rotate phone token` asks first, then shows the new token once and forgets every other remote device. This machine's own browser is never asked. See Security for what device approval does not cover.

Connect phone's link uses the address in `HARNESS_PUBLIC_URL` (in `.env`) when the page is open at `localhost`; without it, it asks for the address instead of drawing a QR code. See Phone access.

Device approval is on unless `.env` has `HARNESS_DEVICE_APPROVAL=false`. That setting exists for Codespaces previews (see Codespaces), where nobody is at the throwaway TeamAI to press Allow; leave it on everywhere else.
