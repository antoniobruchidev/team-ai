"""A box test gives each agent step inside it its answer: the step never waits for a subagent."""

import pytest

import test_tester as tt
from app.library.tester import TestError
from app.nodes.builtin.agent_step import AgentStep
from app.nodes.builtin.operator import TEST_END
from test_box_tests import SLUG, box_request, master, node


@pytest.fixture
async def w(tmp_path):
    world = await tt.World().open(tmp_path)
    world.registry.register(AgentStep())
    try:
        yield world
    finally:
        await world.close()


def judge_graph(**config):
    cfg = {"profile": "keeper", "instructions": "judge it", **config}
    return {
        "nodes": [node("judge", "agent_step", config=cfg)], "edges": [],
        "inputs": [{"name": "n", "targets": [["judge", "input"]]}],
        "outputs": [{"name": "out", "node": "judge", "port": "answer"}],
    }


def asked(graph, answers, **over):
    return box_request(master(graph), expected={"out": {"equals": "fine"}}, agent_answers=answers, **over)


async def refused(w, request):
    with pytest.raises(TestError) as e:
        await w.tester.submit(SLUG, request)
    assert await w.store.test_list(SLUG) == [] and w.escalations.opened == []
    return str(e.value)


async def test_a_box_test_gets_the_steps_answer_and_nothing_waits(w):
    started = await w.tester.submit(SLUG, asked(judge_graph(), {"judge": "fine"}))
    row = await tt.done(w, started["id"])
    assert row["status"] == "passed", row["error"]
    assert row["outputs"] == {"out": "fine"}
    events = await w.store.events(row["run_id"])
    assert not [e for e in events if e.type in ("agent_step_waiting", "node_waiting_input")]
    assert [x["port"] for x in w.wake.woken] == [TEST_END]  # the end of the test, no step wake


async def test_a_json_answer_reaches_the_output(w):
    graph = judge_graph(output="json", schema={"type": "object", "required": ["ok"]})
    request = box_request(master(graph), expected={"out": {"equals": {"ok": True}}},
                          agent_answers={"judge": {"ok": True}})
    row = await tt.done(w, (await w.tester.submit(SLUG, request))["id"])
    assert row["status"] == "passed", row["error"]


async def test_a_missing_answer_is_refused_before_anything_is_stored(w):
    assert await refused(w, asked(judge_graph(), {})) == "agent step judge needs an answer in agent_answers"


async def test_an_answer_of_the_wrong_kind_is_refused(w):
    assert await refused(w, asked(judge_graph(), {"judge": 3})) == \
        "agent step judge: a text output needs a string answer"
    graph = judge_graph(output="json", schema={"type": "object", "required": ["ok"]})
    msg = await refused(w, asked(graph, {"judge": {"no": 1}}))
    assert msg.startswith("agent step judge: ") and "ok" in msg


async def test_an_answer_for_no_agent_step_is_refused(w):
    msg = await refused(w, asked(judge_graph(), {"judge": "fine", "judge2": "x"}))
    assert msg == "judge2 is not an agent step of this box"


async def test_a_step_inside_a_group_is_keyed_by_its_path(w):
    inner = judge_graph()
    graph = {"nodes": [node("g", "group", config=inner)], "edges": [],
             "inputs": [{"name": "n", "targets": [["g", "n"]]}],
             "outputs": [{"name": "out", "node": "g", "port": "out"}]}
    row = await tt.done(w, (await w.tester.submit(SLUG, asked(graph, {"g.judge": "fine"})))["id"])
    assert row["status"] == "passed", row["error"]
