"""The Seatbelt profile and the command line of one sandboxed run on a Mac.

Everything is denied first. macOS cannot show a file at another path, so a mount is seen at its own path, and the
rules name real paths: macOS judges a file by its real path, whatever link led to it.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
# Read-only for every run. Not /usr/local (Homebrew on Intel: the owner's programs, settings and databases), and
# not all of /System: the owner's disk is at /System/Volumes/Data too.
SYSTEM = ["/usr/bin", "/usr/lib", "/usr/libexec", "/usr/sbin", "/usr/share", "/bin", "/sbin",
          "/System/Library", "/System/Cryptexes", "/System/Volumes/Preboot/Cryptexes",
          "/Library/Apple", "/Library/Developer/CommandLineTools",
          "/private/var/db/dyld", "/private/var/db/timezone", "/private/var/select", "/private/etc/ssl"]
SYSTEM_FILES = ["/", "/private/etc/localtime", "/private/var/db/xcode_select_link",
                "/dev/null", "/dev/zero", "/dev/random", "/dev/urandom"]
LINKS = ["/var", "/tmp", "/etc", "/dev"]  # may be looked at, not listed
# By name: what a program asks about the machine it runs on, not its processes or its network.
SYSCTL_STARTS = ["hw.", "machdep.cpu.", "kern.os", "kern.version"]
SYSCTLS = ["kern.argmax", "kern.boottime", "kern.hostname", "kern.maxfilesperproc", "kern.maxproc", "kern.ngroups",
           "kern.secure_kernel", "kern.usrstack64", "kern.ipc.somaxconn", "vm.loadavg", "sysctl.name2oid",
           "sysctl.proc_cputype", "sysctl.proc_native", "sysctl.proc_translated",
           "security.mac.lockdown_mode_state"]
# By full name: "iokit*" does not close iokit-get-properties, which has the serial number.
LEFT_OPEN = ["nvram*", "iokit-get-properties", "iokit-open-service", "fs-quota*", "fs-snapshot*", "darwin-notification-post", "mach-cross-domain-lookup",
             "system-memorystatus-control", "system-privilege"]
# Open and left so: file-test-existence. Closed, no path through a link works any more, /etc and /var included.
# Open as well, but not on every macOS: the first only on 15, the others from 27 on. macOS refuses a profile that names
# what it does not know, so each is asked for. fs-info of 27 stays open: statvfs, and so df and shutil.disk_usage, need it,
# and on 15 and 26 nothing closes that.
IN_SOME = ["mach-kernel-endpoint", "asr-parser-enter", "coalition-info", "isp-command-send"]
MARK = re.compile(r"[A-Za-z0-9._-]+")
# Inside the sandbox, before the code: a hard ceiling on processes between two looks of the watcher, no core files.
START = 'ulimit -c 0; if [ "$1" -gt 0 ]; then ulimit -u "$1" || exit 125; fi; shift; exec "$@"'


def ancestors(paths: list[str]) -> list[str]:
    """Every folder above the paths: the way to them can be looked at, never listed."""
    return sorted({str(p) for path in paths for p in Path(path).parents})


def links(path: str) -> list[str]:
    """Every link on the way from path to the real file (an environment's python leads through several)."""
    found, todo = [], [p for p in Path(path).parts[1:]]
    at = "/"
    while todo and len(found) < 40:
        step = os.path.join(at, todo.pop(0))
        if os.path.islink(step):
            found.append(step)
            target = os.path.normpath(os.path.join(at, os.readlink(step)))
            at, todo = "/", [*Path(target).parts[1:], *todo]
        else:
            at = step
    return found


def profile(*, marks: list[str], reads: list[str], writes: list[str], scratch: str, seen: list[str] = [],
            connect: list[int] = [], listen: list[int] = []) -> tuple[str, dict[str, str]]:
    """The profile and its parameters (paths are parameters, never part of the text).

    reads and writes: folders. seen: links, which may be looked at too, as the folders above them.
    connect and listen: ports of this Mac, the only network there is. For Seatbelt "localhost" is every address
    this Mac has, so listen alone does not keep a program off the home network: PortHold does."""
    params: dict[str, str] = {}

    def param(value: str) -> str:
        name = next((n for n, v in params.items() if v == value), None)
        if name is None:
            name = f"P{len(params)}"
            params[name] = value
        return f'(param "{name}")'

    def each(kind: str, values: list[str]) -> str:
        return " ".join(f"({kind} {param(v)})" for v in values)

    for mark in marks:
        if not MARK.fullmatch(mark):
            raise ValueError(f"bad sandbox mark {mark!r}")
    folders = [*SYSTEM, *reads, *writes, scratch]
    lines = [
        "(version 1)", "(deny default)",
        "(allow process-fork)",
        "(allow signal (target same-sandbox))",
        # "deny default" leaves these open (measured on macOS 15, 26 and 27), process-info* with the environment of
        # every process of the owner. A process may ask about itself: the system's network library dies without.
        # Only this one kind is allowed again: an "allow process-info*" for the process itself opens all of them.
        "(deny process-info*)",
        "(allow process-info-pidinfo (target self))",
        "(deny " + " ".join(LEFT_OPEN) + ")",
        *(f"(when (defined? '{name}) (deny {name}))" for name in IN_SOME),
        "(allow sysctl-read " + " ".join([*(f'(sysctl-name-prefix "{s}")' for s in SYSCTL_STARTS),
                                          *(f'(sysctl-name "{s}")' for s in SYSCTLS)]) + ")",
        "(allow file-read-metadata "
        + each("literal", sorted({*LINKS, *seen, *ancestors([*folders, *SYSTEM_FILES, *seen])})) + ")",
        "(allow file-read* " + each("literal", SYSTEM_FILES) + " " + each("subpath", folders)
        + ' (subpath "/dev/fd"))',
        "(allow process-exec " + each("subpath", folders) + ")",
        '(allow file-write-data (literal "/dev/null") (literal "/dev/zero") (subpath "/dev/fd"))',
        "(allow file-write* " + each("subpath", [*writes, scratch]) + ")",
        # The given folders themselves stay where they are: swapped for a link, the backend and later runs would
        # follow it.
        "(deny file-write-unlink file-write-create " + each("literal", [*writes, scratch]) + ")",
        # Python's multiprocessing locks; shared memory stays closed: it outlives a run and no limit counts it.
        '(allow ipc-posix-sem (ipc-posix-name-regex #"^/mp-"))',
        f"(allow network-bind network-inbound (local unix-socket (subpath {param(scratch)})))",
        f"(allow network-outbound (remote unix-socket (subpath {param(scratch)})))",
        *(f'(allow mach-lookup (global-name "{m}"))' for m in marks),
        *(f'(allow network-outbound (remote tcp "localhost:{int(p)}"))' for p in connect),
        *(f'(allow network-bind network-inbound (local tcp "localhost:{int(p)}"))' for p in listen),
    ]
    return "\n".join(lines) + "\n", params


def command(argv: list[str], text: str, params: dict[str, str], processes: int) -> list[str]:
    """argv under the profile; `processes` caps what the user may have running for the run to start more (0: no)."""
    defined = [word for name, value in params.items() for word in ("-D", f"{name}={value}")]
    return [SANDBOX_EXEC, *defined, "-p", text, "/bin/sh", "-c", START, "sh", str(processes), *argv]
