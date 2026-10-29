import asyncio

from app.codespaces import lifecycle
from app.codespaces.service import CodespaceError


class Tickets:
    def __init__(self, rows):
        self.rows = rows

    def list(self):
        return self.rows


class Svc:
    def __init__(self, jobs):
        self.jobs, self.deleted, self.awake, self.fail = jobs, [], 0, False
        self.created = {}

    def record(self, job):
        return {"created_at": self.created[job]} if job in self.created else None

    async def reap(self, alive):
        if self.fail:
            raise CodespaceError("boom ghp_SECRET")
        for j in list(self.jobs):
            if not alive(j):
                self.deleted.append(j)
        return []

    async def keep_awake(self):
        self.awake += 1
        if self.fail:
            raise CodespaceError("boom ghp_SECRET")


TICKETS = Tickets([
    {"id": 1, "status": "building", "route": "codespace"},
    {"id": 2, "status": "sent", "preview_status": "stopped", "pr": "https://github.com/o/r/pull/2"},
    {"id": 3, "status": "building", "preview_status": "ready", "pr": "https://github.com/o/r/pull/3"},
    {"id": 4, "status": "building", "preview_status": "ready", "pr": "https://github.com/o/r/pull/4", "pr_closed_unmerged": True},
])


async def test_sweep_keeps_live_jobs():
    svc = Svc(["ticket-1-build", "ticket-2-preview", "ticket-3-preview", "ticket-4-preview", "ticket-9-build", "run-r-n"])
    await lifecycle.sweep(svc, TICKETS)
    assert svc.deleted == ["ticket-2-preview", "ticket-4-preview", "ticket-9-build", "run-r-n"]


async def test_sweep_exact_case():
    svc = Svc(["ticket-1-build", "ticket-2-preview", "run-r-n"])
    await lifecycle.sweep(svc, TICKETS)
    assert svc.deleted == ["ticket-2-preview", "run-r-n"]


async def test_sweep_swallows_errors(caplog):
    svc = Svc(["x"])
    svc.fail = True
    await lifecycle.sweep(svc, TICKETS, awake=True)
    assert "SECRET" not in caplog.text and svc.awake == 1


async def test_loop_keeps_awake_every_20th_tick_and_survives_errors():
    svc = Svc([])
    svc.fail = True
    task = asyncio.create_task(lifecycle.run_loop(svc, TICKETS, since=0, tick_s=0))
    for _ in range(100):
        await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled() and svc.awake >= 1


async def test_loop_keeps_node_jobs_started_by_this_process():
    svc = Svc(["run-new", "run-old", "run-serve"])
    svc.created = {"run-new": 150.0, "run-old": 50.0, "run-serve": 120.0}
    await lifecycle.sweep(svc, TICKETS, since=100.0)
    assert svc.deleted == ["run-old"]  # run-serve (kept until its deadline) survives; reap handles the deadline


async def test_startup_sweep_reaps_all_node_jobs():
    svc = Svc(["run-new"])
    svc.created = {"run-new": 150.0}
    await lifecycle.sweep(svc, TICKETS)
    assert svc.deleted == ["run-new"]


async def test_real_store_preview_alive_only_with_open_pr(tmp_path):
    from app.store.tickets import TicketStore

    store = TicketStore(tmp_path)
    for i in range(3):
        await store.file("flow", f"t{i}", "plan", "b", None)
        t = store.get(i + 1)
        t["status"], t["branch"], t["pr"] = "building", f"feat/t{i}", f"https://github.com/o/r/pull/{i + 1}"
        store._save(t)
        await store.begin_preview(i + 1)
    await store.mark_merged(2, "https://github.com/o/r/pull/2", "t", "a" * 40)
    await store.mark_pr_closed(3, "https://github.com/o/r/pull/3")
    alive = lifecycle.make_alive(store)
    assert [alive(f"ticket-{i}-preview") for i in (1, 2, 3)] == [True, False, False]


async def test_interrupted_starting_preview_is_failed_and_deleted(tmp_path):
    from app.store.tickets import TicketStore

    store = TicketStore(tmp_path)
    for i in range(2):
        await store.file("flow", f"t{i}", "plan", "b", None)
        t = store.get(i + 1)
        t["status"], t["branch"], t["pr"] = "building", f"feat/t{i}", f"https://github.com/o/r/pull/{i + 1}"
        store._save(t)
        await store.begin_preview(i + 1)
    await store.finish_preview(2, "cs", "https://cs-7441.app.github.dev", "a" * 40, "t")
    svc = Svc([])
    svc.finish_calls = []

    async def finish(job):
        svc.finish_calls.append(job)

    svc.finish = finish
    assert await lifecycle.fail_interrupted_previews(store, svc) == [1]
    assert svc.finish_calls == ["ticket-1-preview"]
    assert store.get(1)["preview_status"] == "failed" and store.get(1)["preview_tests"] == lifecycle.INTERRUPTED
    assert store.get(2)["preview_status"] == "ready"
    assert (await store.begin_preview(1))["preview_status"] == "starting"


async def test_launching_build_survives_a_tick_but_not_a_restart(tmp_path):
    from app.store.tickets import TicketStore

    store = TicketStore(tmp_path)
    await store.file("flow", "t", "plan", "b", None)
    t = store.get(1)
    t["status"], t["branch"] = "approved", "feat/t"
    store._save(t)
    await store.begin_launch(1)  # status launching, route not yet set
    svc = Svc(["ticket-1-build"])
    task = asyncio.create_task(lifecycle.run_loop(svc, store, since=0, tick_s=0))
    for _ in range(20):
        await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert svc.deleted == []
    assert await store.reset_stranded() == [1]  # restart: launch_unknown
    await lifecycle.sweep(svc, store)
    assert svc.deleted == ["ticket-1-build"]


class Reaper(Svc):
    async def reap(self, alive):
        gone = [j for j in self.jobs if not alive(j)]
        self.deleted += gone
        return gone


async def _preview_ticket(store, status="building"):
    await store.file("flow", "t", "plan", "b", None)
    t = store.get(1)
    t["status"], t["branch"], t["pr"] = status, "feat/t", "https://github.com/o/r/pull/1"
    store._save(t)
    await store.begin_preview(1)
    await store.finish_preview(1, "cs", "https://cs-7441.app.github.dev", "a" * 40, "t")


async def test_reaped_preview_ends_stopped(tmp_path):
    from app.store.tickets import TicketStore

    store = TicketStore(tmp_path)
    await _preview_ticket(store)
    svc = Reaper(["ticket-1-preview"])
    store_rows = store.get(1)
    assert store_rows["preview_status"] == "ready"
    # deadline reap: the service reports the job gone even though the ticket still wants it
    class Deadline(Reaper):
        async def reap(self, alive):
            return ["ticket-1-preview"]

    await lifecycle.sweep(Deadline([]), store)
    assert store.get(1)["preview_status"] == "stopped"


async def test_rebuild_clearing_pr_stops_preview(tmp_path):
    from app.store.tickets import TicketStore

    store = TicketStore(tmp_path)
    await _preview_ticket(store)
    t = store.get(1)
    t["pr"] = None  # Start build again: finish_launch clears the pull request
    store._save(t)
    svc = Reaper(["ticket-1-preview"])
    await lifecycle.sweep(svc, store)
    assert svc.deleted == ["ticket-1-preview"]
    assert store.get(1)["preview_status"] == "stopped"


async def test_preview_of_closed_ticket_is_not_alive(tmp_path):
    from app.store.tickets import TicketStore

    store = TicketStore(tmp_path)
    await _preview_ticket(store)
    t = store.get(1)
    t["status"] = "closed"
    store._save(t)
    assert lifecycle.make_alive(store)("ticket-1-preview") is False
