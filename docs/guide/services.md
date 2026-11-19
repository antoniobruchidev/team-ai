# Paid services

Some nodes call a paid service: a GPU pod rented by the hour, a parsing API charged per page. TeamAI can count what such a node used and add it to the run's cost. This page explains how a service is defined, priced and keyed. How a node declares and reports a service is on the [Node library](node-library.md) page.

## What a service is

A service has an id (lower-case letters, digits and hyphens), a title, how it charges, a price and, optionally, the name of its key. There are two ways to charge:

- **`hour`**: the price is USD per hour. The node reports hours.
- **`unit`**: the price is USD for `per` units of a word you choose (`page`, `image`, `minute`). `per` defaults to 1, so `price: 1.50`, `per: 1000`, `unit: page` is $1.50 per 1000 pages. A `unit` service needs its unit word; an `hour` service has none.

A price is 0 or more. A service with no price is allowed, and counts as $0 (see below).

## The Services tab

`Settings` has a `Services` tab, next to `Models`. It lists every service with its charge, price, key state and `this machine only` switch, and lets you add, edit and delete them. Changes apply at once.

A key is write-only, like the other keys in TeamAI. After Save the tab only shows that it is set, never the value. `Forget` deletes it; deleting a service can forget its key too, unless another service uses the same key name. The key is stored with your other secrets (see [Secrets](secrets.md)), under the name the service gives. Without a `key` name the service needs no key.

### The two files

- **`config/external-resources.yaml`** is committed to the repo. It is the shared list.
- **`config/local-external-resources.yaml`** is not committed (it is in `.gitignore`). It holds the entries marked `this machine only`.

TeamAI reads both and shows one list; a local entry replaces a shared one with the same id. A new service defaults to `this machine only`, so a price or name you type does not end up in a public repo by accident. **This repo is public.** Put only prices you are happy to publish in the shared file. The edit rules are the same as for models (see [Settings](settings.md)): a file changed by hand since TeamAI read it makes a save refuse until you press `Reload`, and a file that does not parse shows its error and is left alone.

## Providers

A provider holds one key for several services, so you paste it once. In the tab it is added with `+ Provider` and its services with `+ Service here`. A service with a provider has no key of its own. Its file choice (`this machine only` or shared) works as for a service.

A provider has a kind: `plain` (default) or `RunPod`. A `plain` provider only shares its key. A `RunPod` provider means TeamAI starts and stops the pods of its services and keeps the key to itself, so a node cannot read it. A RunPod service carries a GPU type and count. Setup and use are on the [RunPod pods](runpod.md) page. Spending is limited per workflow by the budget and ceiling on [Run limits](limits.md).

## How a node reports use

A node declares the services it calls in its spec, and its code calls `spend(service, quantity)` for what it used: hours for an `hour` service, units for a `unit` service. The run multiplies the quantity by the price and adds it to the node's cost, so it counts in the run total and in the node's cost on the cost tab.

- **A key is checked before the code runs.** If the service names a key and none is set, the node fails with `add a key for <service> in Settings → Services` and nothing was called.
- **A report can be refused.** A service the node did not declare, or a quantity that is not a number of 0 or more, is not counted. The node's log shows a warning, and the run goes on.

## An unpriced service

A service without a price still runs. Its use counts as $0 and the node's log says `<service>: no price; counted as $0`. A cost total that includes such a service is lower than the real bill, so add the price. A capped Operator Start is only refused for a model without a price; a service without one does not stop a run.

## Sites

A service can list its sites: the hosts a test of a node that uses it may reach (lower-case DNS names, or `*.` plus a name for every name below it). A test draft reaches only the sites of the services it declares, through a proxy over HTTPS. The Operator asks for a change with a sites proposal, which carries the whole new list and a reason; nothing changes until you approve it. See [Node library](node-library.md).

## Media models

Image and video nodes are not library nodes. `Image edit` and `Video render` take their price from the model's entry in `Settings → Models`, per image, per input image or per second. A model with no price is refused before anything is sent. `Video render` says to add one in Settings → Models. `Image edit` says `no known price; set price_per_image in the config`: its `price_per_image` setting overrides the model's price and is then the whole cost of a call. These models are for the media nodes only and are not offered in chat model pickers. When a call may have been billed but the outcome is unknown, the run counts the quoted or estimated price, so a run's cost is never under-counted.

## New services from the Operator

When the Operator proposes a node for a service the catalog does not have, the proposal carries the service's definition with the price from the service's public pricing. The proposal card, and the Services line on the phone's approval page, mark each service as existing, new or conflict. A conflict means the id exists already: nothing is overwritten, and the node uses the existing price. Approving adds the new ones to your local services file (`this machine only`), where you can move them to the shared file.

## Local services

A local service is a program on this machine or your home network that nodes may use: a cache, a database, a model server. It costs nothing to call, so it has no price. You define it in `Settings → Services`; the Operator cannot, and a proposal that tries is refused.

Each has:

- an **address**, `host:port` (for example `127.0.0.1:6379` or `192.168.1.20:5432`). A node reaches that host and port and nothing else through it. Don't point one at TeamAI's own port (7440): this machine's home-network address on that port, like `127.0.0.1:7440`, reaches TeamAI itself.
- a **note** saying what it offers or holds. The Operator reads it; when it says too little, the Operator asks you before building on it.
- **settings**: named values (a database number, a table) the node reads.
- a **key**: the name of a secret the node gets, set on the canvas like any other key. A key's value is never shown or logged.

### The test side

A test never gets the real settings or key. Each local service has **test settings** (one per setting) and a **test key** for tests, so a test touches a scratch database rather than yours. A real run never gets the test side.

### Open or key

`tests` is `key` or `open`. A `key` service needs a test key with a value before tests may use it; without one a test is refused with "`<id>` has no test key: add one in Settings → Services, or mark it open". An `open` service needs none. A service that is ready for tests needs no approval for a test to use it.

### What the node reads

The node lists the id in `services` and reads `local["<id>"]` in its code: `host`, `port`, `settings` and `key`. In a test the same names hold the test values. The proposal's Services line shows it as `<id> (local, this machine)` or `(local, home network)`.

## A charge neither kind fits

If a service charges some other way (per token, tiered, a monthly plan), the Operator does not propose a node with a made-up price. It files a ticket asking for the new kind of charge (see [Tickets](tickets.md)). Until that is built, such a service cannot be priced.
