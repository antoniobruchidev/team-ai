"""Stands in for app/voice/worker.py: same protocol, no model."""
import json
import os
import sys
import time

for line in sys.stdin:
    req = json.loads(line)
    name = os.path.basename(req["path"])
    if name == "sleep.wav":
        time.sleep(30)
    elif name == "error.wav":
        print(json.dumps({"error": "RuntimeError: bad audio\ntraceback..."}), flush=True)
    elif name == "die.wav":
        sys.stderr.write("boom: out of memory\n")
        sys.exit(3)
    elif name == "silence.wav":
        print(json.dumps({"text": "  "}), flush=True)
    elif name == "pid.wav":
        print(json.dumps({"text": str(os.getpid())}), flush=True)
    else:
        print(json.dumps({"text": "ciao " + name + " "}), flush=True)
