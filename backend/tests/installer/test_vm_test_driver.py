"""The part of scripts/vm_test_driver.py that stands in for a person at a terminal. The programs here
are small shell scripts in a real pseudo-terminal; no virtual machine is started."""
import importlib.util
import sys
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "vm_test_driver", Path(__file__).resolve().parents[3] / "scripts" / "vm_test_driver.py")
driver = sys.modules["vm_test_driver"] = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(driver)
Answer = driver.Answer
pytestmark = pytest.mark.filterwarnings("ignore:.*use of forkpty:DeprecationWarning")  # it execs at once


def run(script: str, *answers: Answer, **limits):
    return driver.use_terminal(["bash", "-c", script], list(answers), **limits)


def test_it_answers_by_the_text_of_the_question_and_not_by_its_place():
    asks = 'read -p "{0}? [y/N] " a; echo "{0}=$a"; '
    answers = Answer(r"Red\? \[y/N\] $", "y"), Answer(r"Blue\? \[y/N\] $", "n")
    for order in (("Red", "Blue"), ("Blue", "Red")):
        done = run("".join(asks.format(color) for color in order) + "exit 3", *answers)
        assert done.code == 3 and "Red=y" in done.text and "Blue=n" in done.text
        assert [one.text.split("\n")[-1] for one in done.asked] == [f"{color}? [y/N]" for color in order]


def test_a_question_in_colour_that_arrives_in_pieces_is_still_seen():
    done = run(r'''printf '\033[1mGo'; sleep 0.4; printf ' on?\033[0m [y'; sleep 0.4; printf '/N] '
                   read a; echo "got $a"''', Answer(r"Go on\? \[y/N\] $", "y"))
    assert "got y" in done.text and len(done.asked) == 1


def test_a_question_nobody_expected_stops_the_run_instead_of_getting_a_guess():
    with pytest.raises(driver.Unexpected, match="Delete everything"):
        run('read -p "Delete everything? [y/N] " a', Answer(r"Run it\? \[y/N\] $", "y"))


def test_an_answer_that_is_not_accepted_does_not_go_on_for_ever():
    with pytest.raises(driver.Unexpected, match="asked 3 times"):
        run('while :; do read -p "Again? [y/N] " a; done', Answer(r"Again\?", "y", limit=2))


def test_a_password_is_not_in_the_list_of_answers():
    done = run('read -s -p "[sudo] password for tester: " a; [ "$a" = hunter2 ]',
               Answer(r"\[sudo[^\n]*: ?$", "hunter2", secret=True))
    assert done.code == 0 and "hunter2" not in repr(done)


def test_a_program_that_hangs_is_ended():
    with pytest.raises(driver.Unexpected, match="last lines"):
        run("echo working; sleep 60", silence_s=0.5)


def test_a_progress_bar_is_shown_as_it_ended_and_the_raw_output_is_kept(tmp_path):
    done = run(r"printf '10%%\r100%%\n'", raw_log=tmp_path / "raw")
    assert done.text == "100%\n" and b"10%\r100%" in (tmp_path / "raw").read_bytes()
