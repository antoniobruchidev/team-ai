"""The person's settings, carried from the installed version (`app`) into the new one (`app.next`), or
kept in a folder while no version is installed.

It needs PyYAML, so an upgrade imports it and is done with it before the program folders move."""
from itertools import takewhile
from pathlib import Path

import yaml

from . import mac
from .state import Paths, write_private
from .system import Result, StepFailed, System

SHARED = ("config/models.yaml", "config/external-resources.yaml")  # tracked by git, and changed by Settings
AGENTS = ".claude/agents/teamai"
_SHIPPED = "shipped"  # in the folder: SHARED as that version brought them


def merge_entries(base: dict, mine: dict, new: dict) -> dict:
    """What the person changed, added or removed since `base` stays so. The rest is as in `new`."""
    own = {name: entry for name, entry in mine.items() if name not in base or entry != base[name]}
    removed = base.keys() - mine.keys()
    merged = {name: own.get(name, entry) for name, entry in new.items() if name not in removed}
    return {**merged, **own}


def merge_settings(sys: System, paths: Paths) -> None:
    """Changes only app.next. Safe to run again."""
    for name in SHARED:
        file, shipped = paths.app / name, paths.next / name
        if file.exists() and shipped.exists():
            shown = _as_shipped(sys, paths.app, name)
            if shown.code:
                raise StepFailed(f"What {file} was when it was installed cannot be read: {shown.err.strip()}")
            _merge_file(file, shown.out, shipped)
    _copy_own(sys, paths.app, paths.next)


def save_settings(sys: System, program: Path, folder: Path) -> None:
    """Keeps them in a folder that is not there yet, with what restore_settings needs to merge them."""
    folder.mkdir(mode=0o700)
    for name in SHARED:
        if (program / name).exists():
            _copy(sys, program / name, folder / name)
            shown = _as_shipped(sys, program, name)
            if not shown.code:
                write_private(folder / _SHIPPED / name, shown.out)
    _copy_own(sys, program, folder)


def restore_settings(sys: System, folder: Path, program: Path) -> None:
    """Puts them in a program that has not run yet. Safe to run again, and .env is there only when all is."""
    for name in SHARED:
        file, base = folder / name, folder / _SHIPPED / name
        if file.exists() and (program / name).exists():
            # Without the base, all that the person had counts as theirs.
            _merge_file(file, base.read_text(encoding="utf-8") if base.exists() else "", program / name)
    _copy_own(sys, folder, program)


def _as_shipped(sys: System, program: Path, name: str) -> Result:
    return sys.run([mac.git() if mac.HERE else "git", "-C", str(program), "show", f"HEAD:{name}"])


def _copy_own(sys: System, source: Path, target: Path) -> None:
    """What no release ships. .env goes last."""
    local = [file.relative_to(source) for file in sorted(source.glob("config/local-*.yaml"))]
    for name in [*local, Path(AGENTS), Path(".env")]:
        if (source / name).exists():
            if name == Path(".env"):  # so that its copy is closed to the Operator from its first moment on
                (source / name).chmod(0o600)
            _copy(sys, source / name, target / name)


def _copy(sys: System, source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    command = ["cp", "-a", "-T", "--", str(source), str(target)]
    done = sys.run(mac.copy_command(source, target) if mac.HERE else command, timeout=None)
    if done.code:
        raise StepFailed(f"{source} could not be copied to {target}: {done.err.strip()}")


def _merge_file(file: Path, base_text: str, shipped: Path) -> None:
    """Into `shipped`."""
    try:
        text = file.read_text(encoding="utf-8")
        base, mine, new = _parse(base_text), _parse(text), _parse(shipped.read_text(encoding="utf-8"))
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
