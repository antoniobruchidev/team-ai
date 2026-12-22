"""The person's settings, carried from the installed version (`app`) into the new one (`app.next`).

It needs PyYAML, so an upgrade imports it and is done with it before the program folders move."""
from itertools import takewhile
from pathlib import Path

import yaml

from .state import Paths
from .system import StepFailed, System

SHARED = ("config/models.yaml", "config/external-resources.yaml")  # tracked by git, and changed by Settings
AGENTS = ".claude/agents/teamai"


def merge_entries(base: dict, mine: dict, new: dict) -> dict:
    """What the person changed, added or removed since `base` stays so. The rest is as in `new`."""
    own = {name: entry for name, entry in mine.items() if name not in base or entry != base[name]}
    removed = base.keys() - mine.keys()
    merged = {name: own.get(name, entry) for name, entry in new.items() if name not in removed}
    return {**merged, **own}


def merge_settings(sys: System, paths: Paths) -> None:
    """Changes only app.next. Safe to run again."""
    for name in SHARED:
        _merge_file(sys, paths, name)
    local = [file.relative_to(paths.app) for file in sorted(paths.app.glob("config/local-*.yaml"))]
    for name in [Path(".env"), *local, Path(AGENTS)]:
        source, target = paths.app / name, paths.next / name
        if not source.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        done = sys.run(["cp", "-a", "-T", "--", str(source), str(target)], timeout=None)
        if done.code:
            raise StepFailed(f"{source} could not be copied to the new version: {done.err.strip()}")


def _merge_file(sys: System, paths: Paths, name: str) -> None:
    file, shipped = paths.app / name, paths.next / name
    if not file.exists() or not shipped.exists():
        return
    shown = sys.run(["git", "-C", str(paths.app), "show", f"HEAD:{name}"])
    if shown.code:
        raise StepFailed(f"What {file} was when it was installed cannot be read: {shown.err.strip()}")
    try:
        text = file.read_text(encoding="utf-8")
        base, mine, new = _parse(shown.out), _parse(text), _parse(shipped.read_text(encoding="utf-8"))
        if mine == base:
            return
        sections = [*new, *(section for section in mine if section not in new)]
        merged = {section: _merge_section(*(version.get(section) for version in (base, mine, new)))
                  for section in sections}
    except (ValueError, yaml.YAMLError) as error:
        raise StepFailed(f"{file} cannot be carried over to the new version: {error}") from error
    comment = "".join(takewhile(lambda line: line.startswith("#"), text.splitlines(keepends=True)))
    shipped.write_text(comment + yaml.safe_dump(merged, sort_keys=False, allow_unicode=True), encoding="utf-8")


def _parse(text: str) -> dict:
    found = yaml.safe_load(text)
    if found is not None and not isinstance(found, dict):
        raise ValueError("it does not hold settings")
    return found or {}


def _merge_section(base, mine, new):
    """`models` is a list; the other sections go by name."""
    versions = [base, mine, new]
    if all(isinstance(version, list | None) for version in versions):
        return list(merge_entries(*(_by_model(version or []) for version in versions)).values())
    if all(isinstance(version, dict | None) for version in versions):
        return merge_entries(*(version or {} for version in versions))
    return new if mine == base else mine


def _by_model(models: list) -> dict[tuple[str, str], dict]:
    """By provider and id, as TeamAI tells them apart: two providers may offer the same id."""
    found = {}
    for model in models:
        if not isinstance(model, dict) or "id" not in model:
            raise ValueError("one of its models has no id")
        provider = str(model.get("provider"))
        found[provider, str(model["id"]).removeprefix(f"{provider}/")] = model
    return found
