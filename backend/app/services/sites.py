"""The sites a service lets a node's test reach: DNS names, or `*.` plus one for every name below it."""

from __future__ import annotations

import re
from collections.abc import Iterable

PYPI_SITES = ("pypi.org", "files.pythonhosted.org")

MAX_SITES = 50
MAX_SITE_LENGTH = 253

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_NAME = re.compile(rf"^(?:\*\.)?{_LABEL}(?:\.{_LABEL})*$")


def site_problem(pattern: str) -> str | None:
    """What is wrong with the pattern, or None if it is a lower-case DNS name or `*.` plus one."""
    if not pattern:
        return "a site cannot be empty"
    if len(pattern) > MAX_SITE_LENGTH:
        return f"a site is at most {MAX_SITE_LENGTH} characters"
    if pattern == "*":
        return "a site cannot be a bare *: write *.example.com"
    if not _NAME.match(pattern):
        return f"{pattern!r} is not a lower-case DNS name (no scheme, port, path or upper case) or *. plus one"
    if pattern.rsplit(".", 1)[-1].isdigit():
        return f"{pattern!r} looks like an IP address: sites are names"
    return None


def host_allowed(host: str, patterns: Iterable[str]) -> bool:
    """Whether the host is one of the patterns; `*.x` matches names below x, never x itself."""
    host = host.lower().rstrip(".")
    for pattern in patterns:
        if pattern.startswith("*."):
            suffix = pattern[1:]  # ".x"
            if host.endswith(suffix) and len(host) > len(suffix):
                return True
        elif host == pattern:
            return True
    return False
