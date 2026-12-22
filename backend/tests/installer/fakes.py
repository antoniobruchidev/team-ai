"""A System that runs nothing: commands get made-up results, questions get the answers given.

Only `run` and `attach` are replaced, so sudo consent, the questions and the log behave as for real."""
import io
import tempfile
from pathlib import Path

from app.installer.system import Result, System


class FakeSystem(System):
    """`results` is keyed by a prefix of the command joined with spaces; the longest prefix wins and a
    command with none succeeds with no output. `calls` holds every command, joined the same way."""

    def __init__(self, answers: list[str] | None = None, results: dict[str, Result] | None = None,
                 log: Path | None = None):
        self.output = io.StringIO()
        super().__init__(log or Path(tempfile.mkdtemp()) / "install.log",
                         stdin=io.StringIO("".join(f"{a}\n" for a in answers or [])), stdout=self.output)
        self.results = results or {}
        self.calls: list[str] = []

    def run(self, argv, *, input=None, timeout=60, env=None) -> Result:
        command = " ".join(argv)
        self.calls.append(command)
        matching = [prefix for prefix in self.results if command.startswith(prefix)]
        return self.results[max(matching, key=len)] if matching else Result(0, "", "")

    def attach(self, argv) -> int:
        return self.run(argv).code
