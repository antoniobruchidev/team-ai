"""For a throwaway computer in CI: what a stuck sudo command does, and how ps names programs."""
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from app.installer import mac
from app.installer.system import System

box = System(Path(tempfile.mkdtemp()) / "log")
command = ["sudo", "-n", "sleep", "20"]
box._approved.add(tuple(command))
began = time.monotonic()
try:
    shown = repr(box.run_approved(command, timeout=3))
except BaseException as error:  # noqa: BLE001
    shown = f"raised {error!r}"
print(f"a sudo command of 20 s with a limit of 3 s: {time.monotonic() - began:.1f} s, {shown}")

if sys.platform == "darwin":
    user = subprocess.run(["id", "-un"], capture_output=True, text=True).stdout.strip()
    started = [subprocess.Popen(argv) for argv in (
        ["/bin/bash", "-c", "exec -a /usr/libexec/not-apples /bin/sleep 41"],
        ["/bin/sleep", "42"],
        ["/usr/bin/ruby", "-e", "sleep 43"],
        ["/usr/bin/osascript", "-e", "delay 44"])]
    time.sleep(3)
    kept = mac.programs_of(box, user)
    for one in started:
        comm = subprocess.run(["/bin/ps", "-p", str(one.pid), "-o", "comm="], capture_output=True, text=True).stdout.strip()
        print(f"{one.args}: ps says {comm!r}, programs_of {'sees' if comm in kept else 'MISSES'} it")
        one.kill()
