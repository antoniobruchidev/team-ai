"""The packet: everything a reviewer reads about one approval request, assembled by TeamAI from
its own records. The reviewer sees nothing else.

Who wrote what is kept apart: `facts` are TeamAI's records (with what the request supplied grouped
under AS_ASKED), `claims` the requester's own words, `blocks` the code asked for, whole, as the
owner's dialog shows it, `summary` the page TeamAI would have sent the owner.

In `text()` only TeamAI's own headings and labels start at the left margin. Every line of text that
came from the request starts with GUTTER (two spaces and a bar), every line of code with its number
and a bar, so no request text can pass as TeamAI's. Secret values never enter a packet: a value
found anywhere (also JSON-escaped) is shown as `<secret NAME>`.

Building a packet has no side effects: it only reads stores, the library and the live run.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from app.engine.paid import _paid
from app.nolinks import real_path
from app.superop.scan import Flag, _is_home, scan_code, scan_text

log = logging.getLogger(__name__)

HEADINGS = [
    "REQUEST",
    "WHAT TEAMAI KNOWS",
    "GOAL OF THE WORKFLOW",
    "CODE",
    "THE REQUESTER'S CLAIMS (written by the agent asking; not verified)",
    "SCAN FLAGS (mechanical; a clean scan is not evidence of safety)",
]
INTRO = ("Lines TeamAI wrote start at the left margin. Every line of the request's own text starts with "
         "two spaces and a bar; every line of code starts with its line number and a bar.")
GUTTER = "  | "  # every line of request-derived text
MAX_CHARS = 400_000
CUT_LINE = "PACKET CUT: too long to review whole"
VALUE_CUT_LINE = "PACKET CUT: an input was too long to show whole"
VALUE_MAX = 8000  # a write's or a test's input: longer ones are cut, marked, and the packet is cut
LOG_MAX = 2000  # a proposal's test log and outputs (TeamAI's records of a past run)
AS_ASKED = "as asked (TeamAI did not verify)"
EARLIER = "earlier reviews of this workflow since the dogs went out: {rejected} rejected, {passed} passed"
HOME_FOLDER = "a folder under a home folder: {path}"
RUNS_LOOKED_AT = 20  # a code proposal's previous code: the newest runs searched for it
_NEWLINES = re.compile(r"\r\n|\r|\n")  # the scan's line breaks: numbering agrees with its flags
_WIRE_RE = re.compile(
    r"storage-wire\ncode:(?P<code>[^\n]*)\nport:(?P<port>[^\n]*)\nstorage:(?P<storage>.*)"
    r"\nkind:(?P<kind>managed|folder|server)\npath:(?P<path>[^\n]*)\naccess:(?P<access>[^\n]*)"
    r"(?:\nserver:(?P<server>[^\n]*)\nfolder:(?P<folder>[^\n]*))?",
    re.S,
)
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


def _gutter(text: str) -> list[str]:
    """Request-derived text as packet lines: each behind GUTTER, every hidden character visible."""
    return [GUTTER + _show(line) for line in _lines(str(text))]


def _json(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, default=str)


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _numbered(code: str) -> list[str]:
    return [f"{i:>5} | {_show(line)}" for i, line in enumerate(_lines(code), 1)]


def _diff(previous: str, code: str) -> list[str]:
    rows = list(difflib.unified_diff(_lines(previous), _lines(code), "previous", "new", lineterm=""))
    return [GUTTER + _show(r) for r in rows] or ["(no difference)"]


def _blank_head(text: str, head: str) -> str:
    """For the scan only: `text` with the header TeamAI generated (`head`, derived from the
    config) blanked, lines kept so the scan's line numbers are the block's. Unchanged unless the
    text starts with exactly that header."""
    if head and head.endswith("\n") and text.startswith(head):
        return "\n" * head.count("\n") + text[len(head):]
    return text


class _Masker:
    """Replaces each secret value found in a string with `<secret NAME>`: as stored, and as JSON
    escapes it (pages hold JSON). A value spanning lines is replaced one line at a time (its
    escaped forms hold no line break), so code keeps its line count and the scan's line numbers."""

    def __init__(self, secrets) -> None:
        pairs: dict[str, str] = {}
        if secrets is not None:
            values = secrets.get_many(sorted(secrets.names()))
            for name, value in values.items():
                multi = "\n" in value or "\r" in value
                pieces = value.splitlines() if multi else [value]
                forms = [json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1]]
                for p in pieces:
                    forms += [p, json.dumps(p)[1:-1], json.dumps(p, ensure_ascii=False)[1:-1]]
                for form in forms:
                    if len(form) >= 4:
                        pairs.setdefault(form, name)
        self.pairs = sorted(pairs.items(), key=lambda p: len(p[0]), reverse=True)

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
    facts: dict  # what TeamAI itself knows; what the request supplied is under AS_ASKED
    blocks: list[dict]  # [{"name", "language", "code", "previous", "previous_label"}]
    claims: dict[str, str]  # the requester's own words
    flags: list[dict]  # [{"id", "rule", "where", "line", "text"}], ids from 1
    versions: dict | None = None  # a master proposal's numbers as read now, passed back at approval
    cut: bool = False  # text() is cut, or a value in it is: the reviewer did not see it all
    digest: str = ""  # sha256 of what was shown as the request's content: re-checked before applying
    values_cut: bool = False  # an input was cut to VALUE_MAX
    history: str = ""  # TeamAI's line on this workflow's earlier reviews since the switch went on

    def _whole(self) -> str:
        out = [HEADINGS[0], INTRO, f"review: {int(self.review_id)}", f"kind: {self.kind}", "workflow:"]
        out += _gutter(self.slug)
        if self.summary:
            out.append("page TeamAI would have sent the owner (TeamAI wrote it; it quotes request text):")
            out += _gutter(self.summary)
        else:
            out.append("page TeamAI would have sent the owner: none is open for this request")

        out += ["", HEADINGS[1]]
        if self.history:
            out.append(self.history)
        for key, value in self.facts.items():
            out.append(f"{key}:")
            out += _gutter(_json(value))

        out += ["", HEADINGS[2], "objective:"]
        out += _gutter(self.goal.get("objective", ""))
        out.append("criteria:")
        out += _gutter(_json(self.goal.get("criteria", [])))

        out += ["", HEADINGS[3]]
        if not self.blocks:
            out.append("(no code in this request)")
        for i, b in enumerate(self.blocks, 1):
            out.append(f"block {i} of {len(self.blocks)} ({b['language']}), named:")
            out += _gutter(b["name"])
            if b.get("previous") is None:
                out.append(b.get("label") or "the code asked for (TeamAI has no earlier code for it on record):")
                out += _numbered(b["code"])
                continue
            # the new code whole, then only what changed: the old code whole as well doubled a long node
            out.append(b.get("label") or "new, the code asked for:")
            out += _numbered(b["code"])
            out.append(f"diff, from {b.get('previous_label') or 'the code it replaces'} to new:")
            out += _diff(b["previous"], b["code"])

        out += ["", HEADINGS[4]]
        if not self.claims:
            out.append("(none)")
        for i, (key, value) in enumerate(self.claims.items(), 1):
            out.append(f"claim {i} name:")
            out += _gutter(key)
            out.append(f"claim {i} text:")
            out += _gutter(value)

        out += ["", HEADINGS[5]]
        if not self.flags:
            out.append("none")
        for f in self.flags:
            at = f", line {int(f['line'])}" if f["line"] is not None else ""
            out.append(f"flag {int(f['id'])}: {f['rule']}{at}, in:")
            out += _gutter(f["where"])
            out.append(f"flag {int(f['id'])} found:")
            out += _gutter(f["text"])
        return "\n".join(out)

    def text(self) -> str:
        """The packet as the reviewer reads it, at most MAX_CHARS characters."""
        whole = self._whole()
        too_long = len(whole) > MAX_CHARS
        self.cut = too_long or self.values_cut
        if not too_long:
            return whole + ("\n" + VALUE_CUT_LINE if self.values_cut else "")
        head = whole[: MAX_CHARS - len(CUT_LINE) - 1]
        if (nl := head.rfind("\n")) > 0:
            head = head[:nl]  # whole lines only
        return head + "\n" + CUT_LINE


@dataclass
class _Parts:
    facts: dict
    blocks: list[dict] = field(default_factory=list)  # also "scan" (text to scan), "sites", "folders", "python"
    claims: dict = field(default_factory=dict)
    texts: list[tuple[str, str]] = field(default_factory=list)  # (where, text) scanned as free text
    versions: dict | None = None
    content: Any = None  # what the digest covers
    goal: dict | None = None  # the run's own goal (a write)
    values_cut: bool = False
    found: list[Flag] = field(default_factory=list)  # flags TeamAI raised itself (a home folder)


# ---- building -------------------------------------------------------------------------------


async def build_packet(review: dict, *, proposals, run_store, manager, tester, workflows, escalations,
                       earlier: dict | None = None) -> Packet:
    """The packet for one review. PacketError when the request vanished, was decided meanwhile, or
    cannot be read; nothing is written, opened or started. `earlier`: {"rejected": n, "passed": m},
    this workflow's reviews that ended so since the switch went on."""
    try:
        packet = await _build(review, proposals=proposals, run_store=run_store, manager=manager,
                              tester=tester, workflows=workflows)
    except PacketError:
        raise
    except Exception as exc:  # noqa: BLE001 - one clear error the caller turns into "pass"
        log.exception("review %s: the packet could not be built", review.get("id"))
        raise PacketError(f"the request could not be read: {type(exc).__name__}: {exc}") from exc
    if earlier is not None:
        packet.history = EARLIER.format(rejected=int(earlier.get("rejected", 0)), passed=int(earlier.get("passed", 0)))
    return packet


async def _build(review, *, proposals, run_store, manager, tester, workflows) -> Packet:
    kind, ref, slug = review["kind"], review["ref"], review["slug"]
    mask = _Masker(getattr(proposals, "secrets", None))
    if kind == "proposal":
        parts = await _proposal(ref, slug, proposals, run_store, workflows)
    elif kind == "write":
        parts = await _write(ref, slug, proposals, run_store, manager, mask)
    elif kind == "test":
        parts = await _test(ref, slug, proposals, run_store, tester, mask)
    else:
        raise PacketError(f"no packet for a {kind} request")
    pages = await run_store.esc_open_ref(kind, ref)
    summary = mask(pages[-1]["text"]) if pages else ""
    goal = mask(_goal_of(parts.goal) if parts.goal is not None else _goal(workflows, slug))
    facts = mask(parts.facts)
    claims = {str(k): str(v) for k, v in mask(parts.claims).items()}

    blocks, found = [], [Flag(f.rule, mask(f.where), f.line, mask(f.text)) for f in parts.found]
    for b in parts.blocks:
        code = mask(b["code"])
        previous = None if b.get("previous") is None else mask(b["previous"])
        name = mask(b["name"])
        blocks.append({"name": name, "language": b["language"], "code": code, "previous": previous,
                       "previous_label": b.get("previous_label"), "label": b.get("label")})
        found += scan_code(mask(b.get("scan", b["code"])), where=name, sites=b.get("sites", ()),
                           folders=b.get("folders", ()), python=b.get("python", False))
    for key, value in claims.items():
        found += scan_text(value, where=key)
    for where, text in parts.texts:
        found += scan_text(mask(text), where=mask(where))
    if goal["objective"] or goal["criteria"]:
        found += scan_text("\n".join([goal["objective"], *goal["criteria"]]), where="goal")
    flags = [_flag(i, f) for i, f in enumerate(found, 1)]

    digest = hashlib.sha256(_canonical({"kind": kind, "content": parts.content}).encode()).hexdigest()
    packet = Packet(review_id=review["id"], kind=kind, slug=slug, summary=summary, goal=goal, facts=facts,
                    blocks=blocks, claims=claims, flags=flags, versions=parts.versions, digest=digest,
                    values_cut=parts.values_cut)
    packet.cut = parts.values_cut or len(packet._whole()) > MAX_CHARS
    return packet


def _flag(i: int, f: Flag) -> dict:
    return {"id": i, "rule": f.rule, "where": f.where, "line": f.line, "text": f.text}


def _goal_of(cfg: dict | None) -> dict:
    cfg = cfg if isinstance(cfg, dict) else {}
    return {"objective": str(cfg.get("objective") or ""), "criteria": [str(c) for c in cfg.get("criteria") or []]}


def _goal(workflows, slug: str) -> dict:
    try:
        wf = workflows.load(slug)
    except Exception:  # noqa: BLE001 - no workflow to read: no goal
        return _goal_of(None)
    node = next((n for n in wf.nodes if n.type == "goal"), None)
    return _goal_of(node.config if node is not None else None)


def _cut_value(value: Any, limit: int = VALUE_MAX) -> tuple[Any, bool]:
    """The value, or when it is longer than `limit` characters (as text, or as JSON), its start,
    marked; and whether it was cut."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    if len(text) <= limit:
        return value, False
    return {"cut": True, "length": len(text), "start": text[:limit]}, True


def _cut_all(values: dict, limit: int = VALUE_MAX) -> tuple[dict, bool]:
    out, cut = {}, False
    for k, v in values.items():
        out[k], was = _cut_value(v, limit)
        cut = cut or was
    return out, cut


def _as_text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)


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


def _test_facts(test: dict | None) -> tuple[dict | None, bool]:
    """What the test a proposal names showed, its log and outputs cut to LOG_MAX; its inputs each
    cut to VALUE_MAX, and whether one was (then the packet is cut)."""
    if test is None:
        return None, False
    out = {k: (_cut_value(v, LOG_MAX)[0] if k in ("log", "outputs") else v) for k, v in test.items()}
    cut = False
    if isinstance(test.get("inputs"), dict):
        out["inputs"], cut = _cut_all(test["inputs"])
    return out, cut


# ---- approved texts: code and storage wires ---------------------------------------------------


def _wire(text: str, code_ids: set[str]) -> dict | None:
    """The storage wire a text approves, when it is exactly a storage-wire text for this node's
    code (its full format and code id); None for any other text, which is then shown as code."""
    m = _WIRE_RE.fullmatch(text)
    if m is None or m["code"] not in code_ids or (m["kind"] == "server") != (m["server"] is not None):
        return None
    return {k: v for k, v in m.groupdict().items() if v is not None and k != "code"}


def _split_texts(texts: list[str], node_type: str | None) -> tuple[list[str], list[dict]]:
    """(code texts, storage wires) of a node's approved texts. The wires are the texts after its
    code (as texts_for_node builds them), each exactly a storage-wire text naming this node's code
    (the hash of its first text, or `library:<type>`); every other text is code and is shown."""
    from app.engine.codegate import code_hash

    if not texts:
        return [], []
    ids = {code_hash(texts[0])} | ({f"library:{node_type}"} if node_type else set())
    i = len(texts)
    while i > 0:
        w = _wire(texts[i - 1], ids)
        if w is None or (i == 1 and not _WIRE_RE.fullmatch(texts[0])["code"].startswith("library:")):
            break
        i -= 1
    return texts[:i], [_wire(t, ids) for t in texts[i:]]


def _wire_folders(wires: list[dict]) -> list[str]:
    return [w["path"] for w in wires if w.get("kind") == "folder"] + [f"/storage/{w['port']}" for w in wires]


def _language(node_type: str | None) -> tuple[str, bool]:
    if node_type == "python_code":
        return "python", True
    if node_type in _EXPRESSION_TYPES:
        return "expression", True
    return ("json" if node_type in _JSON_TYPES else "text"), False


def _header(node_type_obj, config) -> str:
    """The header TeamAI generates in a python_code node's text for this config, derived from the
    config alone: its texts with the code left empty."""
    try:
        if "code" not in type(config).model_fields:
            return ""
        return node_type_obj.code_texts(config.model_copy(update={"code": ""}))[0]
    except Exception:  # noqa: BLE001 - no header known: the whole text is scanned
        return ""


def _strict_head(text: str, node_type_obj) -> str:
    """For the scan only, when the saved config no longer gives the approved text: the leading
    lines of `text` that are exactly a header TeamAI generates, read in order (`effect:`, then
    optional `network:on`, `lan:on`, `limits:`), the first line that does not fit ending it. Each
    candidate is confirmed by building a config from it and generating the header again with the
    node's own code_texts; a `limits:` value counts only when the sandbox's Limits reads it back to
    exactly that text. "" when no header is confirmed."""
    from app.sandbox import Limits

    lines = text.split("\n")
    m = re.fullmatch(r"effect:(read|write)", lines[0]) if len(lines) > 1 else None
    if m is None:
        return ""
    fields: dict = {"effect": m[1]}
    pos = 1
    if pos < len(lines) - 1 and lines[pos] == "network:on":
        fields["network"], pos = True, pos + 1
    if pos < len(lines) - 1 and lines[pos] == "lan:on":
        fields["lan"], pos = True, pos + 1
    if pos < len(lines) - 1 and lines[pos].startswith("limits:"):
        value = lines[pos][len("limits:"):]
        try:
            pairs = dict(part.split("=", 1) for part in value.split(","))
            limits = {k: (float(v) if k == "cpus" else int(v)) for k, v in pairs.items()}
            parsed = Limits.parse(limits)
            if parsed.text() == value and not parsed.is_default():
                fields["limits"], pos = limits, pos + 1
        except (ValueError, TypeError):
            pass  # not a limits line TeamAI writes: it is code
    head = "\n".join(lines[:pos]) + "\n"
    try:
        config = node_type_obj.Config(code="", **fields)
    except Exception:  # noqa: BLE001 - not a config this type takes: no header confirmed
        return ""
    return head if _header(node_type_obj, config) == head else ""


def _code_blocks(codes: list[str], node_id: str, node_type: str | None, *, head: str = "",
                 sites=(), folders=()) -> list[dict]:
    """A node's approved code texts as blocks, each shown whole. `head`: the header TeamAI
    generated for the first text (python_code), blanked for the scan only."""
    language, python = _language(node_type)
    blocks = []
    for i, text in enumerate(codes):
        name = f"node:{node_id}" if len(codes) == 1 else f"node:{node_id}#{i + 1}"
        scan = _blank_head(text, head) if (i == 0 and node_type == "python_code") else text
        blocks.append({"name": name, "language": language, "code": text, "previous": None, "scan": scan,
                       "sites": list(sites), "folders": list(folders), "python": python})
    return blocks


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
    parts.content = {"kind": kind, "code": row["code"], "body": row["body"]}
    return parts


async def _last_ran(run_store, code_gate, registry, slug: str, node_id: str, node_type: str | None,
                    codes: list[str]):
    """(code texts, run id) this node last ran with: the newest of the last RUNS_LOOKED_AT runs
    whose node of this id and type ran code other than `codes`, all its texts still approved; else None."""
    from app.engine.graph import Workflow
    from app.engine.wiring import texts_for_node

    if code_gate is None:
        return None
    for run in await run_store.list_runs(slug, limit=RUNS_LOOKED_AT):
        try:
            wf = Workflow.model_validate(run.workflow_snapshot)
            node = next((x for x in wf.nodes if x.id == node_id), None)
            if node is None or node_type is None or node.type != node_type:
                continue
            texts = texts_for_node(wf, node, registry)
        except Exception:  # noqa: BLE001 - a snapshot that no longer reads says nothing
            continue
        then, _ = _split_texts(texts, node.type)
        if not then or then == codes or not all(code_gate.is_approved(t) for t in texts):
            continue
        return then, run.id
    return None


async def _code(row, slug, proposals, run_store, workflows) -> _Parts:
    """What the approval passes is `row["code"]`, the node's texts at submit: the code shown and
    the folders it may reach come from those, never from the node as saved now (it may be
    rewired after submitting and back after approval). The node as saved now is a comparison.

    How the texts are read and scanned (their language, which texts are code and which are wires)
    comes from the node type they were submitted for, on record in the proposal. A node that is gone,
    or now of another type, raises PacketError: the owner decides."""
    from app.engine.wiring import texts_for_node
    from app.library.proposals import CodeProposal, _limits_text
    from app.nodes.base import network_text

    proposal = CodeProposal.model_validate(row["body"])
    made_for = (row["body"] or {}).get("node_type")
    if not isinstance(made_for, str) or not made_for:
        raise PacketError(f"proposal {row['id']}: the node type its code was made for is not on record")
    texts = list(row["code"] or [])
    registry = proposals.registry
    try:
        graph, node = proposals._code_node(workflows.load(slug), proposal.node_id)
    except Exception as exc:  # the workflow no longer reads: what the texts run as cannot be told
        raise PacketError(f"proposal {row['id']}: the workflow could not be read") from exc
    if node is None:
        raise PacketError(f"proposal {row['id']}: no node {proposal.node_id} in the saved workflow now")
    if node.type != made_for:
        raise PacketError(f"proposal {row['id']}: node {proposal.node_id} is now a {node.type}, "
                          f"not the {made_for} its code was made for")
    node_type_name = made_for
    codes, wires = _split_texts(texts, node_type_name)
    facts: dict = {"what": "run new code", "node": {"id": proposal.node_id, "type": node_type_name},
                   "storage_wires": wires or "none"}
    as_asked: dict = {"node title": node.title or ""}
    head = ""
    try:
        node_type = registry.get(node.type)
        config = registry.parse_config(node.type, node.config)
        texts_now = texts_for_node(graph, node, registry)
    except Exception:  # noqa: BLE001 - a node that no longer parses: said so
        node_type = config = None
        texts_now = None
    codes_now, wires_now = _split_texts(texts_now, node.type) if texts_now is not None else (None, None)
    if config is not None and codes_now == codes:
        # The saved config gives exactly the code approved: its header and grants are the approved ones.
        head = _header(node_type, config) if node.type == "python_code" else ""
        facts["effect"] = node_type.effect(config)
        facts["network"] = network_text(*node_type.network(config)) or "none"
        facts["limits"] = _limits_text(getattr(config, "limits", None)) or "default"
        if head:
            facts["python_header"] = _lines(head)[:-1]
    else:
        if node.type == "python_code" and codes:
            try:
                head = _strict_head(codes[0], registry.get("python_code"))
            except Exception:  # noqa: BLE001 - no header confirmed: the whole text is scanned
                head = ""
        facts["effect_network_limits"] = (
            "the node's saved config no longer gives this code: read them in the code itself "
            "(a python_code text begins with its effect, network, LAN and limits lines)")
    if texts_now != texts:
        facts["saved_now_differs"] = True
        facts["saved_now"] = {"code_differs": codes_now != codes, "storage_wires": wires_now}
    else:
        facts["saved_now_differs"] = False
    facts["secrets"] = []
    facts["packages"] = []
    blocks = _code_blocks(codes, proposal.node_id, node_type_name, head=head, folders=_wire_folders(wires))
    last = await _last_ran(run_store, getattr(proposals, "code_gate", None), registry, slug,
                           proposal.node_id, node_type_name, codes)
    if last is not None:
        then, run_id = last
        for i, b in enumerate(blocks):
            if i < len(then) and then[i] != b["code"]:
                b["previous"] = then[i]
                b["previous_label"] = f"the code this node last ran with (run {run_id[:8]})"
    lib = _LIB_RE.fullmatch(node_type_name)
    if lib is not None:
        # A library node's texts are only its wires: the code that runs is the library version's.
        # Shown from TeamAI's own library with who approved it, so a switch to a version can be judged.
        blocks.append(await _library_block(proposals, run_store, slug, proposal.node_id, lib["name"],
                                           int(lib["version"]), _wire_folders(wires), facts, row["id"]))
    found = _home_wires(wires, f"node:{proposal.node_id}")
    if node_type_name == "storage":
        found += _home_storage(codes, proposal.node_id)
    if as_asked:
        facts[AS_ASKED] = as_asked
    return _Parts(facts=facts, blocks=blocks, claims={"why": proposal.case.why, "reach": proposal.case.reach},
                  found=found)


_LIB_RE = re.compile(r"lib:(?P<name>.+)@(?P<version>\d+)")


async def _library_block(proposals, run_store, slug: str, node_id: str, name: str, version: int,
                         folders: list[str], facts: dict, proposal_id: int) -> dict:
    """The code block of the library version a node runs, read from TeamAI's library, with the record
    of its approval added to `facts`. When this node last ran as another version of the same library
    node, that version's code is the `previous` (so the reviewer gets a diff). A version that cannot
    be read raises PacketError: the owner decides."""
    from datetime import datetime, timezone

    from app.engine.graph import Workflow

    try:
        entry = proposals.library.get(name, version)
    except Exception as exc:
        raise PacketError(f"proposal {proposal_id}: library version {name} v{version} could not be read") from exc
    spec = entry.spec
    python = isinstance(getattr(spec, "code", None), str)
    code = spec.code if python else json.dumps(spec.model_dump(mode="json"), indent=2, sort_keys=True)
    facts["library_version"] = {
        "name": name, "version": version, "approved_by": entry.approved_by,
        "approved_at": datetime.fromtimestamp(entry.approved_at, timezone.utc).isoformat(timespec="seconds"),
        "note": "this version is already in TeamAI's library; the request is to run it in this node with the wires above",
    }
    sites: list[str] = []
    if python:
        facts["library_version"].update(
            effect=spec.effect, secrets=list(spec.secrets), packages=list(spec.packages), services=list(spec.services))
        sites = _spec_sites(proposals.services, spec.services)
        folders = [*folders, *_storage_inside(spec)]
    block = {"name": f"library:{name}@{version}", "language": "python" if python else "json", "code": code,
             "previous": None, "sites": sites, "folders": folders, "python": python,
             "label": "the library version this node will run (from TeamAI's library):"}
    for run in await run_store.list_runs(slug, limit=RUNS_LOOKED_AT):
        try:
            wf = Workflow.model_validate(run.workflow_snapshot)
            was = next((x for x in wf.nodes if x.id == node_id), None)
            m = _LIB_RE.fullmatch(was.type) if was is not None else None
            if m is None or m["name"] != name or int(m["version"]) == version:
                continue
            old = proposals.library.get(name, int(m["version"])).spec
            if python and isinstance(getattr(old, "code", None), str):
                block["previous"] = old.code
                block["previous_label"] = f"library version v{int(m['version'])}, which this node last ran (run {run.id[:8]})"
            break
        except Exception:  # noqa: BLE001 - a snapshot or version that no longer reads says nothing
            continue
    return block


def _home(path: str) -> bool:
    """A path under a home folder, /root or ~."""
    p = str(path).strip()
    return bool(p) and (_is_home(p) or _is_home(p.rstrip("/") + "/"))


def _home_wires(wires: list[dict], where: str) -> list[Flag]:
    """A `path` flag for each folder wire under a home folder: the reviewer explains it or passes."""
    return [Flag("path", f"{where} storage wire {w.get('port', '')}", None, HOME_FOLDER.format(path=w["path"]))
            for w in wires if w.get("kind") == "folder" and _home(w.get("path", ""))]


def _home_storage(codes: list[str], node_id: str) -> list[Flag]:
    """A Storage node's own text (`storage:folder` then `path:<path>`): a `path` flag when that folder is
    under a home folder."""
    out = []
    for i, text in enumerate(codes):
        lines = _lines(text)
        if not lines or lines[0] != "storage:folder":
            continue
        name = f"node:{node_id}" if len(codes) == 1 else f"node:{node_id}#{i + 1}"
        for n, line in enumerate(lines, 1):
            if line.startswith("path:") and _home(line[len("path:"):]):
                out.append(Flag("path", name, n, HOME_FOLDER.format(path=line[len("path:"):])))
    return out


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
    test, cut = _test_facts(full.get("test"))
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
        "test": test,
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
             "previous_label": "the library version it replaces", "sites": sites,
             "folders": _storage_inside(spec), "python": True}
    claims = {"why": proposal.case.why, "reach": proposal.case.reach, "title": spec.title,
              "description": spec.description}
    if proposal.family_description:
        claims["family_description"] = proposal.family_description
    return _Parts(facts=facts, blocks=[block], claims=claims, values_cut=cut)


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
    test, cut = _test_facts(full.get("test"))
    body = row["body"] or {}
    facts: dict = {
        "what": (f"add master node {spec.name}" if proposal.replaces is None
                 else f"change master node {spec.name} (a new version, replacing v{proposal.replaces})"),
        "registry_name": full.get("registry_name"),
        "publishes": [v["registry_name"] for v in full.get("versions") or []],
        "moves": full.get("moves"),
        "changes_inside": full.get("changes"),
        "services": full.get("services") or [],
        "test": test,
    }
    # The box as the workflow holds it now, as the page computed it.
    folders: dict[str, str] = {}
    base, base_label = None, ""
    try:
        wf, box = proposals._box_moved(proposals._load(slug), proposal)
        folders = proposals._inner_folders(spec, wf, box)
        if box is not None:
            base = proposals._inside_of(next(x for x in wf.nodes if x.id == box))
            base_label = "the box's inside as saved now"
    except Exception as exc:  # noqa: BLE001 - said in the facts
        facts["workflow_problem"] = str(exc)
    if base is None and proposal.box is None and proposal.group_nodes is None and proposal.replaces is not None:
        try:
            base = proposals.library.get(spec.name, proposal.replaces).spec.graph
            base_label = "the graph of the version it replaces"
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
            label = ("the version this box runs there" if group.get("source") == "box"
                     else "the library's latest version of this name")
            blocks.append({"name": name, "previous": _library_code(proposals, draft["name"], group["version"]),
                           "previous_label": label, **common})
        claims[f"draft {key} title"] = dspec.title
        claims[f"draft {key} description"] = dspec.description
    graph = json.dumps(spec.graph.model_dump(mode="json"), indent=2, sort_keys=True)
    previous = None if base is None else json.dumps(base.model_dump(mode="json"), indent=2, sort_keys=True)
    blocks.append({"name": "graph", "language": "json", "code": graph, "previous": previous,
                   "previous_label": base_label, "sites": [], "folders": [], "python": False})
    if proposal.family_description:
        claims["family_description"] = proposal.family_description
    for path, names in proposal.group_names.items():
        if names.title:
            claims[f"group {path} title"] = names.title
    found = [Flag("path", f"inside {path} storage", None, HOME_FOLDER.format(path=f))
             for path, fs in paths_folders.items() for f in fs if _home(f)]
    return _Parts(facts=facts, blocks=blocks, claims=claims, versions=body.get("versions"), values_cut=cut,
                  found=found)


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
    listed = []
    for i in body.get("nodes") or []:
        x = nodes.get(i)
        listed.append({"id": i, "type": x.type} if x is not None else {"id": i, "missing": True})
    facts = {"nodes": listed, "note": "nothing inside changes: every node runs as before",
             AS_ASKED: {"node titles": {i: (nodes[i].title or "") for i in body.get("nodes") or [] if i in nodes}}}
    return _Parts(facts=facts, claims={"why": body.get("why", ""), "title": body.get("title", "")})


async def _service_stop(row, slug, proposals, run_store, workflows) -> _Parts:
    body = row["body"] or {}
    runs = getattr(proposals, "runs", None)
    live = runs.live_run(body.get("run_id")) if runs is not None else None
    node = None
    if live is not None and live.slug == slug:
        node = next((x for x in live.workflow.nodes if x.id == body.get("node_id")), None)
    facts = {"run_id": body.get("run_id"), "node_id": body.get("node_id"), "minutes": body.get("minutes"),
             "run_live": live is not None and live.slug == slug,
             "node_type": node.type if node is not None else None}
    if node is not None:
        facts[AS_ASKED] = {"node title": node.title or ""}
    return _Parts(facts=facts, claims={"why": body.get("why", "")})


async def _box_agent(row, slug, proposals, run_store, workflows) -> _Parts:
    body = row["body"] or {}
    facts: dict = {"box": body.get("node"), "profile": body.get("profile"), "was": body.get("was")}
    try:
        _, box = proposals._with_box_agent(workflows.load(slug), body.get("node", ""), None)
        facts["box_type"] = box.type
        facts["agent_now"] = None if box.agent is None else box.agent.model_dump(mode="json")
        facts[AS_ASKED] = {"box title": box.title or ""}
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
    return _Parts(facts={AS_ASKED: {"stored": row["body"]}})


# ---- write approvals ------------------------------------------------------------------------


async def _write(ref: int, slug: str, proposals, run_store, manager, mask) -> _Parts:
    """What runs is the config bound at launch (the request event's), not the live workflow's
    node, which an apply may have replaced while the write waits."""
    from app.nodes.base import network_text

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
    asked = await run_store.write_request_event(row["run_id"], ref)
    if asked is None:
        raise PacketError(f"write approval {ref} has no request on record")
    if await run_store.applied_since_launch(row["run_id"], row["node_id"], row["iteration"], asked.seq):
        # The live node may not be the one that asks: what runs cannot be described from the run.
        raise PacketError(f"write approval {ref}: the workflow was applied to the run after its node started")
    payload = asked.payload
    node = next((x for x in live.workflow.nodes if x.id == row["node_id"]), None)
    if node is None:
        raise PacketError(f"write approval {ref}: its node is not in the run")
    bound = payload.get("config") or {}
    try:
        node_type = live.registry.get(node.type)
        config = live.registry.parse_config(node.type, bound)
    except Exception as exc:  # what runs cannot be described: the owner decides
        raise PacketError(f"write approval {ref}: the config it runs with no longer reads") from exc
    inputs = mask(json.loads(row["inputs"]) if row["inputs"] else {})
    shown_inputs, cut = _cut_all(inputs)
    settings = await run_store.get_workflow_settings(slug)
    try:
        paid = _paid(node.model_copy(update={"config": bound}), live.registry, manager.catalog, manager.services)
    except Exception:  # noqa: BLE001
        paid = None
    facts = {
        "run_id": row["run_id"],
        "node": {"id": node.id, "type": node.type},
        "iteration": row["iteration"],
        "spends_money": paid,
        "price": payload.get("quote") or None,
        "budget_usd": settings.get("budget_usd"),
        "ceiling_usd": settings.get("ceiling_usd"),
        "cost_so_far_usd": live.cost,
        "network": network_text(*node_type.network(config)) or "none",
        "effect": node_type.effect(config),
        "summary": payload.get("summary"),
        AS_ASKED: {"node title": node.title or "", "config bound at launch": bound, "inputs": shown_inputs},
    }
    texts = [(f"input:{port}", _as_text(v)) for port, v in inputs.items()]
    texts.append(("config", _as_text(bound)))
    if node.title:
        texts.append(("node title", node.title))
    try:
        codes = list(node_type.code_texts(config))
        head = _header(node_type, config) if node.type == "python_code" else ""
        blocks = _code_blocks(codes, node.id, node.type, head=head)
    except Exception:  # noqa: BLE001 - a node with no readable code: none shown
        blocks = []
    content = {"config": bound, "inputs": payload.get("inputs"), "node_id": row["node_id"], "run_id": row["run_id"],
               "node_type": node.type}  # the live node's: a live apply that swaps its type changes the digest
    return _Parts(facts=facts, blocks=blocks, texts=texts, content=content,
                  goal=live.goal if live.goal is not None else None, values_cut=cut)


# ---- tests ----------------------------------------------------------------------------------


async def _test(ref: int, slug: str, proposals, run_store, tester, mask) -> _Parts:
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
    reads, titles = _test_reads(tester, slug, row["body"])
    facts["reads_your_folders"] = reads
    facts["local_services_reached"] = tester.overlaps(row["body"])
    facts["new_services"] = {sid: f.model_dump(mode="json") for sid, f in new.items()}
    inputs, cut = _cut_all(mask(request.inputs))
    answers, cut2 = _cut_all(mask(request.agent_answers))
    expected = {k: e.model_dump(mode="json") for k, e in request.expected.items()}
    asked = {"inputs": inputs, "expected": expected, "config": request.config,
             "sites it should reach": request.sites}
    if request.agent_answers:
        asked["agent answers"] = answers
    if titles:
        asked["storage node titles"] = titles
    facts[AS_ASKED] = asked
    texts = [(f"input:{k}", _as_text(v)) for k, v in request.inputs.items()]
    texts += [("expected", _as_text(expected)), ("config", _as_text(request.config))]
    if request.agent_answers:
        texts.append(("agent answers", _as_text(request.agent_answers)))
    found = [Flag("path", f"storage {r['port']}", None, HOME_FOLDER.format(path=r["path"]))
             for r in reads if r.get("kind") == "folder" and _home(r.get("path", ""))]
    # The folders as resolved now are in the digest: a Storage node repointed before the decision changes it.
    content = {"body": row["body"], "reads": reads}
    return _Parts(facts=facts, blocks=blocks, claims=claims, texts=texts, content=content,
                  values_cut=cut or cut2, found=found)


def _test_reads(tester, slug: str, body: dict) -> tuple[list[dict], dict]:
    """The real folders a test reads, each as TeamAI resolves it from the Storage node saved now
    (port, storage id, kind, the real path, access: a test reads read-only), and the node titles by
    port (the Operator's words). A read that cannot be resolved keeps its `problem`."""
    reads = tester.storage_reads(slug, body)
    if not reads:
        return [], {}
    nodes = {n.id: n for n in tester.workflows.load(slug).nodes}
    out, titles = [], {}
    for r in reads:
        port, sid = r.get("port"), r.get("storage_id")
        titles[str(port)] = r.get("title") or ""
        if r.get("problem"):
            out.append({"port": port, "storage_id": sid, "problem": r["problem"]})
            continue
        node = nodes.get(sid)
        if node is None or node.type != "storage":
            raise PacketError(f"storage {port}: {sid} is not a Storage node of this workflow now")
        cfg = tester.registry.parse_config("storage", node.config)
        if cfg.kind == "folder":
            path = str(real_path(cfg.path))
        elif cfg.kind == "server":
            path = f"server {cfg.server}, folder {cfg.folder}"
        else:
            path = f"this workflow's managed storage {sid}"
        out.append({"port": port, "storage_id": sid, "kind": cfg.kind, "path": path, "access": "read",
                    "saved_access": cfg.access})
    return out, titles
