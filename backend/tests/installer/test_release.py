"""scripts/build-release.sh on made-up checkouts, with stand-ins for npm and systemd-run, and the list of
pinned libraries that scripts/install.sh installs from."""
import hashlib
import os
import re
import shutil
import subprocess
import tarfile
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "build-release.sh"
LOCK = REPO / "backend" / "requirements.lock"
VERSION = "1.2.3"
NAME = f"teamai-frontend-{VERSION}.tar.gz"
MODEL = "assets/gestures/hand_landmarker.task"

# Builds what is in its folder: whatever is in public/ goes into dist/, as Vite does it.
NPM = """#!/bin/sh
echo "npm $*" >>"$CALLS"
case "$1 $2" in
  "ci "*) exit 0 ;;
  "run build")
    mkdir -p dist/assets/gestures/wasm && echo '<p>the canvas</p>' >dist/index.html && cp -r public/. dist/
    echo wasm >dist/assets/gestures/wasm/vision.wasm
    [ -n "$NO_MODEL" ] || echo model >dist/assets/gestures/hand_landmarker.task ;;
  *) exit 9 ;;
esac
"""


class Checkout:
    def __init__(self, tmp: Path):
        self.folder = tmp / "checkout"
        self.tools = tmp / "tools"
        self.calls = tmp / "calls"
        self.home = tmp / "home"  # conftest has made it
        self.tools.mkdir()
        self.tool("npm", NPM)
        self.tool("systemd-run", "#!/bin/sh\nexit 1\n")
        self.write("scripts/install.sh", f'#!/usr/bin/env bash\nVERSION="{VERSION}"\nCOMMIT=""\nWEB_SHA256=""\n')
        self.write("backend/pyproject.toml", f'[project]\nname = "x"\nversion = "{VERSION}"\n')
        self.write("frontend/package.json", f'{{\n  "name": "frontend",\n  "version": "{VERSION}"\n}}\n')
        self.write("frontend/public/favicon.svg", "<svg/>\n")
        self.write(".gitignore", "dist-release/\nfrontend/dist/\n*.local\n")
        shutil.copy(SCRIPT, self.folder / "scripts" / "build-release.sh")
        self.git("init", "-q")
        self.commit()

    def tool(self, name: str, text: str) -> None:
        (self.tools / name).write_text(text)
        (self.tools / name).chmod(0o755)

    def write(self, name: str, text: str) -> None:
        file = self.folder / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", str(self.folder), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               *args], check=True, capture_output=True, text=True).stdout

    def commit(self) -> None:
        self.git("add", "-A")
        self.git("commit", "-qm", "made up", "--date=2026-01-02T03:04:05Z")

    def build(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(self.folder / "scripts/build-release.sh"), *args], capture_output=True, text=True, timeout=60,
            cwd=self.home, env={"PATH": f"{self.tools}:/usr/bin:/bin", "HOME": str(self.home), "CALLS": str(self.calls),
                                **env}, preexec_fn=lambda: os.umask(0o077))

    def built(self) -> list[str]:
        out = self.folder / "dist-release"
        return sorted(p.name for p in out.iterdir()) if out.exists() else []

    def npm_calls(self) -> list[str]:
        return self.calls.read_text().splitlines() if self.calls.exists() else []


@pytest.fixture
def checkout(tmp_path):
    return Checkout(tmp_path)


def refused(checkout, done, *words):
    assert done.returncode != 0, done.stdout
    for word in words:
        assert word in done.stderr
    assert checkout.npm_calls() == [] and checkout.built() == []


@pytest.mark.parametrize("args", [(), ("v1.2.3",), ("1.2",), ("1.2.3", "extra")])
def test_without_a_version_it_says_how_to_call_it(checkout, args):
    refused(checkout, checkout.build(*args), "X.Y.Z")


@pytest.mark.parametrize("name, old", [
    ("scripts/install.sh", f'VERSION="{VERSION}"'), ("backend/pyproject.toml", f'version = "{VERSION}"'),
    ("frontend/package.json", f'"version": "{VERSION}"')])
def test_refuses_a_version_that_a_file_does_not_have(checkout, name, old):
    file = checkout.folder / name
    file.write_text(file.read_text().replace(old, old.replace(VERSION, "1.2.2")))
    checkout.commit()
    refused(checkout, checkout.build(VERSION), name, "1.2.2", VERSION)


def test_an_installer_without_a_place_for_the_pins_is_no_release(checkout):
    checkout.write("scripts/install.sh", f'#!/usr/bin/env bash\nVERSION="{VERSION}"\n')
    checkout.commit()
    done = checkout.build(VERSION)
    assert done.returncode != 0 and "no place for the commit" in done.stderr and checkout.built() == []


@pytest.mark.parametrize("name", ["frontend/package.json", "frontend/public/new.svg"])
def test_refuses_a_checkout_with_changes(checkout, name):
    file = checkout.folder / name
    file.write_text((file.read_text() if file.exists() else "") + "\n")
    refused(checkout, checkout.build(VERSION), "changes", name)


def test_builds_the_files_that_the_installer_downloads(checkout, tmp_path):
    # Ignored by git, so the checkout counts as unchanged; none of them belongs in a release.
    checkout.write("frontend/public/private.local", "secret\n")
    checkout.write("frontend/dist/stale.js", "from an earlier build\n")
    done = checkout.build(VERSION)
    assert done.returncode == 0, done.stderr
    assert checkout.built() == [f"teamai-{VERSION}.sh", NAME, f"{NAME}.sha256"]
    assert [c.split()[1:3] for c in checkout.npm_calls()] == [["ci", "--include=dev"], ["run", "build"]]
    out = checkout.folder / "dist-release"
    digest = hashlib.sha256((out / NAME).read_bytes()).hexdigest()
    assert (out / f"{NAME}.sha256").read_text() == f"{digest}  {NAME}\n"
    assert (out / f"teamai-{VERSION}.sh").read_text() == (
        f'#!/usr/bin/env bash\nVERSION="{VERSION}"\nCOMMIT="{checkout.git("rev-parse", "HEAD").strip()}"\nWEB_SHA256="{digest}"\n')
    with tarfile.open(out / NAME) as archive:
        members = {m.name.removeprefix("./"): m for m in archive.getmembers() if m.name != "."}
    assert sorted(members) == ["assets", "assets/gestures", MODEL, "assets/gestures/wasm",
                               "assets/gestures/wasm/vision.wasm", "favicon.svg", "index.html"]
    assert {(m.uid, m.gid, m.uname, m.gname) for m in members.values()} == {(0, 0, "", "")}
    assert {m.mode for m in members.values() if m.isdir()} == {0o755}
    assert {m.mode for m in members.values() if m.isfile()} == {0o644}
    assert checkout.git("status", "--porcelain") == ""
    assert checkout.git("diff", "HEAD", "--stat") == ""


def test_the_same_commit_gives_the_same_bytes(checkout):
    out = checkout.folder / "dist-release" / NAME
    assert checkout.build(VERSION).returncode == 0
    first = out.read_bytes()
    os.utime(checkout.folder / "frontend/public/favicon.svg", (1, 1))
    assert checkout.build(VERSION).returncode == 0
    assert out.read_bytes() == first and checkout.built() == [f"teamai-{VERSION}.sh", NAME, f"{NAME}.sha256"]


def test_refuses_web_pages_without_the_gesture_model(checkout):
    done = checkout.build(VERSION, NO_MODEL="1")
    assert done.returncode != 0 and "gesture" in done.stderr and checkout.built() == []


def test_a_build_that_fails_leaves_no_release_files(checkout):
    assert checkout.build(VERSION).returncode == 0
    checkout.tool("npm", "#!/bin/sh\nexit 1\n")
    done = checkout.build(VERSION)
    assert done.returncode != 0 and "could not be built" in done.stderr and checkout.built() == []


# --- the pinned libraries ---

def pinned() -> dict[str, str]:
    """Each requirement of the lock with its hashes, by name."""
    joined = LOCK.read_text().replace("\\\n", " ")
    lines = [line.strip() for line in joined.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    found = {}
    for line in lines:
        requirement = line.split("--hash")[0].strip()
        parsed = Requirement(requirement)
        found.setdefault(canonicalize_name(parsed.name), []).append((parsed, line))
    return found


def test_the_lock_has_every_dependency_of_the_program():
    project = tomllib.loads((REPO / "backend/pyproject.toml").read_text())["project"]
    lock = pinned()
    for text in project["dependencies"]:
        wanted = Requirement(text)
        entries = lock.get(canonicalize_name(wanted.name))
        assert entries, f"{text} is not in requirements.lock"
        for found, _ in entries:
            versions = [s.version for s in found.specifier]
            assert wanted.specifier.contains(versions[0]), f"{found} does not satisfy {text}"


def test_every_line_of_the_lock_is_one_version_with_its_hashes():
    for entries in pinned().values():
        for requirement, line in entries:
            assert [s.operator for s in requirement.specifier] == ["=="], line
            assert re.search(r"--hash=sha256:[0-9a-f]{64}", line), line


def test_the_lock_holds_only_what_the_program_needs_and_says_how_to_renew_it():
    assert not {"pytest", "pytest-asyncio", "pytest-xdist", "respx", "harness-canvas-backend"} & set(pinned())
    header = LOCK.read_text().split("\n\n")[0]
    assert "uv pip compile --universal --generate-hashes --python-version 3.11" in header
