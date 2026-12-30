import ctypes
import getpass
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "setup-operator-user.sh"
pytestmark = pytest.mark.skipif(sys.platform == "darwin", reason="the Linux script; a Mac has its own")


def print_sudoers(*extra: str, root: Path | None = None) -> str:
    """Runs the script in print mode: no root, nothing on the system changes. With `root`, the
    script looks for installed copies under it instead of on the machine."""
    env = None if root is None else {**os.environ, "SETUP_OPERATOR_TEST_ROOT": str(root)}
    r = subprocess.run(["bash", str(SCRIPT), "--print-sudoers", "--owner", "someone", *extra],
                       capture_output=True, text=True, timeout=30, env=env)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_sudoers_without_opencode_is_unchanged():
    out = print_sudoers()
    assert "opencode" not in out and "env_keep" not in out
    assert "someone ALL=(harness-operator) NOPASSWD: /var/lib/harness-operator/.local/bin/claude, /usr/bin/kill" in out


def test_setup_sudoers_includes_opencode():
    out = print_sudoers("--opencode", "/usr/bin/true")
    assert "/.local/bin/opencode" in out
    line = next(ln for ln in out.splitlines() if ln.startswith("Defaults!"))
    assert line.startswith("Defaults!/var/lib/harness-operator/.local/bin/opencode env_keep += ")
    assert "*" not in line
    assert "NOPASSWD" in out.splitlines()[0] and "opencode" in out.splitlines()[0]


def test_env_keep_has_no_provider_keys():
    # OpenCode gets only its proxy token (in its config), so no provider key name is kept through sudo.
    out = print_sudoers("--opencode", "/usr/bin/true")
    line = next(ln for ln in out.splitlines() if ln.startswith("Defaults!"))
    assert line == ('Defaults!/var/lib/harness-operator/.local/bin/opencode env_keep += '
                    '"OPENCODE_PASSWORD OPENCODE_CONFIG_CONTENT XDG_CONFIG_HOME XDG_DATA_HOME XDG_STATE_HOME XDG_CACHE_HOME"')
    keys = {p["api_key_env"] for p in yaml.safe_load((REPO / "config" / "models.yaml").read_text())["providers"].values()
            if p.get("api_key_env")}
    assert keys and "OPENAI_API_KEY" in keys
    names = set(re.search(r'"([^"]*)"', line).group(1).split())
    assert not (names & keys)


def test_rerun_without_opencode_keeps_its_rule_when_it_is_installed(tmp_path):
    # As a re-run after a Claude Code update finds it: OpenCode copied by an earlier --opencode run.
    installed = tmp_path / "var/lib/harness-operator/.local/bin/opencode"
    installed.parent.mkdir(parents=True)
    installed.write_text("")
    r = subprocess.run(["bash", str(SCRIPT), "--print-sudoers", "--owner", "someone"],
                       capture_output=True, text=True, timeout=30,
                       env={"PATH": "/usr/bin:/bin", "SETUP_OPERATOR_TEST_ROOT": str(tmp_path)})
    assert r.returncode == 0, r.stderr
    assert "/var/lib/harness-operator/.local/bin/claude, /usr/bin/kill, /var/lib/harness-operator/.local/bin/opencode" in r.stdout
    assert "Defaults!/var/lib/harness-operator/.local/bin/opencode env_keep += " in r.stdout
    assert str(tmp_path) not in r.stdout  # the test root only finds the file; the rules name the real paths


@pytest.mark.parametrize("flag", ["--owner", "--repo", "--opencode"])
def test_a_flag_without_its_value_prints_the_usage(flag):
    r = subprocess.run(["bash", str(SCRIPT), "--print-sudoers", flag], capture_output=True, text=True, timeout=30)
    assert r.returncode == 2
    assert "usage:" in r.stderr and "unbound variable" not in r.stderr


def fake_codex_npm(tmp_path: Path) -> Path:
    """An npm layout like `npm i @openai/codex`: .bin/codex -> the Node wrapper, platform package beside it."""
    triple, pkg = (("aarch64-unknown-linux-musl", "codex-linux-arm64") if platform.machine() in ("aarch64", "arm64")
                   else ("x86_64-unknown-linux-musl", "codex-linux-x64"))
    nm = tmp_path / "prefix/node_modules"
    (nm / "@openai/codex/bin").mkdir(parents=True)
    (nm / "@openai/codex/bin/codex.js").write_text("")
    native = nm / "@openai" / pkg / "vendor" / triple / "bin" / "codex"
    native.parent.mkdir(parents=True)
    native.write_text("")
    native.chmod(0o755)
    (nm / ".bin").mkdir()
    (nm / ".bin/codex").symlink_to("../@openai/codex/bin/codex.js")
    return nm / ".bin/codex"


def test_print_sudoers_with_codex_lists_it(tmp_path):
    out = print_sudoers("--codex", str(fake_codex_npm(tmp_path)))
    first = out.splitlines()[0]
    assert first.endswith("/var/lib/harness-operator/.local/bin/claude, /usr/bin/kill, /var/lib/harness-operator/.local/bin/codex")
    keep = [ln for ln in out.splitlines() if ln.startswith("Defaults!/var/lib/harness-operator/.local/bin/codex env_keep += ")]
    assert keep == ['Defaults!/var/lib/harness-operator/.local/bin/codex env_keep += '
                    '"HARNESS_API HARNESS_OPERATOR_TOKEN HARNESS_SLUG HARNESS_AGENT PYTHONPATH HARNESS_CODEX_WS_TOKEN"']


def test_print_sudoers_with_the_native_binary_path(tmp_path):
    npm_bin = fake_codex_npm(tmp_path)
    native = next(npm_bin.parents[1].glob("@openai/codex-linux-*/vendor/*/bin/codex"))
    assert "/.local/bin/codex" in print_sudoers("--codex", str(native))


def test_codex_path_that_is_not_codex_fails_naming_it(tmp_path):
    r = subprocess.run(["bash", str(SCRIPT), "--print-sudoers", "--codex", "/usr/bin/true"],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 1
    assert "/usr/bin/true" in r.stderr


def test_codex_wrapper_without_its_platform_package_fails(tmp_path):
    npm_bin = fake_codex_npm(tmp_path)
    shutil.rmtree(next(npm_bin.parents[1].glob("@openai/codex-linux-*")))
    r = subprocess.run(["bash", str(SCRIPT), "--print-sudoers", "--codex", str(npm_bin)],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 1 and str(npm_bin) in r.stderr


def test_rerun_without_codex_keeps_the_rule_while_the_copy_exists(tmp_path):
    installed = tmp_path / "var/lib/harness-operator/.local/bin/codex"
    installed.parent.mkdir(parents=True)
    installed.write_text("")
    r = subprocess.run(["bash", str(SCRIPT), "--print-sudoers", "--owner", "someone"],
                       capture_output=True, text=True, timeout=30,
                       env={"PATH": "/usr/bin:/bin", "SETUP_OPERATOR_TEST_ROOT": str(tmp_path)})
    assert r.returncode == 0, r.stderr
    assert "/var/lib/harness-operator/.local/bin/claude, /usr/bin/kill, /var/lib/harness-operator/.local/bin/codex" in r.stdout
    assert "Defaults!/var/lib/harness-operator/.local/bin/codex env_keep += " in r.stdout
    assert "opencode" not in r.stdout
    assert str(tmp_path) not in r.stdout


def test_codex_missing_value_prints_usage():
    r = subprocess.run(["bash", str(SCRIPT), "--print-sudoers", "--codex"], capture_output=True, text=True, timeout=30)
    assert r.returncode == 2
    assert "usage:" in r.stderr and "--codex PATH" in r.stderr and "unbound variable" not in r.stderr


def _block(start: str, end: str) -> str:
    text = SCRIPT.read_text()
    i = text.index(start)
    return text[i:text.index(end, i)]


HELPERS = _block("as_operator() {", "# 1. Root only")
# Drops `-u USER -H`: a test cannot become another user. What runs behind it knows that it did.
SUDO_SHIM = """#!/bin/bash
[ "$1 $3" = "-u -H" ] || { echo "unexpected: sudo $*" >&2; exit 9; }
shift 3
AS_OPERATOR=1 exec "$@"
"""


def run_codex_step(tmp_path: Path, first: str = "", times: int = 1, **env: str) -> tuple[subprocess.CompletedProcess, list[list[str]], Path]:
    """Step 3c alone, not as root: shims log each install/chown/chmod/cp/mv with the folder that it runs in, and
    drop the ownership (-o/-g, chown) a non-root run cannot set. SHIM_CP and SHIM_NEW are what the Operator
    does before a copy, and after root made a new folder, $made. `first` goes before the
    step, which runs `times` times. Returns the last run, the logged calls and $OP_HOME."""
    shims, log, home, tmp = tmp_path / "shims", tmp_path / "calls.log", tmp_path / "home", tmp_path / "root/var/tmp"
    for d in (shims, home / ".local" / "bin", tmp):
        d.mkdir(parents=True, exist_ok=True)
    (shims / "sudo").write_text(SUDO_SHIM)
    for name in ("install", "chown", "chmod", "cp", "mv"):
        real = shutil.which(name, path="/usr/bin:/bin")
        (shims / name).write_text(f"""#!/bin/bash
if [ -z "${{AS_OPERATOR:-}}" ]; then
  printf '%s\\0' "$(pwd -P)" "$(stat -c %a .)" {name} "$@" >> "$SHIM_LOG"; printf '\\n' >> "$SHIM_LOG"
  [ "{name}" = cp ] && eval "${{SHIM_CP:-}}"
fi
[ "{name}" = chown ] && exit 0
args=(); skip=0
for a in "$@"; do
  if [ $skip = 1 ]; then skip=0; continue; fi
  if [ "{name}" = install ] && {{ [ "$a" = -o ] || [ "$a" = -g ]; }}; then skip=1; continue; fi
  args+=("$a")
done
exec {real} "${{args[@]}}"
""")
    for name in ("mkdir", "mktemp"):
        (shims / name).write_text(f"""#!/bin/bash
[ -z "${{AS_OPERATOR:-}}" ] || exec /usr/bin/{name} "$@"
echo "{name} ${{!#}}" >> "$SHIM_LOG.new"
made="$(/usr/bin/{name} "$@")" || exit
[ {name} = mktemp ] && echo "$made" || made="${{!#}}"
eval "${{SHIM_NEW:-}}"
""")
    for shim in shims.iterdir():
        shim.chmod(0o755)
    src = tmp_path / "prefix/node_modules/.bin/codex"
    if not src.is_symlink():
        src = fake_codex_npm(tmp_path)
    script = tmp_path / "step3c.sh"
    # Each time in a shell of its own, which stops at an error as the script does.
    script.write_text(HELPERS + _block("resolve_codex_vendor() {", "\n# The sudo rules") + f"\n{first}\n"
                      + f"for i in $(seq {times}); do (\nset -euo pipefail\n" + _block("# 3c.", "# 4.")
                      + '\n); code=$?; [ ! -e "$STOP_WITHOUT" ] && break; done; exit $code\n')
    started_in = tmp_path / "started-in"  # SHIM_CP may rename the folder that cp runs in: never the one of the tests
    started_in.mkdir(exist_ok=True)
    run = subprocess.run(
        ["bash", str(script)], capture_output=True, text=True, timeout=100, cwd=started_in,
        env={"PATH": f"{shims}:/usr/bin:/bin", "SHIM_LOG": str(log), "SETUP_OPERATOR_TEST_ROOT": str(tmp_path / "root"),
             "OP_HOME": str(home), "OP_USER": getpass.getuser(),
             "CODEX_SRC": str(src), "STOP_WITHOUT": str(started_in), **env})
    calls = [line.split("\0")[:-1] for line in log.read_text().splitlines()] if log.exists() else []
    return run, calls, home


def test_codex_copy_is_root_owned_and_made_where_only_root_can_enter(tmp_path):
    run, calls, home = run_codex_step(tmp_path)
    assert run.returncode == 0, run.stderr
    lib = home / ".local" / "lib" / "codex"
    assert {call[2] for call in calls} == {"install", "cp", "chown", "chmod"}  # and no mv, which may copy
    # Nor mktemp: Ubuntu 26.04's makes a whole path of ./name, where the Operator can put a link meanwhile.
    assert re.fullmatch(r"mkdir \./\.teamai-codex\.[\w.]+\n", (tmp_path / "calls.log.new").read_text())
    for folder, mode, *call in calls:
        assert Path(folder).parent == lib.parent and mode == "700", call
        assert call[-1].startswith("./codex") and getpass.getuser() not in " ".join(call), call
    assert ["chown", "-R", "root:root", "./codex"] in [call[2:] for call in calls]
    # The source's own modes may be group-writable (umask 002); the copy is not.
    assert all(p.stat().st_mode & 0o022 == 0 for p in [lib, *lib.rglob("*")])
    assert (lib / "bin" / "codex").is_file() and lib.stat().st_mode & 0o777 == 0o755
    assert f"exec {lib}/bin/codex" in (home / ".local" / "bin" / "codex").read_text()
    assert list(lib.parent.iterdir()) == [lib]  # the folder that it was made in is gone
    run, _, _ = run_codex_step(tmp_path)  # a re-run replaces the copy
    assert run.returncode == 0, run.stderr
    assert (lib / "bin" / "codex").is_file() and not (lib / "codex").exists() and list(lib.parent.iterdir()) == [lib]


def test_a_failed_codex_copy_leaves_the_old_one_and_nothing_of_the_new(tmp_path):
    old = tmp_path / "home/.local/lib/codex/old"
    old.mkdir(parents=True)
    run, _, _ = run_codex_step(tmp_path, SHIM_CP="exit 1")
    assert run.returncode != 0
    assert old.is_dir() and list(old.parent.parent.iterdir()) == [old.parent]


def test_what_a_cut_left_of_a_codex_copy_goes_with_the_next_run(tmp_path):
    lib = tmp_path / "home/.local/lib"
    (lib / ".teamai-codex.AbCdEf/codex/bin").mkdir(parents=True)
    (lib / "other").mkdir()
    run, _, _ = run_codex_step(tmp_path)
    assert run.returncode == 0, run.stderr
    assert sorted(p.name for p in lib.iterdir()) == ["codex", "other"]


@pytest.fixture
def of_the_person(tmp_path):
    """A private folder. Whatever the Operator puts a link to it at, it has to stay as it was."""
    folder = tmp_path / "of-the-person"
    folder.mkdir(mode=0o700)
    yield folder
    assert folder.stat().st_mode & 0o777 == 0o700 and list(folder.iterdir()) == []


def test_a_link_in_place_of_codex_during_the_copy_leads_root_nowhere(tmp_path, of_the_person):
    """With the folders for temporary files on another file system than the Operator's home, where a move is
    a copy: a running program of the Operator changes `codex` for a link as soon as it is there."""
    if not os.path.isdir("/dev/shm") or os.stat("/dev/shm").st_dev == tmp_path.stat().st_dev:
        pytest.skip("no second file system here")
    lib = tmp_path / "home/.local/lib"
    lib.mkdir(parents=True)
    many = fake_codex_npm(tmp_path).resolve().parents[2]
    many = next(many.glob("codex-linux-*/vendor/*"))
    (many / "aaa").mkdir()
    for number in range(3000):
        (many / f"aaa/{number}").write_text("x")
    ended, swapped = threading.Event(), []

    def swap() -> None:
        while not ended.is_set() and not swapped:
            try:
                os.rename(lib / "codex", lib / "taken")
                os.symlink(of_the_person, lib / "codex")
                swapped.append(sum(1 for _ in lib.glob("taken/aaa/*")))
            except FileNotFoundError:
                pass

    with tempfile.TemporaryDirectory(dir="/dev/shm") as elsewhere:
        (tmp_path / "root/var").mkdir(parents=True)
        (tmp_path / "root/var/tmp").symlink_to(elsewhere)
        operator = threading.Thread(target=swap)
        operator.start()
        try:
            run, _, _ = run_codex_step(tmp_path, TMPDIR=elsewhere)
        finally:
            ended.set()
            operator.join()
    assert run.returncode == 0, run.stderr
    assert swapped == [3000]  # it was whole as soon as it had its name


@pytest.mark.parametrize("leads_to", ["of-the-person", "home/.local/lib/open"])
def test_root_does_not_enter_a_folder_that_took_the_place_of_its_own(tmp_path, of_the_person, leads_to):
    lib = tmp_path / "home/.local/lib"
    (lib / "open").mkdir(parents=True)
    run, calls, _ = run_codex_step(
        tmp_path, SHIM_NEW=f'/usr/bin/mv "$made" "$made.away"; ln -s "{tmp_path / leads_to}" "$made"')
    assert run.returncode != 0 and "changed" in run.stderr and calls == []
    assert not (lib / "codex").exists() and list((lib / "open").iterdir()) == []


def test_root_does_not_use_a_folder_that_is_not_its_own(tmp_path):
    (tmp_path / "shims").mkdir()
    (tmp_path / "shims/id").write_text("#!/bin/bash\necho 4242\n")
    run, calls, _ = run_codex_step(tmp_path)
    assert run.returncode != 0 and "changed" in run.stderr and calls == []


TIMES = 100  # of the race


def _with_codex(folder: Path) -> Path:
    """A folder of the person that holds one named codex. Returns what is in that."""
    (folder / "codex").mkdir(parents=True)
    (folder / "codex/precious").write_text("precious")
    return folder / "codex/precious"


def test_root_asks_the_kernel_where_it_is_and_not_its_shell(tmp_path):
    """The link is there only while root enters. What bash remembers is then the right path, but it is not there."""
    lib, elsewhere = tmp_path / "home/.local/lib", tmp_path / "elsewhere"
    precious = _with_codex(elsewhere)
    before = sorted(elsewhere.rglob("*"))
    run, calls, _ = run_codex_step(tmp_path, first=f"""cd() {{
  if [ "${{!#}}" != "{lib}" ]; then builtin cd "$@"; return; fi
  /usr/bin/mv "{lib}" "{lib}.away"; ln -s "{elsewhere}" "{lib}"
  builtin cd -L "{lib}"
  rm "{lib}"; /usr/bin/mv "{lib}.away" "{lib}"
}}""")
    assert precious.exists() and sorted(elsewhere.rglob("*")) == before
    assert run.returncode != 0 and "leads to" in run.stderr and calls == []


def test_root_does_not_use_a_folder_of_somebody_else_at_the_right_place(tmp_path):
    """The Operator can move a folder there that it may change but that is not its own."""
    precious = _with_codex(tmp_path / "home/.local/lib")
    run, calls, _ = run_codex_step(tmp_path, OP_USER="root")
    assert run.returncode != 0 and precious.exists() and calls == []


def test_a_link_that_comes_and_goes_in_place_of_lib_leads_root_nowhere(tmp_path):
    """The race itself, many times: a busy program of the Operator swaps `lib` and a link."""
    home, elsewhere = tmp_path / "home/.local", tmp_path / "elsewhere"
    precious = _with_codex(elsewhere)
    (home / "lib").mkdir(parents=True)
    (home / "link").symlink_to(elsewhere)
    exchange = ctypes.CDLL(None, use_errno=True).renameat2
    lib, link = os.fsencode(home / "lib"), os.fsencode(home / "link")
    if exchange(-100, lib, -100, link, 2):  # AT_FDCWD, RENAME_EXCHANGE
        pytest.skip("this file system cannot swap two names")
    ended, swaps = threading.Event(), [1]

    def swap() -> None:
        while not ended.is_set():
            swaps[0] += not exchange(-100, lib, -100, link, 2)

    operator = threading.Thread(target=swap)
    operator.start()
    try:
        run_codex_step(tmp_path, times=TIMES, STOP_WITHOUT=str(precious))
    finally:
        ended.set()
        operator.join()
    assert swaps[0] > 1000
    assert precious.exists() and [p.name for p in elsewhere.iterdir()] == ["codex"]


def test_a_new_name_for_the_folder_during_the_copy_changes_nothing(tmp_path, of_the_person):
    """The Operator owns the folder around it, so it can do this at any time."""
    run, _, home = run_codex_step(
        tmp_path, SHIM_CP=f'here="$(pwd -P)"; /usr/bin/mv "$here" "$here.away"; ln -s "{of_the_person}" "$here"')
    assert run.returncode == 0, run.stderr
    lib = home / ".local/lib"
    assert (lib / "codex/bin/codex").is_file() and not (lib / "codex").is_symlink()


@pytest.mark.parametrize("link", [".local/lib", ".local"])
def test_codex_is_not_put_where_a_link_of_the_operator_leads(tmp_path, link):
    """Root would delete a folder named codex there, and put a program in its place."""
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "lib/codex").mkdir(parents=True)
    (elsewhere / "codex").mkdir()
    (tmp_path / "home/.local").mkdir(parents=True)
    if link == ".local":
        (tmp_path / "home/.local").rmdir()
    (tmp_path / "home" / link).symlink_to(elsewhere)
    before = sorted(elsewhere.rglob("*"))
    run, _, _ = run_codex_step(tmp_path)
    assert run.returncode != 0 and "leads to" in run.stderr
    assert sorted(p for p in elsewhere.rglob("*") if p.name != "bin") == before


def test_print_sudoers_with_podman_grants_the_wrapper_as_the_containers_user_only(tmp_path):
    lines = print_sudoers("--podman").splitlines()
    assert "someone ALL=(harness-containers) NOPASSWD: /usr/local/libexec/teamai-podman" in lines
    assert not any("(harness-operator)" in l and "teamai-podman" in l for l in lines)
    assert "podman" not in print_sudoers(root=tmp_path)  # an empty root: no wrapper installed


def test_rerun_without_podman_keeps_its_rule_while_the_wrapper_exists(tmp_path):
    installed = tmp_path / "usr/local/libexec/teamai-podman"
    installed.parent.mkdir(parents=True)
    installed.write_text("")
    r = subprocess.run(["bash", str(SCRIPT), "--print-sudoers", "--owner", "someone"],
                       capture_output=True, text=True, timeout=30,
                       env={"PATH": "/usr/bin:/bin", "SETUP_OPERATOR_TEST_ROOT": str(tmp_path)})
    assert r.returncode == 0, r.stderr
    assert "someone ALL=(harness-containers) NOPASSWD: /usr/local/libexec/teamai-podman" in r.stdout.splitlines()


def test_podman_wrapper_sets_the_runtime_dir_and_execs_podman():
    text = (REPO / "scripts" / "teamai-podman").read_text()
    assert "XDG_RUNTIME_DIR=/run/user/$(id -u)" in text
    assert "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u)/bus" in text
    assert 'exec /usr/bin/podman --events-backend=file "$@"' in text
    assert "cgroupfs" not in text.replace("systemd cgroup manager", "")


def next_subid_start(tmp_path: Path, subuid: str = "", subgid: str = "") -> str:
    """The script's next_subid_start against fake /etc/subuid and /etc/subgid under a test root."""
    (tmp_path / "etc").mkdir(exist_ok=True)
    (tmp_path / "etc/subuid").write_text(subuid)
    (tmp_path / "etc/subgid").write_text(subgid)
    script = tmp_path / "subid.sh"
    script.write_text("set -euo pipefail\n" + _block("next_subid_start() {", "\n# Prints the vendor") + "\nnext_subid_start\n")
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=30,
                       env={"PATH": "/usr/bin:/bin", "SETUP_OPERATOR_TEST_ROOT": str(tmp_path)})
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_subid_range_starts_above_an_existing_owner_range(tmp_path):
    assert next_subid_start(tmp_path, "someone:100000:65536\n", "someone:100000:65536\n") == "165536"


def test_subid_range_is_never_inside_a_gap_and_considers_both_files(tmp_path):
    uid = "a:100000:65536\nb:300000:65536\n"
    assert next_subid_start(tmp_path, uid, "a:100000:65536\n") == "365536"
    assert next_subid_start(tmp_path, "a:100000:65536\n", uid) == "365536"


def test_subid_range_with_no_files_starts_at_100000(tmp_path):
    assert next_subid_start(tmp_path) == "100000"


def test_podman_step_makes_the_containers_user_with_its_own_range_and_linger():
    text = SCRIPT.read_text()
    assert "CT_USER=harness-containers" in text
    assert "CT_HOME=/var/lib/harness-containers" in text
    # its own subuid/subgid range (never the operator's), lingering, home 700
    for needle in ('usermod --add-subuids "$SUB_START-$SUB_END" "$CT_USER"',
                   'usermod --add-subgids "$SUB_START-$SUB_END" "$CT_USER"',
                   'loginctl enable-linger "$CT_USER"',
                   'install -d -o "$CT_USER" -g "$CT_USER" -m 700 "$CT_HOME"'):
        assert needle in text


def test_podman_step_adds_a_range_only_when_the_containers_user_has_none():
    text = _block("# 3d.", "# 3c.")
    assert 'grep -q "^$CT_USER:" /etc/subuid' in text and 'grep -q "^$CT_USER:" /etc/subgid' in text
    assert "$OP_USER" not in text
    assert "100000-165535" not in text


OP_CHECK = r'''  if sudo -l -U "$OP_USER" 2>/dev/null | grep -E "\\(([^):]*,)? *($CT_USER|ALL) *(,[^):]*)?( *:[^)]*)?\\)" >/dev/null; then'''
OWNER_CHECK = r'''  if ! sudo -l -U "$OWNER" 2>/dev/null | grep -E "\\($CT_USER( *:[^)]*)?\\).*$PODMAN_WRAPPER" >/dev/null; then'''


def test_the_installed_sudo_rules_are_read_back_after_they_are_moved_into_place():
    text = SCRIPT.read_text()
    moved = text.index('mv "$TMP" "$SUDOERS"')
    for line in (OP_CHECK, OWNER_CHECK):
        assert text.count(line) == 1, line
        assert text.index(line) > moved, line
    assert "sudo -n -u \"$CT_USER\" true" not in text


def run_readback(tmp_path, operator_listing: str, owner_listing: str):
    """The read-back snippet of the script against a stub `sudo -l -U <user>` printing the given listings."""
    stub = tmp_path / "bin"
    stub.mkdir(exist_ok=True)
    (stub / "sudo").write_text('#!/bin/bash\nif [ "$3" = opuser ]; then cat "$OPL"; else cat "$OWL"; fi\n')
    (stub / "sudo").chmod(0o755)
    (tmp_path / "op.txt").write_text(operator_listing)
    (tmp_path / "ow.txt").write_text(owner_listing)
    snippet = _block("# The installed rules, read back", "# 10.")
    script = tmp_path / "rb.sh"
    script.write_text('set -euo pipefail\nwith_podman() { return 0; }\nOP_USER=opuser OWNER=someone CT_USER=harness-containers\n'
                      'PODMAN_WRAPPER=/usr/local/libexec/teamai-podman\n' + snippet)
    return subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=30,
                          env={"PATH": f"{stub}:/usr/bin:/bin", "OPL": str(tmp_path / "op.txt"), "OWL": str(tmp_path / "ow.txt")})


WRAPPER_RULE = "    (harness-containers) NOPASSWD: /usr/local/libexec/teamai-podman\n"
OP_FINE = "    (harness-operator) NOPASSWD: /usr/bin/kill\n"


def test_readback_passes_when_only_the_owner_can_reach_the_containers_user(tmp_path):
    r = run_readback(tmp_path, OP_FINE, WRAPPER_RULE)
    assert r.returncode == 0, r.stderr
    for rule in ("    (root) /usr/bin/true\n", "    (harness-operator, root : harness-operator) NOPASSWD: /usr/bin/kill\n",
                 "    (harness-containers-x) /usr/bin/true\n", "    (ALLOWED) /usr/bin/true\n"):
        r = run_readback(tmp_path, OP_FINE + rule, WRAPPER_RULE)
        assert r.returncode == 0, (rule, r.stderr)


def test_readback_fails_on_any_operator_rule_that_runs_as_the_containers_user(tmp_path):
    for rule in ("    (harness-containers) ALL\n", "    (harness-containers : harness-containers) NOPASSWD: ALL\n", WRAPPER_RULE,
                 "    (ALL) ALL\n", "    (ALL : ALL) ALL\n", "    (root, harness-containers) ALL\n", "    (harness-containers, root : ALL) ALL\n"):
        r = run_readback(tmp_path, OP_FINE + rule, WRAPPER_RULE)
        assert r.returncode != 0 and "opuser has a sudo rule" in r.stderr, rule


def test_readback_fails_when_the_owner_lacks_the_wrapper_rule_as_the_containers_user(tmp_path):
    for listing in ("", "    (harness-operator) NOPASSWD: /usr/local/libexec/teamai-podman\n",
                    "    (harness-containers) NOPASSWD: /usr/bin/true\n"):
        r = run_readback(tmp_path, OP_FINE, listing)
        assert r.returncode != 0 and "someone has no sudo rule" in r.stderr, listing


def test_readback_catches_an_operator_rule_early_in_a_long_listing(tmp_path):
    # grep -q would exit at the first match; the listing's writer then dies of SIGPIPE and, under pipefail,
    # the pipeline fails, so the check would pass. Reading the whole listing keeps it failing.
    filler = "    (harness-operator) NOPASSWD: /usr/bin/kill\n" * 50000
    r = run_readback(tmp_path, "    (harness-containers) ALL\n" + filler, WRAPPER_RULE)
    assert r.returncode != 0 and "opuser has a sudo rule" in r.stderr, r.stderr
    r = run_readback(tmp_path, OP_FINE, WRAPPER_RULE + filler)
    assert r.returncode == 0, r.stderr


def test_no_pipeline_in_the_script_ends_in_grep_q():
    assert not [line for line in SCRIPT.read_text().splitlines() if "|" in line and "grep -q" in line]


def test_the_podman_step_prints_how_to_remove_containers_left_under_the_operator():
    text = SCRIPT.read_text()
    hint = 'sudo -u $OP_USER podman rm -f --filter label=teamai.install'
    done = text.index("# 10. What is left for the owner.")
    assert hint in text[done:] and 'if [ "$WITH_PODMAN" -eq 1 ]' in text[done:text.index("cat <<DONE")]


def test_the_operators_home_is_closed_to_the_owner_unless_the_flag_is_given():
    text = SCRIPT.read_text()
    assert "OWNER_READS_HOME=0" in text and "--owner-reads-home) OWNER_READS_HOME=1" in text
    assert 'OP_HOME_MODE=700\nif [ "$OWNER_READS_HOME" -eq 1 ]; then OP_HOME_MODE=750; fi' in text
    assert 'chmod "$OP_HOME_MODE" "$OP_HOME"' in text  # a run without the flag closes it again
    # the Operator's Claude login stays closed either way
    assert 'chmod g-rwx "$OP_HOME/.claude/.credentials.json"' in text
    # the closed-home check still runs when the flag is absent
    assert 'must_say no "$OWNER" -x "$OP_HOME"' in _block('if [ "$OWNER_READS_HOME" -eq 1 ]; then\n  if !', "# 9.").split("else")[1]


def test_the_flag_is_accepted_and_changes_no_sudo_rule():
    assert print_sudoers("--owner-reads-home") == print_sudoers()


def test_codex_only_rule_has_no_claude(tmp_path):
    out = print_sudoers("--no-claude", "--codex", str(fake_codex_npm(tmp_path)), root=tmp_path / "root")
    first = out.splitlines()[0]
    assert ".local/bin/claude" not in first
    assert first.endswith("NOPASSWD: /usr/bin/kill, /var/lib/harness-operator/.local/bin/codex")


def test_no_claude_and_no_codex_is_refused(tmp_path):
    r = subprocess.run(["bash", str(SCRIPT), "--print-sudoers", "--no-claude"], capture_output=True, text=True,
                       timeout=30, env={"PATH": "/usr/bin:/bin", "SETUP_OPERATOR_TEST_ROOT": str(tmp_path)})
    assert r.returncode == 2 and "--codex" in r.stderr


def installed_copy(root: Path, name: str) -> None:
    copy = root / "var/lib/harness-operator/.local/bin" / name
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_text("")


def test_no_claude_keeps_the_rule_of_an_earlier_copy(tmp_path):
    installed_copy(tmp_path, "claude")
    out = print_sudoers("--no-claude", root=tmp_path)
    assert out.splitlines()[0].endswith("NOPASSWD: /var/lib/harness-operator/.local/bin/claude, /usr/bin/kill")


def run_tool_check(tmp_path: Path, *, owner_has_claude: bool = False, copies: tuple[str, ...] = (),
                   no_claude: int = 0, codex_src: str = "") -> subprocess.CompletedProcess:
    """Step 1b alone: which tools this run has, decided before anything is changed."""
    owner_home = tmp_path / "owner"
    (owner_home / ".local/bin").mkdir(parents=True, exist_ok=True)
    if owner_has_claude:
        (owner_home / ".local/bin/claude").write_text("")
        (owner_home / ".local/bin/claude").chmod(0o755)
    for name in copies:
        installed_copy(tmp_path / "root", name)
    script = tmp_path / "step1b.sh"
    script.write_text("set -euo pipefail\n" + _block("has_claude_copy() {", "\n# Podman's rule")
                      + "\n" + _block("# 1b.", "# 2.") + 'echo "NO_CLAUDE=$NO_CLAUDE"\n')
    return subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=30,
                          env={"PATH": "/usr/bin:/bin", "SETUP_OPERATOR_TEST_ROOT": str(tmp_path / "root"),
                               "OP_HOME": "/var/lib/harness-operator", "OWNER_HOME": str(owner_home),
                               "NO_CLAUDE": str(no_claude), "CODEX_SRC": codex_src})


def test_an_owner_with_claude_code_gets_it_copied_as_before(tmp_path):
    r = run_tool_check(tmp_path, owner_has_claude=True)
    assert r.returncode == 0 and r.stdout == "NO_CLAUDE=0\n" and r.stderr == ""


@pytest.mark.parametrize("have", [{"codex_src": "/x/codex"}, {"copies": ("codex",)}, {"copies": ("claude",)}])
def test_without_claude_code_the_run_goes_on_and_says_so_in_one_line(tmp_path, have):
    r = run_tool_check(tmp_path, **have)
    assert r.returncode == 0, r.stderr
    note, state = r.stdout.splitlines()
    assert "no Claude Code at" in note and state == "NO_CLAUDE=1"


def test_without_either_tool_the_run_is_refused(tmp_path):
    r = run_tool_check(tmp_path)
    assert r.returncode == 1 and "no Claude Code at" in r.stderr and "--codex" in r.stderr
    r = run_tool_check(tmp_path, owner_has_claude=True, no_claude=1)
    assert r.returncode == 2 and "--codex" in r.stderr


def test_the_tools_are_checked_before_anything_is_changed():
    text = SCRIPT.read_text()
    assert text.index("# 1b.") < text.index('useradd --system --home-dir "$OP_HOME"')


def test_root_changes_nothing_inside_the_operators_home_itself(tmp_path):
    """Steps 2 to 3b with a link of the Operator in every place that they touch. Behind the stand-in for
    sudo everything is refused, as it is to the Operator's user; what root does itself would go through."""
    home, target, shims = tmp_path / "home", tmp_path / "of-the-person", tmp_path / "shims"
    for folder in (home / ".claude/projects", home / ".codex", home / ".local/share", target / "bin", shims,
                   tmp_path / "owner/.local/bin"):
        folder.mkdir(parents=True)
    for name in ("file", "bin/tool"):
        (target / name).write_text("secret")
        (target / name).chmod(0o640)
    for link in (".claude/.credentials.json", ".codex/auth.json"):
        (home / link).symlink_to(target / "file")
    (home / ".local/bin").symlink_to(target / "bin")
    program = tmp_path / "owner/.local/bin/claude"
    program.write_text("claude")
    program.chmod(0o755)
    (shims / "sudo").write_text('#!/bin/bash\necho "$*" >>"$LOG"\n')
    (shims / "install").write_text('#!/bin/bash\n[ "${!#}" = "$OP_HOME" ] || { echo "install $*" >&2; exit 9; }\n')
    (shims / "id").write_text("#!/bin/bash\n")
    for shim in shims.iterdir():
        shim.chmod(0o755)
    before = {p: (p.stat().st_mode, p.read_text() if p.is_file() else "") for p in target.rglob("*")}
    script = tmp_path / "steps.sh"
    script.write_text("set -euo pipefail\n" + HELPERS + _block("# 2. The system user", "# 3d."))
    run = subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=30, env={
        "PATH": f"{shims}:/usr/bin:/bin", "OP_HOME": str(home), "OP_USER": "harness-operator", "NO_CLAUDE": "0",
        "OWNER_HOME": str(tmp_path / "owner"), "OWNER_READS_HOME": "1", "OPENCODE_SRC": str(program),
        "LOG": str(tmp_path / "log")})
    assert run.returncode == 0, run.stderr
    assert {p: (p.stat().st_mode, p.read_text() if p.is_file() else "") for p in target.rglob("*")} == before
    asked = (tmp_path / "log").read_text().splitlines()
    assert len(asked) >= 7 and all(line.startswith("-u harness-operator -H ") for line in asked)


def run_helper(tmp_path: Path, command: str, start: Path) -> subprocess.CompletedProcess:
    """One of the script's helpers with a stand-in for sudo, started in that folder."""
    script = tmp_path / "helper.sh"
    script.write_text(f'set -euo pipefail\n{HELPERS}sudo() {{ shift 3; "$@"; }}\n{command}\n')
    return subprocess.run(["bash", str(script)], capture_output=True, text=True, cwd=start,
                          env={"PATH": "/usr/bin:/bin", "OP_USER": "x"})


@pytest.mark.parametrize("home", ["open", "closed"])
def test_a_program_of_the_operator_is_not_started_in_the_persons_folder(tmp_path, home):
    """It would be let into a folder that is behind a closed one, where files can be open to all."""
    start = tmp_path / "home/project"
    start.mkdir(parents=True)
    (start / "note").write_text("note")
    close = f'chmod 000 "{start.parent}"; ' if home == "closed" else ""
    run = run_helper(tmp_path, f'{close}as_operator sh -c \'pwd -P; ls note\' || true; echo "root is in $PWD"', start)
    start.parent.chmod(0o700)
    assert run.stdout == f"/\nroot is in {start}\n", run.stderr


def test_no_step_starts_the_operators_programs_in_the_persons_folder(tmp_path, mcp_venv):
    run, calls, _ = run_venv_step(tmp_path)
    assert run.returncode == 0, run.stderr
    folders = (tmp_path / "calls.log.folders").read_text().splitlines()
    assert len(folders) == len(calls) and set(folders) == {"/"}
    # The others are sudo's own text and what runs as the person.
    left = [line for line in SCRIPT.read_text().splitlines() if 'sudo -u "$OP_USER"' in line and "as_operator()" not in line]
    assert left == []


def test_a_program_is_found_by_its_name_in_the_folder_of_the_start(tmp_path):
    """`--opencode ./opencode`: root opens it, before the Operator's side leaves that folder."""
    (tmp_path / "new").write_text("new")
    run = run_helper(tmp_path, f"copy_for_operator ./new {tmp_path}/there", tmp_path)
    assert run.returncode == 0 and (tmp_path / "there").read_text() == "new", run.stderr


@pytest.mark.parametrize("there", ["a link", "a folder"])
def test_a_program_for_the_operator_is_never_put_in_a_folder_at_its_name(tmp_path, there):
    (tmp_path / "new").write_text("new")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    if there == "a link":
        (tmp_path / "there").symlink_to(elsewhere)
    else:
        (tmp_path / "there").mkdir()
    run = run_helper(tmp_path, f"copy_for_operator {tmp_path}/new {tmp_path}/there", tmp_path)
    assert list(elsewhere.iterdir()) == []
    if there == "a link":
        assert run.returncode == 0 and not (tmp_path / "there").is_symlink() and (tmp_path / "there").read_text() == "new"
    else:
        assert run.returncode != 0 and list((tmp_path / "there").iterdir()) == []


def test_a_program_for_the_operator_takes_the_place_of_the_old_one_whole(tmp_path):
    (tmp_path / "new").write_text("new")
    (tmp_path / "there").write_text("old")
    (tmp_path / "there.new").symlink_to(tmp_path / "new")
    script = tmp_path / "copy.sh"
    script.write_text(f'set -euo pipefail\n{HELPERS}sudo() {{ shift 3; "$@"; }}\n'
                      f'copy_for_operator {tmp_path}/new {tmp_path}/there\n')
    run = subprocess.run(["bash", str(script)], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "OP_USER": "x"})
    assert run.returncode == 0, run.stderr
    assert (tmp_path / "there").read_text() == (tmp_path / "new").read_text() == "new"
    assert (tmp_path / "there").stat().st_mode & 0o777 == 0o755 and not (tmp_path / "there.new").exists()


@pytest.mark.parametrize("no_claude", [0, 1])
def test_claude_code_is_copied_only_when_wanted(tmp_path, no_claude):
    # Step 3 with `install`, `ln` and `chown` replaced by functions that only log.
    (tmp_path / "claude").write_text("")
    (tmp_path / "claude").chmod(0o755)
    script = tmp_path / "step3.sh"
    script.write_text('set -euo pipefail\n' + HELPERS + 'sudo() { echo "sudo $*"; }\n'
                      + _block("# 3. A copy", "# 3b."))
    (tmp_path / ".local/bin").mkdir(parents=True)
    (tmp_path / ".local/bin/claude").symlink_to(tmp_path / "claude")
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=30,
                       env={"PATH": "/usr/bin:/bin", "OP_HOME": "/op", "OP_USER": "harness-operator",
                            "OWNER_HOME": str(tmp_path), "NO_CLAUDE": str(no_claude)})
    assert r.returncode == 0, r.stderr
    assert "/op/.local/bin" in r.stdout  # OpenCode and Codex are copied there too
    assert ("claude" in r.stdout) is (no_claude == 0)


def run_closing_text(tmp_path: Path, claude: bool, codex: bool, from_installer: int = 0) -> str:
    script = tmp_path / "step10.sh"
    script.write_text(f"set -euo pipefail\nwith_claude() {{ {str(claude).lower()}; }}\n"
                      f"with_codex() {{ {str(codex).lower()}; }}\n" + SCRIPT.read_text()[SCRIPT.read_text().index("# 10."):])
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=30,
                       env={"PATH": "/usr/bin:/bin", "WITH_PODMAN": "0", "FROM_INSTALLER": str(from_installer), "REPO": "/repo", "OP_USER": "op",
                            "OP_HOME": "/op", "OP_FILES": "/files", "REPOS": "/repos", "OWNER": "someone"})
    assert r.returncode == 0, r.stderr
    return r.stdout


@pytest.mark.parametrize("claude,codex", [(True, True), (True, False), (False, True)])
def test_the_closing_text_has_sign_in_lines_only_for_what_is_installed(tmp_path, claude, codex):
    out = run_closing_text(tmp_path, claude, codex)
    assert ("sudo -iu op /op/.local/bin/claude\nthen /login\n\n" in out) is claude
    assert ("sudo -iu op /op/.local/bin/codex login --device-auth\n\n" in out) is codex
    assert "HARNESS_OPERATOR_REPOS=/repos\n\n" in out and "\n\nThen restart the backend.\n" in out
    assert "--codex" not in out


def test_the_installer_does_the_last_steps_itself_so_they_are_not_shown(tmp_path):
    assert run_closing_text(tmp_path, True, True, from_installer=1) == ""
    assert print_sudoers("--from-installer") == print_sudoers()


def test_codex_login_stays_closed_when_the_home_is_open():
    step2 = _block("# 2.", "# 3. A copy")
    for login in ("$OP_HOME/.claude/.credentials.json", "$OP_HOME/.codex/auth.json"):
        assert f'chmod g-rwx "{login}"' in step2
    checks = _block("# 8.", "# 9.")
    assert 'for LOGIN in "$OP_HOME/.claude/.credentials.json" "$OP_HOME/.codex/auth.json"; do' in checks
    assert 'must_say no "$OWNER" -r "$LOGIN"' in checks


# --- step 4: the Python environment of the harness MCP server ---

SYSTEM_PYTHON = "/usr/bin/python3"


def run_venv_step(tmp_path: Path) -> tuple[subprocess.CompletedProcess, list[str], Path]:
    """Step 4 alone, not as root, started in a folder that holds a module of somebody else. What runs behind
    the stand-in for sudo is logged. pip installs nothing: that needs the network."""
    shims, home, log, started_in = (tmp_path / name for name in ("shims", "home", "calls.log", "started-in"))
    for folder in (shims, home, started_in):
        folder.mkdir(exist_ok=True)
    for name in ("ensurepip", "sys", "venv"):
        (started_in / f"{name}.py").write_text(f"open({str(tmp_path / 'planted')!r}, 'w')\n")
    (shims / "sudo").write_text("""#!/bin/bash
[ "$1 $2 $3" = "-u harness-operator -H" ] || { echo "unexpected: sudo $*" >&2; exit 9; }
shift 3
echo "$*" >>"$LOG"
pwd -P >>"$LOG.folders"
case "$*" in *" install "*) exit 0 ;; esac
exec "$@"
""")
    (shims / "sudo").chmod(0o755)
    script = tmp_path / "step4.sh"
    script.write_text("set -euo pipefail\n" + HELPERS + _block("# 4. ", "# 5. "))
    run = subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=120, cwd=started_in, env={
        "PATH": f"{shims}:/usr/bin:/bin", "LOG": str(log), "OP_HOME": str(home), "OP_USER": "harness-operator"})
    return run, log.read_text().splitlines() if log.exists() else [], home / "mcp-venv"


def imports_pip(env: Path) -> bool:
    return subprocess.run([env / "bin/python", "-I", "-c", "import pip"], capture_output=True).returncode == 0


@pytest.fixture
def mcp_venv(tmp_path):
    if subprocess.run([SYSTEM_PYTHON, "-I", "-c", "import ensurepip"], capture_output=True).returncode:
        pytest.skip("this computer's Python makes no environments")
    env = tmp_path / "home/mcp-venv"
    subprocess.run([SYSTEM_PYTHON, "-I", "-m", "venv", env], check=True, capture_output=True)
    return env


def test_an_environment_of_the_python_before_a_system_upgrade_is_made_again(tmp_path, mcp_venv):
    """What the upgrade leaves: every file is there, and the new Python does not look where the libraries are."""
    [libraries] = (mcp_venv / "lib").glob("python3*")
    libraries.rename(libraries.with_name("python3.0"))
    assert os.access(mcp_venv / "bin/pip", os.X_OK) and not imports_pip(mcp_venv)
    run, calls, env = run_venv_step(tmp_path)
    assert run.returncode == 0, run.stderr
    assert imports_pip(env) and not (env / "lib/python3.0").exists()
    assert calls[-1].startswith(f"{env}/bin/pip install ")  # after it, so that its packages are there
    assert "httpx==" in calls[-1] and "websockets==" in calls[-1]


def test_an_environment_that_works_is_kept(tmp_path, mcp_venv):
    (mcp_venv / "mine").touch()
    run, calls, env = run_venv_step(tmp_path)
    assert run.returncode == 0, run.stderr
    assert (env / "mine").exists() and not any(" -m venv " in call for call in calls)


@pytest.mark.parametrize("left", ["nothing", "without pip"])
def test_an_environment_that_is_missing_or_half_made_is_made(tmp_path, mcp_venv, left):
    shutil.rmtree(mcp_venv if left == "nothing" else next(mcp_venv.glob("lib/python3*/site-packages/pip")))
    run, _, env = run_venv_step(tmp_path)
    assert run.returncode == 0 and imports_pip(env), run.stderr


def test_root_runs_no_python_of_the_folder_that_it_was_started_in(tmp_path, mcp_venv):
    run, _, _ = run_venv_step(tmp_path)
    assert run.returncode == 0, run.stderr
    assert not (tmp_path / "planted").exists()


def test_every_python_that_root_starts_is_isolated():
    lines = [line.strip() for line in SCRIPT.read_text().splitlines() if not line.lstrip().startswith("#")]
    started = [line for line in lines if "/usr/bin/python3" in line and "as_operator" not in line]
    assert len(started) == 3 and all("/usr/bin/python3 -I " in line for line in started), started


def test_root_only_tries_the_environment_as_the_operator():
    """The Operator owns it, so what root ran or opened there would be the Operator's."""
    for line in _block("# 4. ", "# 5. ").splitlines():
        if "mcp-venv" in line and not line.startswith("#"):
            assert "as_operator " in line, line


# --- step 7: the settings file ---

def run_env_step(repo: Path, tmp_path: Path, *, owner_can: bool = True) -> subprocess.CompletedProcess:
    """The parts of steps 7 and 8 about .env, not as root. The stand-in for sudo runs what is for the owner as this
    user. For the Operator it runs the script's own shell text, with a `test` that answers from the mode for others."""
    shims, script = tmp_path / "shims", tmp_path / "env.sh"
    shims.mkdir(exist_ok=True)
    (shims / "sudo").write_text(f"""#!/bin/bash
echo "$*" >>"$LOG"
who=$2; shift 2
case "$who" in
  someone) {'exec "$@"' if owner_can else 'exit 1'} ;;
  op) [ "$1 $2 $3 $5 $6" = "-H sh -c sh -r" ] || exit 9
      sh -c 'test() {{ [ -e "$2" ] && [ $(( 0$(stat -Lc %a "$2") & 4 )) -ne 0 ]; }}; '"$4" sh "$6" "$7" ;;
  *) exit 9 ;;
esac
""")
    (shims / "sudo").chmod(0o755)
    script.write_text("set -euo pipefail\numask 022\n" + HELPERS + _block("# 7b. ", "# 8. ") + _block("# 8b. ", "# 8c. "))
    return subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=30, env={
        "PATH": f"{shims}:/usr/bin:/bin", "LOG": str(tmp_path / "sudo.log"), "REPO": str(repo), "OWNER": "someone", "OP_USER": "op"})


@pytest.fixture
def clone(tmp_path):
    (tmp_path / "clone").mkdir()
    return tmp_path / "clone"


def test_a_missing_settings_file_is_made_empty_and_closed_by_the_owner(clone, tmp_path):
    r = run_env_step(clone, tmp_path)
    assert r.returncode == 0, r.stderr
    env = clone / ".env"
    assert env.read_text() == "" and env.stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "sudo.log").read_text().startswith("-u someone sh -c ")  # not root: a link leads it nowhere new
    example = clone / ".env.example"
    example.write_text("A=1\n")
    example.chmod(0o644)
    subprocess.run(["cp", str(example), str(env)], check=True)  # as the README says, also after the setup
    assert env.read_text() == "A=1\n" and env.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("mode, after", [(0o644, 0o640), (0o600, 0o600), (0o640, 0o640)])
def test_a_settings_file_that_is_there_is_closed_and_kept(clone, tmp_path, mode, after):
    (clone / ".env").write_text("KEY=1\n")
    (clone / ".env").chmod(mode)
    assert run_env_step(clone, tmp_path).returncode == 0
    assert (clone / ".env").read_text() == "KEY=1\n" and (clone / ".env").stat().st_mode & 0o777 == after


def test_a_settings_file_that_is_a_link_is_not_written_through(clone, tmp_path):
    (tmp_path / "elsewhere").write_text("KEY=1\n")
    (tmp_path / "elsewhere").chmod(0o644)
    (clone / ".env").symlink_to(tmp_path / "elsewhere")
    assert run_env_step(clone, tmp_path).returncode == 0
    assert (clone / ".env").is_symlink() and (tmp_path / "elsewhere").read_text() == "KEY=1\n"
    assert (tmp_path / "elsewhere").stat().st_mode & 0o007 == 0
    (tmp_path / "elsewhere").unlink()
    r = run_env_step(clone, tmp_path)
    assert r.returncode != 0 and "leads to nothing" in r.stderr and not (tmp_path / "elsewhere").exists()


def test_a_link_that_appears_while_the_settings_file_is_made_is_not_followed(clone, tmp_path):
    """The shell of the owner makes the file only when there is nothing of that name, in one step."""
    (tmp_path / "victim").write_text("keep")
    make = re.search(r"sh -c '([^']*)'", _block("# 7b. ", "# 8. "))[1]
    make = make.replace("set -C", f"ln -s {tmp_path / 'victim'} \"$1\"; set -C")  # just before it writes
    r = subprocess.run(["sh", "-c", make, "sh", str(clone / ".env")], capture_output=True, text=True)
    assert r.returncode != 0 and (tmp_path / "victim").read_text() == "keep"


def test_the_setup_stops_when_the_settings_file_cannot_be_made_or_stays_open(clone, tmp_path):
    r = run_env_step(clone, tmp_path, owner_can=False)
    assert r.returncode != 0 and "cannot make" in r.stderr and not (clone / ".env").exists()
    check = _block("# 8b. ", "# 8c. ")
    assert 'must_say no "$OP_USER" -r "$REPO/.env"' in check and "[ -e" not in check  # always looked at


# --- step 8: what the Operator and the owner can reach ---

NO_ANSWER = {"sudo refuses": "exit 1", "killed": "kill -9 $$", "no shell or test there": "exit 127",
             "nothing said": "exit 0", "something else said": "echo maybe", "no, then killed": "echo no; kill -9 $$",
             "yes, then a failure": "echo yes; exit 1"}
MCP, WORKFLOWS, ENV = "repo/backend/app/operator/mcp_server.py", "repo/workflows", "repo/.env"
TOKEN, TICKETS = "owner/.config/harness/owner_token", "owner/.local/share/harness/tickets"
LOGINS = ("op/.claude/.credentials.json", "op/.codex/auth.json")
CHECKS = [("op", MCP, 0), ("op", WORKFLOWS, 0), ("op", ENV, 0), ("op", TOKEN, 0), ("op", TICKETS, 0),
          ("someone", "op", 0), *(("someone", login, 1) for login in LOGINS)]


def run_checks(tmp_path: Path, *, opened: int = 0, who: str = "", path: str = "", instead: str = "",
               **env: str) -> subprocess.CompletedProcess:
    """The whole of step 8, not as root. The stand-in for sudo gives the good answer for every path, by running the
    script's own shell text on a file that can or cannot be read. For one user and path it does `instead`."""
    for folder in ("repo/backend/app/operator", "repo/workflows", TICKETS, "op/repos", "shims", "owner/.config/harness"):
        (tmp_path / folder).mkdir(parents=True, exist_ok=True)
    for file in (MCP, ENV, TOKEN):
        (tmp_path / file).write_text("x")
    script, sudo = tmp_path / "checks.sh", tmp_path / "shims/sudo"
    sudo.write_text(f"""#!/bin/bash
who=$2; path="${{!#}}"
echo "$who $path $PWD" >>"{tmp_path}/asked"
if [ "$who $path" = "{who} {tmp_path / path}" ]; then {instead or ':'}; fi
case "$who $path" in
  "op {tmp_path / MCP}"|"someone {tmp_path}/op/repos") exit_as=0 ;;
  "someone {tmp_path}/op") exit_as={0 if opened else 1} ;;
  *) exit_as=1 ;;
esac
while [ "$1" != sh ] && [ "$1" != test ]; do shift; done
[ "$1" = sh ] || exit "$exit_as"
exec sh -c "test() {{ return $exit_as; }}; $3" "${{@:4}}"
""")
    sudo.chmod(0o755)
    script.write_text("set -euo pipefail\n" + HELPERS + _block("# 8. ", "# 9. ") + "\necho PASSED\n")
    return subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=30, cwd=tmp_path, env={
        "PATH": f"{tmp_path}/shims:/usr/bin:/bin", "REPO": str(tmp_path / "repo"), "OWNER": "someone", "OP_USER": "op",
        "OWNER_HOME": str(tmp_path / "owner"), "OP_HOME": str(tmp_path / "op"), "REPOS": str(tmp_path / "op/repos"),
        "OWNER_READS_HOME": str(opened), **env})


@pytest.mark.parametrize("opened", [0, 1])
def test_the_checks_pass_with_the_right_answers(tmp_path, opened):
    r = run_checks(tmp_path, opened=opened)
    assert r.returncode == 0 and "PASSED" in r.stdout and "note:" not in r.stdout, r.stderr
    asked = (tmp_path / "asked").read_text().splitlines()
    for who, path, only_opened in CHECKS:
        if opened >= only_opened:
            assert any(line.startswith(f"{who} {tmp_path / path} ") for line in asked), path
    assert {line.split()[2] for line in asked if line.startswith("op ")} == {"/"}


@pytest.mark.parametrize("how", NO_ANSWER)
@pytest.mark.parametrize("who, path, opened", CHECKS)
def test_a_check_that_gives_no_answer_stops_the_setup(tmp_path, who, path, opened, how):
    r = run_checks(tmp_path, opened=opened, who=who, path=path, instead=f"{{ {NO_ANSWER[how]}; exit 0; }}")
    assert r.returncode == 1 and "PASSED" not in r.stdout
    assert "Could not find out" in r.stderr and str(tmp_path / path) in r.stderr


@pytest.mark.parametrize("who, path, opened", CHECKS)
def test_the_wrong_answer_stops_the_setup(tmp_path, who, path, opened):
    wrong = "no" if path == MCP else "yes"
    r = run_checks(tmp_path, opened=opened, who=who, path=path, instead=f"{{ echo {wrong}; exit 0; }}")
    assert r.returncode == 1 and "PASSED" not in r.stdout
    assert str(tmp_path / path) in r.stderr and "Could not find out" not in r.stderr


def test_the_other_users_shell_answers_by_what_it_can_read(tmp_path):
    """The real text with the real test. A test that fails itself says nothing."""
    (tmp_path / "open").write_text("x")
    text = re.search(r"sh -c '([^']*)'", _block("must_say() {", "\n}"))[1]
    for how, path, said in (("-r", "open", "yes"), ("-r", "missing", "no"), ("-x", "open", "no"), ("-?", "open", "")):
        r = subprocess.run(["sh", "-c", text, "sh", how, str(tmp_path / path)], capture_output=True, text=True)
        assert r.stdout.strip() == said, (how, path)


def test_a_tickets_folder_given_from_the_folder_of_the_start_is_the_one_that_is_checked(tmp_path):
    (tmp_path / "mine").mkdir()
    r = run_checks(tmp_path, who="op", path="mine", instead="{ echo yes; exit 0; }", HARNESS_TICKETS_DIR="mine")
    assert r.returncode == 1 and f"op can read {tmp_path}/mine" in r.stderr
