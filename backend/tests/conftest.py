import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.fixture
def client(tmp_path):
    app = create_app(Settings(workflows_dir=tmp_path / "wf", data_dir=tmp_path / "data"))
    with TestClient(app) as c:
        yield c
