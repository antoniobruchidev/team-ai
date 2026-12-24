#!/usr/bin/env python3
"""Review only, on a throwaway Mac in CI: what test-installer.py does not try. FOUND lines are observations."""
import importlib.util
import os
import signal
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("t", HERE / "test-installer.py")
t = importlib.util.module_from_spec(spec)
sys.modules["t"] = t
spec.loader.exec_module(t)
Answer, Stop, out, run, note = t.Answer, t.Stop, t.out, t.run, t.note
SECRET = "review-only-password"
MAC_GIT = f"cd {t.SOURCE}/backend && $TEST_PYTHON -c 'from app.installer import mac; print(mac.git())'"


def found(what, value):
    print(f"FOUND {what}:\n" + "\n".join(f"      {line}" for line in str(value).splitlines()[-45:]), flush=True)


def broken_tools():
    """As a new major macOS leaves them: the folder is there and is chosen, what is in it does not work."""
    out(f"sudo mv {t.TOOLS} {t.TOOLS_AWAY}; sudo mkdir -p {t.TOOLS}/usr/bin; sudo mkdir -p /Applications/away; "
        "sudo mv /Applications/Xcode*.app /Applications/away/; sudo xcode-select --reset")
    found("xcode-select -p and git with a folder of tools that holds nothing", out("xcode-select -p; echo exit $?; git --version; echo exit $?"))

    def back(_keys):
        out(f"sudo rm -rf {t.TOOLS}; sudo mv {t.TOOLS_AWAY} {t.TOOLS}")
    done = t.terminal("r1-broken", t.COMMAND, [t.OPEN_GIT, Answer(r"Run (it|them)\? \[y/N\] ?$", "n")],
                      stop=Stop(lambda shown: "waits here and goes on by itself" in shown, back))
    found("the installer with those tools", done.text)
    out(f"sudo mv {t.TOOLS} {t.TOOLS_AWAY}; sudo mkdir -p {t.TOOLS}/usr/bin /opt/homebrew/bin; "
        f"sudo ln -s {t.TOOLS_AWAY}/usr/bin/git {t.TOOLS_AWAY}/usr/bin/git-upload-pack /opt/homebrew/bin/")
    found("with Homebrew's git beside them: install.sh takes it; mac.git() says", out(MAC_GIT))
    back(None)
    out("sudo rm -rf /opt/homebrew; hash -r")


def with_a_password():
    rules = out("sudo grep -rl NOPASSWD /private/etc/sudoers.d /private/etc/sudoers").split()
    print(f"rules without a password: {len(rules)}")
    done = run(f"sudo dscl . -passwd /Users/{os.environ['USER']} {SECRET}")
    print("password set:", done.returncode)
    out("sudo mkdir -p /private/etc/review-away; sudo cp -p /private/etc/sudoers /private/etc/review-away/")
    for rule in rules:
        out(f"sudo mv {rule} /private/etc/review-away/" if "/sudoers.d/" in rule else "true")
    out("sudo -k")
    try:
        t.check("sudo now needs a password", run("sudo -n true").returncode != 0)
        done = t.terminal("r2-password", t.COMMAND, [Answer(r"[Pp]assword:? ?$", SECRET, secret=True, limit=6), *t.PLAIN])
        t.check("the install with a password ends well", done.code == 0, done.text)
        found("its questions", "\n---\n".join(f"{one.text[-260:]} >>> {one.reply}" for one in done.asked))
    finally:
        for rule in rules:
            if "/sudoers.d/" in rule:
                out(f"echo {SECRET} | sudo -S mv /private/etc/review-away/{Path(rule).name} {rule}")
    t.check("sudo without a password is back", run("sudo -k; sudo -n true").returncode == 0)


def the_start_command():
    found("the job", {k: v for k, v in t.job().items() if k in ("state", "pid", "runs", "last exit code")})
    found("the command of HOW_TO_START while launchd has the job", out(f"launchctl bootstrap gui/{os.getuid()} {t.AGENT}; echo exit $?"))
    source = t.APP / "backend/app/main.py"
    text = source.read_text()
    source.write_text("raise RuntimeError('review: does not start')\n" + text)
    out(f"kill -9 {t.job().get('pid', 0)}")
    time.sleep(15)
    found("a job that fails", {k: v for k, v in t.job().items() if k in ("state", "pid", "runs", "last exit code")})
    found("teamai open then", t.terminal("r3-open", "teamai open", []).text)
    found("and what it says to run", out(f"launchctl bootstrap gui/{os.getuid()} {t.AGENT}; echo exit $?"))
    source.write_text(text)
    t.check("it comes back by itself", t.wait(t.answers, 60))


def uninstall_without_an_operator():
    done = t.terminal("r4-delete", "teamai uninstall", t.DELETE)
    left = t.leftovers() - t.HERE_BEFORE
    found("the uninstall, no Operator, with `delete`", done.text)
    t.check("an uninstall without an Operator ends well and leaves nothing", done.code == 0 and not left, (done.code, left))
    found("in ~/.config/harness and /opt/teamai", out(f"ls -A {t.CONFIG} {t.ROOT}"))


def from_an_intel_terminal():
    if run("arch -x86_64 /usr/bin/true").returncode:
        return note("no Rosetta here")
    out(f"rm -rf {t.CONFIG} {t.DATA} ~/.local/state/teamai; sudo rm -rf {t.ROOT} /usr/local/bin/teamai")
    done = t.terminal("r5-rosetta", t.COMMAND.replace("| bash", "| arch -x86_64 /bin/bash"), t.PLAIN)
    t.check("an install from an Intel shell on an Apple chip", done.code == 0, done.text)
    found("its Python", out(f"file {t.ROOT}/python/*/bin/python3.13; ls {t.APP}/backend/.venv/lib/python3.13/site-packages | grep -ci x86"))


if __name__ == "__main__":
    assert sys.platform == "darwin" and os.environ.get("CI") == "true"
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    t.make_releases(Path(sys.argv[1]).resolve())
    t.clean_mac()
    t.HERE_BEFORE.update(t.leftovers())
    for scenario in (broken_tools, with_a_password, the_start_command, uninstall_without_an_operator, from_an_intel_terminal):
        print(f"\n===== {scenario.__name__}", flush=True)
        try:
            scenario()
        except Exception as error:  # noqa: BLE001
            t.check(f"{scenario.__name__} ran to its end", False, repr(error))
    print(f"\n{len(t.failed)} checks failed" + "".join(f"\n  {name}" for name in t.failed))
