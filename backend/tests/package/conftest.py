import tarfile

import pytest

from app.engine.codegate import node_texts
from app.packager.build import build_package
from tests.package.test_engine import GOAL, OPERATOR


@pytest.fixture
def make_package(client, tmp_path):
    """Save a workflow in TeamAI, approve its code, build its package and extract it: the
    extracted `teamai-package` folder."""

    def make(name, nodes, edges=(), *, webhook=None):
        wf = client.post("/api/workflows", json={"name": name}).json()
        wf["nodes"], wf["edges"] = [GOAL, OPERATOR, *nodes], list(edges)
        r = client.put(f"/api/workflows/{wf['slug']}", json=wf)
        assert r.status_code == 200, r.text
        state = client.app.state
        saved = state.workflow_store.load(wf["slug"])
        client.portal.call(state.code_gate.approve,
                           [t for _, ts in node_texts(saved, state.registry) for t in ts], "test")
        record = client.portal.call(lambda: build_package(state, wf["slug"], webhook=webhook))
        archive = state.settings.data_dir / "packages" / record.slug / f"v{record.version}.tar.gz"
        out = tmp_path / f"extracted-{record.slug}"
        with tarfile.open(archive) as tar:
            tar.extractall(out, filter="data")
        return out / "teamai-package"

    return make


@pytest.fixture
def home(tmp_path):
    return tmp_path / "home"
