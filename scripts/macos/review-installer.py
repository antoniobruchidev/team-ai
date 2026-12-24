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


RULE = "/private/etc/sudoers.d/00-review"
PASSWORD = Answer(r"[Pp]assword:? ?$", SECRET, secret=True, limit=40)


def with_a_password():
    """The last rule that fits counts, so the Operator's must stay after this one, as on a real Mac. The password is root's here, because GitHub's account keeps its own. Every
    sudo asks again, as after five minutes on a real Mac."""
    print("password set:", run(f"sudo dscl . -passwd /Users/root {SECRET}").returncode)
    text = f"Defaults rootpw, timestamp_timeout=0\n{os.environ['USER']} ALL=(ALL) PASSWD: ALL"
    out(f"printf '%s\\n' '{text}' >/tmp/rule; sudo install -m 440 -o root -g wheel /tmp/rule {RULE}; sudo mkdir -p /private/etc/review-away; "
        "sudo /bin/sh -c 'for f in $(grep -l NOPASSWD /private/etc/sudoers.d/*); do mv $f /private/etc/review-away/; done'; sudo -k")
    print("rules in the main file without a password:", run(f"echo {SECRET} | sudo -S grep -c '^[^#].*NOPASSWD' /private/etc/sudoers").stdout.strip())
    ready = t.check("sudo now needs a password", run("sudo -n true").returncode != 0)
    try:
        if not ready:
            return
        done = t.terminal("p1-install", t.COMMAND, [PASSWORD, *t.PLAIN])
        t.check("the install with a password ends well", done.code == 0, done.text)
        found("its questions", "\n---\n".join(f"{one.text[-330:]} >>> {one.reply}" for one in done.asked[:6]))
        claude = t.HOME / ".local/bin/claude"
        claude.parent.mkdir(parents=True, exist_ok=True)
        claude.write_text(t.STAND_IN)
        claude.chmod(0o755)
        done = t.terminal("p2-setup", "teamai setup", [PASSWORD,
            Answer(r"What do you want to set up\?[\s\S]*Choose \[\d+\]: ?$", "subscription", limit=1),
            Answer(r"What do you want to set up\?[\s\S]*Choose \[\d+\]: ?$", "nothing", limit=1),
            Answer(r"Which one do you want to connect\?[\s\S]*Choose \[\d+\]: ?$", "claude", limit=1),
            Answer(r"May the super-operator read[^\n]*\[Y/n\] ?$", "", limit=1), t.ALLOW, *t.YES_TO_SUDO])
        t.check("the Operator is set up with a password", done.code == 0 and "Claude Code is signed in for the Operator" in done.text, done.text)
        found("the setup", done.text)
    finally:
        out(f"echo {SECRET} | sudo -S /bin/sh -c 'mv /private/etc/review-away/* /private/etc/sudoers.d/; rm -f {RULE}'")
    t.check("sudo without a password is back", run("sudo -k; sudo -n true").returncode == 0)


def a_licence_and_homebrew():
    """Apple's git refuses, as after an update of Xcode, and Homebrew's works."""
    git = f"{t.TOOLS}/usr/bin/git"
    out("sudo mkdir -p /Applications/away; sudo mv /Applications/Xcode*.app /Applications/away/; "
        f"sudo xcode-select --switch {t.TOOLS}; sudo cp -p {git} {git}-real; printf '#!/bin/sh\\necho You have not agreed to the Xcode license agreements >&2; exit 69\\n' >/tmp/git; "
        f"sudo install -m 755 /tmp/git {git}; sudo mkdir -p /opt/homebrew/bin; sudo ln -s {git}-real /opt/homebrew/bin/git; "
        f"sudo ln -s {t.TOOLS}/usr/bin/git-upload-pack /opt/homebrew/bin/")
    found("Apple's git", out("xcode-select -p; /usr/bin/git --version; echo exit $?; /opt/homebrew/bin/git --version"))
    found("mac.git() says", out(MAC_GIT))
    t.site_has(t.NEWER)
    done = t.terminal("p3-upgrade", t.COMMAND, t.UPGRADE)
    found("the upgrade", done.text)
    t.check("an upgrade with Homebrew's git, which install.sh accepts", done.code == 0, done.code)
    out(f"sudo mv {git}-real {git}; sudo rm -rf /opt/homebrew")


if __name__ == "__main__":
    assert sys.platform == "darwin" and os.environ.get("CI") == "true"
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    t.make_releases(Path(sys.argv[1]).resolve())
    t.clean_mac()
    t.HERE_BEFORE.update(t.leftovers())
    for scenario in (with_a_password, a_licence_and_homebrew):
        print(f"\n===== {scenario.__name__}", flush=True)
        try:
            scenario()
        except Exception as error:  # noqa: BLE001
            t.check(f"{scenario.__name__} ran to its end", False, repr(error))
    print(f"\n{len(t.failed)} checks failed" + "".join(f"\n  {name}" for name in t.failed))
