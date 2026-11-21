import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.sandbox
from app.config import Settings
from app.main import create_app
from sandbox_fake import PassthroughSandbox

# tests/operator has no package (its name would shadow the stdlib module): helpers import by bare name.
sys.path.insert(0, str(Path(__file__).parent / "operator"))

# Tests never read the developer's real .env (it may set HARNESS_OPERATOR_OS_USER and friends).
Settings.model_config["env_file"] = None


@pytest.fixture(autouse=True, scope="session")
def _no_real_tokens_dir(tmp_path_factory):
    """An app booted on the default tokens_dir revokes the live operators' tokens in ~/.config/harness."""
    fields = {
        "tokens_dir": "default-tokens", "tickets_dir": "default-tickets",
        "local_models_yaml": "default-local-models", "models_yaml": "default-models",
        "local_services_yaml": "default-local-services", "services_yaml": "default-services",
    }
    real = {name: Settings.model_fields[name].default for name in fields}
    for name, folder in fields.items():
        made = tmp_path_factory.mktemp(folder)
        if name == "local_models_yaml":
            made = made / "local-models.yaml"
        elif name == "local_services_yaml":
            made = made / "local-external-resources.yaml"
        elif name == "services_yaml":
            copy = made / "external-resources.yaml"
            copy.write_bytes(real[name].read_bytes())
            made = copy
        elif name == "models_yaml":  # a copy of the real file, so tests read the same data but never write it
            copy = made / "models.yaml"
            copy.write_bytes(real[name].read_bytes())
            made = copy
        Settings.model_fields[name].default = made
    Settings.model_rebuild(force=True)
    yield
    for name, value in real.items():
        Settings.model_fields[name].default = value
    Settings.model_rebuild(force=True)


@pytest.fixture(autouse=True)
def _passthrough_sandbox(request, monkeypatch):
    """Tests run code unsandboxed through a fake, except those marked real_sandbox."""
    before = app.sandbox._sandbox  # the app's lifespan sets the module global; put it back afterwards
    if request.node.get_closest_marker("real_sandbox"):
        yield
        app.sandbox._sandbox = before
        return

    async def start(settings):
        return PassthroughSandbox()

    monkeypatch.setattr(app.sandbox, "start_sandbox", start)
    # Tests that run code without booting the app get the same fake.
    monkeypatch.setattr(app.sandbox, "_sandbox", PassthroughSandbox())
    yield
    app.sandbox._sandbox = before


@pytest.fixture(autouse=True)
def _no_real_podman(request, monkeypatch):
    """An app booted on a machine with Podman set up would sweep, or check Podman, through sudo: tests
    never do, except those marked real_podman."""
    if request.node.get_closest_marker("real_podman"):
        return
    import app.serving.manager
    import app.serving.podman

    monkeypatch.setattr(app.serving.manager, "WRAPPER", "/nonexistent/teamai-podman")
    monkeypatch.setattr(app.serving.podman, "WRAPPER", "/nonexistent/teamai-podman")


@pytest.fixture
def settings(tmp_path):
    return Settings(
        workflows_dir=tmp_path / "wf", data_dir=tmp_path / "data", env_file=tmp_path / ".env",
        tokens_dir=tmp_path / "tokens", local_models_yaml=tmp_path / "local-models.yaml",
        local_services_yaml=tmp_path / "local-services.yaml", tickets_dir=tmp_path / "tickets",
        operator_hosts=["127.0.0.1", "::1", "testclient"],
    )


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        yield c


class OperatorClient:
    """Calls the same app with an operator token bound to one workflow."""

    def __init__(self, client, slug):
        self._client = client
        self.headers = {"Authorization": f"Bearer {client.app.state.tokens.issue_operator(slug)}"}

    def request(self, method, url, **kw):
        kw["headers"] = {**self.headers, **kw.get("headers", {})}
        return self._client.request(method, url, **kw)

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def put(self, url, **kw):
        return self.request("PUT", url, **kw)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)

    def delete(self, url, **kw):
        return self.request("DELETE", url, **kw)

    def websocket_connect(self, url, **kw):
        return self._client.websocket_connect(url, headers=self.headers, **kw)


@pytest.fixture
def operator(client):
    return OperatorClient(client, "flow")
