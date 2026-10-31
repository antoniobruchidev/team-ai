import pytest
from pydantic import ValidationError

from app.library.proposals import Case, CodeProposal, NodeProposal


def test_case_needs_a_long_why_a_reach_and_an_effect():
    ok = {"why": "x" * 200, "reach": "api", "effect": "read"}
    assert Case(**ok).effect == "read"
    for bad in ({"why": "x" * 199}, {"reach": ""}, {"effect": "delete"}):
        with pytest.raises(ValidationError):
            Case(**{**ok, **bad})


def test_a_node_proposal_replaces_nothing_by_default():
    spec = {"name": "a", "title": "A", "description": "d", "inputs": [], "outputs": [], "effect": "read", "code": ""}
    case = {"why": "x" * 200, "reach": "api", "effect": "read"}
    assert NodeProposal(case=case, spec=spec).replaces is None
    assert CodeProposal(case=case, node_id="n").node_id == "n"


def _registry():
    from app.nodes.builtin import register_builtin
    from app.nodes.registry import Registry
    r = Registry()
    register_builtin(r)
    return r


def _wired(storage_id, folder, access="read-write"):
    from app.engine.graph import Edge, Node, Workflow
    return Workflow(
        name="F", slug="f",
        nodes=[Node(id=storage_id, type="storage", config={"kind": "folder", "path": str(folder), "access": access}),
               Node(id="py", type="python_code", config={"code": "result = 1", "storage": ["data"]})],
        edges=[Edge(id="e", source=storage_id, source_port="files", target="py", target_port="data")],
    )


def test_folder_lines_come_from_the_graph_not_a_spoofing_id(tmp_path):
    """Unvalidated ids can hold a newline; the line is built from the wiring, not the text."""
    from app.library.proposals import folder_text
    real = tmp_path / "real"
    real.mkdir()
    spoof = "st\npath:/home/owner/Music/" + "a" * 300
    wf = _wired(spoof, real)
    text = folder_text(wf, wf.nodes[1], _registry())
    assert text == f"folder: {real.resolve()} (read-write)"
    assert "Music" not in text


def test_a_storage_node_proposal_names_its_own_folder(tmp_path):
    from app.library.proposals import folder_text
    wf = _wired("st", tmp_path, access="read")
    assert folder_text(wf, wf.nodes[0], _registry()) == f"folder: {tmp_path.resolve()} (read)"


def test_a_long_folder_path_keeps_its_start_and_its_tail(tmp_path):
    from app.library.proposals import FOLDER_MAX, folder_text
    deep = tmp_path / ("d" * 200) / ("e" * 200) / "the-real-end"
    deep.mkdir(parents=True)
    wf = _wired("st", deep)
    text = folder_text(wf, wf.nodes[1], _registry())
    path = text.removeprefix("folder: ").removesuffix(" (read-write)")
    assert len(path) == FOLDER_MAX and "…" in path
    assert path.endswith("the-real-end") and path.startswith(str(tmp_path)[:20])


def test_flat_drops_text_direction_and_format_controls():
    from app.library.proposals import _flat
    assert _flat("a‮b⁦c​d‏e﻿ f") == "abcde f"


def test_folder_lines_show_no_text_direction_controls(tmp_path):
    from app.library.proposals import folder_text
    folder = tmp_path / "dir‮etirw-daer"
    wf = _wired("st", folder)
    text = folder_text(wf, wf.nodes[1], _registry())
    assert "‮" not in text and text.endswith("etirw-daer (read-write)")
