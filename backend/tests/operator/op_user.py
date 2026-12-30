"""Settings and monkeypatches that run an Operator as `harness-operator` through the fake sudo.

Nothing here needs the OS user to exist: the uid lookups are patched to the test's own uid, and the
fake sudo's processes count as root's, as real sudo's do."""

import os
import sys
from pathlib import Path

from app.config import Settings
from app.operator import files
from procs import cmdline as _cmdline

OPERATOR_USER = "harness-operator"
FAKE_SUDO = Path(__file__).resolve().parent / "fake_sudo.py"


def _write_wrapper(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n{body}")
    path.chmod(0o755)
    return path


def as_operator_user(settings: Settings, tmp_path: Path, monkeypatch, *, claude: str | None = None,
                     opencode: Path | None = None,
                     codex: Path | None = None) -> Settings:
    """`settings` with the Operator running as harness-operator: `claude` (Python source) and
    `opencode` and `codex` (scripts run with runpy) become executable wrappers in tmp_path/bin."""
    import app.operator.agents.server_proc as oc

    monkeypatch.setattr(files, "_MAC", False)  # a Mac refuses programs and a sudo of the settings' own, as these are
    real_pid_uid, real_pid_uids, real_comm = oc._pid_uid, oc._pid_uids, oc._comm
    monkeypatch.setattr(oc, "_user_uid", lambda user: os.getuid() if user == OPERATOR_USER else None)
    monkeypatch.setattr(oc, "_pid_uid", lambda pid: 0 if "fake_sudo" in _cmdline(pid) else real_pid_uid(pid))
    # The leftover check reads real and effective uid, laid out as real sudo's are:
    # real = the invoking owner, effective = root.
    monkeypatch.setattr(oc, "_pid_uids",
                        lambda pid: (os.getuid(), 0) if "fake_sudo" in _cmdline(pid) else real_pid_uids(pid))
    monkeypatch.setattr(oc, "_comm", lambda pid: "sudo" if "fake_sudo" in _cmdline(pid) else real_comm(pid))
    monkeypatch.setenv("FAKE_SUDO_FORK", "1")  # the command is sudo's child, as under real sudo
    update: dict = {
        "operator_os_user": OPERATOR_USER, "operator_sudo": [sys.executable, str(FAKE_SUDO)],
        "operator_dir": tmp_path / "opfiles",
    }
    bin_dir = tmp_path / "bin"
    if claude is not None:
        update["operator_claude"] = _write_wrapper(bin_dir / "claude", claude)
    if opencode is not None:
        update["operator_opencode"] = _write_wrapper(
            bin_dir / "opencode", f"import runpy\nrunpy.run_path({str(opencode)!r}, run_name='__main__')\n")
    if codex is not None:
        update["operator_codex"] = _write_wrapper(
            bin_dir / "codex", f"import runpy\nrunpy.run_path({str(codex)!r}, run_name='__main__')\n")
    return settings.model_copy(update=update)
