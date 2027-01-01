import asyncio

import pytest

from app.serving import podman
from app.serving.podman import WRAPPER, ContainerSpec, podman_argv, podman_problem, run_args


def make_spec(**kw) -> ContainerSpec:
    base = dict(image="ghcr.io/x/app@sha256:" + "a" * 64, command=["serve"], env={"MODE": "live"},
                ports=[8080], network=False, memory_mb=512, cpus=1.0)
    return ContainerSpec(**{**base, **kw})


def test_run_args_bind_loopback_only_and_drop_privileges():
    spec = make_spec()
    args = run_args(spec, name="teamai-i1-r1-web", install_id="i1", run_id="r1", host_ports={8080: 41234})
    assert args[:2] == ["run", "-d"]
    assert "--network=none" in args and "-p" not in args          # no network: no published port
    spec.network = True
    args = run_args(spec, name="teamai-i1-r1-web", install_id="i1", run_id="r1", host_ports={8080: 41234})
    assert ["-p", "127.0.0.1:41234:8080"] == args[args.index("-p"):args.index("-p") + 2]
    for flag in ("--security-opt=no-new-privileges", "--log-driver=k8s-file", "--memory=512m", "--cpus=1.0",
                 "--label=teamai.install=i1", "--label=teamai.run=r1", "--rm"):
        assert flag in args
    # rootless Podman's default capabilities, inside the user namespace: nginx, postgres and the like
    # need CHOWN, SETUID and SETGID there; no-new-privileges stays
    assert not any(a.startswith("--cap-drop") or a.startswith("--cap-add") for a in args), args
    assert "--privileged" not in args
    assert "--network=host" not in args and "--network=none" not in args
    assert args[-3:] == ["--", spec.image, "serve"]


def test_run_args_names_the_container_and_its_env_but_never_a_value():
    args = run_args(make_spec(env={"MODE": "live", "EMPTY": ""}), name="teamai-i1-r1-web", install_id="i1", run_id="r1", host_ports={})
    assert args[args.index("--name") + 1] == "teamai-i1-r1-web"
    assert args[args.index("--secret") + 1] == "teamai-i1-r1-web-env-0,type=env,target=MODE"
    assert args[args.index("-e") + 1] == "EMPTY="
    assert not any("live" in a for a in args)
    with pytest.raises(ValueError):
        run_args(make_spec(env={"A,type=mount": "x"}), name="n", install_id="i1", run_id="r1", host_ports={})


def test_run_args_mount_named_volumes_read_write_or_read_only():
    spec = make_spec(volumes=[("v1", "/data", True), ("v2", "/seed", False)])
    args = run_args(spec, name="n", install_id="i1", run_id="r1", host_ports={})
    assert args[args.index("-v"):args.index("-v") + 4] == ["-v", "v1:/data:rw", "-v", "v2:/seed:ro"]
    assert args.index("-v") < args.index("--")
    assert "-v" not in run_args(make_spec(), name="n", install_id="i1", run_id="r1", host_ports={})


@pytest.mark.parametrize("volume, path", [("v1", "data"), ("v1", "/a:/b"), ("v1", "/a,b"),
                                          ("/home/owner", "/data"), ("./here", "/data"), ("v:1", "/data")])
def test_run_args_refuses_a_host_path_or_a_path_podman_would_read_otherwise(volume, path):
    with pytest.raises(ValueError):
        run_args(make_spec(volumes=[(volume, path, True)]), name="n", install_id="i1", run_id="r1", host_ports={})


def test_podman_argv_goes_through_the_wrapper_as_the_containers_user():
    assert podman_argv(["ps"]) == ["sudo", "-n", "-u", "harness-containers", "--", podman.WRAPPER, "ps"]
    assert WRAPPER == "/usr/local/libexec/teamai-podman"  # the real one (tests point podman.WRAPPER away)


def test_run_args_refuses_a_port_without_a_host_port():
    with pytest.raises(ValueError):
        run_args(make_spec(network=True), name="n", install_id="i1", run_id="r1", host_ports={})


class FakeProc:
    def __init__(self, out: bytes, code: int, hang: bool = False):
        self.out, self.returncode, self.hang, self.killed, self.waited = out, code, hang, False, False

    async def communicate(self):
        if self.hang:
            await asyncio.sleep(10)
        return self.out, b""

    def kill(self):
        self.killed = True

    async def wait(self):
        self.waited = True


def fake_exec(monkeypatch, replies: list[tuple[bytes, int]], seen: list):
    async def exec_(*argv, **kw):
        seen.append(list(argv))
        return FakeProc(*replies[min(len(seen), len(replies)) - 1])
    monkeypatch.setattr(podman.asyncio, "create_subprocess_exec", exec_)


ROOTLESS = ["info", "--format", "{{.Host.Security.Rootless}}"]
CGROUPS = ["info", "--format", "{{.Host.CgroupControllers}}"]


def test_podman_problem_is_none_when_rootless_with_limits(monkeypatch):
    seen: list = []
    fake_exec(monkeypatch, [(b"true\n", 0), (b"[cpuset cpu io memory pids]\n", 0)], seen)
    assert asyncio.run(podman_problem()) is None
    assert seen == [podman_argv(ROOTLESS), podman_argv(CGROUPS)]


def test_podman_problem_without_memory_or_cpu_controllers(monkeypatch):
    fake_exec(monkeypatch, [(b"true\n", 0), (b"[cpu pids]\n", 0)], [])
    assert asyncio.run(podman_problem()).endswith(podman.SETUP_HINT)
    fake_exec(monkeypatch, [(b"true\n", 0), (b"[]\n", 0)], [])
    assert asyncio.run(podman_problem()).endswith(podman.SETUP_HINT)


def test_podman_problem_names_the_setup_step_when_it_fails(monkeypatch):
    fake_exec(monkeypatch, [(b"", 1)], [])
    reason = asyncio.run(podman_problem())
    assert reason and reason.endswith("run: sudo scripts/setup-operator-user.sh --podman")


def test_on_a_mac_the_hint_is_that_they_do_not_work_there(monkeypatch):
    monkeypatch.setattr(podman, "_MAC", True)
    called: list = []
    fake_exec(monkeypatch, [], called)
    why = asyncio.run(podman_problem())
    assert why == podman.NOT_ON_A_MAC and "do not work on a Mac" in why and "scripts/" not in why
    assert called == []


def test_podman_problem_when_not_rootless(monkeypatch):
    fake_exec(monkeypatch, [(b"false\n", 0)], [])
    assert "run: sudo scripts/setup-operator-user.sh --podman" in (asyncio.run(podman_problem()) or "")


def test_podman_problem_when_sudo_is_missing(monkeypatch):
    async def boom(*a, **kw):
        raise FileNotFoundError("sudo")
    monkeypatch.setattr(podman.asyncio, "create_subprocess_exec", boom)
    assert asyncio.run(podman_problem()).endswith("run: sudo scripts/setup-operator-user.sh --podman")


def test_podman_problem_kills_a_hung_process(monkeypatch):
    procs: list = []

    async def exec_(*argv, **kw):
        procs.append(FakeProc(b"", 0, hang=True))
        return procs[-1]
    monkeypatch.setattr(podman.asyncio, "create_subprocess_exec", exec_)
    monkeypatch.setattr(podman.asyncio, "wait_for", lambda coro, timeout: _timeout(coro))
    assert asyncio.run(podman_problem()).endswith(podman.SETUP_HINT)
    assert procs[0].killed and procs[0].waited


async def _timeout(coro):
    coro.close()
    raise asyncio.TimeoutError
