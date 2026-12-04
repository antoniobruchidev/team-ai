"""The packet: everything a reviewer reads about one approval request, assembled by TeamAI from
its own records. The reviewer sees nothing else.

Who wrote what is kept apart: `facts` are TeamAI's records, `claims` the requester's own words,
`blocks` the code asked for, `summary` the page TeamAI would have sent the owner. Every string a
request supplied is data: in `text()` no line of it can read as a section heading, and none of it
comes before the `REQUEST` heading. Secret values never enter a packet; a value found in a request
is shown as `<secret NAME>`.

Building a packet has no side effects: it only reads stores, the library and the live run.
"""

from __future__ import annotations

import difflib
import json
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from app.engine.paid import _paid
from app.superop.scan import Flag, scan_code, scan_text

log = logging.getLogger(__name__)

HEADINGS = [
    "REQUEST",
    "WHAT TEAMAI KNOWS",
    "GOAL OF THE WORKFLOW",
    "CODE",
    "THE REQUESTER'S CLAIMS (written by the agent asking; not verified)",
    "SCAN FLAGS (mechanical; a clean scan is not evidence of safety)",
]
MAX_CHARS = 60_000
CUT_LINE = "PACKET CUT: too long to review whole"
VALUE_MAX = 2000  # a write's or a test's input, a test log: longer ones are cut and marked
MARK = "==="  # this module's sub-headings inside a section
# A line of request text whose start reads as one of these is quoted with "> ".
_FORGEABLE = tuple(h.split(" (")[0] for h in HEADINGS) + ("PACKET CUT", MARK)
_NEWLINES = re.compile(r"\r\n|\r|\n")  # the scan's line breaks: numbering agrees with its flags
_PY_HEAD = (re.compile(r"effect:(read|write)\Z"), re.compile(r"network:on\Z"), re.compile(r"lan:on\Z"),
            re.compile(r"limits:.*\Z"))
_WIRE = "storage-wire\n"
_JSON_TYPES = {"docker_service", "app_service", "codespace"}
_EXPRESSION_TYPES = {"condition", "guard", "loop"}


class PacketError(Exception):
    """The request cannot be packed: it is gone, decided, or no longer reads. The caller passes."""


# ---- text helpers ---------------------------------------------------------------------------


def _lines(text: str) -> list[str]:
    return _NEWLINES.split(text)


def _show(line: str) -> str:
    """One line with every control, format and line/paragraph separator character made visible
    as <U+XXXX> (a tab stays): nothing in it can break a line or reorder what is read."""
    out = []
    for c in line:
        if c != "\t" and unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp"):
            out.append(f"<U+{ord(c):04X}>")
        else:
            out.append(c)
    return "".join(out)


def _forged(line: str) -> bool:
    folded = unicodedata.normalize("NFKC", line).lstrip().upper()
    return folded.startswith(_FORGEABLE)


def _theirs(text: str) -> list[str]:
    """Request text as packet lines: made visible, and quoted where a line could pass for a heading."""
    out = []
    for raw in _lines(str(text)):
        line = _show(raw)
        out.append("> " + line if _forged(line) else line)
    return out


def _json(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, default=str)


def _numbered(code: str) -> list[str]:
    return [f"{i:>5} | {_show(line)}" for i, line in enumerate(_lines(code), 1)]


def _diff(previous: str, code: str) -> list[str]:
    rows = difflib.unified_diff(_lines(previous), _lines(code), "previous", "new", lineterm="")
    out = []
    for row in rows:
        line = _show(row)
        out.append("  " + ("> " + line if _forged(line) else line))
    return out or ["  (no difference)"]


def _cut_value(value: Any) -> Any:
    """The value, or when it is longer than VALUE_MAX characters (as text, or as JSON), its start, marked."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    if len(text) <= VALUE_MAX:
        return value
    return {"cut": True, "length": len(text), "start": text[:VALUE_MAX]}


class _Masker:
    """Replaces each secret value found in a string with `<secret NAME>`. A value spanning lines is
    replaced one line at a time, so code keeps its line count (and the scan's line numbers)."""

    def __init__(self, secrets) -> None:
        pairs: list[tuple[str, str]] = []
        if secrets is not None:
            values = secrets.get_many(sorted(secrets.names()))
            for name, value in values.items():
                pieces = value.splitlines() if ("\n" in value or "\r" in value) else [value]
                pairs += [(p, name) for p in pieces if len(p) >= 4]
        self.pairs = sorted(pairs, key=lambda p: len(p[0]), reverse=True)

    def __call__(self, value: Any) -> Any:
        if isinstance(value, str):
            for piece, name in self.pairs:
                if piece in value:
                    value = value.replace(piece, f"<secret {name}>")
            return value
        if isinstance(value, dict):
            return {self(k): self(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self(v) for v in value]
        return value


# ---- the packet -----------------------------------------------------------------------------


@dataclass
class Packet:
    review_id: int
    kind: str  # proposal | write | test
    slug: str
    summary: str  # the page text the owner would have been sent, generated by TeamAI
    goal: dict  # {"objective": str, "criteria": list[str]}
    facts: dict  # what TeamAI itself knows
    blocks: list[dict]  # [{"name", "language", "code", "previous"}]
    claims: dict[str, str]  # the requester's own words
    flags: list[dict]  # [{"id", "rule", "where", "line", "text"}], ids from 1
    versions: dict | None = None  # a master proposal's numbers as read now, passed back at approval
    cut: bool = False  # text() is cut at MAX_CHARS

    def _whole(self) -> str:
        out = [HEADINGS[0],
               f"review: {self.review_id}",
               f"kind: {self.kind}",
               "workflow: " + _show(json.dumps(self.slug, ensure_ascii=False)),
               "The page TeamAI would have sent the owner. TeamAI wrote it from its records; it quotes "
               "request text (titles, inputs, the requester's reasons) inside it:"]
        out += _theirs(self.summary) if self.summary else ["(no page is open for this request)"]

        out += ["", HEADINGS[1]]
        for key, value in self.facts.items():
            first, *rest = _json(value).split("\n")
            out.append(f"{key}: {_show(first)}")
            out += [("> " + _show(r)) if _forged(_show(r)) else _show(r) for r in rest]

        out += ["", HEADINGS[2]]
        out += ["objective: " + _show(json.dumps(self.goal.get("objective", ""), ensure_ascii=False)),
                "criteria: " + _show(json.dumps(self.goal.get("criteria", []), ensure_ascii=False))]

        out += ["", HEADINGS[3]]
        if not self.blocks:
            out.append("(no code in this request)")
        for i, b in enumerate(self.blocks, 1):
            name = _show(json.dumps(b["name"], ensure_ascii=False))
            out.append(f"{MARK} block {i} of {len(self.blocks)}: {name} ({b['language']}) {MARK}")
            if b.get("previous") is None:
                out.append(f"{MARK} the code asked for (TeamAI has no code it replaces) {MARK}")
                out += _numbered(b["code"])
                continue
            out.append(f"{MARK} previous: the code it replaces {MARK}")
            out += _numbered(b["previous"])
            out.append(f"{MARK} new: the code asked for {MARK}")
            out += _numbered(b["code"])
            out.append(f"{MARK} diff, previous to new {MARK}")
            out += _diff(b["previous"], b["code"])

        out += ["", HEADINGS[4]]
        if not self.claims:
            out.append("(none)")
        for key, value in self.claims.items():
            out.append(f"{MARK} {_show(key)} {MARK}")
            out += _theirs(value)

        out += ["", HEADINGS[5]]
        if not self.flags:
            out.append("none")
        for f in self.flags:
            at = f" line {f['line']}" if f["line"] is not None else ""
            out.append(f"#{f['id']} {f['rule']} in {_show(str(f['where']))}{at}: {_show(f['text'])}")
        return "\n".join(out)

    def text(self) -> str:
        """The packet as the reviewer reads it, at most MAX_CHARS characters."""
        whole = self._whole()
        self.cut = len(whole) > MAX_CHARS
        if not self.cut:
            return whole
        head = whole[: MAX_CHARS - len(CUT_LINE) - 1]
        if (nl := head.rfind("\n")) > 0:
            head = head[:nl]  # whole lines only
        return head + "\n" + CUT_LINE


@dataclass
class _Parts:
    facts: dict
    blocks: list[dict] = field(default_factory=list)  # with "sites", "folders", "python" for the scan
    claims: dict = field(default_factory=dict)
    texts: list[tuple[str, str]] = field(default_factory=list)  # (where, text) scanned as free text
    versions: dict | None = None


# ---- building -------------------------------------------------------------------------------


async def build_packet(review: dict, *, proposals, run_store, manager, tester, workflows, escalations) -> Packet:
    """The packet for one review. PacketError when the request vanished, was decided meanwhile, or
    cannot be read; nothing is written, opened or started."""
    try:
        return await _build(review, proposals=proposals, run_store=run_store, manager=manager,
                            tester=tester, workflows=workflows)
    except PacketError:
        raise
    except Exception as exc:  # noqa: BLE001 - one clear error the caller turns into "pass"
        log.exception("review %s: the packet could not be built", review.get("id"))
        raise PacketError(f"the request could not be read: {type(exc).__name__}: {exc}") from exc


async def _build(review, *, proposals, run_store, manager, tester, workflows) -> Packet:
    kind, ref, slug = review["kind"], review["ref"], review["slug"]
    mask = _Masker(getattr(proposals, "secrets", None))
    if kind == "proposal":
        parts = await _proposal(ref, slug, proposals, run_store, workflows)
    elif kind == "write":
        parts = await _write(ref, slug, proposals, run_store, manager, mask)
    elif kind == "test":
        parts = await _test(ref, slug, proposals, run_store, tester)
    else:
        raise PacketError(f"no packet for a {kind} request")
    pages = await run_store.esc_open_ref(kind, ref)
    summary = mask(pages[-1]["text"]) if pages else ""
    goal = mask(_goal(workflows, slug))
    facts = mask(parts.facts)
    claims = {str(k): str(v) for k, v in mask(parts.claims).items()}

    blocks, found = [], []
    for b in parts.blocks:
        code = mask(b["code"])
        previous = None if b.get("previous") is None else mask(b["previous"])
        name = mask(b["name"])
        blocks.append({"name": name, "language": b["language"], "code": code, "previous": previous})
        found += scan_code(code, where=name, sites=b.get("sites", ()), folders=b.get("folders", ()),
                           python=b.get("python", False))
    for key, value in claims.items():
        found += scan_text(value, where=key)
    for where, text in parts.texts:
        found += scan_text(mask(text), where=mask(where))
    if goal["objective"] or goal["criteria"]:
        found += scan_text("\n".join([goal["objective"], *goal["criteria"]]), where="goal")
    flags = [_flag(i, f) for i, f in enumerate(found, 1)]

    packet = Packet(review_id=review["id"], kind=kind, slug=slug, summary=summary, goal=goal, facts=facts,
                    blocks=blocks, claims=claims, flags=flags, versions=parts.versions)
    packet.cut = len(packet._whole()) > MAX_CHARS
    return packet


def _flag(i: int, f: Flag) -> dict:
    return {"id": i, "rule": f.rule, "where": f.where, "line": f.line, "text": f.text}


def _goal(workflows, slug: str) -> dict:
    try:
        wf = workflows.load(slug)
    except Exception:  # noqa: BLE001 - no workflow to read: no goal
        return {"objective": "", "criteria": []}
    node = next((n for n in wf.nodes if n.type == "goal"), None)
    cfg = node.config if node is not None and isinstance(node.config, dict) else {}
    return {"objective": str(cfg.get("objective") or ""), "criteria": [str(c) for c in cfg.get("criteria") or []]}


def _node_row(node) -> dict | None:
    if node is None:
        return None
    return {"id": node.id, "type": node.type, "title": node.title or ""}


def _spec_sites(services, ids, new: dict | None = None) -> list[str]:
    """The sites a node using these services may reach: the catalog's, and a new service's as asked."""
    sites: list[str] = []
    for sid in ids:
        info = services.find(sid) if services is not None else None
        if info is not None:
            sites += list(info.sites or [])
        fields = (new or {}).get(sid)
        if fields is not None:
            sites += list(fields.sites or [])
    return list(dict.fromkeys(sites))


def _storage_inside(spec) -> list[str]:
    return [f"/storage/{p.name}" for p in spec.inputs if p.type == "storage"]


def _test_facts(test: dict | None) -> dict | None:
    """What the test a proposal names showed, its log cut."""
    if test is None:
        return None
    return {k: (_cut_value(v) if k in ("log", "outputs", "inputs") else v) for k, v in test.items()}


# ---- proposals ------------------------------------------------------------------------------


async def _proposal(ref: int, slug: str, proposals, run_store, workflows) -> _Parts:
    row = await run_store.proposal_get(ref)
    if row is None:
        raise PacketError(f"proposal {ref} no longer exists")
    if row["workflow_slug"] != slug:
        raise PacketError(f"proposal {ref} is not a proposal of {slug}")
    if row["status"] not in ("pending", "failed"):
        raise PacketError(f"proposal {ref} is already {row['status']}")
    kind = row["kind"]
    builder = {
        "code": _code, "node": _node, "master": _master, "registry": _registry, "sites": _sites,
        "group": _group, "service_stop": _service_stop, "box_agent": _box_agent, "profile": _profile,
        "limits": _limits,
    }.get(kind, _other)
    parts = await builder(row, slug, proposals, run_store, workflows)
    parts.facts = {"proposal_kind": kind, "proposal_id": ref, "status": row["status"], **parts.facts}
    if row["status"] == "failed" and row.get("error"):
        parts.facts["last_install_error"] = row["error"]
    return parts


def _py_head(text: str) -> tuple[list[str], str]:
    """A python_code node's approved text is a generated header (`effect:`, then `network:on`,
    `lan:on`, `limits:` as set) and its code: split them, so code lines number as in the editor."""
    lines = text.split("\n")
    head: list[str] = []
    for i, pattern in enumerate(_PY_HEAD):
        if lines and len(lines) > 1 and pattern.match(lines[0]):
            head.append(lines.pop(0))
        elif i == 0:
            return [], text  # not a header: show it whole
    return head, "\n".join(lines)


def _code_blocks(texts: list[str], node_id: str, node_type: str | None, sites: list[str],
                 folders: list[str]) -> tuple[list[dict], list[str]]:
    """A node's code texts as blocks (its storage wires left out: the facts name its folders), and
    the generated header of a python_code node's text."""
    codes = [t for t in texts if not t.startswith(_WIRE)]
    blocks, header = [], []
    for i, text in enumerate(codes, 1):
        name = f"node:{node_id}" if len(codes) == 1 else f"node:{node_id}#{i}"
        if node_type == "python_code":
            head, code = _py_head(text)
            header += head
            blocks.append({"name": name, "language": "python", "code": code, "previous": None,
                           "sites": sites, "folders": folders, "python": True})
        elif node_type in _EXPRESSION_TYPES:
            blocks.append({"name": name, "language": "expression", "code": text, "previous": None,
                           "sites": sites, "folders": folders, "python": True})
        else:
            language = "json" if node_type in _JSON_TYPES else "text"
            blocks.append({"name": name, "language": language, "code": text, "previous": None,
                           "sites": sites, "folders": folders, "python": False})
    return blocks, header


async def _code(row, slug, proposals, run_store, workflows) -> _Parts:
    from app.engine.wiring import storage_wiring, texts_for_node
    from app.library.proposals import CodeProposal, _limits_text, folder_text
    from app.nodes.base import network_text

    proposal = CodeProposal.model_validate(row["body"])
    texts = list(row["code"] or [])
    facts: dict = {"what": "run new code", "node": None}
    folders: list[str] = []
    node_type_name = None
    try:
        wf = workflows.load(slug)
        graph, node = proposals._code_node(wf, proposal.node_id)
    except Exception:  # noqa: BLE001 - the workflow no longer reads: the stored texts still do
        graph, node = None, None
    if node is not None:
        node_type_name = node.type
        facts["node"] = _node_row(node)
        registry = proposals.registry
        try:
            node_type = registry.get(node.type)
            config = registry.parse_config(node.type, node.config)
            facts["effect"] = node_type.effect(config)
            facts["network"] = network_text(*node_type.network(config)) or "none"
            facts["limits"] = _limits_text(getattr(config, "limits", None)) or "default"
        except Exception:  # noqa: BLE001 - a node that no longer parses: said so
            facts["node_problem"] = "the node's saved config no longer reads"
        facts["folders"] = folder_text(graph, node, registry) or "none"
        try:
            wires = storage_wiring(graph, node.id, registry)
            folders = [w.path for w in wires if w.kind == "folder"] + [f"/storage/{w.port}" for w in wires]
            facts["saved_node_holds_this_code"] = texts_for_node(graph, node, registry) == texts
        except Exception:  # noqa: BLE001
            facts["saved_node_holds_this_code"] = False
    else:
        facts["node_problem"] = f"no node {proposal.node_id} in the saved workflow now"
    facts["secrets"] = []
    facts["packages"] = []
    blocks, header = _code_blocks(texts, proposal.node_id, node_type_name, [], folders)
    if header:
        facts["python_header"] = header
    facts["storage_wires_approved"] = sum(1 for t in texts if t.startswith(_WIRE))
    return _Parts(facts=facts, blocks=blocks, claims={"why": proposal.case.why, "reach": proposal.case.reach})


def _library_code(proposals, name: str, version: int) -> str | None:
    try:
        return proposals.library.get(name, version).spec.code
    except Exception:  # noqa: BLE001 - deleted or unreadable: nothing to compare with
        return None


async def _node(row, slug, proposals, run_store, workflows) -> _Parts:
    from app.library.proposals import _limits_text, _StoredNodeProposal
    from app.nodes.base import network_text

    proposal = _StoredNodeProposal.model_validate(row["body"])
    spec = proposal.spec
    full = await proposals.get(row["id"])
    replaces = proposal.replaces
    previous = None
    facts: dict = {
        "what": (f"add library node {spec.name}" if replaces is None
                 else f"change library node {spec.name} (a new version, replacing v{replaces})"),
        "registry_name": full.get("registry_name"),
        "effect": spec.effect,
        "network": network_text(spec.network, spec.lan) or "none",
        "host_ports": list(spec.host_ports),
        "limits": _limits_text(spec.limits) or "default",
        "timeout_minutes": spec.timeout_minutes,
        "secrets": [*spec.secrets, *proposals._service_key_names(proposal)],
        "packages": list(spec.packages),
        "services": proposals._services_text(proposal, whole=True) if spec.services else "none",
        "service_entries": full.get("services") or [],
        "new_providers": {pid: f.model_dump(mode="json") for pid, f in proposal.new_providers.items()},
        "ports": {"inputs": [{"name": p.name, "type": p.type} for p in spec.inputs],
                  "outputs": [{"name": p.name, "type": p.type} for p in spec.outputs]},
        "test": _test_facts(full.get("test")),
    }
    if replaces is not None:
        try:
            old = proposals.library.get(spec.name, replaces).spec
            previous = old.code
            facts["replaced_version"] = {
                "version": replaces, "effect": old.effect, "network": network_text(old.network, old.lan) or "none",
                "host_ports": list(old.host_ports), "secrets": list(old.secrets), "packages": list(old.packages),
                "services": list(old.services), "limits": _limits_text(old.limits) or "default",
                "timeout_minutes": old.timeout_minutes}
        except Exception:  # noqa: BLE001
            facts["replaced_version"] = f"v{replaces} could not be read"
    if proposal.entry() is not None:
        facts["registry_pair"] = f"{proposal.family}[{proposal.variant}]"
    sites = _spec_sites(proposals.services, spec.services, proposal.new_services)
    facts["sites"] = sites
    block = {"name": f"node:{spec.name}", "language": "python", "code": spec.code, "previous": previous,
             "sites": sites, "folders": _storage_inside(spec), "python": True}
    claims = {"why": proposal.case.why, "reach": proposal.case.reach, "title": spec.title,
              "description": spec.description}
    if proposal.family_description:
        claims["family_description"] = proposal.family_description
    return _Parts(facts=facts, blocks=[block], claims=claims)


def _folder_paths(text: str) -> list[str]:
    """The paths of a `folder: <path> (<access>). folder: ...` text."""
    return [m.group(1) for m in re.finditer(r"folder: (.*?) \((?:read|write|read-write)\)", text or "")]


async def _master(row, slug, proposals, run_store, workflows) -> _Parts:
    from app.library.proposals import MasterProposal, NodeProposal
    from app.library.spec import DRAFT_PREFIX
    from app.nodes.builtin.agent_step import AgentStepConfig

    proposal = MasterProposal.model_validate(row["body"])
    spec = proposal.spec
    full = await proposals.get(row["id"])
    body = row["body"] or {}
    facts: dict = {
        "what": (f"add master node {spec.name}" if proposal.replaces is None
                 else f"change master node {spec.name} (a new version, replacing v{proposal.replaces})"),
        "registry_name": full.get("registry_name"),
        "publishes": [v["registry_name"] for v in full.get("versions") or []],
        "moves": full.get("moves"),
        "changes_inside": full.get("changes"),
        "services": full.get("services") or [],
        "test": _test_facts(full.get("test")),
    }
    # The box as the workflow holds it now, as the page computed it.
    folders: dict[str, str] = {}
    base = None
    try:
        wf, box = proposals._box_moved(proposals._load(slug), proposal)
        folders = proposals._inner_folders(spec, wf, box)
        if box is not None:
            base = proposals._inside_of(next(x for x in wf.nodes if x.id == box))
    except Exception as exc:  # noqa: BLE001 - said in the facts
        facts["workflow_problem"] = str(exc)
    if base is None and proposal.box is None and proposal.group_nodes is None and proposal.replaces is not None:
        try:
            base = proposals.library.get(spec.name, proposal.replaces).spec.graph
        except Exception:  # noqa: BLE001
            base = None

    inside = proposals.tester.inside(spec) if proposals.tester is not None else []
    facts["effect"] = "write" if any(i.spec.effect == "write" for i in inside) else "read"
    rows = []
    for inner in inside:
        try:
            if inner.draft:
                node = proposals._draft_proposal(proposal, inner.type[len(DRAFT_PREFIX):])
            else:
                node = NodeProposal(case=proposal.case.model_copy(update={"effect": inner.spec.effect}),
                                    spec=inner.spec, test_id=proposal.test_id)
            asks = proposals._node_facts(node, folders.get(inner.path, ""), draft=inner.draft)
        except Exception as exc:  # noqa: BLE001
            asks = f"could not be read: {exc}"
        rows.append({"path": inner.path, "label": inner.label, "draft": inner.draft, "asks": asks})
    facts["inside"] = rows
    steps = {}
    for path, step in (proposals.tester.agent_steps(spec).items() if proposals.tester is not None else []):
        name = AgentStepConfig.model_validate(step.config).profile
        profile = await proposals.profiles.get(name) if (name and proposals.profiles is not None) else None
        steps[path] = {"profile": name, "tools": profile.tools if profile else None,
                       "actions": profile.actions if profile else None}
    if steps:
        facts["agent_steps"] = steps

    blocks: list[dict] = []
    claims = {"why": proposal.case.why, "reach": proposal.case.reach, "title": spec.title,
              "description": spec.description}
    paths_folders = {p: _folder_paths(t) for p, t in folders.items()}
    for draft in full.get("drafts") or []:
        key = draft["key"]
        dspec = spec.drafts.get(key)
        if dspec is None:
            continue
        sites = _spec_sites(proposals.services, dspec.services)
        dfolders = [f for p in draft.get("paths", []) for f in paths_folders.get(p, [])] + _storage_inside(dspec)
        against = draft.get("against") or []
        common = {"language": "python", "code": dspec.code, "sites": sites, "folders": dfolders, "python": True}
        if not against:
            blocks.append({"name": f"draft:{key}", "previous": None, **common})
        for group in against:
            name = f"draft:{key}" if len(against) == 1 else \
                f"draft:{key} (vs v{group['version']} at {', '.join(group['paths'])})"
            blocks.append({"name": name, "previous": _library_code(proposals, draft["name"], group["version"]),
                           **common})
        claims[f"draft {key} title"] = dspec.title
        claims[f"draft {key} description"] = dspec.description
    graph = json.dumps(spec.graph.model_dump(mode="json"), indent=2, sort_keys=True)
    previous = None if base is None else json.dumps(base.model_dump(mode="json"), indent=2, sort_keys=True)
    blocks.append({"name": "graph", "language": "json", "code": graph, "previous": previous,
                   "sites": [], "folders": [], "python": False})
    if proposal.family_description:
        claims["family_description"] = proposal.family_description
    for path, names in proposal.group_names.items():
        if names.title:
            claims[f"group {path} title"] = names.title
    return _Parts(facts=facts, blocks=blocks, claims=claims, versions=body.get("versions"))


async def _registry(row, slug, proposals, run_store, workflows) -> _Parts:
    body = row["body"] or {}

    def pair(e: dict) -> str:
        return f"{e.get('family')}[{e.get('variant')}]"

    families = body.get("families") or {}
    was_families = body.get("families_was") or {}
    facts = {
        "assign": {name: pair(e) for name, e in (body.get("assign") or {}).items()},
        "was": {name: pair(e) for name, e in (body.get("was") or {}).items()},
        "new_families": sorted(f for f in families if f not in was_families),
        "changed_family_descriptions": sorted(was_families),
    }
    claims = {"reason": body.get("reason", "")}
    for f, d in families.items():
        claims[f"family {f} description"] = d
    for f, d in was_families.items():
        claims[f"family {f} description before"] = d
    return _Parts(facts=facts, claims=claims)


async def _sites(row, slug, proposals, run_store, workflows) -> _Parts:
    body = row["body"] or {}
    have = proposals.services.find(body.get("service", "")) if proposals.services is not None else None
    facts = {"service": body.get("service"), "sites_asked": body.get("sites") or [],
             "sites_was": body.get("was") or [], "sites_now": list(have.sites) if have is not None else None}
    return _Parts(facts=facts, claims={"reason": body.get("reason", "")})


async def _group(row, slug, proposals, run_store, workflows) -> _Parts:
    body = row["body"] or {}
    try:
        nodes = {x.id: x for x in workflows.load(slug).nodes}
    except Exception:  # noqa: BLE001
        nodes = {}
    facts = {"nodes": [_node_row(nodes.get(i)) or {"id": i, "missing": True} for i in body.get("nodes") or []],
             "note": "nothing inside changes: every node runs as before"}
    return _Parts(facts=facts, claims={"why": body.get("why", ""), "title": body.get("title", "")})


async def _service_stop(row, slug, proposals, run_store, workflows) -> _Parts:
    body = row["body"] or {}
    runs = getattr(proposals, "runs", None)
    live = runs.live_run(body.get("run_id")) if runs is not None else None
    node = None
    if live is not None and live.slug == slug:
        node = next((x for x in live.workflow.nodes if x.id == body.get("node_id")), None)
    facts = {"run_id": body.get("run_id"), "node_id": body.get("node_id"), "minutes": body.get("minutes"),
             "run_live": live is not None and live.slug == slug, "node": _node_row(node)}
    return _Parts(facts=facts, claims={"why": body.get("why", "")})


async def _box_agent(row, slug, proposals, run_store, workflows) -> _Parts:
    body = row["body"] or {}
    facts: dict = {"box": body.get("node"), "profile": body.get("profile"), "was": body.get("was")}
    try:
        _, box = proposals._with_box_agent(workflows.load(slug), body.get("node", ""), None)
        facts["box_node"] = _node_row(box)
        facts["agent_now"] = None if box.agent is None else box.agent.model_dump(mode="json")
    except Exception as exc:  # noqa: BLE001
        facts["box_problem"] = str(exc)
    name = body.get("profile")
    profile = await proposals.profiles.get(name) if (name and proposals.profiles is not None) else None
    facts["profile_actions"] = profile.actions if profile is not None else None
    facts["profile_tools"] = profile.tools if profile is not None else None
    return _Parts(facts=facts, claims={"why": body.get("why", ""), "instructions": body.get("instructions", "")})


async def _profile(row, slug, proposals, run_store, workflows) -> _Parts:
    from app.agents.profiles import agent_step_uses, box_agent_uses

    body = row["body"] or {}
    name = body.get("name", "")
    now = await proposals.profiles.get(name) if proposals.profiles is not None else None
    facts = {"profile": name, "actions_asked": body.get("actions") or [], "actions_was": body.get("was"),
             "actions_now": None if now is None else now.actions, "tools_now": None if now is None else now.tools}
    try:
        facts["used_by_box_agents"] = [list(u) for u in box_agent_uses(workflows, name)]
        facts["used_by_agent_steps"] = [list(u) for u in agent_step_uses(workflows, name, proposals.registry)]
    except Exception:  # noqa: BLE001
        facts["used_by"] = "could not be read"
    return _Parts(facts=facts, claims={"why": body.get("why", "")})


async def _limits(row, slug, proposals, run_store, workflows) -> _Parts:
    body = row["body"] or {}
    now = await run_store.get_workflow_settings(slug)
    facts = {"budget_usd_asked": body.get("budget_usd"), "ceiling_usd_asked": body.get("ceiling_usd"),
             "budget_usd_now": now.get("budget_usd"), "ceiling_usd_now": now.get("ceiling_usd")}
    return _Parts(facts=facts, claims={"reason": body.get("reason", "")})


async def _other(row, slug, proposals, run_store, workflows) -> _Parts:
    """A kind never reviewed (the deploy kinds): what is stored, no code."""
    return _Parts(facts={"stored": row["body"]})


# ---- write approvals ------------------------------------------------------------------------


async def _write(ref: int, slug: str, proposals, run_store, manager, mask) -> _Parts:
    row = await run_store.write_approval_get(ref)
    if row is None:
        raise PacketError(f"write approval {ref} no longer exists")
    if row["workflow_slug"] != slug:
        raise PacketError(f"write approval {ref} is not one of {slug}")
    if row["status"] != "pending":
        raise PacketError(f"write approval {ref} is already {row['status']}")
    live = manager.live_run(row["run_id"])
    if live is None or live.slug != slug:
        raise PacketError(f"the run of write approval {ref} has ended")
    asked = [e for e in await run_store.events(row["run_id"])
             if e.type == "write_approval_requested" and e.payload.get("approval_id") == ref]
    if len(asked) != 1:
        raise PacketError(f"write approval {ref} has no request on record")
    payload = asked[0].payload
    node = next((x for x in live.workflow.nodes if x.id == row["node_id"]), None)
    inputs = mask(json.loads(row["inputs"]) if row["inputs"] else {})
    config = payload.get("config") or {}
    settings = await run_store.get_workflow_settings(slug)
    try:
        paid = _paid(node, live.registry, manager.catalog, manager.services) if node is not None else None
    except Exception:  # noqa: BLE001
        paid = None
    facts = {
        "run_id": row["run_id"],
        "node": _node_row(node) or {"id": row["node_id"], "missing": True},
        "iteration": row["iteration"],
        "spends_money": paid,
        "price": payload.get("quote"),
        "budget_usd": settings.get("budget_usd"),
        "ceiling_usd": settings.get("ceiling_usd"),
        "cost_so_far_usd": live.cost,
        "network": manager._network_text(live, row["node_id"]) or "none",
        "summary": payload.get("summary"),
        "config": config,
        "inputs": {port: _cut_value(v) for port, v in inputs.items()},
    }
    if not payload.get("quote"):
        facts["price"] = None
    texts = [(f"input:{port}", v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str))
             for port, v in inputs.items()]
    texts.append(("config", json.dumps(config, ensure_ascii=False, default=str)))
    if node is not None and node.title:
        texts.append(("node title", node.title))
    blocks: list[dict] = []
    if node is not None:
        try:
            node_type = live.registry.get(node.type)
            code_texts = node_type.code_texts(live.registry.parse_config(node.type, node.config))
            blocks, _ = _code_blocks(list(code_texts), node.id, node.type, [], [])
        except Exception:  # noqa: BLE001 - a node with no readable code: none shown
            blocks = []
    return _Parts(facts=facts, blocks=blocks, texts=texts)


# ---- tests ----------------------------------------------------------------------------------


async def _test(ref: int, slug: str, proposals, run_store, tester) -> _Parts:
    from app.library.node_tests import TestRequest
    from app.library.proposals import _limits_text
    from app.library.spec import MasterSpec
    from app.nodes.base import network_text

    row = await run_store.test_get(ref)
    if row is None:
        raise PacketError(f"test {ref} no longer exists")
    if row["workflow_slug"] != slug:
        raise PacketError(f"test {ref} is not a test of {slug}")
    if row["status"] != "waiting":
        raise PacketError(f"test {ref} is already {row['status']}")
    request = TestRequest.model_validate(row["body"])
    try:
        spec, type_key = tester._target(request)
    except ValueError as exc:
        raise PacketError(f"test {ref}: {exc}") from exc
    new = request.new_services
    facts: dict = {}
    blocks: list[dict] = []
    claims: dict = {}
    if isinstance(spec, MasterSpec):
        facts["target"] = {"box": spec.name}
        facts["asks"] = tester.approval_needed_box(spec, new=new)
        facts["inside"] = [{"path": i.path, "label": i.label, "draft": i.draft, "effect": i.spec.effect}
                           for i in tester.inside(spec)]
        for key, d in spec.drafts.items():
            blocks.append({"name": f"draft:{key}", "language": "python", "code": d.code, "previous": None,
                           "sites": _spec_sites(tester.services, d.services, new),
                           "folders": _storage_inside(d), "python": True})
            claims[f"draft {key} title"] = d.title
            claims[f"draft {key} description"] = d.description
        claims["title"] = spec.title
        claims["description"] = spec.description
    else:
        draft = type_key is None
        facts["target"] = {"draft": spec.name} if draft else {"library": type_key}
        facts["asks"] = tester.approval_needed(spec, draft=draft, new=new)
        facts.update({
            "effect": spec.effect, "network": network_text(spec.network, spec.lan) or "none",
            "host_ports": list(spec.host_ports), "secrets": list(spec.secrets), "packages": list(spec.packages),
            "limits": _limits_text(spec.limits) or "default", "timeout_minutes": spec.timeout_minutes,
            "services": [tester._service_text(s, (facts["asks"] or {}).get("new")) for s in spec.services],
        })
        if draft:
            blocks.append({"name": f"draft:{spec.name}", "language": "python", "code": spec.code, "previous": None,
                           "sites": _spec_sites(tester.services, spec.services, new),
                           "folders": _storage_inside(spec), "python": True})
        claims["title"] = spec.title
        claims["description"] = spec.description
    facts["reads_your_folders"] = tester.storage_reads(slug, row["body"])
    facts["local_services_reached"] = tester.overlaps(row["body"])
    facts["new_services"] = {sid: f.model_dump(mode="json") for sid, f in new.items()}
    facts["inputs"] = {k: _cut_value(v) for k, v in request.inputs.items()}
    facts["expected"] = {k: e.model_dump(mode="json") for k, e in request.expected.items()}
    facts["config"] = request.config
    facts["sites_it_should_reach"] = request.sites
    if request.agent_answers:
        facts["agent_answers"] = {k: _cut_value(v) for k, v in request.agent_answers.items()}
    texts = [(f"input:{k}", v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str))
             for k, v in request.inputs.items()]
    return _Parts(facts=facts, blocks=blocks, claims=claims, texts=texts)
