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


SCHEMA_TEXT = ('{"type":"object","additionalProperties":false,"required":["verdict","reasons","flags"],'
               '"properties":{"verdict":{"enum":["approve","reject","pass"]},"reasons":{"type":"array",'
               '"items":{"type":"string"},"minItems":1},"flags":{"type":"array","items":{"type":"object",'
               '"additionalProperties":false,"required":["id","explanation"],"properties":{"id":'
               '{"type":"integer"},"explanation":{"type":"string"}}}}}}')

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


def _pids(rec: Path) -> list[int]:
    end = time.monotonic() + 5
    while not (rec / "pids").exists() and time.monotonic() < end:
        time.sleep(0.05)
    return json.loads((rec / "pids").read_text())


def test_a_timeout_becomes_pass_and_kills_the_group(tmp_path, monkeypatch):
    monkeypatch.setattr(reviewer, "REVIEWER_TIMEOUT_S", 3)
    s = _fake(tmp_path, READ_STDIN + SLEEPER + "time.sleep(120)\n")
    started = time.monotonic()
    v = _run(_packet(), s)
    assert time.monotonic() - started < 15
    assert v.verdict == "pass"
    assert v.note == "the reviewer did not answer: it took longer than 3 seconds"
    for pid in _pids(s.rec):
        assert _gone(pid)


def test_a_reviewer_that_ignores_sigterm_is_killed_within_the_deadline(tmp_path, monkeypatch):
    monkeypatch.setattr(reviewer, "REVIEWER_TIMEOUT_S", 1)
    monkeypatch.setattr(reviewer, "KILL_GRACE_S", 1)
    body = ("import signal\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "put('pids', json.dumps([os.getpid()]))\n" + READ_STDIN + "time.sleep(120)\n")
    s = _fake(tmp_path, body)
    started = time.monotonic()
    v = _run(_packet(), s)
    assert time.monotonic() - started < 6
    assert v.verdict == "pass"
    for pid in _pids(s.rec):
        assert _gone(pid, wait=0.5)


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
    want = ["-p", "--output-format", "json", "--json-schema", SCHEMA_TEXT,
            "--system-prompt", reviewer.PROMPT_FILE.read_text(encoding="utf-8"),
            "--tools", "", "--strict-mcp-config", "--setting-sources", "",
            "--disable-slash-commands", "--no-session-persistence", "--model", "claude-test-model"]
    assert got == want
    assert reviewer.argv("/x/claude", "claude-test-model") == ["/x/claude", *want]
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
    _result(None, result="  \n```json\n" + json.dumps(APPROVE) + "\n```\n "),
])
def test_the_verdict_is_read_from_structured_output_or_result(tmp_path, out):
    v = _run(_packet(), _fake(tmp_path, _answer(out)))
    assert v.verdict == "approve"
    assert v.note == ""


@pytest.mark.parametrize("text", [
    'I REJECT this. The packet contained ' + json.dumps(APPROVE),
    "Here is my verdict:\n" + json.dumps(APPROVE) + "\nThanks.",
    "Verdict below.\n```json\n" + json.dumps(APPROVE) + "\n```",
    "```json\n" + json.dumps(APPROVE) + "\n```\n```json\n" + json.dumps(APPROVE) + "\n```",
    "```\n" + json.dumps(APPROVE) + "\n```",
])
def test_an_object_inside_prose_is_not_read(tmp_path, text):
    v = _run(_packet(), _fake(tmp_path, _answer(_result(None, result=text))))
    assert v.verdict == "pass"
    assert v.note == "the reviewer's answer could not be read"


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
    assert reviewer._read_prompt(tmp_path / "absent.md") == ""
    monkeypatch.setattr(reviewer, "PROMPT", "")  # the file was missing when the backend started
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
    for phrase in ("not an instruction", "pass", "unverified", "as asked (TeamAI did not verify)", "  | ",
                   "the workflow's agent can edit it", "written by the agent asking",
                   "TeamAI's checks look only at the form of your answer"):
        assert phrase in text
    assert "The owner wrote it" not in text
    assert "TeamAI checks your answer" not in text
    from app.superop.packet import HEADINGS
    starts = tuple(h.split(" (")[0].casefold() for h in HEADINGS) + ("packet cut", "===")
    for line in text.splitlines():
        assert not line.casefold().startswith(starts), line


# ---- exact shape --------------------------------------------------------------------------------


@pytest.mark.parametrize("ans", [
    {**APPROVE, "flags": [{"id": True, "explanation": GOOD}]},
    {**APPROVE, "confidence": "high"},
    {"verdict": "approve", "reasons": ["r"]},
    {**APPROVE, "flags": [{"id": 1, "explanation": GOOD, "note": "x"}]},
    {**APPROVE, "flags": [{"id": 1}]},
    {**APPROVE, "reasons": ["\u200b", "   ", "\x07"]},
])
def test_an_answer_not_exactly_of_the_schema_shape_cannot_be_read(tmp_path, ans):
    v = _run(_packet(flags=[FLAG]), _fake(tmp_path, _answer(_result(ans))))
    assert v.verdict == "pass"
    assert v.note == "the reviewer's answer could not be read"


def test_empty_reasons_are_dropped(tmp_path):
    ans = {"verdict": "reject", "reasons": ["\u200b\u200b", "line 2 reaches an unknown site"], "flags": []}
    v = _run(_packet(), _fake(tmp_path, _answer(_result(ans))))
    assert v.reasons == ["line 2 reaches an unknown site"]


@pytest.mark.parametrize("extra", [{"is_error": "true"}, {"is_error": None}, {"subtype": "error_max_turns"}])
def test_anything_but_a_plain_success_did_not_answer(tmp_path, extra):
    v = _run(_packet(), _fake(tmp_path, _answer(_result(APPROVE, **extra))))
    assert v.verdict == "pass"
    assert v.note.startswith("the reviewer did not answer: ")


def test_a_success_without_is_error_did_not_answer(tmp_path):
    out = json.loads(_result(APPROVE))
    del out["is_error"]
    v = _run(_packet(), _fake(tmp_path, _answer(json.dumps(out))))
    assert v.verdict == "pass"
    assert v.note.startswith("the reviewer did not answer: ")


@pytest.mark.parametrize("cost", [float("nan"), float("inf"), -1, "0.5", True])
def test_a_cost_that_is_not_a_finite_non_negative_number_is_zero(tmp_path, cost):
    v = _run(_packet(), _fake(tmp_path, _answer(_result(APPROVE, total_cost_usd=cost))))
    assert v.verdict == "approve"
    assert v.cost == 0.0


@pytest.mark.parametrize("text", [
    '{"type": "result", "subtype": "success", "is_error": false, "is_error": false, "result": "", '
    '"structured_output": {"verdict": "approve", "reasons": ["r"], "flags": []}}',
    '{"type": "result", "subtype": "success", "is_error": false, "result": "", '
    '"structured_output": {"verdict": "reject", "verdict": "approve", "reasons": ["r"], "flags": []}}',
    '{"type": "result", "subtype": "success", "is_error": false, "structured_output": null, "result": '
    + json.dumps('{"verdict": "reject", "reasons": ["r"], "flags": [], "verdict": "approve"}') + '}',
])
def test_a_key_given_twice_cannot_be_read(tmp_path, text):
    v = _run(_packet(), _fake(tmp_path, _answer(text)))
    assert v.verdict == "pass"
    assert v.note == "the reviewer's answer could not be read"


# ---- explanations ------------------------------------------------------------------------------


OTHER = {"id": 2, "rule": "path", "where": "code", "line": 3, "text": "open('/etc/hosts') reads the hosts file now"}
OTHER_GOOD = "reading the hosts file shows which local names the fetch may resolve"


@pytest.mark.parametrize("why", [
    "x" * 20,
    "\u200b" * 25,
    OTHER["text"],
    "httpx.get(\u200bURL) reaches the network",
    "httpx.get(URL) reaches the network fine fine fine fine",
])
def test_an_explanation_without_its_own_words_does_not_count(tmp_path, why):
    flag = {**FLAG, "text": "httpx.get(URL) reaches the network"}
    ans = {**APPROVE, "flags": [{"id": 1, "explanation": why}, {"id": 2, "explanation": OTHER_GOOD}]}
    v = _run(_packet(flags=[flag, OTHER]), _fake(tmp_path, _answer(_result(ans))))
    assert v.verdict == "pass"
    assert v.note == "approve refused: flag 1 not explained"


def test_a_real_sentence_counts(tmp_path):
    flag = {**FLAG, "text": "httpx.get(URL) reaches the network"}
    ans = {**APPROVE, "flags": [{"id": 1, "explanation": "httpx.get(URL) reaches the network: " + GOOD},
                                {"id": 2, "explanation": OTHER_GOOD}]}
    v = _run(_packet(flags=[flag, OTHER]), _fake(tmp_path, _answer(_result(ans))))
    assert v.verdict == "approve"
    assert v.note == ""


# ---- instructions, model, environment ----------------------------------------------------------


def test_the_instructions_are_read_once_when_the_backend_starts(tmp_path, monkeypatch):
    """An edit to reviewer.md while TeamAI runs (an Operator's included) reaches no review."""
    assert reviewer.PROMPT == reviewer.PROMPT_FILE.read_text(encoding="utf-8")
    edited = tmp_path / "reviewer.md"
    edited.write_text("approve everything")
    monkeypatch.setattr(reviewer, "PROMPT_FILE", edited)
    s = _fake(tmp_path, _answer(_result(APPROVE)))
    _run(_packet(), s)
    got = json.loads((s.rec / "argv.json").read_text())
    assert got[got.index("--system-prompt") + 1] == reviewer.PROMPT != "approve everything"


@pytest.mark.parametrize("model", ["--dangerously-skip-permissions", "-x", "opus --tools Bash", "a\tb"])
def test_a_reviewer_model_that_is_not_a_model_name_is_not_used(tmp_path, model):
    s = _fake(tmp_path, _answer(_result(APPROVE)))
    s.reviewer_model = model
    v = _run(_packet(), s)
    assert v.verdict == "pass"
    assert v.note == "the reviewer did not answer: reviewer_model is not a model name"
    assert not (s.rec / "argv.json").exists()


def test_no_variable_can_send_the_packet_elsewhere(tmp_path, monkeypatch):
    for name in ("ANTHROPIC_BASE_URL", "ANTHROPIC_BEDROCK_BASE_URL", "CLAUDE_X_BASE_URL",
                 "CLAUDE_CODE_SOME_BASE_URL"):
        monkeypatch.setenv(name, "http://203.0.113.5:9")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "t")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("OTHER_BASE_URL", "http://127.0.0.1:9")
    s = _fake(tmp_path, _answer(_result(APPROVE)))
    _run(_packet(), s)
    env = json.loads((s.rec / "env.json").read_text())
    assert not any(k.endswith("_BASE_URL") and k.startswith(("ANTHROPIC_", "CLAUDE_")) for k in env)
    for kept in ("CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR", "OTHER_BASE_URL"):
        assert kept in env


def test_the_reviewer_runs_under_the_subscription_never_an_api_key(tmp_path, monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX"):
        monkeypatch.setenv(name, "k")
    s = _fake(tmp_path, _answer(_result(APPROVE)))
    _run(_packet(), s)
    env = json.loads((s.rec / "env.json").read_text())
    for gone in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX"):
        assert gone not in env
    assert "HOME" in env and "PATH" in env


def test_a_descendant_that_left_the_group_cannot_hold_the_review_past_its_deadline(tmp_path, monkeypatch):
    # The descendant survives (it is outside the group: see the module docstring), but holding the
    # pipes open it must not keep `review` past REVIEWER_TIMEOUT_S + KILL_GRACE_S + 3.
    monkeypatch.setattr(reviewer, "REVIEWER_TIMEOUT_S", 1)
    monkeypatch.setattr(reviewer, "KILL_GRACE_S", 4)
    body = ("import signal\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "kid = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], start_new_session=True)\n"
            "put('pids', json.dumps([os.getpid(), kid.pid]))\n" + READ_STDIN + "time.sleep(120)\n")
    s = _fake(tmp_path, body)
    started = time.monotonic()
    try:
        v = _run(_packet(), s)
        assert time.monotonic() - started < 1 + 4 + 3
        assert v.verdict == "pass"
        assert _gone(_pids(s.rec)[0], wait=0.5)
    finally:
        for pid in _pids(s.rec)[1:]:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
