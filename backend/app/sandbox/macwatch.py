"""The limits of the Mac sandbox. macOS has no cgroups: a thread looks at every run's processes many times a second,
adds up their memory, processes and threads, processor time and scratch space, and kills a run that is over.

A thread, not a task of the event loop: a busy backend must not stop the watch. If a look fails, every run is
killed: nothing runs unwatched.
"""
from __future__ import annotations

import logging
import signal
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .core import Limits, mb_text
from .macprocs import Usage, folder_bytes

log = logging.getLogger(__name__)

POLL_S = 0.05
SCRATCH_EVERY = 5  # looks between two of the scratch folder
FORGET_EVERY = 40  # looks after which processes known as strangers are asked about again
BREAK_S = 1.0  # so long without a look, and a stranger's number may belong to another process
CPU_BURST_S = 0.5  # processor time a quiet run may save up, times its cpus
MB = 1024 * 1024


@dataclass(eq=False)
class Run:
    mark: str
    limits: Limits
    scratch: Path
    pid: int | None = None  # its first process
    deadline: float | None = None  # monotonic; the backstop past the caller's own timeout
    ports: frozenset[int] = frozenset()  # inbound ports: on the loopback only
    hit: str | None = None  # the limit it ran into, as the run's error text
    ending: bool = False
    paused: bool = False
    saved_cpu_s: float = 0.0
    cpu_s: dict[tuple[int, int], float] = field(default_factory=dict)  # by process and its start, at the last look

    def __post_init__(self) -> None:
        self.saved_cpu_s = self.limits.cpus * CPU_BURST_S


class Watcher:
    def __init__(self, procs, *, mark: str, memory_max_mb: int, tasks_max: int):
        self.procs = procs
        self.mark = mark  # of every run of this backend
        self.memory_max_mb = memory_max_mb
        self.tasks_max = tasks_max
        self._runs: list[Run] = []
        self._owner: dict[int, tuple[Run, int] | None] = {}  # its run and start; None: a stranger
        self._looks = 0
        self._last: float | None = None
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def add(self, run: Run) -> None:
        with self._lock:
            self._runs.append(run)
            if self._thread is None:
                self._last = None
                self._owner = {}
                self._thread = threading.Thread(target=self._loop, name="sandbox-watcher", daemon=True)
                self._thread.start()

    def remove(self, run: Run) -> None:
        with self._lock:
            if run in self._runs:
                self._runs.remove(run)

    def _loop(self) -> None:
        while True:
            started = time.monotonic()
            with self._lock:
                runs = list(self._runs)
                if not runs:
                    self._thread = None
                    return
            try:
                self.look(runs, started)
            except Exception:  # noqa: BLE001 - whatever it is, the runs may not go on unwatched
                log.exception("the sandbox watcher failed: its runs are stopped")
                for run in runs:
                    self._stop(run, "the sandbox could not watch its limits")
            time.sleep(max(0.005, POLL_S - (time.monotonic() - started)))

    def _members(self, runs: list[Run], passed: float) -> dict[Run, dict[int, Usage]]:
        """Each run's processes. A process with a run's mark keeps it, so each is asked about once; the start time
        tells whether the number still means that process. Strangers are not worth a call at every look: macOS
        gives out all other numbers before one comes again, which takes longer than the time between two looks.
        A run's first process is one until sandbox-exec has put its profile on."""
        self._looks += 1
        known = self._owner
        if self._looks % FORGET_EVERY == 0 or passed > BREAK_S:
            known = {p: o for p, o in known.items() if o is not None}
        first = {run.pid for run in runs}
        found: dict[Run, dict[int, Usage]] = {run: {} for run in runs}
        self._owner = {}
        for pid in self.procs.pids():
            if pid in known and known[pid] is None and pid not in first:
                self._owner[pid] = None
                continue
            usage = self.procs.usage(pid)  # before the question, so a number that changes hands shows next time
            if usage is None:
                continue
            run, started = known.get(pid) or (None, 0)
            if run not in found or started != usage.started:
                run = None
                if self.procs.belongs(pid, self.mark):
                    run = next((r for r in runs if self.procs.belongs(pid, r.mark)), None)
                    if run is None:
                        continue  # of a run that comes or goes just now: not a stranger
            self._owner[pid] = None if run is None else (run, usage.started)
            if run is not None:
                found[run][pid] = usage
        return found

    def look(self, runs: list[Run], now: float) -> None:
        passed = 0.0 if self._last is None else now - self._last
        self._last = now
        memory: dict[Run, int] = {}
        tasks: dict[Run, int] = {}
        for run, usages in self._members(runs, passed).items():
            memory[run] = sum(u.memory for u in usages.values())
            tasks[run] = sum(u.threads for u in usages.values())
            if run.ending:
                self._stop(run, run.hit)
            elif memory[run] > run.limits.memory_mb * MB:
                self._stop(run, f"out of memory (limit {mb_text(run.limits.memory_mb)})")
            elif tasks[run] > run.limits.tasks:
                self._stop(run, f"too many processes (limit {run.limits.tasks})")
            elif self._looks % SCRATCH_EVERY == 0 and self._scratch(run, usages) > run.limits.scratch_mb * MB:
                self._stop(run, f"scratch space full (limit {mb_text(run.limits.scratch_mb)})")
            elif run.ports and any(self.procs.exposed_ports(p) & run.ports for p in usages):
                self._stop(run, "the program opened its port to the network: it may listen on 127.0.0.1 only")
            elif run.deadline is not None and now > run.deadline:
                self._stop(run, None)
            else:
                self._pace(run, usages, passed)
        self._together(memory, self.memory_max_mb * MB,
                       f"out of memory (all sandboxes together, limit {mb_text(self.memory_max_mb)})")
        self._together(tasks, self.tasks_max, f"too many processes (all sandboxes together, limit {self.tasks_max})")

    def _scratch(self, run: Run, pids) -> int:
        deleted: dict[tuple[int, int], int] = {}
        for pid in pids:
            deleted.update(self.procs.deleted_files(pid))
        return folder_bytes(run.scratch) + sum(deleted.values())

    def _together(self, amounts: dict[Run, int], limit: int, why: str) -> None:
        """Over the limit of all runs together, the largest goes, until the rest fit."""
        left = {run: n for run, n in amounts.items() if not run.ending}
        while left and sum(left.values()) > limit:
            largest = max(left, key=left.__getitem__)
            del left[largest]
            self._stop(largest, why)

    def _pace(self, run: Run, usages: dict[int, Usage], passed: float) -> None:
        """Hold the run to its cpus on average: past them it is stopped until its time has come again."""
        used = sum(max(0.0, u.cpu_s - run.cpu_s.get((pid, u.started), 0.0)) for pid, u in usages.items())
        run.cpu_s = {(pid, u.started): u.cpu_s for pid, u in usages.items()}
        run.saved_cpu_s = min(run.saved_cpu_s + run.limits.cpus * passed - used, run.limits.cpus * CPU_BURST_S)
        if run.saved_cpu_s < 0:
            run.paused = True
            for pid in usages:  # again at every look: a new process may have been missed
                self.procs.signal(pid, signal.SIGSTOP)
        elif run.paused:
            run.paused = False
            for pid in usages:
                self.procs.signal(pid, signal.SIGCONT)

    def _stop(self, run: Run, why: str | None) -> None:
        """Kill now, and at every look until the run is removed: the others are not kept waiting."""
        if not run.ending:
            run.ending = True
            run.hit = why
        try:
            self.procs.kill_all(run.mark, 0.05)
        except OSError:
            log.exception("a sandboxed run could not be stopped yet")
