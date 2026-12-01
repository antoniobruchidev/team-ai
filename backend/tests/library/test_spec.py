import pytest
from pydantic import ValidationError

from app.library.spec import LibrarySpec


def make(**over):
    base = dict(
        name="gh-issues", title="GH", description="d", inputs=[{"name": "repo", "description": "r"}],
        outputs=[{"name": "out"}], effect="read", code="out = 1",
    )
    return LibrarySpec(**{**base, **over})


def test_spec_refuses_unpinned_packages_and_bad_names():
    assert make(packages=["requests==2.32.3", "httpx[http2]==0.27.0"]).packages
    for bad in ("requests", "requests>=2", "requests==", "-e .", "requests==1 --index-url x", "requests==1\n"):
        with pytest.raises(ValidationError):
            make(packages=[bad])
    for name in ("Gh Issues", "gh_issues", "", "-x"):
        with pytest.raises(ValidationError):
            make(name=name)
    with pytest.raises(ValidationError):
        make(secrets=["lower"])
    with pytest.raises(ValidationError):
        make(inputs=[{"name": "a b", "description": ""}])
    with pytest.raises(ValidationError):
        make(outputs=[{"name": "o"}, {"name": "o"}])
    with pytest.raises(ValidationError):
        make(effect="delete")


def test_type_key():
    from app.library.spec import LibraryVersion

    v = LibraryVersion(spec=make(), version=3, proposed_by="o", proposed_at=1, approved_by="o", approved_at=1)
    assert v.type_key == "lib:gh-issues@3"


def test_library_spec_network_and_limits():
    assert make().network is False and make().limits == {}
    with pytest.raises(ValidationError):
        make(network=True, limits={"tasks": 300})
    assert make(network=True, limits={"tasks": 100}).limits == {"tasks": 100}


def test_library_spec_lan():
    assert make().lan is False
    assert make(network=True, lan=True).lan is True
    with pytest.raises(ValidationError):
        make(lan=True)


def test_library_spec_host_ports():
    assert make().host_ports == []
    assert make(network=True, host_ports=[8188]).host_ports == [8188]
    with pytest.raises(ValidationError):
        make(host_ports=[8188])
    for bad in (7440, 7441, 0, 70000):
        with pytest.raises(ValidationError):
            make(network=True, host_ports=[bad])
    with pytest.raises(ValidationError):
        make(network=True, host_ports=[8188, 8188])


def test_spec_reserves_the_service_key_prefix_for_new_specs_only():
    with pytest.raises(ValidationError, match="reserved for service keys"):
        make(secrets=["LOCAL_SERVICE_X"])
    base = make().model_dump(mode="json")
    stored = LibrarySpec.model_validate({**base, "secrets": ["LOCAL_SERVICE_X"]}, context={"stored": True})
    assert stored.secrets == ["LOCAL_SERVICE_X"]
