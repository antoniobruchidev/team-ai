import json
import os
import tempfile
from pathlib import Path


def write_private_json(path: Path, data, compact: bool = False) -> None:
    """Replace the file atomically; only its owner can read it (mkstemp makes it 600). `compact`
    writes no indentation, for large number arrays."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(data, separators=(",", ":")) if compact else json.dumps(data, indent=2, sort_keys=True))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
