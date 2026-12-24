import io
import json
import tarfile
import time
import tomllib
from importlib import metadata

import pytest

from app.config import REPO
from app.engine.codegate import code_hash
from app.library.node import library_node_type
from app.library.spec import LibrarySpec, MasterSpec
from app.packager.build import PackageRefused, build_package, default_webhook
from app.packager.unit import UNIT_TEMPLATE, render_unit
from app.services.catalog import LocalServiceInfo, ServiceInfo

ROOT = "teamai-package/"
GOAL = {"id": "goal", "type": "goal", "config": {"objective": "x", "criteria": ["y"]}}
OPERATOR = {"id": "operator", "type": "operator"}
VALUES = {
    "secret": "sk-secret-7f3a91c2d4e85b60",
    "destination": "dest-secret-b1e94d07a2c35f88",
    "provider": "prov-key-0c8d2e6a91f4b375",
    "env_key": "env-key-5e2a8b13c70d94f6",
    "webhook_secret": "hook-secret-9a4c61e0d3b72f85",
}


def _edge(i, s, sp, t, tp):
    return {"id": f"e{i}", "source": s, "source_port": sp, "target": t, "target_port": tp}


def _save(client, name, nodes, edges=()):
    wf = client.post("/api/workflows", json={"name": name}).json()
    wf["nodes"], wf["edges"] = [GOAL, OPERATOR, *nodes], list(edges)
    r = client.put(f"/api/workflows/{wf['slug']}", json=wf)
    assert r.status_code == 200, r.text
    return r.json()["workflow"]


def _approve(client, slug):
    state = client.app.state
    wf = state.workflow_store.load(slug)
    from app.engine.codegate import node_texts
    client.portal.call(state.code_gate.approve, [t for _, ts in node_texts(wf, state.registry) for t in ts], "test")


def _add_library(client, spec, proposal=None, by="o"):
    state = client.app.state
    version = state.library.add(spec, proposal=proposal, proposed_by=by, proposed_at=1, approved_by=by)
    state.registry.register_library(library_node_type(
        version, state.library_envs, state.registry, state.secrets, state.service_catalog))
    return version


def _lib_spec(name="pdf-tool", **over):
    return LibrarySpec(**{
        "name": name, "title": "T", "description": "d", "inputs": [{"name": "inp", "description": "i"}],
        "outputs": [{"name": "out"}], "effect": "read", "code": "out = 1", **over})


HOOK = {"id": "hook", "type": "webhook_input", "config": {}}


def _simple(client, name="Plain"):
    wf = _save(client, name, [
        {"id": "hook", "type": "webhook_input", "config": {}},
        {"id": "t", "type": "text", "config": {"text": "hi"}},
    ])
    _approve(client, wf["slug"])
    return wf


def _build(client, slug, **kw):
    return client.portal.call(lambda: build_package(client.app.state, slug, **kw))


def _extract(client, record):
    path = client.app.state.settings.data_dir / "packages" / record.slug / f"v{record.version}.tar.gz"
    out = {}
    with tarfile.open(path) as tar:
        for m in tar.getmembers():
            if m.isfile():
                out[m.name] = tar.extractfile(m).read()
    return out


def _write(client, files, name):
    path = client.app.state.settings.data_dir / "x" / name.replace("/", "_")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(files[ROOT + name])
    return path


def test_archive_has_the_layout(client):
    wf = _simple(client)
    files = _extract(client, _build(client, wf["slug"]))
    for name in ("manifest.json", "workflow.json", "profiles.json", "services.yaml", "config/models.yaml",
                 "engine/requirements.txt", "teamai-package.service", "engine/app/main.py",
                 "engine/app/packager/build.py"):
        assert ROOT + name in files, name
    assert not any("__pycache__" in n or n.endswith(".pyc") for n in files)
    reqs = files[ROOT + "engine/requirements.txt"].decode().splitlines()
    assert any(line.startswith("fastapi==") for line in reqs) and any(line.startswith("uvicorn[standard]==") for line in reqs)
    assert "{python}" in files[ROOT + "teamai-package.service"].decode()
    saved = json.loads(files[ROOT + "workflow.json"])
    assert {n["id"] for n in saved["nodes"]} >= {"operator", "hook", "t"}
    from app.providers.catalog import Catalog
    assert Catalog(_write(client, files, "config/models.yaml")).errors == {}


def test_packaging_needs_no_installed_teamai(client, monkeypatch):
    """The installer's Python environment holds the dependencies only, so TeamAI itself has no metadata."""
    version = metadata.version

    def only_the_dependencies(name):
        if name == "harness-canvas-backend":
            raise metadata.PackageNotFoundError(name)
        return version(name)

    monkeypatch.setattr(metadata, "version", only_the_dependencies)
    wf = _simple(client)
    record = _build(client, wf["slug"])
    project = tomllib.loads((REPO / "backend/pyproject.toml").read_text())["project"]
    assert record.manifest["teamai_version"] == project["version"]


def test_no_secret_value_in_the_archive(client):
    state = client.app.state
    _add_library(client, _lib_spec(secrets=["LIB_SECRET"]))
    state.secrets.set("LIB_SECRET", VALUES["secret"])
    state.destinations.put("crm", "https://hooks.example.com/in", VALUES["destination"])
    keys = state.settings.tokens_dir / "provider-keys"
    keys.mkdir(parents=True, exist_ok=True)
    (keys / "anthropic").write_text(VALUES["provider"])
    state.settings.env_file.write_text(f"OPENAI_API_KEY={VALUES['env_key']}\n")
    (state.settings.tokens_dir / "webhook-secrets.json").write_text(json.dumps({"intake": VALUES["webhook_secret"]}))
    VALUES_ALL = [*VALUES.values(), state.tokens.owner_token(), state.tokens.remote_token(),
                  state.tokens.issue_operator("leaky")]
    wf = _save(client, "Leaky", [
        {"id": "hook", "type": "webhook_input", "config": {}},
        {"id": "lib", "type": "lib:pdf-tool@1", "config": {}},
        {"id": "post", "type": "webhook_post", "config": {"destination": "crm"}},
        {"id": "llm", "type": "llm_call", "config": {"provider": "anthropic", "model": "m"}},
    ])
    _approve(client, wf["slug"])
    record = _build(client, wf["slug"])
    assert record.manifest["secrets"] == ["LIB_SECRET"]
    files = _extract(client, record)
    assert len(files) > 20
    for value in VALUES_ALL:
        assert len(value) > 16
        for name, data in files.items():
            assert value.encode() not in data, f"{name} holds a secret value"
    raw = (state.settings.data_dir / "packages" / "leaky" / "v1.tar.gz").read_bytes()
    assert len(raw) == record.size


def test_manifest_lists_names_and_hashes(client):
    state = client.app.state
    state.service_catalog.services["pdf-parse"] = ServiceInfo(
        id="pdf-parse", charge="unit", unit="page", price=1, key="PDF_KEY", sites=["api.example.com"])
    _add_library(client, _lib_spec(secrets=["LIB_SECRET"], services=["pdf-parse"], effect="write", network=True))
    state.destinations.put("crm", "https://hooks.example.com/in", "s")
    assert client.put("/api/agent-profiles/watch", json={"actions": []}).status_code == 200
    code = "result = 'x'"
    wf = _save(client, "Many Things", [
        {"id": "hook", "type": "webhook_input", "config": {}},
        {"id": "py", "type": "python_code", "config": {"code": code}},
        {"id": "lib", "type": "lib:pdf-tool@1", "config": {}},
        {"id": "post", "type": "webhook_post", "config": {"destination": "crm"}},
        {"id": "step", "type": "agent_step", "config": {"profile": "watch", "instructions": "do"}},
        {"id": "store", "type": "storage", "config": {"kind": "managed"}},
        {"id": "llm", "type": "llm_call", "config": {"provider": "anthropic", "model": "m"}},
    ])
    _approve(client, wf["slug"])
    m = _build(client, wf["slug"], webhook="intake").manifest
    assert m["format"] == 1 and m["slug"] == "many-things" and m["name"] == "Many Things"
    assert m["package_version"] == 1 and m["workflow_revision"] == wf["revision"]
    assert m["python"] == ">=3.12" and m["webhook"] == "intake"
    assert {"path": "py", "type": "python_code"} in m["nodes"]
    assert m["library"] == ["lib:pdf-tool@1"]
    assert m["services"] == [{"id": "pdf-parse", "sites": ["api.example.com"]}]
    assert m["secrets"] == ["LIB_SECRET", "PDF_KEY"]
    assert m["providers"] == ["anthropic"] and m["destinations"] == ["crm"]
    assert m["writes"] == ["lib"] and m["storage"] == ["store"]
    assert m["agents"] == {"steps": ["step"], "boxes": [], "profiles": ["watch"], "actions_offered": ["rerun_step"]}
    from app.engine.codegate import node_texts
    texts = [t for _, ts in node_texts(state.workflow_store.load(wf["slug"]), state.registry) for t in ts]
    assert any(code in t for t in texts)
    assert m["code_hashes"] == sorted({code_hash(t) for t in texts})
    assert isinstance(m["built_at"], float)
    assert _build(client, wf["slug"]).manifest["webhook"] == default_webhook("many-things") == "many-things"


def test_masters_are_resolved_recursively(client):
    state = client.app.state
    _add_library(client, _lib_spec("inner", secrets=["INNER_KEY"]))
    master = MasterSpec(name="outer", title="O", description="d", graph={
        "nodes": [{"id": "a", "type": "lib:inner@1"}], "edges": [], "inputs": [], "outputs": []})
    _add_library(client, master)
    wf = _save(client, "Nested", [
        {"id": "hook", "type": "webhook_input", "config": {}}, {"id": "m", "type": "lib:outer@1", "config": {}}])
    _approve(client, wf["slug"])
    record = _build(client, wf["slug"])
    files = _extract(client, record)
    assert record.manifest["library"] == ["lib:inner@1", "lib:outer@1"]
    assert ROOT + "library/inner/v1.json" in files and ROOT + "library/outer/v1.json" in files
    assert record.manifest["secrets"] == ["INNER_KEY"]


def test_library_files_hold_no_proposal(client):
    from app.library.spec import LibraryVersion
    _add_library(client, _lib_spec(), proposal={"talk": "private words"}, by="someone")
    wf = _save(client, "Lib", [HOOK, {"id": "lib", "type": "lib:pdf-tool@1", "config": {}}])
    _approve(client, wf["slug"])
    raw = _extract(client, _build(client, wf["slug"]))[ROOT + "library/pdf-tool/v1.json"]
    assert "proposal" not in json.loads(raw) and b"private words" not in raw and b"someone" not in raw
    assert LibraryVersion.model_validate_json(raw).version == 1


OWNER_MODELS = (
    "providers:\n"
    "  mine:\n    kind: openai_compat\n    base_url: https://llm.example.com/v1\n    api_key_env: MINE_KEY\n"
    "  spare:\n    kind: openai_compat\n    base_url: https://spare.example.com/v1\n"
    "  home:\n    kind: openai_compat\n    base_url: http://127.0.0.1:9999/v1\n"
    "  tail:\n    kind: openai_compat\n    base_url: https://machine.tailnet-name.ts.net/v1\n"
    "  cgnat:\n    kind: openai_compat\n    base_url: http://100.100.1.2:8080/v1\n"
    "  creds:\n    kind: openai_compat\n    base_url: https://user:pass@creds.example.com/v1\n"
    "models:\n  - {id: big, provider: mine, input_per_m: 1.5, output_per_m: 2}\n"
    "  - {id: small, provider: home}\n  - {id: s, provider: spare}\n  - {id: t, provider: tail}\n"
    "  - {id: c, provider: creds}\n  - {id: g, provider: cgnat}\n")


def _owner_models(client):
    state = client.app.state
    state.settings.local_models_yaml.write_text(OWNER_MODELS)
    state.catalog_store.reload()


def _llm(provider, model):
    return {"id": "llm", "type": "llm_call", "config": {"provider": provider, "model": model}}


def _shipped_catalog(client, raw):
    from app.providers.catalog import Catalog
    path = client.app.state.settings.data_dir / "pkg-models.yaml"
    path.write_bytes(raw)
    loaded = Catalog(path)
    assert loaded.errors == {}
    return loaded


def test_models_yaml_holds_the_shared_providers_and_the_owner_ones_used(client):
    from app.providers.catalog import Catalog
    _owner_models(client)
    wf = _save(client, "Uses Mine", [HOOK, _llm("mine", "big")], [_edge(1, "hook", "body", "llm", "input")])
    _approve(client, wf["slug"])
    raw = _extract(client, _build(client, wf["slug"]))[ROOT + "config/models.yaml"]
    loaded = _shipped_catalog(client, raw)
    shared = Catalog(client.app.state.settings.models_yaml)
    for name, cfg in shared.providers.items():  # the shared ones ship, as the public file has them
        if not cfg.local:
            assert loaded.providers[name] == cfg, name
    assert "local" not in loaded.providers  # the shared catalog's localhost one stays home
    assert loaded.providers["mine"].api_key_env == "MINE_KEY" and loaded.find("mine", "big").input_per_m == 1.5
    for gone in ("spare", "home", "tail", "cgnat", "creds"):  # the owner's, unused or on the owner's network
        assert gone not in loaded.providers and not any(m.provider == gone for m in loaded.models), gone
    for text in (b"127.0.0.1", b"ts.net", b"100.100", b"user:pass", b"spare"):
        assert text not in raw, text


@pytest.mark.parametrize("provider, reason", [
    ("tail", "the local model is on the owner's machine"),
    ("cgnat", "the local model is on the owner's machine"),
    ("creds", "provider creds's address carries a user name or password: it cannot ship"),
])
def test_a_workflow_on_an_owner_network_or_userinfo_provider_is_refused(client, provider, reason):
    _owner_models(client)
    wf = _save(client, f"Uses {provider}", [HOOK, _llm(provider, "x")], [_edge(1, "hook", "body", "llm", "input")])
    _approve(client, wf["slug"])
    with pytest.raises(PackageRefused) as err:
        _build(client, wf["slug"])
    assert err.value.problems == [f"llm (llm_call): {reason}"]


def test_engine_git_records_head_and_dirty(tmp_path):
    import subprocess
    from app.packager.build import _engine_git
    app_dir = tmp_path / "backend" / "app"
    app_dir.mkdir(parents=True)
    assert _engine_git(app_dir) is None  # no git here
    (app_dir / "a.py").write_text("x = 1")
    (tmp_path / "README").write_text("outside backend/app")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run([*git, "add", "."], cwd=tmp_path, check=True)
    subprocess.run([*git, "commit", "-qm", "one"], cwd=tmp_path, check=True)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, capture_output=True, text=True).stdout.strip()
    assert _engine_git(app_dir) == {"head": head, "dirty": False}
    (tmp_path / "README").write_text("changed, but not the engine")
    assert _engine_git(app_dir) == {"head": head, "dirty": False}
    (app_dir / "a.py").write_text("x = 2")
    assert _engine_git(app_dir) == {"head": head, "dirty": True}


def test_the_manifest_records_engine_git(client):
    import re
    wf = _simple(client, "Git Head")
    manifest = _build(client, wf["slug"]).manifest
    git = manifest["engine_git"]
    assert git is None or (re.fullmatch(r"[0-9a-f]{40,64}", git["head"]) and isinstance(git["dirty"], bool))


def test_engine_files_are_tracked_files_only(tmp_path):
    import subprocess
    from app.packager.build import _engine_files
    app_dir = tmp_path / "backend" / "app"
    app_dir.mkdir(parents=True)
    (app_dir / "good.py").write_text("x = 1")
    (app_dir / "tracked.env").write_text("T=1")
    outside = tmp_path / "outside.py"
    outside.write_text("secret = 1")
    (app_dir / "link.py").symlink_to(outside)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "backend/app/good.py", "backend/app/tracked.env"], cwd=tmp_path, check=True)
    (app_dir / "x.env").write_text("K=secret")
    (app_dir / "y.py.bak").write_text("old")
    (app_dir / "late.py").write_text("untracked")
    names = {n for n, _ in _engine_files(app_dir)}
    assert names == {"engine/app/good.py", "engine/app/tracked.env"}


def test_engine_files_fall_back_to_python_suffixes_without_git(tmp_path):
    from app.packager.build import _engine_files
    app_dir = tmp_path / "backend" / "app"
    (app_dir / "__pycache__").mkdir(parents=True)
    (app_dir / "sub").mkdir()
    (app_dir / "good.py").write_text("x = 1")
    (app_dir / "sub" / "deep.py").write_text("x = 2")
    (app_dir / "__pycache__" / "good.cpython-313.pyc").write_text("b")
    (app_dir / "__pycache__" / "mod.py").write_text("c")
    (app_dir / "x.env").write_text("K=secret")
    (app_dir / "y.py.bak").write_text("old")
    outside = tmp_path / "outside.py"
    outside.write_text("secret = 1")
    (app_dir / "link.py").symlink_to(outside)
    assert {n for n, _ in _engine_files(app_dir)} == {"engine/app/good.py", "engine/app/sub/deep.py"}


def test_boxed_nodes_reach_the_manifest(client):
    state = client.app.state
    state.destinations.put("crm", "https://hooks.example.com/in", "s")
    assert client.put("/api/agent-profiles/watch", json={"actions": []}).status_code == 200
    _add_library(client, _lib_spec("writer", effect="write"))
    inner = [
        {"id": "llm", "type": "llm_call", "config": {"provider": "anthropic", "model": "m"}},
        {"id": "post", "type": "webhook_post", "config": {"destination": "crm"}},
        {"id": "store", "type": "storage", "config": {"kind": "managed"}},
        {"id": "w", "type": "lib:writer@1", "config": {}},
    ]
    group = {"id": "box", "type": "group", "config": {"nodes": inner, "edges": [], "inputs": [], "outputs": []},
             "agent": {"profile": "watch", "instructions": "mind it"}}
    wf = _save(client, "Boxed", [HOOK, group])
    _approve(client, wf["slug"])
    m = _build(client, wf["slug"]).manifest
    assert m["providers"] == ["anthropic"] and m["destinations"] == ["crm"]
    assert m["storage"] == ["box.store"] and m["writes"] == ["box.w"]
    assert m["agents"]["boxes"] == ["box"] and m["agents"]["profiles"] == ["watch"]


def test_a_failed_record_leaves_no_file(client, monkeypatch):
    wf = _simple(client)

    async def boom(record):
        raise RuntimeError("db")

    monkeypatch.setattr(client.app.state.run_store, "package_add", boom)
    with pytest.raises(RuntimeError):
        _build(client, wf["slug"])
    assert not list((client.app.state.settings.data_dir / "packages").rglob("*.tar.gz"))


def test_version_counts_up_and_freezes(client):
    wf = _simple(client)
    first = _build(client, wf["slug"])
    wf["nodes"] = [n for n in wf["nodes"] if n["id"] != "t"]
    assert client.put(f"/api/workflows/{wf['slug']}", json=wf).status_code == 200
    second = _build(client, wf["slug"])
    assert (first.version, second.version) == (1, 2) and second.revision > first.revision
    old = json.loads(_extract(client, first)[ROOT + "workflow.json"])
    assert old["revision"] == first.revision and "t" in {n["id"] for n in old["nodes"]}
    new = json.loads(_extract(client, second)[ROOT + "workflow.json"])
    assert "t" not in {n["id"] for n in new["nodes"]}
    rows = client.portal.call(client.app.state.run_store.packages_list, wf["slug"])
    assert [r["version"] for r in rows] == [2, 1]
    assert client.portal.call(client.app.state.run_store.package_get, wf["slug"], 1)["manifest"] == first.manifest


def test_refusal_names_every_problem_including_workflow_lines(client):
    wf = _save(client, "Ask", [{"id": "ask", "type": "human_input", "config": {"prompt": "?"}}])
    with pytest.raises(PackageRefused) as err:
        _build(client, wf["slug"])
    assert any(p.startswith("workflow:") for p in err.value.problems)  # no Webhook input
    assert any(p.startswith("ask (human_input)") for p in err.value.problems)
    assert client.portal.call(client.app.state.run_store.packages_list, wf["slug"]) == []


def test_bad_webhook_name_is_refused(client):
    wf = _simple(client)
    with pytest.raises(ValueError):
        _build(client, wf["slug"], webhook="Bad Name")


def test_default_webhook_fits_the_name_rule():
    from app.agents.profiles import NAME_RE
    for slug in ("flow", "9lives", "a" * 40, "x-" + "y" * 22 + "-z", "123"):
        assert NAME_RE.fullmatch(default_webhook(slug)), slug


def test_render_unit():
    text = render_unit("/usr/bin/python3", "/srv/pkg", "/srv/home")
    assert "ExecStart=/usr/bin/python3 -m app.package serve --archive /srv/pkg --home /srv/home\n" in text
    for line in ("WorkingDirectory=/srv/pkg/engine", "Restart=on-failure", "RestartSec=5",
                 "[Install]", "WantedBy=default.target"):
        assert line in text
    assert "{python}" in UNIT_TEMPLATE and "{archive}" in UNIT_TEMPLATE and "{home}" in UNIT_TEMPLATE
    with pytest.raises(ValueError):
        render_unit("py", "/a\nExecStart=evil", "/h")
    for home in ("/h ome", "/h%h", "/$HOME", "/h\\x", "/h'"):
        with pytest.raises(ValueError):
            render_unit("py", "/a", home)


def test_manifest_lists_local_services(client):
    state = client.app.state
    state.service_catalog.services["pdf-parse"] = ServiceInfo(
        id="pdf-parse", charge="unit", unit="page", price=1, key="PDF_KEY", sites=["api.example.com"])
    for sid in ("site-qdrant", "embeddings-bge"):
        state.service_catalog.local[sid] = LocalServiceInfo(id=sid, address="127.0.0.1:6333", tests="open")
    _add_library(client, _lib_spec(services=["site-qdrant", "pdf-parse", "embeddings-bge"], network=True))
    wf = _save(client, "Local Things", [HOOK, {"id": "lib", "type": "lib:pdf-tool@1", "config": {}}])
    _approve(client, wf["slug"])
    m = _build(client, wf["slug"]).manifest
    assert m["local_services"] == ["embeddings-bge", "site-qdrant"]
    assert "site-qdrant" not in [s["id"] for s in m["services"]]
    assert all(not n.startswith("LOCAL_SERVICE_") for n in m["secrets"])


def test_manifest_lists_folder_names(client):
    wf = _save(client, "Folder Reader", [
        HOOK,
        {"id": "s1", "type": "storage", "config": {"kind": "server", "server": "srv", "folder": "site-content"}},
        {"id": "s2", "type": "storage", "config": {"kind": "server", "server": "other", "folder": "site-content"}},
        {"id": "s3", "type": "storage", "config": {"kind": "managed"}},
    ])
    _approve(client, wf["slug"])
    assert _build(client, wf["slug"]).manifest["folders"] == ["site-content"]


def test_a_display_that_feeds_nothing_is_left_out(client):
    wf = _save(client, "Shows", [
        HOOK, {"id": "t", "type": "text", "config": {"text": "hi"}}, {"id": "d", "type": "display", "config": {}}],
        [_edge(1, "t", "text", "d", "markdown")])
    _approve(client, wf["slug"])
    record = _build(client, wf["slug"])
    assert record.manifest["left_out"] == ["d"]
    assert "d" not in [n["path"] for n in record.manifest["nodes"]]
    files = _extract(client, record)
    shipped = json.loads(files[ROOT + "workflow.json"])
    assert "d" not in [n["id"] for n in shipped["nodes"]] and shipped["edges"] == []
    assert [n.id for n in client.app.state.workflow_store.load(wf["slug"]).nodes if n.id == "d"] == ["d"]
