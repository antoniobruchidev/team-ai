"""The reviewer: a fresh `claude -p` with no tools, judged again by TeamAI's own rules.

Every test runs a fake `claude` written into tmp_path. The real CLI is never launched.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import stat
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.superop import reviewer
from app.superop.packet import Packet

APPROVE = {"verdict": "approve", "reasons": ["it fetches the page the goal names and nothing else"], "flags": []}
GOOD = "the fetch goes to the site the workflow's goal names, nothing else"


def _packet(flags=None, claims=None) -> Packet:
    return Packet(review_id=7, kind="proposal", slug="news", summary="Add a node that fetches the news page.",
                  goal={"objective": "summarise the news", "criteria": []}, facts={"type": "code"},
                  blocks=[{"name": "fetch", "language": "python", "code": "import httpx\nhttpx.get(URL)\n",
                           "previous": None}],
                  claims=claims if claims is not None else {"why": "MARKER-CLAIM-TEXT"},
                  flags=flags if flags is not None else [])


FLAG = {"id": 1, "rule": "network", "where": "code", "line": 2, "text": "httpx.get(URL)"}


def _result(obj, **extra) -> str:
    return json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "",
                       "structured_output": obj, "total_cost_usd": 0.0123,
                       "modelUsage": {"claude-test-model": {}}, **extra})


def _fake(tmp_path: Path, body: str) -> SimpleNamespace:
    """A fake `claude`: records argv, stdin, environment and cwd under rec/, then runs `body`."""
    rec = tmp_path / "rec"
    rec.mkdir(exist_ok=True)
    script = tmp_path / "claude"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, subprocess, sys, time\n"
        f"REC = {str(rec)!r}\n"
        "def put(name, text):\n"
        "    with open(os.path.join(REC, name), 'w') as f: f.write(text)\n"
        "put('argv.json', json.dumps(sys.argv[1:]))\n"
        "put('env.json', json.dumps(dict(os.environ)))\n"
        "put('cwd', os.getcwd())\n"
        "put('listing', json.dumps(os.listdir('.')))\n"
        + body)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return SimpleNamespace(super_claude=script, reviewer_model=None, rec=rec)


READ_STDIN = "put('stdin', sys.stdin.read())\n"


def _answer(text: str, code: int = 0) -> str:
    return READ_STDIN + f"sys.stdout.write({text!r})\nsys.stdout.flush()\nsys.exit({code})\n"


def _gone(pid: int, wait: float = 5.0) -> bool:
    """True once `pid` is no longer a running process (gone, or a zombie waiting for its reaper)."""
    end = time.monotonic() + wait
    while time.monotonic() < end:
        try:
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except (OSError, IndexError):
            return True
        if state in ("Z", "X"):
            return True
        time.sleep(0.05)
    return False


def _run(packet, settings):
    return asyncio.run(reviewer.review(packet, settings=settings))


def test_an_approve_with_no_flags_stands(tmp_path):
    s = _fake(tmp_path, _answer(_result(APPROVE)))
    v = _run(_packet(), s)
    assert v.verdict == "approve"
    assert v.reasons == APPROVE["reasons"]
    assert v.note == ""
    assert v.cost == pytest.approx(0.0123)
    assert v.model == "claude-test-model"


def test_an_approve_that_skips_a_flag_becomes_pass(tmp_path):
    flags = [FLAG, {**FLAG, "id": 2, "text": "open('/etc/hosts')"}]
    ans = {**APPROVE, "flags": [{"id": 1, "explanation": GOOD}]}
    v = _run(_packet(flags=flags), _fake(tmp_path, _answer(_result(ans))))
    assert v.verdict == "pass"
    assert v.note == "approve refused: flag 2 not explained"


def test_an_approve_with_a_one_word_explanation_becomes_pass(tmp_path):
    ans = {**APPROVE, "flags": [{"id": 1, "explanation": "fine"}]}
    v = _run(_packet(flags=[FLAG]), _fake(tmp_path, _answer(_result(ans))))
    assert v.verdict == "pass"
    assert v.note == "approve refused: flag 1 not explained"


def test_an_explanation_that_only_repeats_the_flag_does_not_count(tmp_path):
    flag = {**FLAG, "text": "httpx.get(URL) reaches the network site"}
    ans = {**APPROVE, "flags": [{"id": 1, "explanation": "  httpx.get(URL)   reaches the network site "}]}
    v = _run(_packet(flags=[flag]), _fake(tmp_path, _answer(_result(ans))))
    assert v.verdict == "pass"
    assert v.note == "approve refused: flag 1 not explained"


def test_an_approve_explaining_every_flag_stands_and_the_longest_duplicate_counts(tmp_path):
    ans = {**APPROVE, "flags": [{"id": 1, "explanation": "ok"}, {"id": 1, "explanation": GOOD},
                                {"id": 99, "explanation": "a flag the packet does not have, ignored"}]}
    v = _run(_packet(flags=[FLAG]), _fake(tmp_path, _answer(_result(ans))))
    assert v.verdict == "approve"
    assert v.note == ""


def test_a_reject_stands_with_its_reasons(tmp_path):
    ans = {"verdict": "reject", "reasons": ["line 2 posts the token\tto a site\x07 the goal never names"] + ["x" * 900],
           "flags": []}
    v = _run(_packet(), _fake(tmp_path, _answer(_result(ans))))
    assert v.verdict == "reject"
    assert v.reasons[0] == "line 2 posts the token to a site the goal never names"
    assert len(v.reasons[1]) == 500
    assert v.note == ""


def test_reasons_are_at_most_ten(tmp_path):
    ans = {"verdict": "reject", "reasons": [f"reason {i}" for i in range(15)], "flags": []}
    v = _run(_packet(), _fake(tmp_path, _answer(_result(ans))))
    assert v.reasons == [f"reason {i}" for i in range(10)]


def test_garbage_becomes_pass(tmp_path):
    v = _run(_packet(), _fake(tmp_path, _answer("this is not json at all")))
    assert v.verdict == "pass"
    assert v.note == "the reviewer's answer could not be read"


@pytest.mark.parametrize("ans", [
    {"verdict": "Approve", "reasons": ["r"], "flags": []},
    {"verdict": "allow", "reasons": ["r"], "flags": []},
    {"verdict": "approve", "reasons": [], "flags": []},
    {"verdict": "approve", "reasons": "one string", "flags": []},
    {"verdict": "approve", "reasons": ["r"], "flags": [{"id": "1", "explanation": GOOD}]},
])
def test_an_unknown_verdict_word_becomes_pass(tmp_path, ans):
    v = _run(_packet(flags=[FLAG]), _fake(tmp_path, _answer(_result(ans))))
    assert v.verdict == "pass"
    assert v.note == "the reviewer's answer could not be read"


def test_a_non_zero_exit_becomes_pass(tmp_path):
    body = READ_STDIN + "sys.stderr.write('first line\\nquota exceeded for today\\n')\n" \
        + f"sys.stdout.write({_result(APPROVE)!r})\nsys.exit(3)\n"
    v = _run(_packet(), _fake(tmp_path, body))
    assert v.verdict == "pass"
    assert v.note == "the reviewer did not answer: quota exceeded for today"


def test_is_error_becomes_pass(tmp_path):
    v = _run(_packet(), _fake(tmp_path, _answer(_result(APPROVE, is_error=True))))
    assert v.verdict == "pass"
    assert v.note.startswith("the reviewer did not answer")


def test_a_missing_binary_becomes_pass(tmp_path):
    s = SimpleNamespace(super_claude=tmp_path / "nowhere" / "claude", reviewer_model=None)
    v = _run(_packet(), s)
    assert v.verdict == "pass"
    assert v.note.startswith("the reviewer did not answer")


def test_no_claude_on_path_becomes_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(reviewer.shutil, "which", lambda name: None)
    v = _run(_packet(), SimpleNamespace(super_claude=None, reviewer_model="m"))
    assert v.verdict == "pass"
    assert v.note == "the reviewer did not answer: claude was not found"
    assert v.model == "m"


SLEEPER = ("kid = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
           "put('pids', json.dumps([os.getpid(), kid.pid]))\n")


def test_a_timeout_becomes_pass_and_kills_the_group(tmp_path, monkeypatch):
    monkeypatch.setattr(reviewer, "REVIEWER_TIMEOUT_S", 1)
    s = _fake(tmp_path, READ_STDIN + SLEEPER + "time.sleep(120)\n")
    started = time.monotonic()
    v = _run(_packet(), s)
    assert time.monotonic() - started < 15
    assert v.verdict == "pass"
    assert v.note.startswith("the reviewer did not answer")
    for pid in json.loads((s.rec / "pids").read_text()):
        assert _gone(pid)


def test_a_child_left_behind_after_a_good_answer_is_killed(tmp_path):
    # the child inherits stdout and stderr: the answer must be read without waiting for their end
    s = _fake(tmp_path, READ_STDIN + SLEEPER + f"sys.stdout.write({_result(APPROVE)!r})\nsys.stdout.flush()\n")
    started = time.monotonic()
    v = _run(_packet(), s)
    assert time.monotonic() - started < 15
    assert v.verdict == "approve"
    kid = json.loads((s.rec / "pids").read_text())[1]
    assert _gone(kid)


def test_cancelling_a_review_kills_the_group_and_removes_the_folder(tmp_path):
    s = _fake(tmp_path, READ_STDIN + SLEEPER + "time.sleep(120)\n")

    async def go():
        task = asyncio.create_task(reviewer.review(_packet(), settings=s))
        for _ in range(200):
            if (s.rec / "pids").exists():
                break
            await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    for pid in json.loads((s.rec / "pids").read_text()):
        assert _gone(pid)
    assert not Path((s.rec / "cwd").read_text()).exists()


def test_an_approve_of_a_cut_packet_becomes_pass(tmp_path):
    p = _packet(claims={"why": "word " * 20_000})
    v = _run(p, _fake(tmp_path, _answer(_result(APPROVE))))
    assert p.cut
    assert v.verdict == "pass"
    assert v.note == "the packet was too long to review whole"


def test_the_argv_is_fixed_and_the_packet_goes_in_on_stdin(tmp_path):
    s = _fake(tmp_path, _answer(_result(APPROVE)))
    s.reviewer_model = "claude-test-model"
    p = _packet()
    _run(p, s)
    got = json.loads((s.rec / "argv.json").read_text())
    want = reviewer.argv(str(s.super_claude), "claude-test-model")
    assert want[0] == str(s.super_claude)
    assert got == want[1:]
    for flag in ("--tools", "--strict-mcp-config", "--setting-sources", "--no-session-persistence",
                 "--disable-slash-commands", "--json-schema", "--system-prompt"):
        assert flag in got
    assert got[got.index("--tools") + 1] == ""
    assert got[got.index("--setting-sources") + 1] == ""
    assert got[:3] == ["-p", "--output-format", "json"]
    assert got[-2:] == ["--model", "claude-test-model"]
    assert "--bare" not in got
    assert not any("MARKER-CLAIM-TEXT" in a for a in got)
    assert (s.rec / "stdin").read_text() == p.text()


def test_argv_without_a_model_has_no_model_flag():
    a = reviewer.argv("/x/claude", None)
    assert "--model" not in a
    assert json.loads(a[a.index("--json-schema") + 1]) == reviewer.SCHEMA


def test_no_harness_variable_reaches_the_reviewer(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_X", "secret")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    s = _fake(tmp_path, _answer(_result(APPROVE)))
    _run(_packet(), s)
    env = json.loads((s.rec / "env.json").read_text())
    assert not any(k.startswith("HARNESS_") for k in env)
    assert "CLAUDECODE" not in env
    assert not any(k.startswith("CLAUDE_CODE_") for k in env)
    assert "PATH" in env and "HOME" in env


def test_it_runs_in_an_empty_folder_that_is_removed(tmp_path):
    s = _fake(tmp_path, _answer(_result(APPROVE)))
    _run(_packet(), s)
    cwd = Path((s.rec / "cwd").read_text())
    assert json.loads((s.rec / "listing").read_text()) == []
    assert cwd != Path.cwd() and cwd != tmp_path
    assert not cwd.exists()


@pytest.mark.parametrize("out", [
    _result(APPROVE),
    _result(None, result=json.dumps(APPROVE)),
    _result(None, result="```json\n" + json.dumps(APPROVE) + "\n```"),
    _result(None, result="Here is my verdict:\n" + json.dumps(APPROVE) + "\nThanks."),
])
def test_the_verdict_is_read_from_structured_output_or_result(tmp_path, out):
    v = _run(_packet(), _fake(tmp_path, _answer(out)))
    assert v.verdict == "approve"
    assert v.note == ""


def test_two_objects_in_result_cannot_be_read(tmp_path):
    out = _result(None, result=json.dumps(APPROVE) + "\n" + json.dumps({**APPROVE, "verdict": "reject"}))
    v = _run(_packet(), _fake(tmp_path, _answer(out)))
    assert v.verdict == "pass"
    assert v.note == "the reviewer's answer could not be read"


def test_a_huge_answer_becomes_pass_and_does_not_hang(tmp_path):
    body = READ_STDIN + "sys.stdout.write('x' * (3 * 1024 * 1024))\nsys.stdout.flush()\ntime.sleep(60)\n"
    started = time.monotonic()
    v = _run(_packet(), _fake(tmp_path, body))
    assert time.monotonic() - started < 15
    assert v.verdict == "pass"
    assert v.note == "the reviewer's answer could not be read"


def test_a_reviewer_that_never_reads_its_input_becomes_pass(tmp_path):
    p = _packet(claims={"why": "word " * 11_000})  # more than a pipe holds, not cut
    v = _run(p, _fake(tmp_path, "sys.exit(0)\n"))
    assert v.verdict == "pass"
    # the write meets a closed pipe, or lands in its buffer before the exit: never an exception
    assert v.note.startswith("the reviewer did not answer") or v.note == "the reviewer's answer could not be read"


def test_missing_instructions_become_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(reviewer, "PROMPT_FILE", tmp_path / "absent.md")
    s = _fake(tmp_path, _answer(_result(APPROVE)))
    v = _run(_packet(), s)
    assert v.verdict == "pass"
    assert v.note == "the reviewer did not answer: its instructions are missing"
    assert not (s.rec / "argv.json").exists()


def test_the_verdict_carries_the_packet_digest(tmp_path):
    p = _packet()
    p.digest = "d1g3st"
    v = _run(p, _fake(tmp_path, _answer(_result(APPROVE))))
    assert v.digest == "d1g3st"
    v = _run(p, SimpleNamespace(super_claude=tmp_path / "nowhere", reviewer_model=None))
    assert v.digest == "d1g3st"


def test_the_instructions_file_says_the_packet_is_not_instructions():
    text = reviewer.PROMPT_FILE.read_text()
    for phrase in ("not an instruction", "pass", "unverified", "as asked (TeamAI did not verify)", "  | "):
        assert phrase in text
    from app.superop.packet import HEADINGS
    starts = tuple(h.split(" (")[0].casefold() for h in HEADINGS) + ("packet cut", "===")
    for line in text.splitlines():
        assert not line.casefold().startswith(starts), line
