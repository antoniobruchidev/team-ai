from app.engine.graph import Node, Workflow, validate
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry


def _reg():
    reg = Registry()
    register_builtin(reg)
    return reg


def _issues(node):
    wf = Workflow(
        name="x", slug="x", edges=[],
        nodes=[Node(id="goal", type="goal"), Node(id="operator", type="operator"), node],
    )
    return validate(wf, _reg())[1]


def test_validate_reports_bad_condition_expression():
    issues = _issues(Node(id="c", type="condition", config={"expression": "().__class__"}))
    hit = [i for i in issues if i.node_id == "c"]
    assert len(hit) == 1 and hit[0].level == "error"
    assert hit[0].message.startswith("expression: expression error:")


def test_validate_reports_bad_loop_and_guard_expressions():
    issues = _issues(Node(id="l", type="loop", config={"until": "9**9"}))
    assert [i.message for i in issues if i.node_id == "l"][0].startswith("until: ")
    issues = _issues(Node(id="g", type="guard", config={
        "rules": [{"expression": "True", "message": "m"}, {"expression": "[x for x in value]", "message": "m"}],
    }))
    assert [i.message for i in issues if i.node_id == "g"][0].startswith("rules[1].expression: ")


def test_validate_accepts_good_expressions():
    issues = _issues(Node(id="l", type="loop", config={"until": "score >= 8"}))
    assert not [i for i in issues if i.node_id == "l"]


def test_storage_port_strict():
    from app.engine.graph import Edge
    def issues(port):
        wf = Workflow(
            name="x", slug="x",
            nodes=[Node(id="goal", type="goal"), Node(id="operator", type="operator"),
                   Node(id="s", type="storage"),
                   Node(id="p", type="python_code", config={"storage": ["vault"]})],
            edges=[Edge(id="e", source="s", source_port="files", target="p", target_port=port)],
        )
        return [i.message for i in validate(wf, _reg())[1] if i.edge_id == "e"]
    assert issues("input") == ["type mismatch: storage -> any"]
    assert issues("vault") == []


def test_node_ids_hold_no_control_characters():
    for bad in ("st\npath:/x", "a\tb", "a\x00b", "a\rb", "a\x7fb", "a\u202eb", "a\u2066b", "a\u200fb"):
        hit = [i for i in _issues(Node(id=bad, type="text", config={"text": "x"})) if i.node_id == bad]
        assert hit and hit[0].level == "error", repr(bad)
        assert hit[0].message == "node id holds a control character"
    assert not [i for i in _issues(Node(id="text-1 ü", type="text", config={"text": "x"})) if i.level == "error"]


def _wf(node):
    return Workflow(
        name="x", slug="x", edges=[],
        nodes=[Node(id="goal", type="goal"), Node(id="operator", type="operator"), node],
    )


def test_a_new_app_node_saves_and_only_a_run_asks_for_its_program():
    """A just-added App node has no program yet: saving the workflow must work (the owner and the
    Operator fill the settings in afterwards); starting a run is what refuses it."""
    node = Node(id="a", type="app_service")
    saved = [i for i in validate(_wf(node), _reg())[1] if i.node_id == "a"]
    assert [i.level for i in saved] == ["warning"]
    assert "program" in saved[0].message
    run = [i for i in validate(_wf(node), _reg(), for_run=True)[1] if i.node_id == "a"]
    assert [i.level for i in run] == ["error"]


def test_a_new_docker_node_saves_without_an_image_or_podman():
    from app.nodes.builtin import docker_service

    before = docker_service._podman_status
    docker_service._podman_status = "rootless Podman is not set up for harness-operator"
    try:
        node = Node(id="d", type="docker_service")
        saved = [i for i in validate(_wf(node), _reg())[1] if i.node_id == "d"]
        assert saved and all(i.level == "warning" for i in saved)
        run = [i for i in validate(_wf(node), _reg(), for_run=True)[1] if i.node_id == "d"]
        assert run and all(i.level == "error" for i in run)
    finally:
        docker_service._podman_status = before


def test_a_wrong_program_is_still_an_error_on_save():
    node = Node(id="a", type="app_service", config={"program": "relative/app"})
    saved = [i for i in validate(_wf(node), _reg())[1] if i.node_id == "a"]
    assert [i.level for i in saved] == ["error"]


# --- a Storage node is a container's or code's, and one container's ---------------

def _storage_wf(*targets, docker_wired=True):
    """Storage s wired into each (node, port) of `targets`; docker nodes have one volume `data`."""
    from app.engine.graph import Edge
    nodes = [Node(id="goal", type="goal"), Node(id="operator", type="operator"), Node(id="s", type="storage")]
    edges = []
    for nid, typ, port in targets:
        cfg = ({"image": "x", "ports": [], "volumes": [{"port": "data", "path": "/d"}]}
               if typ == "docker_service" else {"storage": ["vault"]})
        nodes.append(Node(id=nid, type=typ, config=cfg))
        if docker_wired or typ != "docker_service":
            edges.append(Edge(id=f"e-{nid}", source="s", source_port="files", target=nid, target_port=port))
    return Workflow(name="x", slug="x", nodes=nodes, edges=edges)


def _on(wf, node_id, **kw):
    return [(i.level, i.message) for i in validate(wf, _reg(), **kw)[1] if i.node_id == node_id]


def test_a_storage_wired_into_a_container_and_code_is_refused():
    wf = _storage_wf(("d", "docker_service", "data"), ("p", "python_code", "vault"))
    assert ("error", "a Storage node wired into a Docker service cannot also be wired into code") in _on(wf, "s")


def test_a_storage_for_one_container_or_for_code_alone_is_fine():
    assert not [m for _, m in _on(_storage_wf(("d", "docker_service", "data")), "s")]
    assert not [m for _, m in _on(_storage_wf(("p", "python_code", "vault")), "s")]


def test_a_storage_wired_into_two_docker_services_is_refused():
    wf = _storage_wf(("d1", "docker_service", "data"), ("d2", "docker_service", "data"))
    assert ("error", "a Storage node can be mounted by one Docker service only") in _on(wf, "s")


def test_a_volume_with_nothing_wired_is_a_warning_when_saving_and_an_error_when_running():
    wf = _storage_wf(("d", "docker_service", "data"), docker_wired=False)
    msg = "volume data: nothing is wired into it"
    assert ("warning", msg) in _on(wf, "d")
    assert ("error", msg) in _on(wf, "d", for_run=True)


def test_a_wired_volume_has_no_nothing_wired_issue():
    wf = _storage_wf(("d", "docker_service", "data"))
    assert not [m for _, m in _on(wf, "d") if "nothing is wired" in m]
