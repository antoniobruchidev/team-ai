"""One way to a Storage folder: StoragePath.open(), and then the Folder it gives (app/nolinks.py).

A run that may write in a folder can put a link in place of anything in it at any moment, and of the folder itself if
it may write above it. So backend code must never use the path of a Storage folder twice. Two things hold that:

- StorageMount.host is no path to os and pathlib;
- every raw file call in a module that has to do with Storage is in ALLOWED below, with why it cannot be led astray.
  A new one fails here: use a Folder, or, when no run can write in that place or above it, add it with the reason."""
import ast
import os
import re
import shutil
from pathlib import Path

import pytest

from app.nodes.base import StorageMount
from app.nolinks import StoragePath

APP = Path(__file__).parents[1] / "app"
ABOUT = re.compile(r"[Ss]torage|\bMount\b|\bFolder\b|open_mount")  # a module that says one of these is looked at
ALSO = ("render/", "api/thumbs.py")  # they get what is in a Storage folder from their callers

OS = set("""open stat lstat listdir scandir walk fwalk mkdir makedirs unlink remove rmdir removedirs rename renames
replace link symlink readlink chmod lchmod chown lchown utime truncate access statvfs mkfifo mknod getxattr setxattr
listxattr""".split())
OS_PATH = set("realpath exists lexists isdir isfile islink getsize getmtime getctime samefile ismount".split())
PATH = set("""open stat lstat exists is_dir is_file is_symlink is_mount is_fifo is_socket iterdir glob rglob walk
mkdir unlink rmdir rename touch chmod symlink_to hardlink_to readlink resolve read_text read_bytes write_text
write_bytes samefile for_mount for_making""".split())
MODULES = ("shutil", "tempfile", "glob", "subprocess")
NOT_FILES = re.compile(r"(Image|escalations|run_store)$")  # what comes before .open there

FOLDER = "methods of an open Folder or StoragePath"
OWN = "the backend's own folder: no run can write in it or above it"
DATA = "data/storage and data/storage/<workflow>: no run can write in these, only in the node folders below"
TEXT = "the name is only shown or approved, nothing is opened by it"
ONCE = "looked up once; that string is judged, and then opened with no link followed"
PROGRAM = "a program, no path of a Storage in its arguments"

ALLOWED: dict[str, dict[str, tuple[str, str]]] = {
    "api/storage.py": {
        "_readable": ("os.path.realpath", ONCE),
        "_open": (".open", FOLDER),
        "_walk": (".walk", FOLDER),
        "upload": (".for_making .mkdir .open", DATA),
        "_receive": (".rename", FOLDER),
        "open_inside": (".open .resolve", FOLDER),
        "delete_file": (".open .resolve", FOLDER),
        "_leftovers": (".is_dir os.path.realpath os.scandir", DATA),
        "delete_leftover": (".is_dir .is_symlink .open .rmdir os.path.realpath", DATA),
    },
    "api/thumbs.py": {
        "_video_frame": ("asyncio.create_subprocess_exec", "ffmpeg gets the open file"),
        "_write": (".glob .mkdir .unlink os.replace tempfile.mkstemp", OWN),
        "thumbnail": (".is_file", OWN),
    },
    "api/tv.py": {
        "tv_slug": (".resolve", "casts, not files"),
        "_Media.storage": (".read_bytes", "of the thumbnail, in the cache"),
        "_Media.handed": (".read_bytes open", OWN),
        "tv_feed": (".open .resolve", "casts, not files"),
    },
    "api/workflows.py": {
        "_refuse_leftover_storage": ("os.path.lexists", DATA),
        "import_workflow": ("os.path.lexists", DATA),
        "_move_the_rest": (".rename", "replies, not files"),
        "_move_the_rest.work_dir": (".exists .rename", OWN),
        "_move_the_rest.storage": (".exists .rename", DATA),
        "rename_workflow": ("os.path.lexists", DATA),
    },
    "deployer/folders.py": {name: (calls, OWN + " (snapshots are given to runs read-only)") for name, calls in {
        "_ends_complete": ".stat open", "read_state": ".read_text", "_write_state": ".mkdir .write_text os.replace",
        "current_version": ".is_dir .is_symlink", "_versions": ".iterdir", "_clean": ".unlink shutil.rmtree",
        "_snapshots": ".is_dir .iterdir", "_forget_one": ".is_dir", "unpack": ".is_dir .mkdir .open .stat",
        "_make_dir": ".is_dir .is_symlink os.chmod os.mkdir", "_write_member": "os.open",
        "ServerFolders.ensure": ".is_dir", "ServerFolders._ensure": ".mkdir .unlink",
        "ServerFolders._unpack": "shutil.rmtree"}.items()},
    "engine/wiring.py": {
        "storage_wiring": ("os.path.realpath", ONCE),
        "wire_mount": (".mkdir .open", DATA),
        "_server_mount": ("os.path.realpath", OWN),
        "_homes": ("os.path.realpath", TEXT),
        "package_folder_refusal": ("os.path.realpath", TEXT),
        "_package_folder_mount": ("os.access os.path.isdir os.path.realpath",
                                  "a package has no folder Storage, so none of its runs can write near it"),
    },
    "library/envs.py": {name: (calls, OWN + ", but for the one environment a build of it writes in") for name, calls in {
        "LibraryEnvs._sandboxed": ".mkdir", "LibraryEnvs._spawn": "os.path.realpath",
        "LibraryEnvs.ensure": ".is_dir .is_file .is_symlink .mkdir .unlink os.open shutil.rmtree",
        "LibraryEnvs.purge": ".is_dir .iterdir shutil.rmtree"}.items()},
    "library/node_tests.py": {"_judge_apart": ("asyncio.create_subprocess_exec", PROGRAM)},
    "library/proposals.py": {
        "folder_text": ("os.path.realpath", TEXT),
        "ProposalService._inner_folders": ("os.path.realpath", TEXT),
    },
    "library/test_storage.py": {
        "resolve_storage": (".mkdir os.path.realpath", ONCE),
        "scratch_listing": (".open .walk", FOLDER),
        "_unlock": ("os.chmod os.open os.readlink", "by descriptor, and the test's run has ended"),
        "remove_scratch": ("os.path.isdir os.path.islink os.path.lexists os.path.realpath os.unlink os.walk "
                           "shutil.rmtree", "the test's run has ended, and no other run is given its scratch folder"),
    },
    "main.py": {
        "lifespan": (".mkdir os.chmod", OWN),
        "create_app": (".is_dir .is_file .resolve", OWN),
        "create_app.spa": (".is_file .resolve", OWN),
    },
    "nodes/base.py": {
        "StorageMount.open": (".open", FOLDER),
        "opened": (".open", FOLDER),
    },
    "nodes/builtin/app_service.py": {
        "_real": ("os.path.realpath", ONCE),
        "AppService.run.launch": (".for_mount .open", FOLDER),
    },
    "nodes/builtin/docker_service.py": {
        "podman_status": ("os.path.exists", PROGRAM),
        "_podman": ("asyncio.create_subprocess_exec", PROGRAM),
        "_holds_files": (".open", FOLDER),
        "PodmanContainer.create": ("asyncio.create_subprocess_exec", PROGRAM),
    },
    "nodes/builtin/image_edit.py": {"ImageEdit._write": (".rename", FOLDER)},
    "nodes/builtin/storage.py": {"Storage.code_texts": ("os.path.realpath", TEXT)},
    "nodes/builtin/unhost.py": {"Unhost.run": (".open", FOLDER)},
    "nodes/builtin/video_render.py": {
        "_frame": (".resolve", FOLDER),
        "keep_take": (".rename", FOLDER),
        "_clip": (".resolve", FOLDER),
        "VideoRender._download": (".rename", FOLDER),
    },
    "nodes/subprocess_runner.py": {
        "hosts_proxy": ("os.path.realpath shutil.rmtree tempfile.mkdtemp", OWN),
        "local_relay": ("os.path.realpath shutil.rmtree tempfile.mkdtemp", OWN),
        "_run_python": (".for_mount", "the sandbox opens it with no link followed"),
    },
    "operator/mcp_server.py": {name: (calls, "runs as the Operator's user, with that user's rights") for name, calls in {
        "file_body": "os.stat", "_read_capped": "os.open", "proc_parent": ".read_text", "find_session_file": ".is_file",
        "session_report": ".glob .read_text", "_token": ".read_text"}.items()},
    "package/home.py": {name: (calls, OWN) for name, calls in {
        "PackageHome.__init__": ".resolve", "PackageHome.make": ".mkdir os.chmod", "PackageHome.settings": ".is_file",
        "PackageHome.check_files": ".is_file", "_json_file": ".read_text"}.items()},
    "packager/build.py": {name: (calls, "TeamAI's own code and the package being built") for name, calls in {
        "_project": ".read_text .resolve", "_engine_files": ".is_file .is_symlink .resolve .rglob subprocess.run",
        "_engine_git": ".resolve subprocess.run", "build_package": ".stat .unlink",
        "_write_archive": ".mkdir .open .read_bytes .unlink"}.items()},
    "render/hosting.py": {"host": (".touch", FOLDER)},
    "sandbox/command.py": {"_top_dir": (".is_symlink .readlink", "the system's /bin, /lib and such")},
    "sandbox/core.py": {"env_interpreter_problem": (".is_dir .is_symlink .iterdir os.path.realpath",
                                                    OWN + ", but for the one environment a build of it writes in")},
    "sandbox/systemd.py": {
        "_sweep_hand_overs": ("open_unlinked", "below the open runtime folder, following no link"),
        "_HandOver.__init__": ("open_mount os.open tempfile.mkdtemp", "opens with no link followed; the socket's folder is OWN"),
        "_HandOver._clean": ("shutil.rmtree", OWN),
        **{name: (calls, "the system's files and programs, and " + OWN) for name, calls in {
            "_run": "asyncio.create_subprocess_exec", "_counts": ".read_text", "_sbin": ".exists",
            "nameserver": ".read_text", "SystemdSandbox.__init__": "os.path.realpath", "SystemdSandbox.start": ".exists",
            "SystemdSandbox._check_network": ".mkdir .write_text", "SystemdSandbox.python_paths": ".is_file os.path.realpath",
            "SystemdSandbox.spawn": "asyncio.create_subprocess_exec", "SystemdSpawned._watch_cgroup": ".exists"}.items()}},
    "sandbox/paths.py": {
        "open_mount": ("open_unlinked", "opens with no link followed: this is what the sandbox mounts"),
        "managed_storage": ("os.path.realpath", DATA),
        "_run_or_served": ("os.path.realpath", TEXT),
        "refused_reason": ("os.path.realpath", TEXT),
    },
    "serving/manager.py": {
        "machine_addresses": ("asyncio.create_subprocess_exec os.path.exists", PROGRAM),
        "ServiceManager.sweep": ("asyncio.create_subprocess_exec os.path.exists", PROGRAM),
    },
    "store/volumes.py": {"VolumeRecord._read": (".is_file .read_text os.path.lexists", OWN)},
    "superop/packet.py": {"_test_reads": ("os.path.realpath", TEXT)},
}
ITSELF = "nolinks.py"  # the one way


def _call(n: ast.AST) -> str | None:
    if isinstance(n, ast.Name):
        return n.id if n.id in ("open", "open_unlinked", "open_mount") else None
    if not isinstance(n, ast.Attribute):
        return None
    on = ast.unparse(n.value)
    if on == "os":
        return f"os.{n.attr}" if n.attr in OS else None
    if on == "os.path":
        return f"os.path.{n.attr}" if n.attr in OS_PATH else None
    if on in MODULES:
        return None if n.attr[0].isupper() or n.attr in ("which", "gettempdir") else f"{on}.{n.attr}"
    if on == "asyncio":
        return f"asyncio.{n.attr}" if n.attr.startswith("create_subprocess") else None
    return f".{n.attr}" if n.attr in PATH and not (n.attr == "open" and NOT_FILES.search(on)) else None


def raw_calls(source: str) -> dict[str, dict[str, int]]:
    """Function -> its raw file calls, each with a line."""
    found: dict[str, dict[str, int]] = {}

    def visit(node: ast.AST, where: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = where
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                inner = f"{where}.{child.name}" if where else child.name
            if call := _call(child):
                found.setdefault(inner, {}).setdefault(call, child.lineno)
            visit(child, inner)

    visit(ast.parse(source), "")
    return found


def _modules() -> dict[str, dict[str, dict[str, int]]]:
    found = {}
    for file in sorted(APP.rglob("*.py")):
        name, source = file.relative_to(APP).as_posix(), file.read_text()
        if name != ITSELF and (ABOUT.search(source) or name.startswith(ALSO)):
            found[name] = raw_calls(source)
    return found


def test_no_code_goes_around_the_open_folder():
    new = [f"{name}:{line} {function or 'the module'}: {call}"
           for name, functions in _modules().items() for function, calls in functions.items()
           for call, line in calls.items()
           if call not in ALLOWED.get(name, {}).get(function, ("", ""))[0].split()]
    assert not new, "raw file calls near a Storage folder; see the top of this file:\n" + "\n".join(new)


def test_the_table_lists_nothing_that_is_gone():
    found = _modules()
    gone = [f"{name} {function}: {call}" for name, functions in ALLOWED.items()
            for function, (calls, _) in functions.items() for call in calls.split()
            if call not in found.get(name, {}).get(function, {})]
    assert not gone


@pytest.mark.parametrize("line", [
    "open(root / name)", "Path(root).resolve()", "os.path.realpath(mount.host)", "os.open(p, 0)", "shutil.rmtree(p)",
    "asyncio.create_subprocess_exec('cat', p)", "mount.host.for_mount()", "await asyncio.to_thread(shutil.copy, a, b)",
    "root.exists()"])
def test_the_scan_sees(line):
    assert raw_calls(f"async def f():\n    {line}\n")["f"]


@pytest.mark.parametrize("use", [open, os.stat, os.path.realpath, os.listdir, os.fspath, Path, shutil.rmtree,
                                 shutil.disk_usage, lambda p: p / "x", lambda p: os.path.join(p, "x")])
def test_the_folder_of_a_mount_is_no_path(tmp_path, use):
    host = StorageMount("media", tmp_path, "/storage/media", True, 1).host
    assert isinstance(host, StoragePath)
    with pytest.raises(TypeError):
        use(host)
    assert tmp_path.is_dir() and host == tmp_path and str(host) == str(tmp_path)
