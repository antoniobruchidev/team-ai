"""An upgrade keeps the person's settings and brings in what the new release ships."""
import stat
import subprocess

import pytest
import yaml

from app.installer import merge
from app.installer.merge import merge_entries, merge_settings
from app.installer.system import StepFailed
from app.providers.catalog import Catalog
from app.services.catalog import ServiceCatalog

from .fakes import FakeSystem

MODELS = """\
# Shipped comment.
providers:
  one: {kind: openai_compat, base_url: "https://one.example"}
  two: {kind: openai_compat, base_url: "https://two.example"}
models:
  - {id: small, provider: one, input_per_m: 1.0}
  - {id: large, provider: one, input_per_m: 5.0}
  - {id: small, provider: two, input_per_m: 2.0}
"""
NEW_MODELS = """\
# New shipped comment.
providers:
  one: {kind: openai_compat, base_url: "https://one.example/v2"}
  two: {kind: openai_compat, base_url: "https://two.example"}
models:
  - {id: newest, provider: one, input_per_m: 9.0}
  - {id: small, provider: one, input_per_m: 0.5}
  - {id: large, provider: one, input_per_m: 4.0}
  - {id: small, provider: two, input_per_m: 2.5}
"""
SERVICES = "# How to write one.\nservices: {}\n"


@pytest.mark.parametrize("mine, new, expected", [
    ({"a": 1, "b": 2}, {"a": 1, "b": 2, "c": 3}, {"a": 1, "b": 2, "c": 3}),
    ({"a": 9, "b": 2}, {"a": 1, "b": 5}, {"a": 9, "b": 5}),  # one changed by the person, one shipped
    ({"a": 9, "b": 2}, {"a": 7, "b": 2}, {"a": 9, "b": 2}),  # both changed it: the person's
    ({"b": 2}, {"a": 7, "b": 2}, {"b": 2}),  # removed by the person, changed by the release
    ({"a": 1, "b": 2}, {"b": 2}, {"b": 2}),  # no longer shipped, and never touched
    ({"a": 9, "b": 2}, {"b": 2}, {"b": 2, "a": 9}),  # no longer shipped, but the person's now
    ({"a": 1, "b": 2, "x": 4}, {"a": 1, "b": 2, "x": 8}, {"a": 1, "b": 2, "x": 4}),  # both added it
])
def test_merge_entries(mine, new, expected):
    assert merge_entries({"a": 1, "b": 2}, mine, new) == expected


class Git(FakeSystem):
    """Runs git and cp for real, in the test's own folders."""

    def run(self, argv, **kwargs):
        if argv[0].removeprefix("/bin/") not in ("git", "cp"):  # a Mac's cp by its whole path
            return super().run(argv, **kwargs)
        self.calls.append(" ".join(argv))
        return super(FakeSystem, self).run(argv, **kwargs)


def git(folder, *argv):
    subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@example.com", "-C", folder, *argv],
                   check=True, capture_output=True)


@pytest.fixture
def two(paths):
    """The installed release, committed, and the new one beside it."""
    for folder, models in ((paths.app, MODELS), (paths.next, NEW_MODELS)):
        (folder / "config").mkdir(parents=True)
        (folder / "config/models.yaml").write_text(models)
        (folder / "config/external-resources.yaml").write_text(SERVICES)
    git(paths.app, "init", "-q")
    git(paths.app, "add", "config")
    git(paths.app, "commit", "-qm", "release")
    return paths


def prices(paths):
    catalog = Catalog(paths.next / "config/models.yaml")
    assert not catalog.errors
    return {(m.provider, m.id): m.input_per_m for m in catalog.models}


def test_files_never_touched_are_the_shipped_ones(two):
    merge_settings(Git(), two)
    assert (two.next / "config/models.yaml").read_text() == NEW_MODELS
    assert (two.next / "config/external-resources.yaml").read_text() == SERVICES


def test_a_price_changed_by_the_person_survives_and_the_rest_is_new(two):
    mine = yaml.safe_load(MODELS)
    mine["models"][0]["input_per_m"] = 0.0
    del mine["models"][1]
    (two.app / "config/models.yaml").write_text("# Edited by Settings.\n" + yaml.safe_dump(mine))
    merge_settings(Git(), two)
    assert prices(two) == {("one", "newest"): 9.0, ("one", "small"): 0.0, ("two", "small"): 2.5}
    text = (two.next / "config/models.yaml").read_text()
    assert text.startswith("# Edited by Settings.\n")
    assert yaml.safe_load(text)["providers"]["one"]["base_url"] == "https://one.example/v2"


def test_a_service_the_person_added_survives(two):
    (two.app / "config/external-resources.yaml").write_text(
        "providers: {mine: {title: Mine, key: MINE_KEY}}\n"
        "services: {pages: {title: Pages, charge: unit, unit: page, price: 1.5, provider: mine}}\n")
    merge_settings(Git(), two)
    catalog = ServiceCatalog(two.next / "config/external-resources.yaml", two.next / "config/none.yaml")
    assert not catalog.errors and catalog.services["pages"].price == 1.5


def test_the_persons_own_files_are_copied_as_they_are(two):
    (two.app / ".env").write_text("OPENAI_API_KEY=mine\n")
    (two.app / ".env").chmod(0o600)
    (two.app / "config/local-models.yaml").write_text("local")
    agents = two.app / ".claude/agents/teamai"
    agents.mkdir(parents=True)
    (agents / "box.md").write_text("agent")
    for _ in range(2):  # an upgrade that was refused runs it again
        merge_settings(Git(), two)
    assert (two.next / ".env").read_text() == "OPENAI_API_KEY=mine\n"
    assert stat.S_IMODE((two.next / ".env").stat().st_mode) == 0o600
    assert (two.next / "config/local-models.yaml").read_text() == "local"
    assert [p.name for p in (two.next / ".claude/agents/teamai").iterdir()] == ["box.md"]


def test_an_upgrade_closes_settings_that_were_open(two):
    (two.app / ".env").write_text("OPENAI_API_KEY=mine\n")
    (two.app / ".env").chmod(0o644)
    merge_settings(Git(), two)
    assert [stat.S_IMODE((folder / ".env").stat().st_mode) for folder in (two.app, two.next)] == [0o600, 0o600]


def test_settings_that_cannot_be_read_stop_it_and_name_the_file(two):
    (two.app / "config/models.yaml").write_text("models: [")
    with pytest.raises(StepFailed, match="config/models.yaml"):
        merge_settings(Git(), two)


def test_a_program_that_is_no_checkout_stops_it(two):
    system = FakeSystem(results={f"git -C {two.app} show": merge_result(128)})
    with pytest.raises(StepFailed, match="not a git repository"):
        merge_settings(system, two)


def merge_result(code):
    from app.installer.system import Result
    return Result(code, "", "fatal: not a git repository")


def test_the_module_reads_the_two_files_that_settings_can_change():
    assert merge.SHARED == ("config/models.yaml", "config/external-resources.yaml")
