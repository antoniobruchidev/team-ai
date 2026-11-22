import asyncio
import json
import socket
import time

import httpx
import pytest

from app.package import server as server_mod
from app.package.engine import open_engine
from app.package.jobs import JobQueue
from app.package.__main__ import _serve as serve_command
from app.package.server import _bind, make_app, parse_listen, serve
from app.webhooks import sign
from tests.package.test_engine import (HOOK, HOOK_TO_CODE, _code, _done, _set_up, engine_and_jobs,  # noqa: F401
                                       home, make_package)

SECRET = "hook-secret"


@pytest.fixture
async def package(make_package, home):
    archive = make_package("Hooked", [HOOK, _code("result = inputs['input']")], HOOK_TO_CODE, webhook="intake")
    _set_up(home, webhook="intake")
    return archive


def _post(app_client, body=b'{"a": 1}', *, name="intake", post_id=None, secret=SECRET, ts=None, sig=None):
    ts = str(int(time.time()) if ts is None else ts)
    headers = {"X-TeamAI-Timestamp": ts, "X-TeamAI-Signature": sig or sign(secret, ts, body)}
    if post_id is not None:
        headers["X-TeamAI-Post-Id"] = post_id
    return app_client.post(f"/hooks/{name}", content=body, headers=headers)


async def _client(engine, jobs):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=make_app(engine, jobs)), base_url="http://t")


async def test_each_refusal_and_health(package, home):
    async with engine_and_jobs(package, home) as (engine, jobs):
        async with await _client(engine, jobs) as c:
            assert (await _post(c, name="other")).status_code == 404
            r = await _post(c, b"x" * (256 * 1024 + 1))
            assert (r.status_code, r.json()["detail"]) == (413, server_mod.TOO_BIG)
            assert (await _post(c, secret="wrong")).status_code == 401
            assert (await _post(c, ts=1)).status_code == 401
            assert (await c.post("/hooks/intake", content=b"{}")).status_code == 401
            r = await _post(c, b"not json")
            assert (r.status_code, r.json()["detail"]) == (400, "the body is not JSON")
            r = await _post(c, post_id="bad id!")
            assert (r.status_code, r.json()["detail"]) == (400, "bad post id")
            h = await c.get("/health")
            assert h.json() == {"ok": True, "package": engine.manifest["slug"],
                                "version": engine.manifest["package_version"]}


async def test_no_secret_fails_closed(package, home):
    async with engine_and_jobs(package, home) as (engine, jobs):
        engine.home.hook_secrets.delete("intake")
        async with await _client(engine, jobs) as c:
            assert (await _post(c)).status_code == 401


async def test_a_good_post_queues_a_job_that_runs(package, home):
    async with engine_and_jobs(package, home) as (engine, jobs):
        async with await _client(engine, jobs) as c:
            r = await _post(c, b'{"order": 7}')
            assert r.status_code == 202
            job = await _done(engine, r.json()["job_id"])
        run = await engine.run_store.get_run(job["run_id"])
        assert run.status == "completed"
        events = await engine.run_store.events(run.id)
        out = next(e.payload["outputs"] for e in events if e.type == "node_finished" and e.node_id == "code")
        assert out == {"result": {"order": 7}}


async def test_same_post_id_twice_one_job(package, home):
    async with engine_and_jobs(package, home) as (engine, jobs):
        async with await _client(engine, jobs) as c:
            first = await _post(c, post_id="p-1")
            assert first.status_code == 202
            again = await _post(c, post_id="p-1", ts=int(time.time()) - 1)  # a fresh signature, same id
            assert (again.status_code, again.json()) == (200, {"job_id": first.json()["job_id"], "duplicate": True})
        ids = {j["id"] for s in ("queued", "running", "done") for j in await engine.run_store.package_jobs(s)}
        assert ids == {first.json()["job_id"]}


async def test_a_replayed_signature_is_taken(package, home):
    async with engine_and_jobs(package, home) as (engine, jobs):
        async with await _client(engine, jobs) as c:
            ts = int(time.time())
            assert (await _post(c, ts=ts)).status_code == 202
            r = await _post(c, ts=ts)
            assert (r.status_code, r.json()["detail"]) == (409, "this post was already taken")


async def test_an_id_in_flight_is_409(package, home, monkeypatch):
    async with engine_and_jobs(package, home) as (engine, jobs):
        gate, entered = asyncio.Event(), asyncio.Event()
        real = jobs.submit

        async def slow(body, post_id=None):
            entered.set()
            await gate.wait()
            return await real(body, post_id)

        monkeypatch.setattr(jobs, "submit", slow)
        async with await _client(engine, jobs) as c:
            first = asyncio.create_task(_post(c, post_id="p-2"))
            await entered.wait()
            r = await _post(c, post_id="p-2", ts=int(time.time()) - 1)
            assert (r.status_code, r.json()["detail"]) == (409, "this post is being taken")
            gate.set()
            assert (await first).status_code == 202


async def test_429_when_full(package, home, monkeypatch):
    async with engine_and_jobs(package, home, max_runs=1, max_queued=1) as (engine, jobs):
        for t in jobs._workers:
            t.cancel()  # nothing takes jobs off the queue
        await asyncio.gather(*jobs._workers, return_exceptions=True)
        async with await _client(engine, jobs) as c:
            assert (await _post(c, ts=int(time.time()) - 2)).status_code == 202
            ts = int(time.time())
            r = await _post(c, ts=ts)
            assert (r.status_code, r.json()["detail"]) == (429, "the queue is full")
            assert (await _post(c, ts=ts)).status_code == 429  # released: the sender may retry it


async def test_post_id_and_job_are_one_commit(package, home, monkeypatch):
    async with engine_and_jobs(package, home) as (engine, jobs):
        store = engine.run_store
        real = store.db.commit

        async def boom():
            raise RuntimeError("disk")

        monkeypatch.setattr(store.db, "commit", boom)
        with pytest.raises(RuntimeError):
            await jobs.submit({"a": 1}, "p-3")
        monkeypatch.setattr(store.db, "commit", real)
        assert await store.package_post_id_get("p-3") is None
        assert await store.package_jobs("queued") == []


async def test_only_newest_1000_post_ids_kept(package, home, monkeypatch):
    monkeypatch.setattr("app.store.runs.PACKAGE_POST_IDS_KEEP", 3)
    async with engine_and_jobs(package, home) as (engine, jobs):
        for i in range(5):
            await engine.run_store.package_job_add(f"j-{i}", {}, float(i), f"p-{i}")
        got = [await engine.run_store.package_post_id_get(f"p-{i}") for i in range(5)]
        assert got == [None, None, "j-2", "j-3", "j-4"]


async def test_a_job_keeps_its_run_id(package, home):
    async with engine_and_jobs(package, home) as (engine, jobs):
        store = engine.run_store
        await store.package_job_add("j-x", {}, 1.0)
        from app.package.jobs import CURRENT_JOB
        token = CURRENT_JOB.set("j-x")
        try:
            first = await store.create_run(engine.workflow)
            await store.create_run(engine.workflow, parent_run_id=first.id)  # a child in the same context
        finally:
            CURRENT_JOB.reset(token)
        assert (await store.package_job_get("j-x"))["run_id"] == first.id


async def test_only_two_routes_exist(package, home):
    async with engine_and_jobs(package, home) as (engine, jobs):
        app = make_app(engine, jobs)
        assert sorted(r.path for r in app.routes) == ["/health", "/hooks/{name}"]
        async with await _client(engine, jobs) as c:
            for path in ("/docs", "/redoc", "/openapi.json"):
                assert (await c.get(path)).status_code == 404


async def test_serve_listens_on_every_socket_and_stops(package, home):
    async with engine_and_jobs(package, home) as (engine, jobs):
        socks = []
        for _ in range(2):
            s = socket.socket()
            s.bind(("127.0.0.1", 0))
            socks.append(s)
        ports = [s.getsockname()[1] for s in socks]
        task = asyncio.create_task(serve(engine, jobs, [], sockets=socks))
        async with httpx.AsyncClient() as c:
            for port in ports:
                for _ in range(200):
                    try:
                        r = await c.get(f"http://127.0.0.1:{port}/health")
                        break
                    except httpx.TransportError:
                        await asyncio.sleep(0.05)
                assert r.json()["ok"] is True
            body = b'{"n": 1}'
            ts = str(int(time.time()))
            r = await c.post(f"http://127.0.0.1:{ports[1]}/hooks/intake", content=body,
                             headers={"X-TeamAI-Timestamp": ts, "X-TeamAI-Signature": sign(SECRET, ts, body)})
            assert r.status_code == 202
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.parametrize("entry", ["7450", ":7450", "127.0.0.1:abc", "127.0.0.1:99999", "[::1]", "::1:80", ":", "h:-1", "[]:7450", " :7450"])
def test_bad_listen_entries_are_refused(entry):
    with pytest.raises(ValueError, match="listen entry"):
        parse_listen(entry)


def test_good_listen_entries():
    assert parse_listen("127.0.0.1:7450") == ("127.0.0.1", 7450)
    assert parse_listen("[::]:80") == ("::", 80)
    assert parse_listen("0.0.0.0:65535") == ("0.0.0.0", 65535)


def test_ipv6_binds_v6_only():
    try:
        sock = _bind("[::1]:0")
    except OSError:
        pytest.skip("no IPv6")
    with sock:
        assert sock.getsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY) == 1


def test_a_failed_bind_closes_the_earlier_sockets(monkeypatch):
    from app.package import server as mod
    made = []
    real = mod._bind

    def bind(address):
        if address.endswith(":99999"):
            raise ValueError("bad")
        sock = real(address)
        made.append(sock)
        return sock

    monkeypatch.setattr(mod, "_bind", bind)
    with pytest.raises(ValueError):
        mod._bind_all(["127.0.0.1:0", "127.0.0.1:99999"])
    assert len(made) == 1 and made[0].fileno() == -1


async def test_serve_command_refuses_a_bad_listen_entry(package, home, capsys):
    settings = json.loads(home.joinpath("settings.json").read_text())
    settings["listen"] = ["127.0.0.1:abc"]
    home.joinpath("settings.json").write_text(json.dumps(settings))
    assert await serve_command(package, home) == 2
    assert 'listen entry "127.0.0.1:abc" is not host:port' in capsys.readouterr().err


async def test_a_bad_signature_with_a_known_post_id_is_401(package, home):
    async with engine_and_jobs(package, home) as (engine, jobs):
        async with await _client(engine, jobs) as c:
            assert (await _post(c, post_id="p-9")).status_code == 202
            assert (await _post(c, post_id="p-9", secret="wrong")).status_code == 401
            assert (await c.post("/hooks/intake", content=b"{}", headers={"X-TeamAI-Post-Id": "p-9"})).status_code == 401
