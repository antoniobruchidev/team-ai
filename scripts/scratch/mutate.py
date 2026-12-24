"""Takes one protection out. Each change must fit exactly once, or the run would prove nothing."""
import sys
from pathlib import Path
setup, profile = "scripts/setup-operator-user-macos.sh", "backend/app/sandbox/macprofile.py"
CHANGES = {
    "operators-profile": [(setup, '/usr/bin/env SHELL=/bin/bash /usr/bin/sandbox-exec -f "$PROFILE" "\\$PROGRAM"', '/usr/bin/env SHELL=/bin/bash "\\$PROGRAM"')],
    "closed-env": [(setup, 'chmod go-rwx "$1/workflows" "$1/data" "$1/.env"', 'chmod go-rwx "$1/workflows" "$1/data"'),
                   (setup, 'closed "$REPO/.env"\n', "")],
    "folder-write": [(profile, 'each("subpath", [*writes, scratch]) + ")"', 'each("subpath", [*writes, *reads, scratch]) + ")"')],
    "folder-read": [(profile, "folders = [*SYSTEM, *reads,", 'folders = [*SYSTEM, "/Users", *reads,')],
}
for name, old, new in CHANGES[sys.argv[1]]:
    text = Path(name).read_text()
    assert text.count(old) == 1, (name, old, text.count(old))
    Path(name).write_text(text.replace(old, new))
print("taken out:", sys.argv[1])
