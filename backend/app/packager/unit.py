"""The systemd user unit that runs a package."""

from __future__ import annotations

UNIT_TEMPLATE = """[Unit]
Description=TeamAI package
After=network-online.target

[Service]
ExecStart={python} -m app.package serve --archive {archive} --home {home}
WorkingDirectory={archive}/engine
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
"""


def render_unit(python: str, archive_dir: str, home: str) -> str:
    if any(c in v for v in (python, archive_dir, home) for c in "\n\r \t%$\\\"'"):  # they mean something to systemd
        raise ValueError("a unit path is one line with no spaces, quotes, backslashes, % or $")
    return UNIT_TEMPLATE.format(python=python, archive=archive_dir, home=home)
