"""Podman named volumes, through the containers user's wrapper (podman.podman_argv).

Nothing here prunes or force-removes: `volume rm` without -f refuses a volume a container still uses.
"""
import asyncio
import contextlib
import json

from app.serving.podman import podman_argv

TIMEOUT_S = 60
TAIL_CHARS = 2000


class VolumeError(Exception):
    pass


def _tail(text: str) -> str:
    text = text.strip()[-TAIL_CHARS:]
    return f":\n{text}" if text else ""


async def _run(args: list[str]) -> tuple[int, str, str]:
    """One podman call: (exit code, stdout, stderr); VolumeError on a timeout or an OSError."""
    what = "podman " + " ".join(args[:2])
    try:
        proc = await asyncio.create_subprocess_exec(
            *podman_argv(args), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except OSError as e:
        raise VolumeError(f"{what} could not run ({type(e).__name__}: {e})") from e
    try:
        out, err = await asyncio.wait_for(proc.communicate(), TIMEOUT_S)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise VolumeError(f"{what} timed out after {TIMEOUT_S} s") from None
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await asyncio.shield(proc.wait())
        raise
    return proc.returncode, out.decode(errors="replace"), err.decode(errors="replace")


def _failed(args: list[str], code: int, err: str) -> VolumeError:
    return VolumeError(f"podman {' '.join(args[:2])} failed (exit {code}){_tail(err)}")


async def create_volume(name: str, labels: dict[str, str]) -> None:
    args = ["volume", "create"]
    for key, value in labels.items():
        args += ["--label", f"{key}={value}"]
    args.append(name)
    code, _, err = await _run(args)
    if code != 0:
        raise _failed(args, code, err)


async def volume_exists(name: str) -> bool:
    args = ["volume", "exists", name]
    code, _, err = await _run(args)
    if code in (0, 1):
        return code == 0
    raise _failed(args, code, err)


async def volume_bytes(name: str) -> int:
    args = ["system", "df", "-v", "--format", "json"]
    code, out, err = await _run(args)
    if code != 0:
        raise _failed(args, code, err)
    try:
        for entry in json.loads(out).get("Volumes") or []:
            if entry.get("VolumeName") == name:
                return int(entry["Size"])
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise VolumeError(f"podman system df gave output that is not understood ({type(e).__name__})") from e
    raise VolumeError(f"podman system df does not list the volume {name}")


async def remove_volume(name: str) -> None:
    args = ["volume", "rm", name]
    code, _, err = await _run(args)
    if code != 0 and "no such volume" not in err.lower():
        raise _failed(args, code, err)
