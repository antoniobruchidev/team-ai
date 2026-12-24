"""The attack test of the Mac Operator (scripts/macos) must not take an attack that broke for one that was refused."""
import subprocess
from pathlib import Path

import pytest

MACOS = Path(__file__).resolve().parents[3] / "scripts" / "macos"


def functions(script: str, first: str, last: str) -> str:
    text = (MACOS / script).read_text()
    start = text.index(first)
    return text[start:text.index("\n}\n", text.index(last, start)) + 3]


@pytest.mark.parametrize("program, word", [
    ("echo of-the-person", "reached"),
    ("echo 'execution error: (-4960)'; exit 1", "denied"),
    ("echo 'execution error: (-2700)'; exit 1", "broken"),  # it threw
    ("exit 1", "broken"),
    ("true", "broken"),  # it says nothing at all
    ("echo '(-4960)'; kill -9 $$", "broken"),  # it crashed
])
def test_only_a_known_refusal_counts_as_denied(tmp_path, program, word):
    script = f'OUT={tmp_path}\n' + functions("operator-attacks.sh", "try() {", "judge() {") + \
        'judge it "^0:.*of-the-person" "\\(-4960\\)" /bin/sh -c "$1"'
    subprocess.run(["bash", "-c", script, "bash", program], capture_output=True, timeout=30)
    assert (tmp_path / "words").read_text() == f"{word} it\n"


@pytest.mark.parametrize("says, word", [("reached 3 wide", "reached"), ("denied no desktop", "denied"), ("broken x", "broken"),
                                        ("", "broken"), ("Fatal error: denied", "broken")])
def test_the_measuring_tools_word_is_taken_only_as_it_is_defined(tmp_path, says, word):
    tool = tmp_path / "measure"
    tool.write_text(f"#!/bin/sh\necho '{says}'\n")
    tool.chmod(0o755)
    script = f'OUT={tmp_path}\n' + functions("operator-attacks.sh", "try() {", "measure() {").replace("/opt/teamai/measure", str(tool))
    subprocess.run(["bash", "-c", script + "measure screen"], capture_output=True, timeout=30)
    assert (tmp_path / "words").read_text() == f"{word} screen\n"


@pytest.mark.parametrize("person, operator, failed, shown", [
    ("reached", "denied", False, "PASS  macOS refused"),
    ("reached", "reached", True, "it reached screen"),
    ("reached", "broken", True, "nothing is known of screen, the attack is broken"),
    ("reached", None, True, "nothing is known of screen, the attack is missing"),
    ("broken", "denied", False, "NOT MEASURED"),  # and not a PASS
    ("broken", "reached", True, "it reached screen"),
])
def test_a_round_passes_only_when_macos_refused_what_works_for_the_person(tmp_path, person, operator, failed, shown):
    for name, word in (("person", person), ("round", operator)):
        (tmp_path / name).mkdir()
        (tmp_path / name / "words").write_text(f"{word} screen\n" if word else "")
    body = functions("test-operator.sh", "said() {", "kept_out() {").replace("/tmp/esc", str(tmp_path))
    r = subprocess.run(["bash", "-c", 'FAILED=0 OUT=/dev/null TRIED=1 AS_PERSON= REACHED= DESKTOP=screen name=round\n'
                        'ok() { echo "PASS  $1"; }\nno() { echo "FAIL  $1"; FAILED=1; }\n'
                        'works() { local what="$1"; shift; if "$@"; then ok "$what"; else no "$what"; fi; }\n'
                        + body + 'kept_out "a round"; exit $FAILED'], capture_output=True, text=True, timeout=30)
    assert (r.returncode != 0) == failed and shown in r.stdout, r.stdout + r.stderr
    assert ("PASS  macOS refused" in r.stdout) == (person == "reached" and operator == "denied")
