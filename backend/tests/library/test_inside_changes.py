"""What a master proposal changes inside the box it replaces, line by line."""

from app.engine.boxes import InnerGraph
from app.library.inside_changes import inside_changes


def _n(id_, type_, **kw):
    return {"id": id_, "type": type_, **kw}


def _graph(nodes, edges=(), inputs=(), outputs=()):
    return InnerGraph.model_validate({"nodes": list(nodes), "edges": list(edges),
                                      "inputs": list(inputs), "outputs": list(outputs)})


def _e(src, sp, tgt, tp):
    return {"id": f"{src}:{sp}->{tgt}:{tp}", "source": src, "source_port": sp, "target": tgt, "target_port": tp}


def _render(prompt):
    return _graph([_n("render", "llm_call", config={"prompt": prompt, "model": "m"})],
                  inputs=[{"name": "text", "type": "text", "targets": [["render", "prompt"]]}],
                  outputs=[{"name": "out", "type": "text", "node": "render", "port": "text"}])


def test_an_identical_graph_changes_nothing():
    assert inside_changes(_render("hi"), _render("hi")) == []


def test_a_new_box_has_no_base():
    assert inside_changes(None, _render("hi")) is None


def test_a_changed_setting_names_its_key_and_both_values_cut_long():
    old, new = "old " + "o" * 200, "new " + "n" * 200
    [line] = inside_changes(_render(old), _render(new))
    assert line.startswith('render: prompt "old ooo') and '…" → "new nnn' in line and line.endswith('…"')
    assert len(line) < 200
    assert inside_changes(_render("a"), _render("b")) == ['render: prompt "a" → "b"']


def test_a_setting_added_or_removed_says_not_set():
    base = _graph([_n("c", "condition", config={"expression": "true"})])
    new = _graph([_n("c", "condition", config={"expression": "true", "extra": 3})])
    assert inside_changes(base, new) == ["c: extra (not set) → 3"]
    assert inside_changes(new, base) == ["c: extra 3 → (not set)"]


def test_replacing_every_node_lists_each_removal_and_addition():
    base = _graph([_n("a", "text"), _n("b", "condition")], [_e("a", "text", "b", "value")])
    new = _graph([_n("x", "llm_call"), _n("y", "guard")], [_e("x", "text", "y", "value")])
    assert inside_changes(base, new) == [
        "removed node a (text)", "removed node b (condition)",
        "added node x (llm_call)", "added node y (guard)",
        "removed wire a:text → b:value", "added wire x:text → y:value",
    ]


def test_a_type_change_and_a_rename():
    base = _graph([_n("a", "lib:shout@1", title="Up")])
    new = _graph([_n("a", "lib:shout@2", title="Upper")])
    assert inside_changes(base, new) == ["a: lib:shout@1 → lib:shout@2", 'a: title "Up" → "Upper"']


def test_a_draft_compares_as_the_version_it_replaces():
    base = _graph([_n("a", "lib:shout@1")])
    new = _graph([_n("a", "draft:louder")])
    assert inside_changes(base, new, replaced={"a": "lib:shout@1"}) == []  # by path: what the box runs there
    assert inside_changes(base, new, replaced={}) == ["a: lib:shout@1 → draft:louder"]
    assert inside_changes(base, new, replaced={"draft:louder": "lib:shout@1"}) == ["a: lib:shout@1 → draft:louder"]


def test_box_ports_added_removed_retyped_and_rewired():
    base = _graph([_n("a", "text"), _n("b", "text")],
                  inputs=[{"name": "x", "type": "text", "targets": [["a", "text"]]},
                          {"name": "gone", "type": "any", "targets": []}],
                  outputs=[{"name": "o", "type": "text", "node": "a", "port": "text"}])
    new = _graph([_n("a", "text"), _n("b", "text")],
                 inputs=[{"name": "x", "type": "any", "targets": [["b", "text"]]},
                         {"name": "fresh", "type": "text", "targets": []}],
                 outputs=[{"name": "o", "type": "text", "node": "b", "port": "text"},
                          {"name": "p", "type": "any", "node": "a", "port": "text"}])
    assert inside_changes(base, new) == [
        "removed input gone (any)", "added input fresh (text)", "input x: text → any",
        "input x: feeds b:text (was a:text)",
        "added output p (any)", "output o: from b:text (was a:text)",
    ]


def test_a_group_inside_is_compared_inside_with_its_path():
    inner_old = {"nodes": [_n("in", "condition", config={"expression": "true"})], "edges": [],
                 "inputs": [], "outputs": []}
    inner_new = {**inner_old, "nodes": [_n("in", "condition", config={"expression": "false"})]}
    base = _graph([_n("g", "group", config=inner_old)])
    new = _graph([_n("g", "group", config=inner_new)])
    assert inside_changes(base, new) == ['g.in: expression "true" → "false"']


def test_positions_are_not_changes():
    base = _graph([_n("a", "text", position={"x": 0, "y": 0})])
    new = _graph([_n("a", "text", position={"x": 50, "y": 9})])
    assert inside_changes(base, new) == []


def test_long_values_that_differ_past_the_cut_show_where_they_differ():
    head = "a calm sea at " + "and so on " * 12
    old, new = head + "dusk, the waves low", head + "dawn, the waves low"
    [line] = inside_changes(_render(old), _render(new))
    before, after = line.removeprefix("render: prompt ").split(" → ")
    assert before != after
    assert "dusk" in before and "dawn" in after
    assert before.startswith('"…') and after.startswith('"…')
    assert len(line) < 220


def test_an_added_node_lists_its_settings():
    base = _graph([_n("a", "llm_call", config={"prompt": "old"})])
    new = _graph([_n("b", "llm_call", config={"prompt": "new", "model": "m"})])
    assert inside_changes(base, new) == [
        "removed node a (llm_call)",
        "added node b (llm_call)", '  prompt = "new"', '  model = "m"',
    ]


def test_an_added_box_lists_its_inside():
    inner = {"nodes": [_n("x", "condition", config={"expression": "true"}), _n("y", "text", config={"text": "t"})],
             "edges": [_e("y", "text", "x", "value")],
             "inputs": [{"name": "in", "type": "text", "targets": [["x", "value"]]}],
             "outputs": [{"name": "out", "type": "any", "node": "x", "port": "true"}]}
    new = _graph([_n("g", "group", config=inner)])
    assert inside_changes(_graph([]), new) == [
        "added node g (group)",
        "added node g.x (condition)", '  expression = "true"',
        "added node g.y (text)", '  text = "t"',
        "added wire g.y:text → g.x:value",
        "added input g.in (text)", "added output g.out (any)",
    ]


def test_a_box_replaced_by_a_plain_node_is_a_removal_and_an_addition():
    inner = {"nodes": [_n("x", "text")], "edges": [], "inputs": [], "outputs": []}
    box = _graph([_n("a", "group", config=inner)])
    plain = _graph([_n("a", "text", config={"text": "hi"})])
    assert inside_changes(box, plain) == ["removed node a (group)", "added node a (text)", '  text = "hi"']
    assert inside_changes(plain, box) == ["removed node a (text)", "added node a (group)", "added node a.x (text)"]


def test_a_group_that_does_not_parse_is_never_diffed_as_json():
    broken = _graph([_n("a", "group", config={"nodes": "not a list"})])
    inner = {"nodes": [_n("x", "text")], "edges": [], "inputs": [], "outputs": []}
    good = _graph([_n("a", "group", config=inner)])
    assert inside_changes(broken, good) == ["removed node a (group)", "added node a (group)", "added node a.x (text)"]
    assert inside_changes(good, broken) == ["removed node a (group)", "added node a (group)",
                                            "  (its inside cannot be read)"]


def test_a_wire_flipped_to_back_is_two_different_lines():
    fwd = _e("a", "text", "b", "value")
    base = _graph([_n("a", "text"), _n("b", "condition")], [fwd])
    new = _graph([_n("a", "text"), _n("b", "condition")], [{**fwd, "back": True}])
    assert inside_changes(base, new) == ["removed wire a:text → b:value", "added wire a:text → b:value (back)"]
