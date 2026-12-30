"""Text of a run reaches it as it is: systemd puts values of its own for `$NAME` and `${NAME}` in a unit's command."""
import json
import secrets
import subprocess
import sys

import pytest
from test_real_sandbox import make_sandbox  # noqa: F401

import app.sandbox
from app.library.envs import LibraryEnvs
from app.sandbox import Limits, Mount
from app.sandbox.command import as_it_is

pytestmark = pytest.mark.skipif(sys.platform == "darwin",
                                reason="systemd's part: the text of a run on a Mac is tried in test_mac_sandbox.py")

PY = sys.executable
TEXTS = ["$HOME", "${HOME}", "a $HOME b", "x${HOME}y", "$$", "$", "a$", "$$HOME", "$NO_SUCH_NAME", "x${NO_SUCH_NAME}y",
         "%h", "%%", "\\", "b\\n\\x41\\", "\"q' `id` $(id)", "two\nlines", " ", "", "é"]
SHOW = """
import json, os, sys
print(json.dumps([sys.argv[1:], {k: v for k, v in os.environ.items() if k.startswith("T_")},
                  {p: os.listdir(p) for p in json.loads(os.environ["FOLDERS"])}]))
"""


@pytest.mark.real_sandbox
@pytest.mark.parametrize("network", [False, True])
async def test_text_arrives_as_it_is(make_sandbox, tmp_path, network):  # noqa: F811
    sb = await make_sandbox()
    if network and not sb.network:
        pytest.skip(sb.network_reason)
    folders = [tmp_path / name for name in ("$HOME", "d${HOME}", "d$$", "d%h", "d\\x41", "d\"q'", "d\nl")]
    for n, folder in enumerate(folders):
        folder.mkdir()
        (folder / f"file {n}").touch()
    env = {f"T_{n}": text for n, text in enumerate(TEXTS)} | {"T_$HOME": "k", "T_${HOME}": "b"}
    spawned = await sb.spawn([PY, "-I", "-c", SHOW, *TEXTS], python=PY, limits=Limits(), network=network,
                             mounts=[Mount(f, str(f)) for f in folders], timeout_s=60,
                             env={**env, "FOLDERS": json.dumps([str(f) for f in folders])})
    out, err = await spawned.proc.communicate()
    assert spawned.proc.returncode == 0, err.decode()
    args, got_env, listed = json.loads(out)
    assert args == TEXTS
    assert got_env == env
    assert listed == {str(f): [f"file {n}"] for n, f in enumerate(folders)}


@pytest.mark.real_sandbox
async def test_a_package_install_gets_its_words_as_they_are(make_sandbox, tmp_path):  # noqa: F811
    previous = app.sandbox.get_sandbox()
    app.sandbox.set_sandbox(await make_sandbox())
    root = tmp_path / "data ${HOME}"
    show = "import json, sys; open(sys.argv[1] + '/made', 'w').close(); print(json.dumps(sys.argv[1:]))"
    words = [str(root / "env"), *TEXTS]
    try:
        code, out = await LibraryEnvs(root)._step([PY, "-I", "-c", show, *words], root / "env", [])
    finally:
        app.sandbox.set_sandbox(previous)
    assert code == 0, out
    assert json.loads(out) == words and (root / "env/made").exists()


@pytest.mark.real_sandbox
async def test_the_program_of_a_unit_may_have_any_name(make_sandbox, tmp_path):  # noqa: F811
    sb = await make_sandbox()
    for name in ("$HOME", "d${HOME}", "d$$", "a=b", "d%h"):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "sh").symlink_to("/bin/sh")
        words = [str(folder / "sh"), "-c", 'printf "%s|" "$0" "$@"', "$HOME", "x${HOME}"]
        for given, name_seen in ((words, "$HOME"), ([*words[:2], 'echo "$0|$@|"', *words[3:]], "$HOME")):
            p = subprocess.run(["systemd-run", "--user", "--pipe", "--wait", "--quiet", "--collect", f"--slice={sb.slice}",
                                f"--unit={sb.prefix}{secrets.token_hex(4)}", "--", *as_it_is(given)],
                               capture_output=True, text=True, timeout=30)
            assert (p.returncode, p.stdout.strip()) == (0, f"{name_seen}|x${{HOME}}|"), (name, p.stderr)
