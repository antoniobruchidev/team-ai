"""Stands in for sudo: requires `-u harness-operator --`, drops it (and -n -H), execs the rest."""

import os
import sys

args = [a for a in sys.argv[1:] if a not in ("-n", "-H")]
if args[:3] != ["-u", "harness-operator", "--"] or len(args) < 4:
    print(f"fake_sudo: bad arguments {sys.argv[1:]}", flush=True)
    sys.exit(2)
os.execv(args[3], args[3:])
