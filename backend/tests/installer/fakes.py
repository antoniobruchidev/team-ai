"""A System that runs nothing: commands get made-up results, questions get the answers given.

Only `run` and `attach` are replaced, so sudo consent, the questions and the log behave as for real."""
import io
import tempfile
from pathlib import Path

from app.installer.state import Paths
from app.installer.system import Result, System


def made_paths(tmp_path: Path) -> Paths:
    root, home = tmp_path / "opt", tmp_path / "home"
    return Paths(root=root, app=root / "app", next=root / "app.next", previous=root / "app.previous",
                 data=home / "data", config=home / ".config" / "harness", tickets=home / "tickets",
                 backups=home / "backups", log=home / "install.log", unit=home / "teamai.service",
                 command=tmp_path / "teamai", operator_files=tmp_path / "operator", journal=root / "upgrade.json")


class FakeSystem(System):
    """`results` is keyed by a prefix of the command joined with spaces; the longest prefix wins and a
    command with none succeeds with no output. `calls` holds every command, joined the same
    way, and `inputs` what each was given to read."""

    def __init__(self, answers: list[str] | None = None, results: dict[str, Result] | None = None,
                 log: Path | None = None):
        self.output = io.StringIO()
        super().__init__(log or Path(tempfile.mkdtemp()) / "install.log",
                         stdin=io.StringIO("".join(f"{a}\n" for a in answers or [])), stdout=self.output)
        self.results = results or {}
        self.calls: list[str] = []
        self.inputs: list[str | None] = []

    def run(self, argv, *, input=None, timeout=60, env=None) -> Result:
        command = " ".join(argv)
        self.calls.append(command)
        self.inputs.append(input)
        matching = [prefix for prefix in self.results if command.startswith(prefix)]
        return self.results[max(matching, key=len)] if matching else Result(0, "", "")

    def attach(self, argv) -> int:
        return self.run(argv).code
