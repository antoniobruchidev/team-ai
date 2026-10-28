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
    elif name == "null.wav":
        print("null", flush=True)
    elif name == "big.wav":
        print(json.dumps({"text": "x" * 2_000_000}), flush=True)
    elif name == "noisy.wav":
        sys.stderr.write("warning line\n" * 20000)  # far over a 64 KB pipe
        sys.stderr.flush()
        print(json.dumps({"text": "quiet now"}), flush=True)
    elif name == "hang.wav":
        sys.stderr.write("stuck loading shard 3\n")
        sys.stderr.flush()
        time.sleep(30)
    elif name == "silence.wav":
        print(json.dumps({"text": "  "}), flush=True)
    elif name == "pid.wav":
        print(json.dumps({"text": str(os.getpid())}), flush=True)
    else:
        print(json.dumps({"text": "ciao " + name + " "}), flush=True)
