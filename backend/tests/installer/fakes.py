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
    way, `inputs` what each was given to read, `folders` where it ran and `private` those whose output
    stays out of the log."""

    def __init__(self, answers: list[str] | None = None, results: dict[str, Result] | None = None,
                 log: Path | None = None):
        self.output = io.StringIO()
        super().__init__(log or Path(tempfile.mkdtemp()) / "install.log",
                         stdin=io.StringIO("".join(f"{a}\n" for a in answers or [])), stdout=self.output)
        self.results = results or {}
        self.calls: list[str] = []
        self.inputs: list[str | None] = []
        self.folders: list[str | None] = []
        self.private: list[str] = []

    def run(self, argv, *, input=None, timeout=60, env=None, cwd=None, private=False, read_from=None,
            write_to=None) -> Result:
        command = " ".join(argv)
        self.calls.append(command)
        self.inputs.append(input)
        self.folders.append(cwd)
        if private:
            self.private.append(command)
        matching = [prefix for prefix in self.results if command.startswith(prefix)]
        return self.results[max(matching, key=len)] if matching else Result(0, "", "")

    def attach(self, argv, *, cwd=None, env=None) -> int:
        return self.run(argv, cwd=cwd, env=env).code

    def launch(self, argv, timeout) -> int | None:
        return self.run(argv, timeout=timeout).code


class ServiceSystem(FakeSystem):
    """A FakeSystem with TeamAI's service and port 7440. A start gives the service `PID`, listening.
    Questions about the two go to `queries`, not `calls`. `running` says how it is at the beginning."""
    PID = 500

    def __init__(self, answers=None, results=None, log=None, running=False):
        super().__init__(answers, results, log)
        self.queries: list[str] = []
        self.active, self.pid, self.restarts = "inactive", 0, 0
        self.listeners: list[int | None] = []  # None: another account's program, which shows no number
        if running:
            self.started()

    def started(self) -> None:
        self.active, self.pid, self.listeners = "active", self.PID, [self.PID]

    def asked(self) -> None:
        """Runs before each question about the service."""

    def run(self, argv, **kwargs) -> Result:
        if argv[:4] == ["systemctl", "--user", "show", "teamai"]:
            self.queries.append(" ".join(argv))
            self.asked()
            sub = {"active": "running", "activating": "auto-restart", "inactive": "dead"}.get(self.active, self.active)
            return Result(0, f"NRestarts={self.restarts}\nMainPID={self.pid}\n"
                             f"ActiveState={self.active}\nSubState={sub}\n", "")
        if argv[0] == "ss":
            self.queries.append(" ".join(argv))
            users = ["" if pid is None else f'users:(("python",pid={pid},fd=13))' for pid in self.listeners]
            return Result(0, "".join(f"LISTEN 0 2048 127.0.0.1:7440 0.0.0.0:* {user}\n" for user in users), "")
        result = super().run(argv, **kwargs)
        if argv[:2] == ["systemctl", "--user"] and result.code == 0:
            if argv[2] in ("start", "restart"):
                self.started()
            elif argv[2] == "stop":
                self.active, self.pid = "inactive", 0
                self.listeners = [pid for pid in self.listeners if pid != self.PID]
        return result
