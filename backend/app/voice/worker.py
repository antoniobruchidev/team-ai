"""Transcription worker, run under the voice Python (not the backend's).

Protocol: one JSON line per request on stdin, {"path", "expect", "fallback"};
one JSON line back on stdout, {"text": ...} or {"error": ...}.
"""
import argparse
import json
import sys


def _transcribe(model, path: str, language: str | None) -> tuple[str, str]:
    segments, info = model.transcribe(path, language=language)
    return "".join(s.text for s in segments).strip(), info.language


def transcribe_clip(model, path: str, expect: str | None, fallback: str | None) -> str:
    # A forced language is reported back as detected, so the first pass must
    # auto-detect for the comparison to mean anything.
    text, detected = _transcribe(model, path, None)
    if expect and detected not in (expect, fallback) and fallback:
        text, _ = _transcribe(model, path, fallback)
    return text


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--device", required=True)
    ap.add_argument("--compute-type", required=True)
    args = ap.parse_args()

    from faster_whisper import WhisperModel

    model = WhisperModel(args.model, device=args.device, compute_type=args.compute_type)
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
            text = transcribe_clip(model, req["path"], req.get("expect"), req.get("fallback"))
            out = {"text": text}
        except Exception as e:  # noqa: BLE001 - reported to the client, worker stays up
            out = {"error": f"{type(e).__name__}: {e}"}
        sys.stdout.write(json.dumps(out) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
