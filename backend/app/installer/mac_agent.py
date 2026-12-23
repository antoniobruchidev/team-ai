"""What launchd starts on a Mac: TeamAI, with a log of limited size, which launchd itself cannot give it.

This process becomes TeamAI, so that launchd watches the right one. A child of it writes the log: at most two files of
LIMIT bytes, for the person only."""
import os
import signal
import sys
from pathlib import Path

from .mac import service_log

LIMIT = 5 << 20
PORT = 7440  # as service.py has it


def keep_log(source: int, log: Path, limit: int = LIMIT) -> None:
    """Until nobody can write any more. It always goes on reading: otherwise TeamAI would stand still."""
    file = -1
    while data := os.read(source, 1 << 16):
        try:
            if file < 0:
                log.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                file = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            os.write(file, data)
            if os.fstat(file).st_size >= limit:
                os.close(file)
                file = -1
                os.replace(log, log.with_name(f"{log.name}.1"))
        except OSError:  # a full disk, or a log that is gone
            if file >= 0:
                os.close(file)
            file = -1


def main() -> None:
    source, target = os.pipe()
    if os.fork() == 0:
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(number, signal.SIG_IGN)  # TeamAI's last words come after them
        os.setsid()  # launchd ends what is left of TeamAI's own group with it
        os.close(target)
        try:
            keep_log(source, service_log())
        finally:
            os._exit(0)
    os.close(source)
    os.dup2(target, 1)
    os.dup2(target, 2)
    os.close(target)
    os.execv(sys.executable, [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(PORT)])


if __name__ == "__main__":
    main()
