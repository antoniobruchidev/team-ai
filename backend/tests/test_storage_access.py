"""One way to a Storage folder: StoragePath.open(), and then the Folder it gives (app/nolinks.py).

A run that may write in a folder can put a link in place of anything in it at any moment, and of the folder itself if
it may write above it. So backend code must never use the path of a Storage folder twice. Two things hold that:

- StorageMount.host is no path to os and pathlib;
- every raw file call in a module that has to do with Storage is in ALLOWED below, with why it cannot be led astray.
  A new one fails here, also one more of the same kind in a function: use a Folder, or, when no run can write in that
  place or above it, add it with the reason ("os.stat*2": twice)."""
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
listxattr system popen posix_spawn posix_spawnp startfile
execl execle execlp execlpe execv execve execvp execvpe spawnl spawnle spawnlp spawnlpe spawnv spawnve spawnvp
spawnvpe""".split())
OS_PATH = set("realpath exists lexists isdir isfile islink getsize getmtime getctime samefile ismount".split())
PATH = set("""open stat lstat exists is_dir is_file is_symlink is_mount is_fifo is_socket iterdir glob rglob walk
mkdir unlink rmdir rename touch chmod symlink_to hardlink_to readlink resolve read_text read_bytes write_text
write_bytes samefile for_mount for_making""".split())
MODULES = ("shutil", "tempfile", "glob", "subprocess", "sqlite3", "aiosqlite", "codecs", "pty")
NO_NAMES_OF = {"os", "os.path", "posixpath", "io", *MODULES, "PIL.Image"}  # `from os import open` would hide it from the scan
NOT_FILES = re.compile(r"(escalations|run_store)$")  # what comes before .open there

FOLDER = "methods of an open Folder or StoragePath"
OWN = "the backend's own folder: no run can write in it or above it"
DATA = "data/storage and data/storage/<workflow>: no run can write in these, only in the node folders below"
TEXT = "the name is only shown or approved, nothing is opened by it"
ONCE = "looked up once; that string is judged, and then opened with no link followed"
PROGRAM = "a program, no path of a Storage in its arguments"

ALLOWED: dict[str, dict[str, tuple[str, str]]] = {
    "api/identity.py": {"_resolve": (".resolve", "a token, not a file")},
    "api/login.py": {"login": (".resolve", "a token, not a file"), "login_pair": (".resolve", "a token, not a file")},
    "browser_sessions.py": {name: (calls, OWN) for name, calls in {
        "BrowserSessions._stamp": ".stat", "BrowserSessions._load": ".read_text"}.items()},
    "api/storage.py": {
        "_readable": ("real_path", ONCE),
        "_open": (".open", FOLDER),
        "_walk": (".walk", FOLDER),
        "upload": (".for_making .mkdir .open", DATA),
        "_receive": (".rename", FOLDER),
        "open_inside": (".open .resolve", FOLDER),
        "delete_file": (".open .resolve", FOLDER),
        "_leftovers": (".is_dir*2 os.scandir*2 real_path", DATA),
        "delete_leftover": (".is_dir .is_symlink .open .rmdir real_path*2", DATA),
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
        "tv_feed": (".open .resolve*3", "casts, not files"),
    },
    "api/workflows.py": {
        "_refuse_leftover_storage": ("os.path.lexists", DATA),
        "import_workflow": ("os.path.lexists", DATA),
        "_move_the_rest": (".rename", "replies, not files"),
        "_move_the_rest.work_dir": (".exists*2 .rename", OWN),
        "_move_the_rest.storage": (".exists*2 .rename", DATA),
        "rename_workflow": ("os.path.lexists", DATA),
    },
    "deployer/folders.py": {name: (calls, OWN + " (snapshots are given to runs read-only)") for name, calls in {
        "_ends_complete": ".stat open", "read_state": ".read_text", "_write_state": ".mkdir .write_text os.replace",
        "current_version": ".is_dir .is_symlink", "_versions": ".iterdir", "_clean": ".unlink shutil.rmtree",
        "_snapshots": ".is_dir .iterdir", "_forget_one": ".is_dir", "unpack": ".is_dir .mkdir .open .stat",
        "_make_dir": ".is_dir .is_symlink os.chmod os.mkdir", "_write_member": "os.open",
        "ServerFolders.ensure": ".is_dir", "ServerFolders._ensure": ".mkdir .unlink",
        "ServerFolders._unpack": "shutil.rmtree*2"}.items()},
    "engine/codegate.py": {"_folder": ("real_path", TEXT)},
    "engine/wiring.py": {
        "storage_wiring": ("real_path", ONCE),
        "wire_mount": (".mkdir .open", DATA),
        "_server_mount": ("os.path.realpath", OWN),
        "_homes": ("os.path.realpath", TEXT),
        "package_folder_refusal": ("os.path.realpath real_path", TEXT),
        "_package_folder_mount": ("os.access os.path.isdir real_path",
                                  "a package has no folder Storage, so none of its runs can write near it"),
    },
    "library/envs.py": {name: (calls, OWN + ", but for the one environment a build of it writes in") for name, calls in {
        "LibraryEnvs._sandboxed": ".mkdir", "LibraryEnvs._spawn": "os.path.realpath",
        "LibraryEnvs.ensure": ".is_dir .is_file .is_symlink*2 .mkdir .unlink os.open shutil.rmtree*5",
        "LibraryEnvs.purge": ".is_dir*2 .iterdir shutil.rmtree"}.items()},
    "library/node_tests.py": {"_judge_apart": ("asyncio.create_subprocess_exec", PROGRAM)},
    "library/proposals.py": {
        "folder_text": ("real_path", TEXT),
        "ProposalService._inner_folders": ("real_path", TEXT),
    },
    "library/test_storage.py": {
        "resolve_storage": (".mkdir os.path.realpath real_path", ONCE),
        "scratch_listing": (".open .walk", FOLDER),
        "_unlock": ("os.chmod os.open os.readlink", "by descriptor, and the test's run has ended"),
        "remove_scratch": ("os.path.isdir os.path.islink os.path.lexists os.path.realpath os.unlink os.walk "
                           "shutil.rmtree*2", "the test's run has ended, and no other run is given its scratch folder"),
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
        "_real": ("real_path", ONCE),
        "_socket_in": (".open os.lstat", "only whether it is a socket; the sandbox opens it again with no link followed"),
        "AppService.run.launch": (".for_mount .open", FOLDER),
    },
    "nodes/builtin/docker_service.py": {
        "podman_status": ("os.path.exists", PROGRAM),
        "_podman": ("asyncio.create_subprocess_exec", PROGRAM),
        "_holds_files": (".open", FOLDER),
        "PodmanContainer.create": ("asyncio.create_subprocess_exec", PROGRAM),
    },
    "nodes/builtin/image_edit.py": {"ImageEdit._write": (".rename", FOLDER)},
    "nodes/builtin/storage.py": {"Storage.code_texts": ("real_path", TEXT)},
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
        "PackageHome.__init__": ".resolve", "PackageHome.make": ".mkdir*2 os.chmod", "PackageHome.settings": ".is_file",
        "PackageHome.check_files": ".is_file", "_json_file": ".read_text"}.items()},
    "packager/build.py": {name: (calls, "TeamAI's own code and the package being built") for name, calls in {
        "_project": ".read_text .resolve", "_engine_files": ".is_file .is_symlink .resolve*2 .rglob subprocess.run",
        "_engine_git": ".resolve*2 subprocess.run*2", "build_package": ".stat .unlink",
        "_write_archive": ".mkdir .open .read_bytes .unlink"}.items()},
    "render/hosting.py": {"host": (".touch", FOLDER)},
    "sandbox/command.py": {"_top_dir": (".is_symlink .readlink", "the system's /bin, /lib and such")},
    "sandbox/core.py": {"env_interpreter_problem": (".is_dir .is_symlink .iterdir real_path*2",
                                                    OWN + ", but for the one environment a build of it writes in")},
    "sandbox/systemd.py": {
        "_open_text": ("open", "a file in memory, by its descriptor"),
        "_sweep_hand_overs": ("open_unlinked", "below the open runtime folder, following no link"),
        "_HandOver.__init__": ("open_mount os.open tempfile.mkdtemp", "opens with no link followed; the socket's folder is OWN"),
        "_HandOver._clean": ("shutil.rmtree", OWN),
        **{name: (calls, "the system's files and programs, and " + OWN) for name, calls in {
            "_counts": ".read_text", "_sbin": ".exists",
            "nameserver": ".read_text", "SystemdSandbox.__init__": "os.path.realpath", "SystemdSandbox.start": ".exists",
            "SystemdSandbox._check_network": ".mkdir .write_text",
            "SystemdSandbox.spawn": "asyncio.create_subprocess_exec", "SystemdSpawned._watch_cgroup": ".exists"}.items()}},
    "sandbox/macos.py": {
        "moved": ("os.stat", "only which folder is there, nothing is opened"),
        "_keep": ("open os.open", "the scratch folder of a run that has not begun: no other run can write in it"),
        "MacSandbox._folders": ("open_mount", "opens with no link followed, and compares it with the open folder"),
        **{name: (calls, "the system's files and programs, and " + OWN) for name, calls in {
        "MacSandbox.__init__": "real_path subprocess.Popen", "MacSandbox.start": "os.path.exists",
        "MacSandbox._self_test": ".mkdir .write_text", "MacSandbox._start_guard": "subprocess.Popen",
        "MacSandbox._spawn": "asyncio.create_subprocess_exec os.mkdir real_path"}.items()}},
    "sandbox/paths.py": {
        "": ("getattr.os", "a constant: O_PATH"),
        "open_mount": ("open_unlinked*2", "opens with no link followed: this is what the sandbox mounts"),
        "socket_in": (".walk", FOLDER),
        "managed_storage": ("real_path*2", DATA),
        "_run_or_served": ("real_path", TEXT),
        "refused_reason": ("real_path", TEXT),
        "_refused": ("real_path", TEXT),
    },
    "serving/manager.py": {
        "machine_addresses": ("asyncio.create_subprocess_exec os.path.exists", PROGRAM),
        "ServiceManager.sweep": ("os.path.exists", PROGRAM),
        "ServiceManager._sweep_podman": ("asyncio.create_subprocess_exec", PROGRAM),
    },
    "store/volumes.py": {"VolumeRecord._read": (".is_file .read_text os.path.lexists", OWN)},
    "superop/packet.py": {"_test_reads": ("real_path", TEXT)},
}
ITSELF = "nolinks.py"  # the one way


def _call(n: ast.AST) -> str | None:
    if isinstance(n, ast.Name):
        return n.id if n.id in ("open", "open_unlinked", "open_mount", "real_path") else None
    if isinstance(n, ast.ImportFrom) and n.module in NO_NAMES_OF:
        return f"from.{n.module}"
    if isinstance(n, ast.Import) and any(a.asname and a.name in NO_NAMES_OF for a in n.names):
        return "import.as"
    if isinstance(n, ast.Call) and ast.unparse(n.func) == "getattr" and ast.unparse(n.args[0]) in NO_NAMES_OF:
        return f"getattr.{ast.unparse(n.args[0])}"
    if not isinstance(n, ast.Attribute):
        return None
    on = ast.unparse(n.value)
    if on == "os":
        return f"os.{n.attr}" if n.attr in OS else None
    if on == "os.path":
        return f"os.path.{n.attr}" if n.attr in OS_PATH else None
    if on in MODULES:
        no_call = n.attr[0].isupper() and n.attr != "Popen" or n.attr in ("which", "gettempdir")
        return None if no_call else f"{on}.{n.attr}"
    if on == "io":
        return "io.open" if n.attr in ("open", "open_code", "FileIO") else None
    if on == "asyncio":
        return f"asyncio.{n.attr}" if n.attr.startswith("create_subprocess") else None
    if n.attr == "open" and on.split(".")[-1] == "Image":
        return "Image.open"
    return f".{n.attr}" if n.attr in PATH and not (n.attr == "open" and NOT_FILES.search(on)) else None


def raw_calls(source: str) -> dict[str, dict[str, list[int]]]:
    """Function -> its raw file calls, each with its lines."""
    found: dict[str, dict[str, list[int]]] = {}

    def visit(node: ast.AST, where: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = where
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                inner = f"{where}.{child.name}" if where else child.name
            if call := _call(child):
                found.setdefault(inner, {}).setdefault(call, []).append(child.lineno)
            visit(child, inner)

    visit(ast.parse(source), "")
    return found


def _allowed(name: str, function: str) -> dict[str, int]:
    """Call -> how often the table has it: "os.stat*2" is twice."""
    calls = (c.partition("*") for c in ALLOWED.get(name, {}).get(function, ("", ""))[0].split())
    return {call: int(times or 1) for call, _, times in calls}


def _modules() -> dict[str, dict[str, dict[str, list[int]]]]:
    found = {}
    for file in sorted(APP.rglob("*.py")):
        name, source = file.relative_to(APP).as_posix(), file.read_text()
        if name != ITSELF and (ABOUT.search(source) or name.startswith(ALSO)):
            found[name] = raw_calls(source)
    return found


def test_no_code_goes_around_the_open_folder():
    new = [f"{name}:{lines} {function or 'the module'}: {call} {len(lines)} times, {allowed.get(call, 0)} in the table"
           for name, functions in _modules().items() for function, calls in functions.items()
           for allowed in [_allowed(name, function)] for call, lines in calls.items() if len(lines) > allowed.get(call, 0)]
    assert not new, "raw file calls near a Storage folder; see the top of this file:\n" + "\n".join(new)


def test_the_table_lists_nothing_that_is_gone():
    found = _modules()
    gone = [f"{name} {function}: {call}" for name, functions in ALLOWED.items() for function in functions
            for call, times in _allowed(name, function).items()
            if len(found.get(name, {}).get(function, {}).get(call, [])) < times]
    assert not gone


def test_images_are_opened_in_one_place():
    """raster.open_image() lets only the usual formats through: this holds for all of the backend."""
    assert [file.relative_to(APP).as_posix() for file in sorted(APP.rglob("*.py"))
            if any("Image.open" in calls or "from.PIL.Image" in calls for calls in raw_calls(file.read_text()).values())
            ] == ["raster.py"]


@pytest.mark.parametrize("line", [
    "open(root / name)", "Path(root).resolve()", "os.path.realpath(mount.host)", "os.open(p, 0)", "shutil.rmtree(p)",
    "asyncio.create_subprocess_exec('cat', p)", "mount.host.for_mount()", "await asyncio.to_thread(shutil.copy, a, b)",
    "root.exists()", "from os import stat", "from shutil import copy as c", "import os as o", "os.system(f'cat {p}')",
    "os.posix_spawn('cat', [p], {})", "os.execvp('cat', [p])", "getattr(os, 'open')(p, 0)", "sqlite3.connect(p)",
    "Image.open(p)", "PIL.Image.open(p)", "io.open(p)", "subprocess.Popen(['cat', p])"])
def test_the_scan_sees(line):
    assert raw_calls(f"async def f():\n    {line}\n")["f"]


def test_the_scan_counts():
    assert raw_calls("def f():\n    os.stat(a)\n    os.stat(b)\n")["f"] == {"os.stat": [2, 3]}


@pytest.mark.parametrize("use", [open, os.stat, os.path.realpath, os.listdir, os.fspath, Path, shutil.rmtree,
                                 shutil.disk_usage, lambda p: p / "x", lambda p: os.path.join(p, "x")])
def test_the_folder_of_a_mount_is_no_path(tmp_path, use):
    host = StorageMount("media", tmp_path, "/storage/media", True, 1).host
    assert isinstance(host, StoragePath)
    with pytest.raises(TypeError):
        use(host)
    assert tmp_path.is_dir() and host == tmp_path and str(host) == str(tmp_path)
