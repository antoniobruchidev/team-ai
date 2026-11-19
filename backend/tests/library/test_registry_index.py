import pytest
from pydantic import ValidationError

from app.library.registry_index import Entry, RegistryError, RegistryIndex, display_name
from app.library.store import LibraryStore


def _filled(path):
    index = RegistryIndex(path)
    index.apply({"runpod": Entry(family="image-render", variant="comfyui")}, {"image-render": "Renders images"})
    return index


def test_missing_file_is_an_empty_registry(tmp_path):
    index = RegistryIndex(tmp_path / "registry.json")
    assert index.entries() == {}
    assert index.families() == {}


def test_apply_then_read_back(tmp_path):
    path = tmp_path / "registry.json"
    index = _filled(path)
    assert index.entry("runpod").family == "image-render"
    assert index.name_for("image-render", "comfyui") == "runpod"
    assert index.name_for("image-render", "nope") is None
    assert index.entry("missing") is None
    fresh = RegistryIndex(path)
    assert fresh.entries() == index.entries()
    assert fresh.families() == {"image-render": "Renders images"}


def test_pair_taken_by_another_name_refused(tmp_path):
    index = _filled(tmp_path / "registry.json")
    with pytest.raises(RegistryError, match=r"image-render\[comfyui\] is already"):
        index.apply({"other": Entry(family="image-render", variant="comfyui")}, {})


def test_same_pair_twice_in_one_apply_refused(tmp_path):
    index = RegistryIndex(tmp_path / "registry.json")
    both = {"a": Entry(family="f", variant="v"), "b": Entry(family="f", variant="v")}
    with pytest.raises(RegistryError, match=r"f\[v\] is already"):
        index.apply(both, {"f": "d"})
    assert index.entries() == {}


def test_name_with_a_different_entry_refused(tmp_path):
    index = _filled(tmp_path / "registry.json")
    with pytest.raises(RegistryError):
        index.apply({"runpod": Entry(family="pdf", variant="x")}, {"pdf": "Pdfs"})


def test_same_entry_again_is_a_noop(tmp_path):
    path = tmp_path / "registry.json"
    index = _filled(path)
    before = path.read_text()
    index.apply({"runpod": Entry(family="image-render", variant="comfyui")}, {})
    assert path.read_text() == before


def test_family_description_is_replaced(tmp_path):
    index = _filled(tmp_path / "registry.json")
    index.apply({}, {"image-render": "New words"})
    assert index.families() == {"image-render": "New words"}


def test_family_needs_a_description(tmp_path):
    index = RegistryIndex(tmp_path / "registry.json")
    with pytest.raises(RegistryError, match="needs a description"):
        index.apply({"a": Entry(family="new", variant="v")}, {})


def test_unsorted_is_not_a_family():
    with pytest.raises(ValidationError):
        Entry(family="unsorted", variant="x")


def test_non_slug_refused():
    with pytest.raises(ValidationError):
        Entry(family="Image_Render", variant="x")
    with pytest.raises(ValidationError):
        Entry(family="ok", variant="")


def test_corrupt_file_reads_empty_and_refuses_writes(tmp_path):
    path = tmp_path / "registry.json"
    path.write_text("{not json")
    index = RegistryIndex(path)
    assert index.entries() == {}
    with pytest.raises(RegistryError, match="cannot be read"):
        index.apply({"a": Entry(family="f", variant="v")}, {"f": "d"})
    assert path.read_text() == "{not json"


def test_display_name():
    assert display_name(Entry(family="template-picker", variant="runpod"), 8) == "template-picker[runpod][v8]"
    assert display_name(None, 3, name="flux2-ref") == "unsorted[flux2-ref][v3]"


def test_registry_file_in_the_library_dir_does_not_break_versions(tmp_path):
    _filled(tmp_path / "registry.json")
    assert LibraryStore(tmp_path).versions() == []


def test_empty_family_description_refused(tmp_path):
    index = RegistryIndex(tmp_path / "registry.json")
    with pytest.raises(RegistryError, match="needs a description"):
        index.check({"a": Entry(family="f", variant="v")}, {"f": "  "})
    with pytest.raises(RegistryError, match="needs a description"):
        index.apply({"a": Entry(family="f", variant="v")}, {"f": ""})
    assert not (tmp_path / "registry.json").exists()


def test_check_on_a_corrupt_file_raises_and_does_not_write(tmp_path):
    path = tmp_path / "registry.json"
    path.write_text("{not json")
    with pytest.raises(RegistryError, match="cannot be read"):
        RegistryIndex(path).check({"a": Entry(family="f", variant="v")}, {"f": "d"})
    assert path.read_text() == "{not json"
    assert [p.name for p in tmp_path.iterdir()] == ["registry.json"]


# --- final review fixes ---

def test_wrong_shape_json_reads_empty_and_refuses_writes(tmp_path):
    path = tmp_path / "registry.json"
    for text in ("[]", '{"families": []}'):
        path.write_text(text)
        index = RegistryIndex(path)
        assert index.entries() == {}
        assert index.families() == {}
        with pytest.raises(RegistryError, match="cannot be read"):
            index.apply({"a": Entry(family="f", variant="v")}, {"f": "d"})
        assert path.read_text() == text


def test_move_changes_an_entry(tmp_path):
    index = _filled(tmp_path / "registry.json")
    moved = {"runpod": Entry(family="pods", variant="runpod")}
    index.check(moved, {"pods": "Pods"}, move=True)
    index.apply(moved, {"pods": "Pods"}, move=True)
    assert index.entry("runpod") == Entry(family="pods", variant="runpod")
    # the old pair is free again
    index.apply({"other": Entry(family="image-render", variant="comfyui")}, {})
    assert index.name_for("image-render", "comfyui") == "other"


def test_move_onto_a_pair_held_by_another_name_refused(tmp_path):
    index = _filled(tmp_path / "registry.json")
    index.apply({"flux": Entry(family="image-render", variant="flux")}, {})
    with pytest.raises(RegistryError, match=r"image-render\[flux\] is already flux"):
        index.apply({"runpod": Entry(family="image-render", variant="flux")}, {}, move=True)
    assert index.entry("runpod") == Entry(family="image-render", variant="comfyui")


def test_move_two_names_swapping_pairs(tmp_path):
    index = _filled(tmp_path / "registry.json")
    index.apply({"flux": Entry(family="image-render", variant="flux")}, {})
    swap = {"runpod": Entry(family="image-render", variant="flux"),
            "flux": Entry(family="image-render", variant="comfyui")}
    index.apply(swap, {}, move=True)
    assert index.entries() == swap


def test_without_move_a_different_entry_is_still_refused(tmp_path):
    index = _filled(tmp_path / "registry.json")
    with pytest.raises(RegistryError, match="is already image-render"):
        index.check({"runpod": Entry(family="pods", variant="runpod")}, {"pods": "Pods"})


def test_remove_drops_an_entry_and_its_family_when_unused(tmp_path):
    index = _filled(tmp_path / "registry.json")
    index.remove("runpod")
    assert index.entry("runpod") is None
    assert index.families() == {}  # no other name used image-render
    index.remove("missing")  # nothing to remove: no error


def test_write_error_becomes_a_registry_error(tmp_path, monkeypatch):
    index = RegistryIndex(tmp_path / "registry.json")

    def boom(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr("app.library.registry_index.os.replace", boom)
    with pytest.raises(RegistryError, match="disk full"):
        index.apply({"a": Entry(family="f", variant="v")}, {"f": "d"})
    assert list(tmp_path.iterdir()) == []


def test_family_and_variant_capped_at_64():
    Entry(family="f" * 64, variant="v" * 64)
    with pytest.raises(ValidationError):
        Entry(family="f" * 65, variant="v")
    with pytest.raises(ValidationError):
        Entry(family="f", variant="v" * 65)


def test_unreadable_file_logs_one_warning(tmp_path, caplog):
    path = tmp_path / "registry.json"
    path.write_text("{not json")
    index = RegistryIndex(path)
    with caplog.at_level("WARNING", logger="app.library.registry_index"):
        index.entries()
        index.families()
    warnings = [r for r in caplog.records if r.name == "app.library.registry_index"]
    assert len(warnings) == 1
    assert "registry.json cannot be read" in warnings[0].getMessage()
