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
