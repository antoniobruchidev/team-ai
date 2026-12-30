"""Where TeamAI's files are, the installer's record of what it did, and .env editing.

Standard library only: an upgrade runs this while the Python environment's files move. So .env is read
and written here as python-dotenv, which the program reads it with, would."""
import codecs
import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal

from . import mac
from .system import StepFailed

RECORD = ".teamai-installer.json"


@dataclass(frozen=True)
class Paths:
    """Paths.default() for real use; tests pass their own."""
    root: Path
    app: Path
    next: Path
    previous: Path
    data: Path
    config: Path
    tickets: Path
    backups: Path
    log: Path
    unit: Path
    command: Path
    operator_files: Path
    journal: Path

    @classmethod
    def default(cls) -> "Paths":
        root, home = Path("/opt/teamai"), Path.home()
        return cls(
            root=root, app=root / "app", next=root / "app.next", previous=root / "app.previous",
            data=home / ".local/share/teamai", config=home / ".config/harness",
            tickets=home / ".local/share/harness/tickets", backups=home / ".local/share/teamai-backups",
            log=home / ".local/state/teamai/install.log", unit=mac.agent_file(home) if mac.HERE else home / ".config/systemd/user/teamai.service",
            command=Path("/usr/local/bin/teamai"),
            operator_files=Path(mac.LIB if mac.HERE else "/var/lib") / "harness/operator",
            journal=root / "upgrade.json")


@dataclass
class State:
    """The installer's record, config/.teamai-installer.json. Its being there also says that this
    TeamAI is the installer's to change."""
    path: Path
    version: str = ""
    agents: list[str] = field(default_factory=list)
    owner_reads_home: bool = False
    serve_port: int | None = None
    voice: Literal["", "local", "remote"] = ""
    skipped: list[str] = field(default_factory=list)
    added_profiles: list[str] = field(default_factory=list)
    added_delegation: bool = False
    finished: bool = False
    phone: Literal["", "yes", "no"] = ""  # whether TeamAI will be used from one
    paired: bool = False  # a phone was paired by the installer once; it may have been removed since
    restart_needed: bool = False  # .env changed and TeamAI still runs with the old one
    setup_pending: bool = False  # the Operator's user may not have what agents and owner_reads_home say
    claude_copied: str = ""  # which of the person's Claude Code programs the Operator has a copy of
    # The computer's Python, such as 3.12 (on a Mac TeamAI's own, by its folder's name), when the Operator's user was
    # last set up: its own environment works with no other. Empty in a record from before this was kept, and without an Operator.
    operator_python: str = ""
    # The copy that an uninstall made of the Operator's folders, while it has not deleted them all. Only another
    # uninstall reads it, to go on: whatever else changes TeamAI empties it first.
    archived: str = ""
    to_restore: list[str] = field(default_factory=list)  # the archives that wait for an Operator to have them back
    unknown: dict = field(default_factory=dict)  # a newer version's keys, saved back as they were

    @classmethod
    def load(cls, paths: Paths) -> "State":
        path = paths.config / RECORD
        state = cls(path)
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(record, dict):
                raise ValueError("it does not hold a record")
            for key, value in record.items():
                if key in ("path", "unknown") or key not in cls.__dataclass_fields__:
                    state.unknown[key] = value
                elif _fits(key, value):
                    setattr(state, key, value)
                else:
                    raise ValueError(f"its {key} is not what the installer writes")
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as error:
            raise StepFailed(f"The installer's record, {path}, cannot be read: {error}") from error
        return state

    def save(self) -> None:
        record = asdict(self)
        del record["path"]
        record = {**record.pop("unknown"), **record}
        write_private(self.path, json.dumps(record, indent=2) + "\n")


def _fits(key: str, value: object) -> bool:
    if key in ("agents", "skipped", "added_profiles", "to_restore"):
        return isinstance(value, list) and all(isinstance(item, str) for item in value)
    if key in ("owner_reads_home", "added_delegation", "finished", "paired", "restart_needed",
               "setup_pending"):
        return isinstance(value, bool)
    if key == "serve_port":
        return value is None or type(value) is int
    if key == "voice":
        return value in ("", "local", "remote")
    if key == "phone":
        return value in ("", "yes", "no")
    return isinstance(value, str)


def write_private(path: Path, text: str) -> None:
    """Replaces the file in one step, mode 600. A folder that was missing is made, mode 700."""
    path = Path(os.path.realpath(path))  # a link stays a link
    temporary = None
    try:
        if not path.parent.is_dir():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.parent.chmod(0o700)
        fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
        with open(fd, "w", encoding="utf-8") as file:
            os.fchmod(fd, 0o600)
            file.write(text)
            file.flush()
            mac.flush(fd)
        os.replace(temporary, path)
    except OSError as error:
        raise StepFailed(f"{path} cannot be written: {error.strerror}.") from error
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


# --- .env ---

# One setting or line of the file. A quoted value may go over several lines.
_ENTRY = re.compile(
    r"""[^\S\n]*(?:export[^\S\n]+)?[^=#\s'"]+[^\S\n]*=[^\S\n]*"""
    r"""(?:'(?:\\[\s\S]|[^'\\])*'|"(?:\\[\s\S]|[^"\\])*")[^\n]*\n?"""
    r"""|[^\n]*\n?""")
_SETTING = re.compile(r"[^\S\n]*(?:export[^\S\n]+)?([^=#\s'\"]+)[^\S\n]*(=[^\S\n]*)?([\s\S]*)")
_QUOTED = {"'": (re.compile(r"'((?:\\[\s\S]|[^'\\])*)'"), re.compile(r"\\[\\']")),
           '"': (re.compile(r'"((?:\\[\s\S]|[^"\\])*)"'), re.compile(r"""\\[\\'"abfnrtv]"""))}
_VARIABLE = re.compile(r"\$\{([^\}:]*)(?::-([^\}]*))?\}")


def env_get(path: Path, key: str) -> str | None:
    """The value the program will see for `key`, or None."""
    values: dict[str, str | None] = {}
    for entry in _entries(path):
        setting = _SETTING.match(entry)
        if not setting:
            continue
        name, equals, rest = setting.groups()
        value = None
        if equals:
            value = _value(equals, rest)
            known = {**os.environ, **values}
            value = _VARIABLE.sub(lambda m: known.get(m[1], m[2] or "") or "", value)
        values[name] = value
    return values.get(key)


def env_set(path: Path, values: dict[str, str | None]) -> None:
    """Sets each key, or removes it for None. A key's line takes the place of its setting, or else of
    its commented-out example, or else goes at the end. Everything else stays."""
    for key, value in values.items():
        if not re.fullmatch(r"[A-Za-z_]\w*", key, re.ASCII):
            raise ValueError(f"{key!r} is not the name of a setting")
        if value is not None and ("\n" in value or "\r" in value):
            raise ValueError(f"the value of {key} has more than one line")
    entries = _entries(path)
    for key, value in values.items():
        name = rf"[^\S\n]*(?:export[^\S\n]+)?{key}[^\S\n]*(?:=|\n|$)"
        found = [i for i, entry in enumerate(entries) if re.match(name, entry)]
        if value is None:
            entries = [entry for i, entry in enumerate(entries) if i not in found]
            continue
        line = f"{key}={_quote(value)}\n"
        examples = (i for i, entry in enumerate(entries) if re.match(rf"[^\S\n]*#{name}", entry))
        place = found[0] if found else next(examples, None)
        if place is None:
            if entries and not entries[-1].endswith("\n"):
                entries[-1] += "\n"
            entries.append(line)
        else:
            entries[place] = line
            entries = [entry for i, entry in enumerate(entries) if i == place or i not in found]
    if entries or path.exists():  # removing from a file that is not there makes none
        write_private(path, "".join(entries))


def _entries(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as error:
        raise StepFailed(f"{path} cannot be read: {error}") from error
    return [entry for entry in _ENTRY.findall(text) if entry]


def _value(equals: str, rest: str) -> str:
    quoted = _QUOTED.get(rest[:1])
    if quoted:
        whole, escapes = quoted
        match = whole.match(rest)
        return escapes.sub(lambda m: codecs.decode(m[0], "unicode-escape"), match[1]) if match else ""
    if len(equals) > 1 and rest.startswith("#"):
        return ""
    return re.sub(r"\s+#.*", "", rest.split("\n")[0]).rstrip()


def _quote(value: str) -> str:
    """Single quotes keep everything but \\ and ', which are escaped. python-dotenv still expands
    ${...}, and has no escape for that: ${:-$} is the variable with no name, so it gives a $."""
    value = value.replace("\\", "\\\\").replace("'", "\\'")
    return "'" + value.replace("${", "${:-$}{") + "'"
