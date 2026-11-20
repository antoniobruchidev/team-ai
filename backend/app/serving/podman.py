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

    Network: with `network=False` the container gets `--network=none` and nothing is published, so it is
    unreachable (Podman 5 cannot give a pasta network that blocks outbound traffic while still publishing a
    port). A node with ports therefore needs `network=True` (the caller's problems() check refuses the
    rest): the container then uses Podman's default rootless network (pasta) and each port in host_ports is
    published on 127.0.0.1 only, never on a public interface and never with host networking.
    """
    args = ["run", "-d", "--rm", "--name", name,
            "--cap-drop=all", "--security-opt=no-new-privileges",
            f"--memory={spec.memory_mb}m", f"--cpus={spec.cpus}",
            f"--label=teamai.install={install_id}", f"--label=teamai.run={run_id}"]
    if not spec.network:
        args.append("--network=none")
    else:
        for port in spec.ports:
            if port in host_ports:
                args += ["-p", f"127.0.0.1:{host_ports[port]}:{port}"]
    for key, value in spec.env.items():
        args += ["-e", f"{key}={value}"]
    return [*args, spec.image, *spec.command]


async def podman_problem() -> str | None:
    """None when the operator's rootless Podman works, else why it does not (and how to fix it)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *podman_argv(["info", "--format", "{{.Host.Security.Rootless}}"]),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=30)
    except (OSError, asyncio.TimeoutError) as e:
        return f"rootless Podman is not available for {OPERATOR_USER} ({type(e).__name__}); {SETUP_HINT}"
    if proc.returncode == 0 and out.decode().strip() == "true":
        return None
    return f"rootless Podman is not set up for {OPERATOR_USER}; {SETUP_HINT}"
