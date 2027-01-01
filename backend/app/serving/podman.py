"""Rootless Podman as the harness-containers user (never the operator): the command prefix and the `run` arguments.

Every Podman call goes through sudo to the root-owned wrapper (WRAPPER), the only Podman command the sudo
rule allows. Containers run as that user's rootless Podman, never as the owner or the operator.
"""
import asyncio
import re
import sys
from dataclasses import dataclass, field

CONTAINERS_USER = "harness-containers"
WRAPPER = "/usr/local/libexec/teamai-podman"
SETUP_HINT = "run: sudo scripts/setup-operator-user.sh --podman"
_MAC = sys.platform == "darwin"
NOT_ON_A_MAC = "service nodes that run a container do not work on a Mac: they need Linux"
# A volume name, never a host path: Podman reads a source starting with / or . as a bind mount.
VOLUME_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


def podman_argv(args: list[str]) -> list[str]:
    return ["sudo", "-n", "-u", CONTAINERS_USER, "--", WRAPPER, *args]


@dataclass
class ContainerSpec:
    image: str
    command: list[str]
    env: dict[str, str]
    ports: list[int]
    network: bool
    memory_mb: int
    cpus: float
    volumes: list[tuple[str, str, bool]] = field(default_factory=list)  # (named volume, container path, writable)


def env_secrets(spec: ContainerSpec, name: str) -> dict[str, tuple[str, str]]:
    """{env key: (secret name, value)}: what reaches the container as a Podman secret, made just before `run` and
    removed just after. Every user of the machine can read a command line, and a value may be a key. An empty value is
    left out: Podman makes no empty secret."""
    return {key: (f"{name}-env-{n}", value) for n, (key, value) in enumerate(spec.env.items()) if value}


def run_args(spec: ContainerSpec, *, name: str, install_id: str, run_id: str, host_ports: dict[int, int]) -> list[str]:
    """The arguments after `podman` for a detached, throwaway, unprivileged container.

    host_ports maps a container port to the loopback port it is published on.

    Capabilities: rootless Podman's default set, which holds only inside the containers user's user
    namespace (common images such as nginx and postgres need CHOWN, SETUID and SETGID there); with
    no-new-privileges nothing in the container gains more.

    Network: with `network=False` the container gets `--network=none` and nothing is published, so it is
    unreachable (Podman 5 cannot give a pasta network that blocks outbound traffic while still publishing a
    port). A node with ports therefore needs `network=True` (the caller's problems() check refuses the
    rest): the container then uses Podman's default rootless network (pasta) and each port in host_ports is
    published on 127.0.0.1 only, never on a public interface and never with host networking.

    Env: the values are not here (see env_secrets), only the names of the secrets that hold them.

    Volumes: each is a named volume of the containers user's Podman (never a host path), mounted read-write
    or read-only at its absolute container path. A path Podman would split (':' or ',') is refused.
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
    secrets = env_secrets(spec, name)
    for key in spec.env:
        if "," in key:  # Podman would read the rest as another option
            raise ValueError(f"env key {key!r} cannot hold a comma")
        args += ["--secret", f"{secrets[key][0]},type=env,target={key}"] if key in secrets else ["-e", f"{key}="]
    for volume, path, writable in spec.volumes:
        if not VOLUME_NAME_RE.fullmatch(volume) or not path.startswith("/") or ":" in path or "," in path:
            raise ValueError(f"volume {volume} cannot be mounted at {path!r}")
        args += ["-v", f"{volume}:{path}:{'rw' if writable else 'ro'}"]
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
    """None when the containers user's rootless Podman works and can limit memory and cpu, else why not."""
    if _MAC:
        return NOT_ON_A_MAC
    try:
        code, out = await _podman_out(["info", "--format", "{{.Host.Security.Rootless}}"])
        if code != 0 or out.strip() != "true":
            return f"rootless Podman is not set up for {CONTAINERS_USER}; {SETUP_HINT}"
        code, out = await _podman_out(["info", "--format", "{{.Host.CgroupControllers}}"])
    except (OSError, asyncio.TimeoutError) as e:
        return f"rootless Podman is not available for {CONTAINERS_USER} ({type(e).__name__}); {SETUP_HINT}"
    if code != 0 or not {"memory", "cpu"} <= set(out.replace("[", " ").replace("]", " ").split()):
        return f"rootless Podman for {CONTAINERS_USER} cannot limit memory and cpu (cgroup controllers not delegated); {SETUP_HINT}"
    return None
