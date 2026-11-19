# Local services

Date: 2026-11-19. Status: design, from the owner's answers in conversation. Builds on the node
tests branch (`feat/node-tests`): sites, draft tests, the test approval rule.

## Why

The owner runs things on this machine that nodes should use: Redis, Qdrant, ComfyUI, Postgres,
and apps such as Kitchen Manager and Janet that could act as services. Later some may live on
the home network.

Today a node reaches them by hard-coding an address in its code and asking for `host_ports`
(this machine's ports) or `lan` (the whole home network). That has three costs:

- The Operator learns a local service exists only by reading an old node.
- The address is copied into every node; moving a service means editing every node.
- `host_ports` and `lan` are broad: they open the whole internet too, and `lan` the whole home
  network, where the node needed one port.

## What the owner decided

- Local services are catalog entries, like paid services. All current ones run on this machine;
  home-network ones are allowed too.
- **A local service behaves like a service.** A node calls it; a test judges the node's output.
  Calling a local service is not in itself something the owner approves.
- **Tests may change data, but only where the owner says.** The owner sets that up with fields;
  "as long as I have the fields to set it I'm happy to set it, and if the required fields are not
  set it does not work."
- The Operator skill gets a line telling the Operator to ask its owner what the local services
  offer.

## Goals

- The owner adds a local service once, in Settings → Services, and every node uses it by id.
- A node that uses a local service reaches exactly that address and port: nothing else on the
  machine, nothing else on the home network, and no internet unless it has it for other reasons.
- Tests use the test setting and test key of a local service, never the ones real runs use.
- A test whose local services are set up for tests runs without waiting for the owner.
- The Operator sees what local services exist and what the owner wrote about them.

## Non-goals

- Finding services on the machine or network automatically.
- Looking inside connections. The app opens or closes the network to an address; what the code
  does once connected is limited only by the credentials the service itself enforces (a Redis
  ACL user, a Postgres role, a Qdrant key).
- Creating those users or keys for the owner.
- Replacing `lan` and `host_ports`. They stay as they are for nodes that ask for them directly.

## Anti-goals (failure even if it works)

- A node or test reaches any address or port it did not get through a listed local service,
  unless the owner approved that exact grant (`host_ports`, `lan`) after seeing it named.
- A test is handed a local service's run setting or run key without the owner seeing it named.
- A test runs against a service whose required test fields are missing.
- A local address, setting or key ends up in the repo (it is public).
- The Operator invents a local service or an address.

## The entry

A local service has:

| Field | Required | Meaning |
|---|---|---|
| id, title | yes | as for other services |
| address | yes | `host:port`. Host is an IP literal or `localhost`. Loopback means this machine; a private or link-local address means the home network. A public address is refused (that is what sites are for). |
| note | no | Free text from the owner: what it offers, what it holds. Shown to the Operator. |
| settings | no | Non-secret name → value pairs handed to the node for real runs (for example `db: 0`, `user: teamai`). |
| key | no | Secret name (in the secret store) handed to the node for real runs, when the service needs auth. |
| test settings | no | The same, for tests (for example `db: 5`, `database: teamai_test`). |
| test key | see below | Secret name handed to tests instead of the key. |
| tests | yes, default `key` | `key`: a test needs the test key set, or it is refused. `open`: the owner states there is nothing to protect (ComfyUI); tests run with the test settings and no key. |

Local services have no price, sites, provider or GPU. They live only in the local services
file, never the shared one (the shared one is in the repo).

Only the owner creates or changes local services, in Settings → Services. A node proposal may
list existing local service ids in its `services`; it cannot define a local service.

## Running a node that uses one

- A node lists local service ids in `services`, as it lists paid ones.
- At run time the app opens exactly each listed service's host and port for that run, and hands
  the node, per service: the address to connect to, its settings, and its key's value if it has
  one. The node never needs the real address in its code.
- If the node has no other network, it gets no internet and no DNS: only those addresses.
  If it also has sites, it gets those sites and those addresses. If it has `network` (an
  approved node), it gets that and those addresses.
- A missing key for a service that has a `key` field fails the run with "add a key for <id> in
  Settings → Services", as paid services do now.
- Keys are masked in logs as other keys are.

## Testing a node that uses one

- A test is handed the test settings and the test key, never the run ones.
- With `tests: key` and no test key set, the test is refused before it runs:
  "<id> has no test key: add one in Settings → Services, or mark it open".
- *(My call.)* Required test fields, checked when the entry is saved and again before a test:
  every run setting has a test setting of the same name (so a test never falls back to the
  run's `db: 0`), and the test key is a different secret from the key. An entry that breaks
  either is saved, but tests refuse it and the page names what is missing.
- *(My call.)* The paths `lan`, `host_ports` and `secrets` stay, and stay owner-approved. When a
  draft test asks for a port or an address that is a local service's, or names a local
  service's key in `secrets`, its approval page says so in plain words ("port 6379 is Redis;
  this test reaches it directly, without its test settings").
- Approval: a test's local services add nothing to the approval rule when each is `open` or
  has its test key set. The test key is one the owner made to be limited, so setting it is the
  owner's yes. Everything else in the rule stays (declared secrets, paid services, keyed
  non-local services, RunPod, a draft asking for `lan` or `host_ports`).

## Editing an entry

*(My call.)* Nodes follow the entry live: a run reads the address, settings and keys from the
catalog as it is now, not as it was when the node was approved. Only the owner edits entries,
so an edit is the owner's own decision; that is what makes "move a service, edit one entry"
work. A node that lists an id with no entry fails with "<id> is not a local service: add it in
Settings → Services".

## What the Operator sees

- The catalog the Operator reads lists each local service: id, title, whether it is on this
  machine or the home network, the note, the names (not values) of its settings and test
  settings, and whether tests can use it now (open, or test key set) or not.
- It never sees addresses' secrets or key values. Whether it sees the address itself is the
  builder's call; the node does not need it.
- Operator skill line (owner's): when a local service's note does not say what it offers or
  holds, ask the owner before building on it.

## Settings → Services

The owner adds, edits and removes local services there, with every field above. The page shows,
per local service, whether tests can use it, and names a missing test key.

## Left to the builder

- How the run gets exactly those addresses. The requirement is above; one approach that also
  works for home-network addresses and with sites-only runs is a relay like the sites proxy: the
  node connects to a loopback port inside its sandbox, and the backend forwards that connection to
  the real address. A firewall rule on the existing network path is another.
- The exact shape in which the node receives a service's address, settings and key.
- File format of the entry in the local services file.
- How a library version's approval page shows the local services it uses.
