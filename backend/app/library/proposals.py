"""Operator proposals: new code for a node, or a new library node, that the owner decides."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import unicodedata
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field, field_validator, model_validator

from app.nodes.builtin.agent_step import AgentStepConfig
from app.agents.profiles import Profile, ProfileStore, agent_step_uses, box_agent_uses, sync_profile_users
from app.api.limits import LimitsRequest, ceiling_problem
from app.engine.codegate import folders_of
from app.engine.boxes import GROUP_TYPE, LIBRARY_PREFIX, SEP, InnerGraph, UnpackError, graph_of, group, unpack
from app.engine.graph import BoxAgent, Node, Workflow, slugify, validate
from app.engine.wiring import storage_wiring, texts_for_node
from app.library.envs import EnvError
from app.library.inside_changes import inside_changes
from app.library.node import publish_version
from app.library.node_tests import SITES_CHECK, spec_hash
from app.library.registry_index import (
    UNSORTED, Entry, RegistryError, RegistryIndex, display_name, family_name,
)
from app.library.spec import DRAFT_PREFIX, LibrarySpec, LibraryVersion, MasterSpec
from app.library.store import KindError
from app.nodes.base import network_text
from app.nodes.builtin.operator import PROPOSAL
from app.nolinks import as_written, one_lookup, real_path
from app.operator.escalation import MAX_TEXT, clip, visible
from app.sandbox import Limits
from app.providers.catalog_store import CatalogEditError
from app.services.catalog import SERVICE_ID, ProviderFields, ServiceFields, provider_problem
from app.services.local import where
from app.services.sites import MAX_SITES, site_problem

log = logging.getLogger(__name__)


def _flat(text: str, limit: int | None = None) -> str:
    """One line: operator-supplied text must not fake the layout of the owner's page; with
    `limit`, cut so the facts after it still reach the phone."""
    flat = " ".join(visible(text).split())
    return clip(flat, limit) if limit else flat


TITLE_MAX, REACH_MAX, WHY_MAX, SECRETS_MAX, PACKAGES_MAX, FOLDER_MAX = 80, 300, 300, 300, 600, 300
SERVICES_MAX = 600
SITES_MAX = 300  # a new service's sites on the phone page; the dashboard shows them all


CONFLICT_NOTE = "exists already; the node will use the existing price"
DEFAULT_TIMEOUT_MINUTES = 5  # LibrarySpec's default: the pages say nothing about it

# Room the page keeps for the lines escalation_text adds (a reminder count of up to six digits).
MINUTE_S = 60.0  # a timed stop's minute, in seconds (tests shorten it)
MAX_STOP_MINUTES = 7 * 24 * 60  # a timed stop is at most a week away
PAGE_RESERVE = len("\nReminder 999999: I will keep messaging until you tap Approve or Reject.")


def _limits_text(raw) -> str:
    """`limits: memory 2 GB, cpus 2.0` for limits other than the defaults; empty for the defaults."""
    if not raw:
        return ""
    limits = Limits.parse(raw)
    if limits.is_default():
        return ""
    return "limits: " + limits.text().replace(",", ", ")


def _money(price: float) -> str:
    """`$1.50`, `$0.00001`: fixed-point, at least two decimals, never an exponent."""
    text = format(Decimal(repr(float(price))), "f")
    whole, _, frac = text.partition(".")
    return f"${whole}.{frac.rstrip('0').ljust(2, '0')}"


def middle_cut(text: str, limit: int) -> str:
    """At most `limit` characters, cut in the middle: a path keeps its start and its end."""
    if len(text) <= limit:
        return text
    head = (limit - 1) // 2
    return text[:head] + "…" + text[len(text) - (limit - 1 - head):]


def folder_text(wf, node, registry) -> str:
    """One `folder: <real path> (<access>)` per folder the node's proposal approves: its own,
    for a Storage node, else each folder wired into it. Built from the graph, never parsed out
    of the texts (ids are free strings). Managed storage says nothing: it lives in the data folder."""
    found: list[tuple[str, str]] = []
    if node.type == "storage":
        cfg = registry.parse_config("storage", node.config)
        if cfg.kind == "folder":
            real, written = real_path(cfg.path), as_written(cfg.path)
            found.append((str(real), cfg.access))
            if real != written:  # the approval holds for this link to that folder
                return f"{_folder_lines(found)}. reached by a link at: {shown_path(str(written))}"
    else:
        found += [(w.path, w.access) for w in storage_wiring(wf, node.id, registry) if w.kind == "folder"]
    return _folder_lines(found)


def shown_path(path: str) -> str:
    """A path to read, not to use: one line of at most FOLDER_MAX characters, no hidden or direction-changing ones."""
    return middle_cut("".join(" " if c.isspace() or unicodedata.category(c) in ("Cc", "Cs") else c
                              for c in visible(path)), FOLDER_MAX)


def _folder_lines(found: list[tuple[str, str]]) -> str:
    """`folder: <real path> (<access>)` for each (path, access), once each, joined by `. `."""
    lines: list[str] = []
    for path, access in found:
        line = f"folder: {shown_path(path)} ({access})"
        if line not in lines:
            lines.append(line)
    return ". ".join(lines)


class Case(BaseModel):
    why: str = Field(min_length=200)
    reach: str = Field(min_length=1, max_length=REACH_MAX)
    effect: Literal["read", "write"]


class CodeProposal(BaseModel):
    case: Case
    node_id: str


class NodeProposal(BaseModel):
    case: Case
    spec: LibrarySpec
    test_id: int  # a test that passed on exactly this spec
    replaces: int | None = None
    new_services: dict[str, ServiceFields] = {}  # definitions of services the catalog lacks
    new_providers: dict[str, ProviderFields] = {}  # providers the new services name that the catalog lacks
    # Where the node sits in the registry: required for a new node, optional for a new version.
    family: str | None = None
    variant: str | None = None
    family_description: str | None = Field(default=None, max_length=300)  # only for a new family

    @model_validator(mode="after")
    def _registry_pair(self) -> "NodeProposal":
        if (self.family is None) != (self.variant is None):
            raise ValueError("give both family and variant, or neither")
        self.entry()  # the slug and "unsorted" rules live in Entry
        return self

    def entry(self) -> Entry | None:
        if self.family is None or self.variant is None:
            return None
        return Entry(family=self.family, variant=self.variant)


class _StoredNodeProposal(NodeProposal):
    """A node proposal as stored: one made before proposals carried a test has no test_id."""
    test_id: int | None = None


REASON_MAX = 300


class LimitsProposal(LimitsRequest):
    """New budget and ceiling for the workflow, validated like the limits route; None leaves a
    limit unset."""
    reason: str = Field(min_length=1, max_length=2000)


class GroupProposal(BaseModel):
    """Nodes of the proposing workflow put into one plain box, as the owner's Group does: no node
    changes, so no test. The owner refuses a box that is too big."""
    nodes: list[str] = Field(min_length=2, max_length=200)
    title: str = Field(min_length=1, max_length=TITLE_MAX)
    why: str = Field(min_length=1, max_length=2000)


class ServiceStopProposal(BaseModel):
    """A stop of one service of a live run of the proposing workflow, `minutes` after approval."""
    run_id: str = Field(min_length=1, max_length=200)
    node_id: str = Field(min_length=1, max_length=400)
    minutes: int = Field(ge=1, le=MAX_STOP_MINUTES)
    why: str = Field(min_length=1, max_length=2000)


class BoxAgentProposal(BaseModel):
    """The agent of one box of the proposing workflow set or changed (`profile` None removes it).
    `node` is the box's path: dotted for a box inside plain groups, never inside a master."""
    node: str = Field(min_length=1, max_length=400)
    profile: str | None
    instructions: str = Field("", max_length=4000)
    why: str = Field(min_length=1, max_length=2000)


class ProfileProposal(Profile):
    """A new permission profile, or new actions for one; one that only narrows applies at once."""
    why: str = Field(min_length=1, max_length=2000)


class SitesProposal(BaseModel):
    """New sites for a service in the catalog: the hosts a test of a node using it may reach."""
    service: str
    sites: list[str] = Field(max_length=MAX_SITES)
    reason: str = Field(min_length=1, max_length=2000)

    @field_validator("sites")
    @classmethod
    def _sites(cls, v: list[str]) -> list[str]:
        for pattern in v:
            problem = site_problem(pattern)
            if problem is not None:
                raise ValueError(problem)
        if len(set(v)) != len(v):
            raise ValueError("sites must be unique")
        return v


FamilyKey = Annotated[str, AfterValidator(family_name)]
FamilyDescription = Annotated[str, Field(min_length=1, max_length=300)]


class RegistryProposal(BaseModel):
    """Sorts library nodes into registry families and variants; a node that has an entry
    already may move to another."""
    assign: dict[str, Entry] = Field(min_length=1, max_length=200)  # library name -> entry
    families: dict[FamilyKey, FamilyDescription] = Field(default={}, max_length=200)  # family -> description
    reason: str = Field(min_length=1, max_length=2000)


class RegistryNames(BaseModel):
    """Where a node a master proposal publishes sits: its library name, its registry family and
    variant (needed for a new name), and for a group the title its master node gets."""
    name: str
    family: str | None = None
    variant: str | None = None
    title: str | None = Field(default=None, min_length=1, max_length=TITLE_MAX)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not v or v != slugify(v):
            raise ValueError("name must be a slug: lower-case letters, digits and hyphens")
        return v

    @model_validator(mode="after")
    def _registry_pair(self) -> "RegistryNames":
        if (self.family is None) != (self.variant is None):
            raise ValueError("give both family and variant, or neither")
        self.entry()
        return self

    def entry(self) -> Entry | None:
        if self.family is None or self.variant is None:
            return None
        return Entry(family=self.family, variant=self.variant)


class MasterProposal(BaseModel):
    """A master node's next version (or its first), backed by a passing test of exactly this
    spec. Approving it also publishes each draft inside as its own next version and each
    unpublished group inside as a master node of its own, and moves the proposing workflow's box."""
    case: Case
    spec: MasterSpec
    test_id: int
    replaces: int | None = None
    family: str | None = None
    variant: str | None = None
    family_description: str | None = Field(default=None, max_length=300)  # only for a new family
    draft_names: dict[str, RegistryNames] = {}  # draft key -> what it publishes as
    group_names: dict[str, RegistryNames] = {}  # path of a group inside (`g`, `g.h`) -> what it publishes as
    box: str | None = None  # the box in the proposing workflow that moves to the new version
    group_nodes: list[str] | None = None  # or: nodes of the proposing workflow grouped into it

    @model_validator(mode="after")
    def _shape(self) -> "MasterProposal":
        if (self.family is None) != (self.variant is None):
            raise ValueError("give both family and variant, or neither")
        self.entry()
        if self.box is not None and self.group_nodes is not None:
            raise ValueError("give box or group_nodes, not both")
        if set(self.draft_names) != set(self.spec.drafts):
            raise ValueError("draft_names must name every draft of the spec, and only those")
        return self

    def entry(self) -> Entry | None:
        if self.family is None or self.variant is None:
            return None
        return Entry(family=self.family, variant=self.variant)


def _groups_inside(graph: InnerGraph, prefix: str = "") -> list[tuple[str, str]]:
    """(path, title) of every `group` node in the graph, at any depth, innermost first."""
    found: list[tuple[str, str]] = []
    for node in graph.nodes:
        if node.type == GROUP_TYPE:
            path = prefix + node.id
            found += _groups_inside(InnerGraph.model_validate(node.config), path + SEP)
            found.append((path, node.title or node.id))
    return found


def _drafts_used(graph: InnerGraph) -> set[str]:
    """The keys of the drafts the graph's nodes run, at any depth."""
    used: set[str] = set()
    for node in graph.nodes:
        if node.type.startswith(DRAFT_PREFIX):
            used.add(node.type[len(DRAFT_PREFIX):])
        elif node.type == GROUP_TYPE:
            try:
                used |= _drafts_used(InnerGraph.model_validate(node.config))
            except ValueError:
                continue  # refused as an invalid group graph
    return used


def _pinned_version(type_name: str | None, name: str) -> int | None:
    """N when `type_name` is `lib:<name>@N`, else None."""
    prefix = f"{LIBRARY_PREFIX}{name}@"
    if type_name is None or not type_name.startswith(prefix) or not type_name[len(prefix):].isdigit():
        return None
    return int(type_name[len(prefix):])


def _draft_paths(graph: InnerGraph, prefix: str = "") -> dict[str, list[str]]:
    """By draft key, the paths of the nodes that run it, at any depth."""
    found: dict[str, list[str]] = {}
    for node in graph.nodes:
        if node.type.startswith(DRAFT_PREFIX):
            found.setdefault(node.type[len(DRAFT_PREFIX):], []).append(prefix + node.id)
        elif node.type == GROUP_TYPE:
            try:
                inner = InnerGraph.model_validate(node.config)
            except ValueError:
                continue
            for key, paths in _draft_paths(inner, prefix + node.id + SEP).items():
                found.setdefault(key, []).extend(paths)
    return found


def _shared_description(proposal: "MasterProposal", family: str | None) -> str | None:
    """The master's new-family description, for a name inside sorted into the same family."""
    return proposal.family_description if family is not None and family == proposal.family else None


def _pair_text(entry: Entry | None, name: str) -> str:
    """`family[variant]`: the registry name without its version."""
    return f"{entry.family}[{entry.variant}]" if entry is not None else f"{UNSORTED}[{name}]"


def _graph_fingerprint(graph: InnerGraph) -> str:
    """A hash of a box's inside, positions left out (at any depth): moving a node inside is not a change."""
    def plain(g: InnerGraph) -> dict:
        nodes = []
        for node in g.nodes:
            row = node.model_dump(mode="json", exclude={"position"})
            if node.type == GROUP_TYPE:
                try:
                    row["config"] = plain(InnerGraph.model_validate(node.config))
                except ValueError:
                    pass  # compared as saved
            nodes.append(row)
        return {**g.model_dump(mode="json", exclude={"nodes"}), "nodes": nodes}

    text = json.dumps(plain(graph), sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def _inside_fields(plan: dict) -> dict:
    """What a master proposal's stored body keeps of the changes inside its page shows."""
    return {"changes": plan["changes"], "inside_base": plan["inside_base"], "draft_against": plan["draft_against"]}


class _NotApplied(Exception):
    """A master proposal's approval failed midway: what it did is undone, it stays pending."""


class ProposalError(ValueError):
    """The proposal cannot be made (422)."""


class ProposalNotFound(KeyError):
    pass


A_FOLDER = "one that its code names"


class ApprovalRefused(Exception):
    """The approval cannot go ahead as asked. `status` and `detail` are the HTTP answer. Not `final`
    (keys to paste, an operation running): nothing is recorded and the proposal stays as it was.
    `final` (it can never run as asked): the proposal is rejected with the reason, then this is
    raised."""

    def __init__(self, status: int, detail, *, final: bool = False) -> None:
        super().__init__(detail if isinstance(detail, str) else "; ".join(detail.get("problems", [])))
        self.status = status
        self.detail = detail
        self.final = final


class MissingKeys(ApprovalRefused):
    """An approval without every key the operation needs."""

    def __init__(self, names: list[str]) -> None:
        super().__init__(422, f"missing keys: {', '.join(names)}")
        self.names = names


class ProposalDecided(Exception):
    """The proposal is not pending or failed any more (409)."""


def _registry_change(index: RegistryIndex, name: str, entry: Entry | None,
                     family_description: str | None) -> tuple[dict[str, Entry], dict[str, str]]:
    """What approving writes to the registry index for library name `name`: its entry, and the
    family's description when the family is new (an existing family keeps its own). Empty when
    no family is named: then the index is neither read nor written."""
    if entry is None:
        return {}, {}
    families = {}
    if entry.family not in index.families():
        families[entry.family] = family_description or ""
    return {name: entry}, families


def _new_family_text(families: dict[str, str]) -> str:
    """`New family <f>: <description>. ` for each family a proposal adds."""
    return "".join(f"New family {f}: {_flat(d).rstrip('.')}. " for f, d in families.items())


class ProposalService:
    def __init__(self, run_store, code_gate, library_store, envs, registry, escalations, wake, workflow_store,
                 secrets, library_lock: asyncio.Lock | None = None, services=None, service_store=None,
                 registry_index: RegistryIndex | None = None) -> None:
        self.run_store = run_store
        self.code_gate = code_gate
        self.library = library_store
        self.envs = envs
        self.registry = registry
        self.escalations = escalations
        self.wake = wake
        self.workflow_store = workflow_store
        self.secrets = secrets
        self.services = services  # the ServiceCatalog a published node finds its services' keys in
        self.run_limits = None  # RunLimits: told when an approved proposal changes a workflow's limits
        self.service_store = service_store  # where an approved proposal's new services are written
        self.registry_index = registry_index  # library names -> registry family and variant
        self.tester = None  # the Tester: what the nodes inside a master node ask for
        self.workflow_bus = None  # tells the canvases when an approved master proposal moves a box
        self.on_saved = None  # async (slug, wf): the box agents' files follow a workflow a proposal saved
        self.runs = None  # the RunManager: the live runs a service stop proposal names
        self.profiles: ProfileStore | None = None  # the box agents' permission profiles
        self.library_lock = library_lock or asyncio.Lock()  # one version published at a time
        self._deciding: set[int] = set()  # a double tap decides once
        self._background: set[asyncio.Task] = set()
        # Kinds handled elsewhere (the deployer's): `submit(slug, body, *, operator) -> (stored, facts)` and
        # `apply(row, *, keys, agents) -> dict`. Keys reach `apply` only, never the row.
        self.extra_kinds: dict = {}

    async def submit(self, slug: str, kind: str, body: dict, *, page: bool = True, operator: bool = False) -> dict:
        """`page=False`: the owner asked and approves at once (an extra kind only): no page opens.
        `operator`: the Operator asked; an extra kind then reaches no server while it checks."""
        if kind in self.extra_kinds:
            return await self._submit_extra(slug, kind, body, page=page, operator=operator)
        if kind == "code":
            proposal = CodeProposal.model_validate(body)
            title, texts, folders, named = self._code_target(slug, proposal)
            what, secrets, packages, services, timeout = "run new code", [], [], "", ""
            registry_name, new_families, tested = "", "", ""
            node_type, config = self._code_config(slug, proposal)
            net = network_text(*node_type.network(config))
            limits = _limits_text(getattr(config, "limits", None))
            # The node's type at submit, on record: what the texts were made for (a review reads them so).
            stored = {**proposal.model_dump(mode="json"),
                      "node_type": self._code_node(self.workflow_store.load(slug), proposal.node_id)[1].type,
                      "folders": named}
        elif kind == "node":
            proposal = NodeProposal.model_validate(body)
            # Checked under the lock an approval publishes under: no check sees a publish half done.
            async with self.library_lock:
                spec = proposal.spec
                title = spec.title
                if proposal.case.effect != spec.effect:
                    raise ProposalError("case.effect must equal the spec's effect")
                self._check_services(proposal)
                self._check_runpod_keys(proposal)
                latest = self.library.latest(spec.name)
                if latest is not None and isinstance(latest.spec, MasterSpec):
                    raise ProposalError(f"{spec.name} is a master node, not a single node")
                if proposal.replaces is None:
                    if latest is not None:
                        raise ProposalError(f"a node named {spec.name} exists: say which version this replaces")
                    what = f"add library node {spec.name}"
                else:
                    try:
                        self.library.get(spec.name, proposal.replaces)
                    except KeyError:
                        raise ProposalError(f"{spec.name} has no version {proposal.replaces}")
                    what = f"change library node {spec.name} (a new version, replacing v{proposal.replaces})"
                registry_name, new_families = self._check_registry(
                    spec.name, proposal.replaces, proposal.entry(), proposal.family_description,
                    1 if latest is None else latest.version + 1)
                tested = await self._check_test(slug, proposal)
                texts, packages, folders = None, spec.packages, ""
                # Every key the node will be handed: its declared secrets and each service's key.
                secrets = [*spec.secrets, *self._service_key_names(proposal)]
                services = self._services_text(proposal) if spec.services else ""
                net = network_text(spec.network, spec.lan)
                if spec.host_ports:
                    net += ". this machine's ports: " + ", ".join(str(p) for p in spec.host_ports)
                limits = _limits_text(spec.limits)
                timeout = (f"Time limit: {spec.timeout_minutes} min"
                           if spec.timeout_minutes != DEFAULT_TIMEOUT_MINUTES else "")
            stored = proposal.model_dump(mode="json")
        elif kind == "limits":
            return await self._submit_limits(slug, LimitsProposal.model_validate(body))
        elif kind == "registry":
            return await self._submit_registry(slug, RegistryProposal.model_validate(body))
        elif kind == "sites":
            return await self._submit_sites(slug, SitesProposal.model_validate(body))
        elif kind == "master":
            return await self._submit_master(slug, MasterProposal.model_validate(body))
        elif kind == "group":
            return await self._submit_group(slug, GroupProposal.model_validate(body))
        elif kind == "service_stop":
            return await self._submit_service_stop(slug, ServiceStopProposal.model_validate(body))
        elif kind == "box_agent":
            return await self._submit_box_agent(slug, BoxAgentProposal.model_validate(body))
        elif kind == "profile":
            return await self._submit_profile(slug, ProfileProposal.model_validate(body))
        else:
            raise ProposalError(f"unknown proposal kind {kind!r}")
        case = proposal.case
        keys = ", ".join(secrets)
        if len(keys) > SECRETS_MAX:  # every key the node gets is shown whole, or the proposal is refused
            raise ProposalError("too many secrets to show on one page: declare fewer or shorter secret names")
        # Generated facts first (what it may reach, read or write), then what the Operator wrote:
        # a page too long for the phone loses the end of the Operator's text, never a fact.
        facts = (f"wants to {what}. {'Registry: ' + registry_name + '. ' if registry_name else ''}"
                 f"{tested}{new_families}Effect: {case.effect}. "
                 f"{folders + '. ' if folders else ''}{net + '. ' if net else ''}{limits + '. ' if limits else ''}"
                 f"{timeout + '. ' if timeout else ''}"
                 f"Secrets: {keys or 'none'}. "
                 f"Packages: {clip(', '.join(packages), PACKAGES_MAX) or 'none'}. "
                 f"{'Services: ' + services + '. ' if services else ''}")
        if len(f"[{slug}] {facts}") + PAGE_RESERVE > MAX_TEXT:
            raise ProposalError("too many folders to show on one page: wire fewer Storage nodes into the node")
        id = await self.run_store.proposal_add(slug, kind, stored, texts)
        await self.escalations.open(
            slug,
            f"{facts}Node: {_flat(title, TITLE_MAX)}. Reach: {_flat(case.reach, REACH_MAX)}. "
            f"Why: {_flat(case.why, WHY_MAX)}",
            kind="proposal", ref=id,
        )
        return {"id": id, "status": "pending"}

    async def _submit_extra(self, slug: str, kind: str, body: dict, *, page: bool = True,
                            operator: bool = False) -> dict:
        stored, facts = await self.extra_kinds[kind].submit(slug, body, operator=operator)
        room = MAX_TEXT - PAGE_RESERVE - len(slug) - 3  # the escalation puts `[slug] ` first
        id = await self.run_store.proposal_add(slug, kind, stored, None)
        if page:
            await self.escalations.open(slug, clip(facts, room), kind="proposal", ref=id)
        return {"id": id, "status": "pending"}

    async def _submit_limits(self, slug: str, proposal: LimitsProposal) -> dict:
        problem = ceiling_problem(proposal.budget_usd, proposal.ceiling_usd)
        if problem:
            raise ProposalError(problem)
        reason = _flat(proposal.reason)
        if not reason:
            raise ProposalError("say why: cite the run history in reason")
        now = await self.run_store.get_workflow_settings(slug)

        def show(value) -> str:
            return "none" if value is None else _money(value)

        head = (f"{slug}: budget {show(now['budget_usd'])} → {show(proposal.budget_usd)}, "
                f"ceiling {show(now['ceiling_usd'])} → {show(proposal.ceiling_usd)}. Reason: ")
        # the figures come first: a reason too long for the phone page is cut, never a figure
        text = head + clip(reason, max(0, MAX_TEXT - PAGE_RESERVE - len(slug) - 3 - len(head)))
        id = await self.run_store.proposal_add(slug, "limits", proposal.model_dump(mode="json"), None)
        await self.escalations.open(slug, text, kind="proposal", ref=id)
        return {"id": id, "status": "pending"}

    async def _submit_registry(self, slug: str, proposal: RegistryProposal) -> dict:
        for name in proposal.assign:
            if self.library.latest(name) is None:
                raise ProposalError(f"{name} is not a library node")
        index = self.registry_index
        if index is None:
            raise ProposalError("there is no registry to sort nodes into")
        try:
            index.check(proposal.assign, proposal.families, move=True)
        except RegistryError as exc:
            raise ProposalError(str(exc))
        stored_families, stored = index.families(), index.entries()
        used = {e.family for e in proposal.assign.values()}
        for family in proposal.families:
            if family not in used and family not in stored_families:
                raise ProposalError(
                    f"family {family} is not used by any node: describe only the families you sort into")
        reason = _flat(proposal.reason)
        if not reason:
            raise ProposalError("say why: give the reason for the sorting")
        # a description the family has already changes nothing: neither shown nor stored
        proposal.families = {f: d for f, d in proposal.families.items() if stored_families.get(f) != d}
        # What the owner approves, as it stands now: kept with the proposal for the canvas.
        was = {n: stored[n].model_dump() for n, e in proposal.assign.items() if n in stored and stored[n] != e}
        families_was = {f: stored_families[f] for f, d in proposal.families.items()
                        if f in stored_families and stored_families[f] != d}
        parts = []
        for name, e in proposal.assign.items():
            moved = f" (was {was[name]['family']}[{was[name]['variant']}])" if name in was else ""
            parts.append(f"{name} → {e.family}[{e.variant}]{moved}")
        sorted_ = ", ".join(parts) + ". " + _new_family_text(
            {f: d for f, d in proposal.families.items() if f not in stored_families})
        for f, old in families_was.items():
            sorted_ += f'family {f}: "{_flat(proposal.families[f])}" (was "{_flat(old)}"). '
        sorted_ = sorted_.rstrip(" ").removesuffix(".")
        head = f"{slug}: wants to sort library nodes into the registry: "
        tail = ". Why: "
        # the escalation puts `[slug] ` before the text, as on the limits page
        room = MAX_TEXT - PAGE_RESERVE - len(slug) - 3 - len(head) - len(tail) - len(sorted_)
        if room < 1:
            raise ProposalError("too many nodes to show on one page: sort fewer at once")
        text = head + sorted_ + tail + clip(reason, room)
        stored_body = {**proposal.model_dump(mode="json"), "was": was, "families_was": families_was}
        id = await self.run_store.proposal_add(slug, "registry", stored_body, None)
        await self.escalations.open(slug, text, kind="proposal", ref=id)
        return {"id": id, "status": "pending"}

    # --- master nodes ------------------------------------------------------

    def _draft_proposal(self, proposal: MasterProposal, key: str) -> NodeProposal:
        """A draft inside a master proposal as the node proposal it would be: its spec under the
        name it publishes as, replacing that name's latest version if it has one."""
        names = proposal.draft_names[key]
        spec = LibrarySpec.model_validate({**proposal.spec.drafts[key].model_dump(mode="json"), "name": names.name})
        latest = self.library.latest(names.name)
        if latest is not None and isinstance(latest.spec, MasterSpec):
            raise ProposalError(f"draft {key}: {names.name} is a master node, not a single node")
        return NodeProposal(
            case=proposal.case.model_copy(update={"effect": spec.effect}), spec=spec, test_id=proposal.test_id,
            replaces=None if latest is None else latest.version, family=names.family, variant=names.variant,
            family_description=_shared_description(proposal, names.family),
        )

    def _master_plan(self, proposal: MasterProposal) -> dict:
        """Checks what approving would publish, as it stands now (the caller holds the library
        lock); returns the drafts as node proposals, the version numbers each name gets, the
        registry entries and families approving writes, and the page's lines. ProposalError for
        anything that cannot be published."""
        spec = proposal.spec
        index = self.registry_index
        assign: dict[str, Entry] = {}
        families: dict[str, str] = {}
        taken: list[str] = []

        def claim(name: str, replaces: int | None, entry: Entry | None, description: str | None,
                  version: int) -> tuple[str, str]:
            if name in taken:
                raise ProposalError(f"{name} is published twice by this proposal")
            taken.append(name)
            shown, new_families = self._check_registry(name, replaces, entry, description, version)
            if index is not None:
                more, fams = _registry_change(index, name, entry, description)
                assign.update(more)
                families.update(fams)
            return shown, new_families

        latest = self.library.latest(spec.name)
        if latest is not None and not isinstance(latest.spec, MasterSpec):
            raise ProposalError(f"{spec.name} is a single node, not a master node")
        if proposal.replaces is None:
            if latest is not None:
                raise ProposalError(f"a master node named {spec.name} exists: say which version this replaces")
            what = f"add master node {spec.name}"
        else:
            try:
                self.library.get(spec.name, proposal.replaces)
            except KeyError:
                raise ProposalError(f"{spec.name} has no version {proposal.replaces}")
            what = f"change master node {spec.name} (a new version, replacing v{proposal.replaces})"
        # The number the store gives: past any number given before, a deleted one included.
        version = self.library.next_version(spec.name)
        registry_name, new_families = claim(spec.name, proposal.replaces, proposal.entry(),
                                            proposal.family_description, version)
        pair = _pair_text(proposal.entry() or (index.entry(spec.name) if index is not None else None), spec.name)
        versions: dict = {"master": version, "drafts": {}, "groups": {}}

        used = _drafts_used(spec.graph)
        drafts: dict[str, NodeProposal] = {}
        lines = ""
        for key in spec.drafts:
            if key not in used:
                raise ProposalError(f"draft {key} is not used in the box")
            node = self._draft_proposal(proposal, key)
            self._check_services(node)
            self._check_runpod_keys(node)
            name = node.spec.name
            draft_version = self.library.next_version(name)
            _, fams = claim(name, node.replaces, node.entry(), node.family_description, draft_version)
            new_families += fams
            entry = node.entry() or (index.entry(name) if index is not None else None)
            lines += f"Draft {_flat(key, TITLE_MAX)}: publishes {_pair_text(entry, name)} v{draft_version}. "
            drafts[key] = node
            versions["drafts"][key] = draft_version

        try:
            groups = _groups_inside(spec.graph)
        except ValueError:
            raise ProposalError("a group inside has no valid graph")
        if unknown := sorted(set(proposal.group_names) - {path for path, _ in groups}):
            raise ProposalError(f"group_names names no group inside: {unknown[0]}")
        for path, _ in groups:
            names = proposal.group_names.get(path)
            if names is None:
                raise ProposalError(f"group {path} needs its library name, family and variant in group_names")
            if self.library.latest(names.name) is not None:
                raise ProposalError(f"group {path}: a node named {names.name} exists; a group publishes a new name")
            group_version = self.library.next_version(names.name)
            _, fams = claim(names.name, None, names.entry(), _shared_description(proposal, names.family),
                            group_version)
            new_families += fams
            lines += (f"Group {_flat(path, TITLE_MAX)}: publishes {_pair_text(names.entry(), names.name)} "
                      f"v{group_version}. ")
            versions["groups"][path] = group_version
        if assign and index is not None:  # two names of this proposal may claim one pair
            try:
                index.check(assign, families)
            except RegistryError as exc:
                raise ProposalError(str(exc))
        return {"what": what, "registry_name": registry_name, "pair": pair, "version": version,
                "versions": versions, "new_families": new_families, "lines": lines, "drafts": drafts,
                "assign": assign, "families": families}

    def _box_moved(self, wf: Workflow, proposal: MasterProposal) -> tuple[Workflow, str | None]:
        """The workflow with the proposal's box in it (grouped first from group_nodes), and its id;
        None when the proposal moves no box. ProposalError when its wires need ports the master
        node lacks."""
        spec = proposal.spec
        if proposal.box is not None:
            box = proposal.box
            node = next((x for x in wf.nodes if x.id == box), None)
            if node is None:
                raise ProposalError(f"no node {box} in the saved workflow")
            if graph_of(node, self.registry) is None:
                raise ProposalError(f"node {box} is not a box")
        elif proposal.group_nodes is not None:
            try:
                wf, box = group(wf, proposal.group_nodes, self.registry, title=spec.title)
            except UnpackError as exc:
                raise ProposalError(str(exc))
        else:
            return wf, None
        inputs, outputs = {i.name for i in spec.graph.inputs}, {o.name for o in spec.graph.outputs}
        for e in wf.edges:
            if e.target == box and e.target_port not in inputs:
                raise ProposalError(f"{_flat(spec.title, TITLE_MAX)} has no input {e.target_port}, "
                                    f"which box {box} is wired to")
            if e.source == box and e.source_port not in outputs:
                raise ProposalError(f"{_flat(spec.title, TITLE_MAX)} has no output {e.source_port}, "
                                    f"which box {box} is wired from")
        return wf, box

    def _inside_of(self, node) -> InnerGraph | None:
        """A node's inner graph when it is a box; None for any other node, or a box that does not parse."""
        try:
            return graph_of(node, self.registry)
        except ValueError:
            return None

    def _type_at(self, graph: InnerGraph | None, path: str) -> str | None:
        """The type of the node at dotted `path` in `graph`, through the boxes on the way; None when
        there is none."""
        node = None
        for step in path.split(SEP):
            if graph is None:
                return None
            node = next((x for x in graph.nodes if x.id == step), None)
            if node is None:
                return None
            graph = self._inside_of(node)
        return node.type if node is not None else None

    def _draft_against(self, proposal: MasterProposal, base: InnerGraph | None) -> dict[str, list[dict]]:
        """By draft key, the versions its code is compared with: at each path that runs it, the
        version of the same name the base runs there (`box`); where the base runs no version of
        that name, the library's latest (`latest`); nothing for a new name. Paths that compare
        with one version are listed together."""
        paths = _draft_paths(proposal.spec.graph)
        out: dict[str, list[dict]] = {}
        for key, names in proposal.draft_names.items():
            groups: dict[tuple[int, str], list[str]] = {}
            latest = self.library.latest(names.name)
            for path in paths.get(key, []):
                pinned = _pinned_version(self._type_at(base, path), names.name)
                if pinned is not None:
                    groups.setdefault((pinned, "box"), []).append(path)
                elif latest is not None:
                    groups.setdefault((latest.version, "latest"), []).append(path)
            out[key] = [{"paths": p, "version": v, "source": src} for (v, src), p in groups.items()]
        return out

    def _changes_inside(self, proposal: MasterProposal, wf: Workflow, box: str | None,
                        draft_versions: dict[str, int] | None = None,
                        ) -> tuple[list[str] | None, str | None, dict[str, list[dict]]]:
        """What approving changes inside the box, against its base: the box's inside as it is saved
        now (grouped first from group_nodes), else the graph of the version it replaces; None when
        there is no base (a new box). Also a fingerprint of the base, None without one: approving
        re-checks it, so a box the owner edited since is not replaced unseen; and what each draft's
        code is compared with (`_draft_against`)."""
        spec = proposal.spec
        base = None
        if box is not None:
            base = self._inside_of(next(x for x in wf.nodes if x.id == box))
        elif proposal.replaces is not None:
            base = self.library.get(spec.name, proposal.replaces).spec.graph
        against = self._draft_against(proposal, base)
        if base is None:
            return None, None, against
        # A draft at a path where the base runs a version of its name stands for that version there.
        replaced = {path: f"lib:{proposal.draft_names[key].name}@{group['version']}"
                    for key, groups in against.items() for group in groups if group["source"] == "box"
                    for path in group["paths"]}
        changes = inside_changes(base, spec.graph, replaced=replaced, inside_of=self._inside_of)
        # A draft standing for the version the box runs is still new code there: say so, since the
        # diff above compares it as that version and the page carries no code.
        for key, groups in against.items():
            name = proposal.draft_names[key].name
            number = (draft_versions or {}).get(key)
            target = f"draft {key} ({name} v{number})" if number is not None else f"draft {key}"
            for group in groups:
                if group["source"] != "box":
                    continue
                changes += [f"{path}: new code: lib:{name}@{group['version']} (in this box) → {target}"
                            for path in group["paths"]]
        return [_flat(c) for c in changes], _graph_fingerprint(base), against

    def _load(self, slug: str) -> Workflow:
        try:
            return self.workflow_store.load(slug)
        except (FileNotFoundError, ValueError):
            raise ProposalError(f"no workflow {slug}")

    def _inner_folders(self, spec: MasterSpec, wf: Workflow, box: str | None) -> dict[str, str]:
        """By inner path, the `folder: ...` text of the chosen folders the box's Storage inputs
        hand that inner node in the proposing workflow."""
        from app.library.tester import NODE_ID  # the tester imports this module

        if box is None:
            return {}
        fed = self.tester.box_storage(spec)
        by_id = {x.id: x for x in wf.nodes}
        found: dict[str, list[tuple[str, str]]] = {}
        for e in wf.edges:
            src = by_id.get(e.source)
            if e.kind != "data" or e.target != box or src is None or src.type != "storage":
                continue
            try:
                cfg = self.registry.parse_config("storage", src.config)
            except Exception:  # noqa: BLE001 - a broken Storage node mounts nothing
                continue
            if cfg.kind != "folder":
                continue
            for nid, _ in fed.get(e.target_port, []):
                path = nid.removeprefix(NODE_ID + SEP)
                found.setdefault(path, []).append((str(real_path(cfg.path)), cfg.access))
        return {path: _folder_lines(f) for path, f in found.items()}

    def _node_facts(self, node: NodeProposal, folders: str, *, draft: bool) -> str:
        """What one node inside asks for, as a node proposal's page says it, whole: its effect,
        folders, network, every key and service; for a draft also its limits, time and packages."""
        spec = node.spec
        net = network_text(spec.network, spec.lan)
        if spec.host_ports:
            net += ". this machine's ports: " + ", ".join(str(p) for p in spec.host_ports)
        keys = ", ".join([*spec.secrets, *self._service_key_names(node)])
        text = f"Effect: {spec.effect}. {folders + '. ' if folders else ''}{net + '. ' if net else ''}"
        if draft:
            limits = _limits_text(spec.limits)
            text += limits + ". " if limits else ""
            if spec.timeout_minutes != DEFAULT_TIMEOUT_MINUTES:
                text += f"Time limit: {spec.timeout_minutes} min. "
        text += f"Secrets: {keys or 'none'}. "
        if draft:
            text += f"Packages: {', '.join(spec.packages) or 'none'}. "
        if spec.services:
            text += f"Services: {self._services_text(node, whole=True)}. "
        return text

    async def _master_page(self, slug: str, proposal: MasterProposal) -> tuple[str, dict, dict]:
        """Checks the proposal as it stands now (the caller holds the library lock); returns the
        owner's page, the version numbers it shows, and the plan. ProposalError when it cannot
        be made or approved."""
        from app.library.tester import TestError  # the tester imports this module

        spec = proposal.spec
        if self.tester is None:
            raise ProposalError("master nodes cannot be proposed in this TeamAI: it has no tester")
        try:
            inside = self.tester.inside(spec)
        except TestError as exc:
            raise ProposalError(str(exc))
        effect = "write" if any(i.spec.effect == "write" for i in inside) else "read"
        if proposal.case.effect != effect:
            raise ProposalError(f"case.effect must be {effect}: the effect of the nodes inside")
        plan = self._master_plan(proposal)
        tested = await self._check_test(slug, proposal)
        wf, box = self._box_moved(self._load(slug), proposal)
        try:
            folders = self._inner_folders(spec, wf, box)
        except TestError as exc:
            raise ProposalError(str(exc))
        inner_lines = ""
        for inner in inside:
            if inner.draft:
                node = plan["drafts"][inner.type[len(DRAFT_PREFIX):]]
            else:
                node = NodeProposal(case=proposal.case.model_copy(update={"effect": inner.spec.effect}),
                                    spec=inner.spec, test_id=proposal.test_id)
            inner_lines += (f"Inside: {_flat(inner.path, TITLE_MAX)} ({_flat(inner.label, TITLE_MAX)}): "
                            + self._node_facts(node, folders.get(inner.path, ""), draft=inner.draft))
        for path, step in self.tester.agent_steps(spec).items():
            name = AgentStepConfig.model_validate(step.config).profile
            if not name:
                raise ProposalError(f"agent step {_flat(path, TITLE_MAX)} needs a profile: "
                                    "ask the owner to set one before proposing")
            profile = await self.profiles.get(name) if self.profiles is not None else None
            if profile is None:
                raise ProposalError(f"agent step {_flat(path, TITLE_MAX)}: unknown profile {_flat(name, TITLE_MAX)}")
            inner_lines += (f"Inside: {_flat(path, TITLE_MAX)} (agent step \"{_flat(step.title, TITLE_MAX)}\"): "
                            f"profile {profile.name} ({', '.join(profile.tools) or 'no tools'}), "
                            f"{len(profile.actions)} actions. ")
        moves = ""
        if proposal.box is not None:
            moves = (f"In this workflow: box {_flat(box, TITLE_MAX)} moves to {plan['pair']} v{plan['version']}; "
                     "other workflows keep their version. ")
        elif box is not None:
            moves = (f"In this workflow: nodes {_flat(', '.join(proposal.group_nodes), TITLE_MAX)} go into one box, "
                     f"{plan['pair']} v{plan['version']}. ")
        changes, plan["inside_base"], plan["draft_against"] = self._changes_inside(
            proposal, wf, box, plan["versions"]["drafts"])
        plan["changes"] = changes  # None: a new box, nothing to compare with
        # Never clipped: a page that cannot show every change is refused below.
        changed = "a new box" if changes is None else "; ".join(changes) or "none"
        facts = (f"wants to {plan['what']}. Registry: {plan['registry_name']}. {tested}{plan['new_families']}"
                 f"Effect: {effect}. {plan['lines']}{inner_lines}{moves}Changes inside: {changed}. ")
        if len(f"[{slug}] {facts}") + PAGE_RESERVE > MAX_TEXT:
            raise ProposalError("too much to show on one page: propose fewer nodes inside at once")
        page = (f"{facts}Node: {_flat(spec.title, TITLE_MAX)}. Reach: {_flat(proposal.case.reach, REACH_MAX)}. "
                f"Why: {_flat(proposal.case.why, WHY_MAX)}")
        return page, plan["versions"], plan

    async def _submit_master(self, slug: str, proposal: MasterProposal) -> dict:
        async with self.library_lock:  # as a node proposal: no check sees a publish half done
            page, versions, plan = await self._master_page(slug, proposal)
            # The numbers the page shows: approving publishes exactly these, or re-opens the page.
            body = {**proposal.model_dump(mode="json"), "versions": versions, **_inside_fields(plan)}
            id = await self.run_store.proposal_add(slug, "master", body, None)
        await self.escalations.open(slug, page, kind="proposal", ref=id)
        return {"id": id, "status": "pending"}

    async def _apply_master(self, row: dict, *, versions: dict | None = None, page: int | None = None,
                            approved_by: str = "owner") -> dict:
        """Publishes, under the library lock: each draft as its next version, each group inside
        (innermost first) as a master node, then the master node, pinned to them; writes their
        registry entries and moves the proposing workflow's box. ProposalError when it cannot be
        approved any more; _NotApplied when the numbers changed since the page was sent (the page
        is re-opened with the new ones), or when a step fails (what was done is undone)."""
        proposal = MasterProposal.model_validate(row["body"])
        spec = proposal.spec
        slug = row["workflow_slug"]
        published: list[LibraryVersion] = []
        indexed: list[str] = []
        async with self.library_lock:
            # What the approver saw, checked while this decision is held: only a decision renumbers.
            stored = await self.run_store.proposal_get(row["id"])
            if page is not None:
                if not await self._page_open(row["id"], page):
                    raise _NotApplied("the numbers changed; the page shows the new ones")
            elif versions is None:
                raise _NotApplied("approve from the page that shows the numbers")
            elif versions != (stored["body"] or {}).get("versions"):
                raise _NotApplied("the numbers changed; the page shows the new ones")
            done = next((v for v in self.library.versions()
                         if v.spec.name == spec.name and (v.proposal or {}).get("id") == row["id"]), None)
            if done is not None:  # published before a restart cut the approval short
                try:
                    moved = self._repair_master(slug, proposal, done)
                except Exception as exc:  # noqa: BLE001 - the master stays published; a retry repairs again
                    if not isinstance(exc, (ValueError, RegistryError, OSError)):
                        log.exception("proposal %s: repairing the master node failed", row["id"])
                    raise _NotApplied(str(exc) or type(exc).__name__) from exc
                master = done
            else:
                page, versions, plan = await self._master_page(slug, proposal)
                box_changed = plan["inside_base"] != row["body"].get("inside_base")
                if box_changed or versions != row["body"].get("versions"):
                    await self._new_page(row, page, versions, plan)
                    if box_changed:
                        raise _NotApplied("the box changed since this was proposed; the page shows the new changes")
                    raise _NotApplied("the version numbers it publishes changed since the page was sent; "
                                      "the page shows the new ones")
                for draft in spec.drafts.values():
                    await self.envs.ensure(draft.packages)
                # No await from here to the save: nothing sees the steps half done.
                try:
                    master = self._publish_master(row, proposal, plan, published, approved_by)
                    if plan["assign"]:
                        indexed = [n for n in plan["assign"] if self.registry_index.entry(n) is None]
                        self.registry_index.apply(plan["assign"], plan["families"])
                    moved = self._move_box(slug, proposal, master.type_key)
                except Exception as exc:  # noqa: BLE001 - any failure: what was done is undone
                    self._undo(published, indexed)
                    if not isinstance(exc, (ValueError, EnvError, RegistryError, OSError)):
                        log.exception("proposal %s: approving the master node failed", row["id"])
                    reason = str(exc) or type(exc).__name__
                    # The undone numbers are never given again: the owner sees the next ones now.
                    try:
                        page, versions, plan = await self._master_page(slug, proposal)
                    except ProposalError:
                        page = None  # the next approval re-checks it and says why
                    if page is not None and versions != row["body"].get("versions"):
                        await self._new_page(row, page, versions, plan)
                        reason += "; the page now shows the numbers a retry publishes"
                    raise _NotApplied(reason) from exc
        if moved is not None and self.workflow_bus is not None:
            self.workflow_bus.publish(slug, {"type": "workflow_changed", "revision": moved.revision, "by": "owner",
                                             "workflow": moved.model_dump(mode="json")})
        if moved is not None:
            await self._saved(slug, moved)
        return {"type": master.type_key, "version": master.version}

    async def _saved(self, slug: str, wf: Workflow) -> None:
        if self.on_saved is not None:
            await self.on_saved(slug, wf)

    async def _new_page(self, row: dict, page: str, versions: dict, plan: dict | None = None) -> None:
        """Stores the numbers a master proposal now publishes (and, given the plan, the changes
        inside it now makes) and sends a new page with them; a tap on the old page, with the old
        numbers, decides nothing."""
        body = {**row["body"], "versions": versions, **(_inside_fields(plan) if plan is not None else {})}
        await self.run_store.proposal_set_body(row["id"], body)
        await self.escalations.close_ref("proposal", row["id"], "superseded")
        await self.escalations.open(row["workflow_slug"], page, kind="proposal", ref=row["id"])

    def _publish_master(self, row: dict, proposal: MasterProposal, plan: dict,
                        published: list[LibraryVersion], approved_by: str = "owner") -> LibraryVersion:
        """Publishes the drafts, then the groups inside (innermost first) and the master node,
        each at the number the page showed; `published` collects them as they are stored."""
        spec = proposal.spec
        versions = plan["versions"]

        def publish(version_spec: LibrarySpec | MasterSpec, replaces: int | None, number: int) -> LibraryVersion:
            version = publish_version(
                self.library, self.envs, self.registry, self.secrets, version_spec, services=self.services,
                proposal={"id": row["id"], "case": proposal.case.model_dump(), "replaces": replaces},
                proposed_by=f"operator:{row['workflow_slug']}", proposed_at=row["created"], approved_by=approved_by,
                index=self.registry_index,
            )
            published.append(version)
            if version.version != number:  # the lock is held: only a bug gets here
                raise RuntimeError(f"{version.type_key} published, the page said v{number}")
            return version

        drafts = {key: publish(node.spec, node.replaces, versions["drafts"][key]).type_key
                  for key, node in plan["drafts"].items()}

        def pinned(graph: InnerGraph, prefix: str) -> InnerGraph:
            nodes = []
            for node in graph.nodes:
                path = prefix + node.id
                if node.type.startswith(DRAFT_PREFIX):
                    node = node.model_copy(update={"type": drafts[node.type[len(DRAFT_PREFIX):]]})
                elif node.type == GROUP_TYPE:
                    inner = pinned(InnerGraph.model_validate(node.config), path + SEP)
                    names = proposal.group_names[path]
                    box = publish(MasterSpec(name=names.name, title=names.title or node.title or node.id,
                                             description=f"Published inside {spec.title}.", graph=inner),
                                  None, versions["groups"][path])
                    node = node.model_copy(update={"type": box.type_key, "config": {}})
                nodes.append(node)
            return graph.model_copy(update={"nodes": nodes})

        return publish(MasterSpec(name=spec.name, title=spec.title, description=spec.description,
                                  graph=pinned(spec.graph, "")), proposal.replaces, versions["master"])

    def _repair_master(self, slug: str, proposal: MasterProposal, done: LibraryVersion) -> Workflow | None:
        """After a restart between publishing the master node and saving the workflow: writes the
        registry entries still missing and moves the box, if it has not moved."""
        index = self.registry_index
        if index is not None:
            named = [(proposal.spec.name, proposal.entry(), proposal.family_description)]
            named += [(n.name, n.entry(), _shared_description(proposal, n.family))
                      for n in [*proposal.draft_names.values(), *proposal.group_names.values()]]
            for name, entry, description in named:
                if entry is not None and index.entry(name) is None:
                    index.apply(*_registry_change(index, name, entry, description))
        wf = self._load(slug)
        ids = {x.id: x for x in wf.nodes}
        if proposal.box is not None:
            if proposal.box in ids and ids[proposal.box].type == done.type_key:
                return None
        elif proposal.group_nodes is not None:
            if not all(nid in ids for nid in proposal.group_nodes):
                return None  # grouped already
        else:
            return None
        return self._move_box(slug, proposal, done.type_key)

    def _move_box(self, slug: str, proposal: MasterProposal, type_key: str) -> Workflow | None:
        """Saves the proposing workflow with its box (grouped first from group_nodes) retyped to
        `type_key`, config {}; None when the proposal moves no box."""
        stored = self._load(slug)
        wf, box = self._box_moved(stored, proposal)
        if box is None:
            return None
        wf = wf.model_copy(update={"nodes": [x.model_copy(update={"type": type_key, "config": {}}) if x.id == box else x
                                             for x in wf.nodes]})
        wf, issues = validate(wf, self.registry)
        if errors := [i for i in issues if i.level == "error"]:
            raise ProposalError(f"the workflow would not be valid: {errors[0].message}")
        wf = wf.model_copy(update={"revision": stored.revision + 1})
        self.workflow_store.save(wf)
        return wf

    def _undo(self, published: list[LibraryVersion], indexed: list[str]) -> None:
        """Takes back the registry entries written and the versions published, newest first."""
        for name in indexed:
            try:
                self.registry_index.remove(name)
            except RegistryError as exc:
                log.error("library %s: registry entry not removed: %s", name, exc)
        for version in reversed(published):
            try:
                self.library.delete(version.spec.name, version.version)
            except (OSError, KeyError) as exc:
                log.error("library %s: version not removed: %s", version.type_key, exc)
            self.registry.unregister(version.type_key)

    async def _check_test(self, slug: str, proposal: NodeProposal | MasterProposal) -> str:
        """Refuses a test that is not a passing test of this workflow on exactly the proposed
        spec; returns the page text that names it."""
        test = await self.run_store.test_get(proposal.test_id)
        if (test is None or test["workflow_slug"] != slug or test["status"] != "passed"
                or test["spec_hash"] != spec_hash(proposal.spec)):
            raise ProposalError(f"test #{proposal.test_id} is not a passing test of this code: "
                                "run_test on exactly the spec you propose")
        outputs = [c for c in test["checks"] or [] if c["output"] != SITES_CHECK]
        ok = sum(1 for c in outputs if c["ok"])
        return f"Test #{proposal.test_id} passed: {ok}/{len(outputs)} outputs as expected. "

    def _grouped(self, wf: Workflow, proposal: GroupProposal) -> tuple[Workflow, str]:
        """`wf` with the nodes grouped, and the box id; refused with the canvas's own reason (a
        node gone, the Operator node, a tool wire across)."""
        if not _flat(proposal.title):
            raise ProposalError("name the box: give it a title")
        try:
            return group(wf, proposal.nodes, self.registry, title=_flat(proposal.title))
        except UnpackError as exc:
            raise ProposalError(str(exc))

    async def _submit_group(self, slug: str, proposal: GroupProposal) -> dict:
        wf, box = self._grouped(self._load(slug), proposal)
        why = _flat(proposal.why)
        if not why:
            raise ProposalError("say why: give the reason for the box")
        inside = InnerGraph.model_validate(next(x for x in wf.nodes if x.id == box).config).nodes
        names = ", ".join(f"{_flat(x.title, TITLE_MAX)} ({x.id})" if x.title else x.id for x in inside)
        head = (f"wants to group nodes {names} into one box, {_flat(proposal.title, TITLE_MAX)}. "
                "Nothing inside changes: every node runs as before. Why: ")
        # the escalation puts `[slug] ` before the text; the Why is cut, never a node
        room = MAX_TEXT - PAGE_RESERVE - len(slug) - 3 - len(head)
        if room < 1:
            raise ProposalError("too many nodes to show on one page: propose a smaller box")
        id = await self.run_store.proposal_add(slug, "group", proposal.model_dump(mode="json"), None)
        await self.escalations.open(slug, head + clip(why, room), kind="proposal", ref=id)
        return {"id": id, "status": "pending"}

    async def _apply_group(self, row: dict) -> dict:
        """Groups the nodes in the workflow as it is at approval; a node gone since is a reject."""
        slug = row["workflow_slug"]
        stored = self._load(slug)
        wf, box = self._grouped(stored, GroupProposal.model_validate(row["body"]))
        await self._save_approved(slug, stored, wf)
        return {"box": box}

    async def _save_approved(self, slug: str, stored: Workflow, wf: Workflow) -> None:
        """Saves the owner-approved change `wf` of `stored` one revision on and tells the canvases
        and the box agents' files; refused when the workflow would not be valid."""
        wf, issues = validate(wf, self.registry)
        if errors := [i for i in issues if i.level == "error"]:
            raise ProposalError(f"the workflow would not be valid: {errors[0].message}")
        wf = wf.model_copy(update={"revision": stored.revision + 1})
        self.workflow_store.save(wf)
        if self.workflow_bus is not None:
            self.workflow_bus.publish(slug, {"type": "workflow_changed", "revision": wf.revision, "by": "owner",
                                             "workflow": wf.model_dump(mode="json")})
        await self._saved(slug, wf)

    def _serving_node(self, slug: str, proposal: ServiceStopProposal) -> str:
        """The title of the service the proposal names; refused when its run is not a live run of
        this workflow or the node has no service running."""
        live = self.runs.live_run(proposal.run_id) if self.runs is not None else None
        if live is None or live.slug != slug:
            raise ProposalError(f"run {_flat(proposal.run_id, TITLE_MAX)} is not live")
        services = self.runs.service_manager
        if services is None or not services.serves(proposal.run_id, proposal.node_id):
            raise ProposalError(f"{_flat(proposal.node_id, TITLE_MAX)} is not a service of this run")
        node = next((n for n in live.workflow.nodes if n.id == proposal.node_id), None)
        return _flat((node.title if node is not None else None) or proposal.node_id, TITLE_MAX)

    async def _submit_service_stop(self, slug: str, proposal: ServiceStopProposal) -> dict:
        title = self._serving_node(slug, proposal)
        why = _flat(proposal.why)
        if not why:
            raise ProposalError("say why: give the reason for the stop")
        head = f"wants to stop {title} in {proposal.minutes} min. Why: "
        # the escalation puts `[slug] ` before the text; the Why is cut, never the facts
        room = MAX_TEXT - PAGE_RESERVE - len(slug) - 3 - len(head)
        id = await self.run_store.proposal_add(slug, "service_stop", proposal.model_dump(mode="json"), None)
        await self.escalations.open(slug, head + clip(why, room), kind="proposal", ref=id)
        return {"id": id, "status": "pending"}

    def _apply_service_stop(self, row: dict) -> None:
        """Sets the timer from approval; a run ended or a service stopped since is a reject."""
        proposal = ServiceStopProposal.model_validate(row["body"])
        self._serving_node(row["workflow_slug"], proposal)
        self.runs.service_manager.stop_at(proposal.run_id, proposal.node_id, proposal.minutes * MINUTE_S)

    async def service_stopped(self, run_id: str, node_id: str) -> None:
        """A service stopped (any reason, the run's end too): its pending stop proposals are
        rejected, so the owner is not reminded of a stop that no longer applies."""
        for row in await self.run_store.proposal_list(None, "pending"):
            body = row["body"] or {}
            if (row["kind"] != "service_stop" or body.get("run_id") != run_id
                    or body.get("node_id") != node_id or row["id"] in self._deciding):
                continue
            try:
                await self.decide(row["id"], False, "the service already stopped", "system")
            except ProposalDecided:
                pass  # decided meanwhile

    async def _profile(self, name: str) -> Profile:
        profile = await self.profiles.get(name) if self.profiles is not None else None
        if profile is None:
            raise ProposalError(f"unknown profile: {name}")
        return profile

    def _with_box_agent(self, wf: Workflow, path: str, agent: BoxAgent | None) -> tuple[Workflow, Node]:
        """`wf` with `agent` on the box at `path`, and that box as it was. The path is walked as
        box_agents walks it: through plain groups only, since a master's inside is its version's."""
        data = wf.model_dump(mode="json")
        nodes, parts = data["nodes"], path.split(SEP)
        for i, part in enumerate(parts):
            found = next((n for n in nodes if isinstance(n, dict) and n.get("id") == part), None)
            try:
                node = Node.model_validate(found)
            except ValueError:  # gone, or an inner node that does not parse
                raise ProposalError(f"no box {path}")
            try:
                box = node.type == GROUP_TYPE or graph_of(node, self.registry) is not None
            except ValueError:
                box = False
            if i == len(parts) - 1:
                if not box:
                    raise ProposalError(f"{path} is not a box: only a box can have an agent")
                found["agent"] = None if agent is None else agent.model_dump(mode="json")
                return Workflow.model_validate(data), node
            if node.type != GROUP_TYPE:
                if box:
                    raise ProposalError(f"{SEP.join(parts[:i + 1])} is a master node: "
                                        "the boxes inside it are fixed by its version")
                raise ProposalError(f"no box {path}")
            nodes = (found.get("config") or {}).get("nodes")
            if not isinstance(nodes, list):
                raise ProposalError(f"no box {path}")
        raise AssertionError("unreachable: a path splits into at least one part")

    async def _box_agent_of(self, proposal: BoxAgentProposal) -> BoxAgent | None:
        """The agent the proposal puts on its box, its profile checked to exist now."""
        if proposal.profile is None:
            if proposal.instructions:
                raise ProposalError("instructions need a profile: removing an agent takes none")
            return None
        await self._profile(proposal.profile)
        return BoxAgent(profile=proposal.profile, instructions=proposal.instructions)

    async def _submit_box_agent(self, slug: str, proposal: BoxAgentProposal) -> dict:
        agent = await self._box_agent_of(proposal)
        _, box = self._with_box_agent(self._load(slug), proposal.node, agent)
        path = _flat(proposal.node, TITLE_MAX)
        if box.agent == agent:
            raise ProposalError(f"box {path} has no agent to remove" if agent is None
                                else f"box {path} already has this agent")
        why = _flat(proposal.why)
        if not why:
            raise ProposalError("say why: give the reason for the agent")
        name = f"{_flat(box.title, TITLE_MAX)} ({path})" if _flat(box.title) else path
        if agent is None:
            head = f"wants to remove the agent {box.agent.profile} of box {name}. "
        else:
            actions = ", ".join((await self._profile(agent.profile)).actions) or "read only"
            head = f"wants to give box {name} the agent {agent.profile}, which may: {actions}. "
            if box.agent is not None:
                head += f"It replaces the agent {box.agent.profile}. "
        # the facts first; the Operator's text after them, cut (the instructions last), never a fact
        text = head + f"Why: {clip(why, WHY_MAX)}"
        if agent is not None:
            text += (" " if text.endswith((".", "!", "?", "…")) else ". ") + "Instructions: "
            room = MAX_TEXT - PAGE_RESERVE - len(slug) - 3 - len(text)
            if room < 1:
                raise ProposalError("the box's path is too long to show on one page")
            text += clip(_flat(agent.instructions), room) or "none"
        stored = {**proposal.model_dump(mode="json"),
                  "was": None if box.agent is None else box.agent.model_dump(mode="json")}
        id = await self.run_store.proposal_add(slug, "box_agent", stored, None)
        await self.escalations.open(slug, text, kind="proposal", ref=id)
        return {"id": id, "status": "pending"}

    async def _apply_box_agent(self, row: dict) -> None:
        """Sets the agent on the box as the workflow is at approval; a box or profile gone since,
        or a box whose agent changed since, is a reject."""
        slug = row["workflow_slug"]
        proposal = BoxAgentProposal.model_validate(row["body"])
        was = row["body"].get("was")
        was = None if was is None else BoxAgent.model_validate(was)
        # Under the profiles' lock: the profile cannot be deleted between the check and the save.
        async with self._profiles_lock():
            agent = await self._box_agent_of(proposal)
            stored = self._load(slug)
            wf, box = self._with_box_agent(stored, proposal.node, agent)
            if box.agent != was:
                raise ProposalError("the box's agent changed since this was proposed")
            await self._save_approved(slug, stored, wf)

    def _profiles_lock(self) -> asyncio.Lock:
        if self.profiles is None:
            raise ProposalError("there are no profiles to change")
        return self.profiles.lock

    async def _profile_saved(self, name: str) -> None:
        """The files of every box agent and agent step using profile `name` follow its change."""
        await sync_profile_users(self.workflow_store, name, self._saved, self.registry)

    async def _submit_profile(self, slug: str, proposal: ProfileProposal) -> dict:
        if self.profiles is None:
            raise ProposalError("there are no profiles to change")
        new = Profile(name=proposal.name, actions=proposal.actions)
        why = _flat(proposal.why)
        if not why:
            raise ProposalError("say why: give the reason for the profile")
        # Under the profiles' lock from the read on: no owner save lands between the read a
        # narrowing is judged against and its write.
        async with self._profiles_lock():
            old = await self.profiles.get(new.name)
            if old is not None:  # a proposal speaks of actions only: the tools stay as they are
                new = new.model_copy(update={"tools": old.tools})
            if old is not None and old.actions == new.actions:
                raise ProposalError(f"profile {new.name} already allows exactly these actions")
            stored = {**proposal.model_dump(mode="json"), "was": None if old is None else old.actions}
            narrows = not ProfileStore.widens(old, new)
            if narrows:  # applies at once, recorded approved
                await self.profiles.put(new)
                id = await self.run_store.proposal_add(slug, "profile", stored, None)
                await self.run_store.proposal_decide(id, "approved", reason=None, error=None, via="narrowing",
                                                     result=None)
        if narrows:
            await self._profile_saved(new.name)
            return {"id": id, "status": "approved"}
        uses = box_agent_uses(self.workflow_store, new.name)
        steps = agent_step_uses(self.workflow_store, new.name, self.registry)
        slugs = sorted({s for s, _ in uses + steps})
        was = "a new profile" if old is None else ", ".join(old.actions) or "read only"
        counts = [f"{len(found)} {what}{'' if len(found) == 1 else 's'}"
                  for found, what in ((uses, "box agent"), (steps, "agent step")) if found]
        used = (f"Used by {' and '.join(counts)}, in: {clip(', '.join(slugs), FOLDER_MAX)}. "
                if counts else "Used by no box agent. ")
        head = (f"wants profile {new.name} to allow: {', '.join(new.actions) or 'read only'} (was: {was}). "
                f"{used}Why: ")
        # the escalation puts `[slug] ` before the text; the Why is cut, never an action
        room = MAX_TEXT - PAGE_RESERVE - len(slug) - 3 - len(head)
        id = await self.run_store.proposal_add(slug, "profile", stored, None)
        await self.escalations.open(slug, head + clip(why, room), kind="proposal", ref=id)
        return {"id": id, "status": "pending"}

    async def _apply_profile(self, row: dict) -> None:
        """Writes the proposed actions when the profile is still as the proposal saw it; one the
        owner changed, created or deleted since is a reject."""
        proposal = ProfileProposal.model_validate(row["body"])
        async with self._profiles_lock():
            now = await self.profiles.get(proposal.name)
            if (None if now is None else now.actions) != row["body"].get("was"):
                raise ProposalError("the profile changed since this was proposed")
            await self.profiles.put(Profile(name=proposal.name, actions=proposal.actions,
                                            tools=[] if now is None else now.tools))
        await self._profile_saved(proposal.name)

    async def _submit_sites(self, slug: str, proposal: SitesProposal) -> dict:
        have = self.services.find(proposal.service) if self.services is not None else None
        if have is None:
            raise ProposalError(f"unknown service {proposal.service}")
        reason = _flat(proposal.reason)
        if not reason:
            raise ProposalError("say why: give the reason for the sites")

        def show(sites: list[str]) -> str:
            return ", ".join(sites) or "none"

        head = (f"{slug}: wants the sites of {proposal.service} to be: {show(proposal.sites)} "
                f"(was: {show(have.sites)}). Why: ")
        # the escalation puts `[slug] ` before the text; the Why is cut, never a site
        room = MAX_TEXT - PAGE_RESERVE - len(slug) - 3 - len(head)
        if room < 1:
            raise ProposalError("too many sites to show on one page")
        stored = {**proposal.model_dump(mode="json"), "was": have.sites}
        id = await self.run_store.proposal_add(slug, "sites", stored, None)
        await self.escalations.open(slug, head + clip(reason, room), kind="proposal", ref=id)
        return {"id": id, "status": "pending"}

    def _check_registry(self, name: str, replaces: int | None, entry: Entry | None,
                        family_description: str | None, version: int) -> tuple[str, str]:
        """Refuses a registry family and variant the index would not take for library name
        `name`; returns the name the approved version would show, e.g.
        `image-render[comfyui][v2]`, and the page text of the family it adds, if any."""
        if replaces is None and entry is None:
            raise ProposalError(f"a new node needs a registry family and variant (slugs): {name} has none")
        index = self.registry_index
        if index is None:
            return display_name(entry, version, name=name), ""
        assign, families = _registry_change(index, name, entry, family_description)
        if assign:
            try:
                index.check(assign, families)
            except RegistryError as exc:
                raise ProposalError(str(exc))
        return display_name(entry or index.entry(name), version, name=name), _new_family_text(families)

    def _check_services(self, proposal: NodeProposal) -> None:
        for sid in proposal.new_services:
            if not SERVICE_ID.match(sid):
                raise ProposalError(f"service ids are lower-case letters, digits and hyphens: {sid!r}")
            if self.services is not None and self.services.find_local(sid) is not None:
                raise ProposalError(f"{sid} is a local service: only the owner defines it, in Settings → Services")
            if sid not in proposal.spec.services:
                raise ProposalError(f"new service {sid} is not listed in spec.services")
        for sid in proposal.spec.services:
            if sid not in proposal.new_services and (
                    self.services is None or (self.services.find(sid) is None and self.services.find_local(sid) is None)):
                raise ProposalError(f"unknown service {sid}: add it to new_services")
        for pid in proposal.new_providers:
            if not SERVICE_ID.match(pid):
                raise ProposalError(f"provider ids are lower-case letters, digits and hyphens: {pid!r}")
            if not any(f.provider == pid for f in proposal.new_services.values()):
                raise ProposalError(f"new provider {pid} is not named by a new service")
        for sid, fields in proposal.new_services.items():
            found = self._provider(proposal, fields.provider)
            problem = provider_problem(fields, found[0] if found else None)
            if problem is not None:
                raise ProposalError(f"new service {sid}: {problem}")

    def _check_runpod_keys(self, proposal: NodeProposal) -> None:
        """A RunPod provider's key stays with TeamAI: no declared secret, service key or plain
        provider key, in the catalog or in the proposal, may name it."""
        catalog = self.services.providers if self.services is not None else {}
        providers = [*catalog.values(), *proposal.new_providers.values()]
        held = {p.key for p in providers if p.kind == "runpod" and p.key}
        given = list(proposal.spec.secrets)
        for sid in proposal.spec.services:
            have = self.services.find(sid) if self.services is not None else None
            for fields in (have, proposal.new_services.get(sid)):
                if fields is None:
                    continue
                given.append(fields.key)
                if fields.provider is not None:
                    for p in (catalog.get(fields.provider), proposal.new_providers.get(fields.provider)):
                        if p is not None and p.kind != "runpod":
                            given.append(p.key)
        for key in given:
            if key and key in held:
                raise ProposalError(f"{key} is held by TeamAI for RunPod pods; a node can't receive it")

    def _provider(self, proposal: NodeProposal, pid: str | None) -> tuple[ProviderFields, str] | None:
        """The provider a service names and where the node will find it: the catalog's entry
        ("existing", kept on approval) or the one the proposal brings ("new")."""
        if pid is None:
            return None
        have = self.services.providers.get(pid) if self.services is not None else None
        if have is not None:
            return have, "existing"
        new = proposal.new_providers.get(pid)
        return (new, "new") if new is not None else None

    def _with_provider(self, proposal: NodeProposal, fields: dict) -> dict:
        """A service's fields plus its provider's kind, title and state (None without a provider)."""
        found = self._provider(proposal, fields.get("provider"))
        p, state = found if found else (None, None)
        return {**fields, "provider_kind": p.kind if p else None,
                "provider_title": (p.title or fields["provider"]) if p else None, "provider_state": state}

    def _service_entries(self, proposal: NodeProposal, open_: bool) -> list[dict]:
        found: list[dict] = []
        for sid in proposal.spec.services:
            local = self.services.find_local(sid) if self.services is not None else None
            if local is not None:
                found.append({"id": sid, "title": local.title or sid, "state": "existing", "local": True,
                              "where": where(local.host), "note": local.note})
                continue
            have = self.services.find(sid) if self.services is not None else None
            defined = proposal.new_services.get(sid)
            if defined is None or (have is not None and not open_):
                # Decided: the catalog is what the node uses, whoever put the entry there.
                entry = {"id": sid, **(have.model_dump(exclude={"id"}) if have else {}), "state": "existing"}
            elif have is None:
                entry = {"id": sid, **defined.model_dump(), "state": "new"}
            else:
                entry = {"id": sid, **defined.model_dump(), "state": "conflict",
                         "existing": self._with_provider(proposal, have.model_dump()), "note": CONFLICT_NOTE}
            found.append(self._with_provider(proposal, entry))
        return found

    def _service_key_names(self, proposal: NodeProposal) -> list[str]:
        """Every key the node's services hand it: `KEY (provider id)` once per provider, else
        `KEY (service id)`; for a conflict the existing service's, the one the node will get. A
        RunPod provider's key is never one: TeamAI holds it."""
        names = []
        for e in self._service_entries(proposal, True):
            fields = e["existing"] if e["state"] == "conflict" else e
            found = self._provider(proposal, fields.get("provider"))
            if found is not None:
                p = found[0]
                if p.kind == "runpod" or not p.key:
                    continue
                name = f"{p.key} (provider {fields['provider'][:64]})"
            elif fields.get("key"):
                name = f"{fields['key']} (service {e['id'][:64]})"
            else:
                continue
            if name not in names:
                names.append(name)
        return names

    async def _with_services(self, row: dict) -> dict:
        """The row, plus the services its node proposal declares and what each is, the
        registry name the version gets (or got), and the test it names."""
        if row["kind"] == "master":
            proposal = MasterProposal.model_validate(row["body"])
            return {**row, "services": self._master_services(proposal, row["status"] in ("pending", "failed")),
                    **self._master_versions(proposal, row),
                    "changes": (row["body"] or {}).get("changes", []),  # None: a new box
                    "drafts": self._master_drafts(proposal, row),
                    "registry_name": self._registry_name(proposal, row),
                    "test": await self._test_record(proposal.test_id)}
        if row["kind"] != "node":
            return row
        proposal = _StoredNodeProposal.model_validate(row["body"])
        return {**row, "services": self._service_entries(proposal, row["status"] in ("pending", "failed")),
                "registry_name": self._registry_name(proposal, row), "test": await self._test_record(proposal.test_id)}

    async def _test_record(self, test_id: int | None) -> dict | None:
        """What the test showed: its inputs and expectations, each check, the outputs, the sites
        it reached, its log and cost; `missing` once pruned."""
        if test_id is None:
            return None
        test = await self.run_store.test_get(test_id)
        if test is None:
            return {"id": test_id, "status": "missing"}
        body = test["body"] or {}
        return {"id": test["id"], "status": test["status"], "inputs": body.get("inputs", {}),
                "expected": body.get("expected", {}), "checks": test["checks"], "outputs": test["outputs"],
                "reached": test["reached"], "granted": test.get("granted"), "log": test["log"], "cost": test["cost"]}

    def _master_versions(self, proposal: MasterProposal, row: dict) -> dict:
        """What the page shows the approval publishes, from the stored numbers: `versions`, each
        draft, then each group inside (innermost first), then the master node, as
        `{registry_name, version}`; and `moves`, the line on the proposing workflow's box."""
        stored = (row["body"] or {}).get("versions") or {}
        index = self.registry_index

        def shown(name: str, entry: Entry | None, version: int) -> dict:
            entry = entry or (index.entry(name) if index is not None else None)
            return {"registry_name": display_name(entry, version, name=name), "version": version}

        versions = [shown(proposal.draft_names[key].name, proposal.draft_names[key].entry(), v)
                    for key, v in (stored.get("drafts") or {}).items() if key in proposal.draft_names]
        versions += [shown(proposal.group_names[path].name, proposal.group_names[path].entry(), v)
                     for path, v in (stored.get("groups") or {}).items() if path in proposal.group_names]
        master = stored.get("master")
        moves = None
        if master is not None:
            versions.append(shown(proposal.spec.name, proposal.entry(), master))
            entry = proposal.entry() or (index.entry(proposal.spec.name) if index is not None else None)
            pair = _pair_text(entry, proposal.spec.name)
            if proposal.box is not None:
                moves = (f"In this workflow: box {_flat(proposal.box, TITLE_MAX)} moves to {pair} v{master}; "
                         "other workflows keep their version.")
            elif proposal.group_nodes is not None:
                moves = (f"In this workflow: nodes {_flat(', '.join(proposal.group_nodes), TITLE_MAX)} "
                         f"go into one box, {pair} v{master}.")
        return {"versions": versions, "moves": moves}

    def _master_drafts(self, proposal: MasterProposal, row: dict) -> list[dict]:
        """Each draft inside, so the owner reads its code and its grants: its key, the paths that
        run it, the library name and registry name it publishes as, the versions its code is
        compared with as the page computed them (`against`), its services, limits and time limit."""
        body = row["body"] or {}
        stored = (body.get("versions") or {}).get("drafts") or {}
        against = body.get("draft_against")
        if against is None:  # stored before the page computed it
            against = self._draft_against(proposal, None)
        paths = _draft_paths(proposal.spec.graph)
        index = self.registry_index
        open_ = row["status"] in ("pending", "failed")
        out = []
        for key, names in proposal.draft_names.items():
            number = stored.get(key) or self.library.next_version(names.name)
            entry = names.entry() or (index.entry(names.name) if index is not None else None)
            spec = proposal.spec.drafts.get(key)
            services, limits, time_limit = [], "", ""
            if spec is not None:
                node = NodeProposal(case=proposal.case.model_copy(update={"effect": spec.effect}),
                                    spec=LibrarySpec.model_validate({**spec.model_dump(mode="json"),
                                                                     "name": names.name}),
                                    test_id=proposal.test_id)
                services = self._service_entries(node, open_)
                limits = _limits_text(spec.limits)
                if spec.timeout_minutes != DEFAULT_TIMEOUT_MINUTES:
                    time_limit = f"Time limit: {spec.timeout_minutes} min"
            out.append({"key": key, "paths": paths.get(key, []), "name": names.name,
                        "registry_name": display_name(entry, number, name=names.name),
                        "against": against.get(key, []), "services": services,
                        "limits": limits, "time_limit": time_limit})
        return out

    def _master_services(self, proposal: MasterProposal, open_: bool) -> list[dict]:
        """The services of every node inside the master node, once each, as a node proposal's row
        lists its own; [] when the nodes inside can no longer be read."""
        try:
            inside = self.tester.inside(proposal.spec) if self.tester is not None else []
        except ValueError:  # TestError: a type inside is gone
            return []
        found: dict[str, dict] = {}
        for inner in inside:
            node = NodeProposal(case=proposal.case.model_copy(update={"effect": inner.spec.effect}),
                                spec=inner.spec, test_id=proposal.test_id)
            for entry in self._service_entries(node, open_):
                found.setdefault(entry["id"], entry)
        return list(found.values())

    def _registry_name(self, proposal: NodeProposal | MasterProposal, row: dict) -> str:
        name = proposal.spec.name
        version = (row.get("result") or {}).get("version")
        if version is None and row["kind"] == "master":
            version = ((row["body"] or {}).get("versions") or {}).get("master")  # what the page shows
        if version is None:
            version = self.library.next_version(name)  # past a number an undone publish used
        index = self.registry_index
        return display_name(proposal.entry() or (index.entry(name) if index is not None else None),
                            version, name=name)

    def _services_text(self, proposal: NodeProposal, *, whole: bool = False) -> str:
        """`Services: PDF parsing (new), $1.50 per 1000 page; ...`: what the node will be charged at,
        built from the proposal, so the owner sees every price before approving. Cut to whole
        entries at SERVICES_MAX, unless `whole` (the caller bounds the page itself)."""
        parts = []
        for e in self._service_entries(proposal, True):
            if e.get("local"):
                parts.append(f"{e['id']} (local, {e['where']})")
                continue
            name = _flat(e.get("title") or e["id"], TITLE_MAX)
            if e["state"] == "conflict":
                parts.append(f"{name}: {CONFLICT_NOTE}")
                continue
            new = " (new)" if e["state"] == "new" else ""
            # A new service's sites are written on approval: the owner sees them first.
            sites = f", sites: {clip(', '.join(e.get('sites') or []), SITES_MAX) or 'none'}" if new else ""
            provider = ""
            if e.get("provider_kind") is not None:
                provider = _flat(e["provider_title"], TITLE_MAX) + (" (new)" if e["provider_state"] == "new" else "")
            if e.get("provider_kind") == "runpod":
                gpu = e.get("gpu") or {}
                rate = ("no price, cannot start pods" if e.get("price") is None
                        else f"{_money(e['price'])}/h, started and stopped by TeamAI")
                parts.append(f"{name}{new}: {provider} {gpu.get('count', 1)}× "
                             f"{_flat(str(gpu.get('type', '')), TITLE_MAX)}, {rate}{sites}")
                continue
            if e.get("price") is None:
                price = "no price"
            elif e["charge"] == "hour":
                price = f"{_money(e['price'])} per hour"
            else:
                per = f"{e['per']} " if e["per"] != 1 else ""
                price = f"{_money(e['price'])} per {per}{_flat(e['unit'] or '')}"
            parts.append(f"{name}{new}, {price}{', provider ' + provider if provider else ''}{sites}")
        if whole:
            return "; ".join(parts)
        # Whole entries only: one that does not fit is counted, never cut in half.
        for kept in range(len(parts), -1, -1):
            text = "; ".join(parts[:kept])
            if kept < len(parts):
                text += f"{'; ' if kept else ''}+{len(parts) - kept} more (see the proposal in the dashboard)"
            if len(text) <= SERVICES_MAX:
                return text
        return text

    def _code_node(self, wf, node_id: str):
        """(graph, node) for a proposal's node: a canvas node, or one inside a box by its path id
        (`b1.py`), found in the graph the box unpacks into, whose wires are the ones it runs with.
        Approval is by text, so approving the proposal approves the inner node."""
        node = next((n for n in wf.nodes if n.id == node_id), None)
        if node is None:
            try:
                wf = unpack(wf, self.registry).workflow
            except ValueError:  # boxes that do not unpack hold no node to find
                return wf, None
            node = next((n for n in wf.nodes if n.id == node_id), None)
        return wf, node

    def _code_config(self, slug: str, proposal: CodeProposal):
        wf = self.workflow_store.load(slug)
        _, node = self._code_node(wf, proposal.node_id)
        return self.registry.get(node.type), self.registry.parse_config(node.type, node.config)

    def _code_target(self, slug: str, proposal: CodeProposal) -> tuple[str, list[str], str, list]:
        """(title, texts to approve, the folders shown for them, and the same as data): the very folders in the texts."""
        with one_lookup():
            return self._look_at_code(slug, proposal)

    def _look_at_code(self, slug: str, proposal: CodeProposal) -> tuple[str, list[str], str, list]:
        try:
            wf = self.workflow_store.load(slug)
        except (FileNotFoundError, ValueError):
            raise ProposalError(f"no workflow {slug}")
        saved = wf
        inside = not any(n.id == proposal.node_id for n in wf.nodes)
        wf, node = self._code_node(wf, proposal.node_id)
        if node is None:
            raise ProposalError(f"no node {proposal.node_id} in the saved workflow")
        if graph_of(node, self.registry) is not None:
            # A box never runs: a run unpacks it, and the gate reads its inner nodes' texts. An
            # approval of the box's own wiring would let nothing through (ticket 38).
            waiting = sorted(p for p in self.code_gate.unapproved_paths(saved, self.registry)
                             if p.startswith(node.id + SEP))
            raise ProposalError(f"node {node.id} is a box: it never runs, its inner nodes do. "
                                + (f"Propose the code of each that waits: {', '.join(waiting)}" if waiting
                                   else "None of them waits for approval"))
        try:
            node_type = self.registry.get(node.type)
            config = self.registry.parse_config(node.type, node.config)
        except Exception:  # noqa: BLE001 - unknown type or invalid config: nothing to approve
            raise ProposalError(f"node {node.id} has no valid code")
        texts = texts_for_node(wf, node, self.registry)
        if not texts:
            raise ProposalError(f"node {node.id} has no code")
        if all(self.code_gate.is_approved(t) for t in texts):
            raise ProposalError(f"the code of node {node.id} is already approved")
        if proposal.case.effect != node_type.effect(config):
            raise ProposalError("case.effect must equal the node's saved effect")
        # An inner node's title already names its box (`Box › Shouter`); its path says which one.
        title = f"{node.title or node.id} ({node.id})" if inside else node.title or node.id
        return title, texts, folder_text(wf, node, self.registry), folders_of(wf, node, self.registry)

    async def get(self, id: int) -> dict:
        row = await self.run_store.proposal_get(id)
        if row is None:
            raise ProposalNotFound(id)
        return await self._with_services(row)

    async def list(self, slug: str | None = None, status: str | None = None) -> list[dict]:
        return [await self._with_services(r) for r in await self.run_store.proposal_list(slug, status)]

    def _folders_of(self, row: dict) -> list:
        """The folders a code proposal names; for one of an older version, those of its node if that is still the same."""
        if (named := row["body"].get("folders")) is not None:
            return named
        try:
            with one_lookup():
                wf, node = self._code_node(self.workflow_store.load(row["workflow_slug"]), row["body"]["node_id"])
                same = node is not None and texts_for_node(wf, node, self.registry) == row["code"]
                return folders_of(wf, node, self.registry) if same else []
        except Exception:  # noqa: BLE001 - the workflow or the node is not what it was: its next folder is asked for again
            return []

    async def new_folders(self, id: int) -> list[str]:
        """The folders of the computer that approving this waiting proposal gives its workflow, or gives with another
        access, where they really are. Only code names one. Not from Telegram, nor from a locked device."""
        row = await self.run_store.proposal_get(id)
        if row is None or row["kind"] != "code" or row["status"] not in ("pending", "failed"):
            return []
        named = row["body"].get("folders")
        if named is None:  # of an older version, which did not say: whatever could name one counts
            return [A_FOLDER] if any("\nkind:folder\n" in t or t.startswith(("storage:folder\n", "{")) for t in row["code"]) else []
        return await self.code_gate.not_had(row["workflow_slug"], named)

    async def start_decision(self, id: int, approved: bool, via: str, page: int | None = None) -> bool:
        """Begin a decision in the background (an install can take minutes) and return at once;
        False when the proposal is gone, decided, already being decided, or `page` (the page the
        tap was on) is no longer its open page. The decision is held from the check on, so no
        renumber can supersede the page in between."""
        if id in self._deciding:
            return False
        self._deciding.add(id)  # no await since the check: the second caller is refused
        try:
            row = await self.run_store.proposal_get(id)
            if row is None or row["status"] not in ("pending", "failed") or (
                    page is not None and not await self._page_open(id, page)):
                self._deciding.discard(id)
                return False
            task = asyncio.create_task(self._decide_logged(id, approved, via, page))
        except BaseException:
            self._deciding.discard(id)
            raise
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        return True

    async def _decide_logged(self, id: int, approved: bool, via: str, page: int | None) -> None:
        try:  # start_decision holds the decision for this task
            await self._decide(id, approved, None, via, page=page)
        except ApprovalRefused as exc:  # pending, or rejected when final: the owner hears why where they tapped
            row = await self.run_store.proposal_get(id)
            if row is not None:
                await self.escalations.say(row["workflow_slug"], _flat(f"proposal {id}: {exc}")[:400])
        except (ProposalDecided, ProposalNotFound):
            log.info("proposal %s: decision ignored, already decided", id)
        except Exception:  # noqa: BLE001 - nothing may escape a background task
            log.exception("proposal %s: decision failed", id)
        finally:
            self._deciding.discard(id)

    async def _page_open(self, id: int, page: int) -> bool:
        """True when escalation `page` is a still open page of proposal `id`."""
        row = await self.run_store.esc_get(page)
        return (row is not None and row.get("kind") == "proposal" and row["ref"] == id
                and row["acked_at"] is None)

    async def close(self) -> None:
        tasks = list(self._background)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def decide(self, id: int, approved: bool, reason: str | None, via: str, *,
                     versions: dict | None = None, page: int | None = None,
                     keys: dict[str, str] | None = None, agents: dict | None = None,
                     notify: bool = True) -> dict:
        """`versions` (the numbers a dashboard row showed) or `page` (the bot page tapped) say what
        the approver saw; a master proposal is approved only when that is what it publishes.
        `keys` and `agents` (pasted on the approval page) go to an extra kind's `apply` only.
        ApprovalRefused: not applied (see its `final`). `notify=False`: the owner's own click, which
        opened no page: no page is closed or written to and the Operator gets no wake."""
        if id in self._deciding:
            raise ProposalDecided(id)
        self._deciding.add(id)  # no await since the check: the second caller is refused
        try:
            return await self._decide(id, approved, reason, via, versions=versions, page=page,
                                      keys=keys, agents=agents, notify=notify)
        finally:
            self._deciding.discard(id)

    async def _decide(self, id: int, approved: bool, reason: str | None, via: str, *,
                      versions: dict | None = None, page: int | None = None,
                      keys: dict[str, str] | None = None, agents: dict | None = None,
                      notify: bool = True) -> dict:
        row = await self.get(id)
        if row["status"] not in ("pending", "failed"):
            raise ProposalDecided(id)
        status, error, result, refusal = "rejected", None, None, None
        if approved and row["kind"] in self.extra_kinds:
            status = "approved"
            try:
                result = await self.extra_kinds[row["kind"]].apply(
                    row, keys=keys if via == "canvas" else None, agents=agents)
            except MissingKeys:
                if via != "canvas":  # keys are pasted only in TeamAI, never on the bot page
                    raise ApprovalRefused(422, "open TeamAI to paste the keys") from None
                raise
            except ApprovalRefused as exc:
                if not exc.final:
                    raise
                status, reason, refusal = "rejected", _flat(f"not applied: {exc}"), exc
        elif approved:
            status = "approved"
            try:
                result = await self._apply(row, versions=versions, page=page,
                                            approved_by="super" if via == "super" else "owner")
            except _NotApplied as exc:  # undone: the proposal stays as it was
                text = (f"proposal {id} was not applied: {_flat(str(exc))[:300]}. "
                        "It is still pending: tap Approve to retry or Reject.")
                await self.escalations.say(row["workflow_slug"], text)
                return {**await self.get(id), "not_applied": str(exc)}
            except (EnvError, RegistryError) as exc:  # retryable once the cause is fixed
                status, error = "failed", str(exc)
            except ProposalError as exc:  # cannot be applied any more: terminal
                status, reason = "rejected", str(exc)
        public = getattr(self.extra_kinds.get(row["kind"]), "public", None)
        if public is not None and reason:  # every reason of such a kind, as the Operator may read it
            reason = await public(reason)
        await self.run_store.proposal_decide(
            id, status, reason=reason, error=error, via=via, result=result
        )
        slug = row["workflow_slug"]
        if notify:
            if status == "failed":
                text = f"proposal {id} failed: {_flat(error)[:300]}. Tap Approve to retry or Reject."
                await self.escalations.retext("proposal", id, text)
                await self.escalations.say(slug, text)
            else:
                await self.escalations.close_ref("proposal", id, via)
            value = {"id": id, "status": status, "reason": error if status == "failed" else reason}
            if result:
                value.update(result)
            mode = (await self.run_store.get_workflow_settings(slug))["operator_mode"]
            await self.wake.enqueue(slug, "", PROPOSAL, None, value, mode)
        if refusal is not None:  # rejected for the record; the approver still hears why
            raise refusal
        return await self.get(id)

    async def _apply(self, row: dict, *, versions: dict | None = None, page: int | None = None,
                     approved_by: str = "owner") -> dict | None:
        """`approved_by`: who the published versions name as approving them ("super": the reviewer)."""
        if row["kind"] == "limits":
            proposal = LimitsProposal.model_validate(row["body"])
            problem = ceiling_problem(proposal.budget_usd, proposal.ceiling_usd)
            if problem:
                raise ProposalError(problem)
            slug = row["workflow_slug"]
            await self.run_store.set_limits(slug, proposal.budget_usd, proposal.ceiling_usd, by="owner")
            if self.run_limits is not None:
                await self.run_limits.limits_changed(slug)
            return None
        if row["kind"] == "registry":
            proposal = RegistryProposal.model_validate(row["body"])
            if self.registry_index is None:
                raise ProposalError("there is no registry to sort nodes into")
            async with self.library_lock:  # serialised with a node proposal's check, publish and apply
                for name in proposal.assign:
                    if self.library.latest(name) is None:
                        raise ProposalError(f"{name} is not a library node")
                self.registry_index.apply(proposal.assign, proposal.families, move=True)
            return None
        if row["kind"] == "code":
            await self.code_gate.approve(row["code"], via=f"proposal:{row['id']}")
            await self.code_gate.add_folders(row["workflow_slug"], self._folders_of(row))
            return None
        if row["kind"] == "sites":
            await self._apply_sites(SitesProposal.model_validate(row["body"]))
            return None
        if row["kind"] == "master":
            return await self._apply_master(row, versions=versions, page=page, approved_by=approved_by)
        if row["kind"] == "group":
            return await self._apply_group(row)
        if row["kind"] == "service_stop":
            return self._apply_service_stop(row)
        if row["kind"] == "box_agent":
            return await self._apply_box_agent(row)
        if row["kind"] == "profile":
            return await self._apply_profile(row)
        proposal = _StoredNodeProposal.model_validate(row["body"])
        spec = proposal.spec
        async with self.library_lock:
            # Published already, and the backend stopped before the decision was stored: the
            # proposal id in the version makes approving again a no-op instead of a second version.
            done = next((v for v in self.library.versions()
                         if v.spec.name == spec.name and (v.proposal or {}).get("id") == row["id"]), None)
            if done is not None:
                if self.registry_index is not None:  # stopped between the publish and the index write
                    self._apply_published(proposal, done.version)
                return {"type": done.type_key, "version": done.version}
            await self.envs.ensure(spec.packages)
            # Checked again after the install, with no await before the publish.
            if proposal.replaces is None:
                if self.library.latest(spec.name) is not None:
                    raise ProposalError(f"a node named {spec.name} was added meanwhile")
            else:
                try:
                    self.library.get(spec.name, proposal.replaces)
                except KeyError:
                    raise ProposalError(f"{spec.name} v{proposal.replaces} no longer exists")
            self._check_runpod_keys(proposal)  # the catalog may have changed since the proposal
            change = (_registry_change(self.registry_index, spec.name, proposal.entry(), proposal.family_description)
                      if self.registry_index is not None else ({}, {}))
            if change[0]:  # another proposal may have claimed the pair since
                self.registry_index.check(*change)
            if self.service_store is not None:
                try:  # an existing entry is kept; providers first, as the services name them
                    for pid, provider in proposal.new_providers.items():
                        self.service_store.add_provider_if_missing(pid, provider.model_dump(exclude_none=True))
                    for sid, fields in proposal.new_services.items():
                        self.service_store.add_if_missing(sid, fields.model_dump(exclude_none=True))
                except CatalogEditError as exc:  # e.g. a provider a new service names was deleted
                    raise ProposalError(str(exc))
            try:
                version = publish_version(
                    self.library, self.envs, self.registry, self.secrets, spec, services=self.services,
                    proposal={"id": row["id"], "case": proposal.case.model_dump(), "replaces": proposal.replaces},
                    proposed_by=f"operator:{row['workflow_slug']}", proposed_at=row["created"], approved_by=approved_by,
                    index=self.registry_index,
                )
            except KindError as exc:  # a master took the name meanwhile
                raise ProposalError(str(exc))
            if change[0]:
                self.registry_index.apply(*change)
        return {"type": version.type_key, "version": version.version}

    async def _apply_sites(self, proposal: SitesProposal) -> None:
        """The service as it is now, with the new sites, written in the file it lives in."""
        if self.service_store is None:
            raise ProposalError("there is no service catalog to write")
        async with self.library_lock:  # serialised with a node proposal's service writes
            have = self.services.find(proposal.service)
            if have is None:
                raise ProposalError(f"service {proposal.service} no longer exists")
            fields = {**have.model_dump(exclude={"id"}, exclude_none=True), "sites": proposal.sites}
            try:
                self.service_store.put_service(proposal.service, fields, self.services.source(proposal.service))
            except CatalogEditError as exc:
                raise ProposalError(str(exc))

    def _apply_published(self, proposal: NodeProposal, version: int) -> None:
        """Writes the entry of a version published before a crash; the error says the version
        is out already when another name took the pair meanwhile."""
        index = self.registry_index
        assign, families = _registry_change(index, proposal.spec.name, proposal.entry(), proposal.family_description)
        if not assign:
            return
        try:
            index.apply(assign, families)
        except RegistryError as exc:
            entry = assign[proposal.spec.name]
            other = index.name_for(entry.family, entry.variant)
            if other is None or other == proposal.spec.name:
                raise
            raise RegistryError(f"v{version} of {proposal.spec.name} is published; "
                                f"{entry.family}[{entry.variant}] is now held by {other}") from exc
