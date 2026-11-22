"""Node tests: what the Operator asks to run a node on, what it expects out, and how that is matched."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.library.check_worker import cut as _cut
from app.library.spec import LibrarySpec, MasterSpec
from app.services.catalog import ServiceFields
from app.services.sites import MAX_SITES, host_allowed, site_problem

TEST_STATUSES = ("waiting", "rejected", "running", "passed", "failed", "error")

MAX_SCHEMA_BYTES = 64 * 1024
# `matches` and `schema` checks run in a process of their own, killed after this long in all.
CHECK_TIMEOUT_S = 5.0
TIMED_OUT = "check timed out"
_WORKER = Path(__file__).with_name("check_worker.py")
# Hosts the proxy reports for traffic it could not name: they match no pattern.
UNNAMED_HOSTS = ("(other)", "(too many connections)")
SITES_CHECK = "(sites)"

_RULES = ("equals", "contains", "matches", "present", "schema_")


def _local_refs_only(node: Any) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("$ref", "$dynamicRef") and isinstance(value, str) and not value.startswith("#"):
                raise ValueError(f"{key} {value!r} points outside the schema: only '#...' references are allowed")
            _local_refs_only(value)
    elif isinstance(node, list):
        for item in node:
            _local_refs_only(item)


class Expectation(BaseModel):
    """What one output must be; exactly one rule is set."""

    model_config = ConfigDict(populate_by_name=True)

    equals: Any = None
    contains: str | None = None
    matches: str | None = None
    present: bool | None = None
    schema_: dict | None = Field(None, alias="schema")  # a JSON Schema the actual value must satisfy

    @model_validator(mode="after")
    def _one_rule(self) -> Expectation:
        # `equals` may be None on purpose, so "set" is whether it was given, not its value.
        given = [r for r in _RULES if r in self.model_fields_set
                 and (r == "equals" or getattr(self, r) is not None)]
        if len(given) != 1:
            raise ValueError("an expectation sets exactly one of equals, contains, matches, present, schema")
        if self.matches is not None:
            try:
                re.compile(self.matches)
            except re.error as e:
                raise ValueError(f"matches is not a regular expression: {e}") from e
        if self.schema_ is not None:
            if len(json.dumps(self.schema_)) > MAX_SCHEMA_BYTES:
                raise ValueError(f"a schema is at most {MAX_SCHEMA_BYTES // 1024} KB")
            _local_refs_only(self.schema_)
            try:
                Draft202012Validator.check_schema(self.schema_)
            except SchemaError as e:
                raise ValueError(f"schema is not a valid JSON Schema: {e.message}") from e
        return self


class LibraryRef(BaseModel):
    name: str
    version: int


class TestTarget(BaseModel):
    """The node under test: a spec not yet in the library, a library version (a single node or a
    master node), or a master node not yet in the library (a box, tested whole)."""

    __test__ = False

    spec: LibrarySpec | None = None
    library: LibraryRef | None = None
    master: MasterSpec | None = None

    @model_validator(mode="after")
    def _one_target(self) -> TestTarget:
        if [self.spec, self.library, self.master].count(None) != 2:
            raise ValueError("a test target is exactly one of spec, library or master")
        return self


class TestRequest(BaseModel):
    __test__ = False

    target: TestTarget
    inputs: dict[str, Any] = {}
    expected: dict[str, Expectation] = Field(min_length=1)
    config: dict = {}
    sites: list[str] | None = None  # the sites the Operator expects the node to reach
    # A Storage port (a box's: its input) to the id of a Storage node of the workflow it reads.
    storage: dict[str, str] = {}
    # Services the catalog lacks, as a proposal would bring them: a draft's test reaches their sites
    # after the owner approves it, and nothing else of them (ticket 37).
    new_services: dict[str, ServiceFields] = {}
    # A box test: each agent step's answer, keyed by the step's path inside the box. A test never
    # waits for a subagent.
    agent_answers: dict[str, Any] = {}

    @field_validator("sites")
    @classmethod
    def _sites(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return v
        if len(v) > MAX_SITES:
            raise ValueError(f"at most {MAX_SITES} sites")
        for pattern in v:
            problem = site_problem(pattern)
            if problem:
                raise ValueError(problem)
        if len(set(v)) != len(v):
            raise ValueError("sites must be unique")
        return v


class OutputCheck(BaseModel):
    output: str
    expected: Expectation
    actual: Any = None
    ok: bool
    note: str = ""


def _json_round_trip(value: Any) -> Any:
    return json.loads(json.dumps(value))


def _judge_here(rule: Expectation, actual: Any) -> tuple[bool, str] | None:
    """The verdict of a rule judged in this process; None for a `matches` or `schema` check on a
    value it applies to, which only the check worker judges."""
    if rule.present is not None:
        return (actual is not None, "") if rule.present else (actual is None, "")
    if rule.contains is not None:
        if not isinstance(actual, str):
            return False, f"expected a string to search, got {type(actual).__name__}"
        return (rule.contains in actual, "" if rule.contains in actual else "does not contain it")
    if rule.matches is not None:
        if not isinstance(actual, str):
            return False, f"expected a string to match, got {type(actual).__name__}"
        return None
    if rule.schema_ is not None:
        try:
            _json_round_trip(actual)
        except (TypeError, ValueError) as e:
            return False, _cut(f"not JSON: {e}")
        return None
    try:
        same = _json_round_trip(actual) == _json_round_trip(rule.equals)
    except (TypeError, ValueError) as e:
        return False, _cut(f"not JSON: {e}")
    return same, "" if same else "not equal"


async def _judge_apart(items: list[dict]) -> list[tuple[bool, str]]:
    """Each `matches` or `schema` item judged by the check worker; every one fails with TIMED_OUT
    when the worker has not answered within CHECK_TIMEOUT_S (it is killed)."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-I", str(_WORKER), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, env={"PATH": os.defpath},  # never the backend's keys
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(json.dumps(items).encode()), CHECK_TIMEOUT_S)
    except asyncio.TimeoutError:
        return [(False, TIMED_OUT)] * len(items)
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
    try:
        verdicts = json.loads(out)
        if proc.returncode != 0 or not isinstance(verdicts, list) or len(verdicts) != len(items):
            raise ValueError
        return [(bool(ok), str(note)) for ok, note in verdicts]
    except (ValueError, TypeError):
        line = (err.decode(errors="replace").strip().splitlines() or [f"exit {proc.returncode}"])[-1]
        return [(False, _cut(f"check could not run: {line}"))] * len(items)


async def evaluate(expected: dict[str, Expectation], actual: dict[str, Any]) -> list[OutputCheck]:
    """Each output against its rule. `equals`, `contains` and `present` are judged here; `matches`
    and `schema` (a schema's `pattern` is a regex too) in one worker process, so a pattern that
    backtracks fails its check with TIMED_OUT instead of freezing TeamAI."""
    verdicts: dict[str, tuple[bool, str]] = {}
    apart: list[str] = []
    for name, rule in expected.items():
        if name not in actual:
            verdicts[name] = (False, "no such output")
        elif (verdict := _judge_here(rule, actual[name])) is not None:
            verdicts[name] = verdict
        else:
            apart.append(name)
    if apart:
        items = [{"matches": expected[n].matches, "actual": actual[n]} if expected[n].matches is not None
                 else {"schema": expected[n].schema_, "actual": _json_round_trip(actual[n])} for n in apart]
        verdicts.update(zip(apart, await _judge_apart(items)))
    return [OutputCheck(output=name, expected=rule, actual=actual.get(name), ok=verdicts[name][0],
                        note=verdicts[name][1]) for name, rule in expected.items()]


def check_reached(sites: list[str] | None, reached: list[dict]) -> OutputCheck | None:
    """The `(sites)` check: every host reached or refused must be one of the sites the Operator named."""
    if sites is None:
        return None
    unexpected: list[str] = []
    for entry in reached:
        host = entry["host"]
        if (host in UNNAMED_HOSTS or not host_allowed(host, sites)) and host not in unexpected:
            unexpected.append(host)
    return OutputCheck(
        output=SITES_CHECK, expected=Expectation(equals=[]), actual=unexpected, ok=not unexpected,
        note=_cut("reached hosts outside the sites: " + ", ".join(unexpected)) if unexpected else "",
    )


def spec_hash(spec: LibrarySpec | MasterSpec) -> str:
    # A single node without `kind`: it hashes as it did before master nodes, so its passed tests
    # still count. A master node hashes whole, its drafts included.
    dumped = spec.model_dump(mode="json", exclude={"kind"} if isinstance(spec, LibrarySpec) else None)
    return hashlib.sha256(json.dumps(dumped, sort_keys=True).encode()).hexdigest()
