"""Rootless Podman as the harness-operator user: the command prefix and the `run` arguments.

Every Podman call goes through sudo to the root-owned wrapper (WRAPPER), the only Podman command the sudo
rule allows. Containers run as that user's rootless Podman, never as the owner.
"""
import asyncio
from dataclasses import dataclass

OPERATOR_USER = "harness-operator"
WRAPPER = "/usr/local/libexec/teamai-podman"
SETUP_HINT = "run: sudo scripts/setup-operator-user.sh --podman"


def podman_argv(args: list[str]) -> list[str]:
    return ["sudo", "-n", "-u", OPERATOR_USER, "--", WRAPPER, *args]


@dataclass
class ContainerSpec:
    image: str
    command: list[str]
    env: dict[str, str]
    ports: list[int]
    network: bool
    memory_mb: int
    cpus: float


def run_args(spec: ContainerSpec, *, name: str, install_id: str, run_id: str, host_ports: dict[int, int]) -> list[str]:
    """The arguments after `podman` for a detached, throwaway, unprivileged container.

    host_ports maps a container port to the loopback port it is published on.

    Capabilities: rootless Podman's default set, which holds only inside the operator user's user
    namespace (common images such as nginx and postgres need CHOWN, SETUID and SETGID there); with
    no-new-privileges nothing in the container gains more.

    Network: with `network=False` the container gets `--network=none` and nothing is published, so it is
    unreachable (Podman 5 cannot give a pasta network that blocks outbound traffic while still publishing a
    port). A node with ports therefore needs `network=True` (the caller's problems() check refuses the
    rest): the container then uses Podman's default rootless network (pasta) and each port in host_ports is
    published on 127.0.0.1 only, never on a public interface and never with host networking.
    """
    args = ["run", "-d", "--rm", "--name", name,
            "--security-opt=no-new-privileges",
            # journald logs cannot be followed from a sudo session: `podman logs -f` would end at once
            "--log-driver=k8s-file",
            f"--memory={spec.memory_mb}m", f"--cpus={spec.cpus}",
            f"--label=teamai.install={install_id}", f"--label=teamai.run={run_id}"]
    if not spec.network:
        args.append("--network=none")
    else:
        for port in spec.ports:
            if port not in host_ports:
                raise ValueError(f"no host port for container port {port}")
            args += ["-p", f"127.0.0.1:{host_ports[port]}:{port}"]
    for key, value in spec.env.items():
        args += ["-e", f"{key}={value}"]
    return [*args, "--", spec.image, *spec.command]


async def _podman_out(args: list[str]) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *podman_argv(args), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=30)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise
    return proc.returncode, out.decode()


async def podman_problem() -> str | None:
    """None when the operator's rootless Podman works and can limit memory and cpu, else why not."""
    try:
        code, out = await _podman_out(["info", "--format", "{{.Host.Security.Rootless}}"])
        if code != 0 or out.strip() != "true":
            return f"rootless Podman is not set up for {OPERATOR_USER}; {SETUP_HINT}"
        code, out = await _podman_out(["info", "--format", "{{.Host.CgroupControllers}}"])
    except (OSError, asyncio.TimeoutError) as e:
        return f"rootless Podman is not available for {OPERATOR_USER} ({type(e).__name__}); {SETUP_HINT}"
    if code != 0 or not {"memory", "cpu"} <= set(out.replace("[", " ").replace("]", " ").split()):
        return f"rootless Podman for {OPERATOR_USER} cannot limit memory and cpu (cgroup controllers not delegated); {SETUP_HINT}"
    return None
