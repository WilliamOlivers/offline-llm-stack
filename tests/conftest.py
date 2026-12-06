import httpx
import pytest
from fastapi.testclient import TestClient

from back.config import Settings
from back.db import make_engine
from back.main import create_app
from ingestion.load import init_db, load_all
from mock_llm.server import create_app as create_mock
from synth.generate import generate


@pytest.fixture(scope="session")
def synth_dir(tmp_path_factory):
    path = tmp_path_factory.mktemp("synth")
    generate(path, seed=42)
    return path


@pytest.fixture
def make_client(tmp_path, synth_dir, monkeypatch):
    """Build a test client on a fresh SQLite database, with the mock model as upstream."""

    def build() -> TestClient:
        monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
        monkeypatch.setenv("FILES_DIR", str(tmp_path / "files"))
        monkeypatch.setenv("AUDIT_LOG", str(tmp_path / "audit.jsonl"))
        monkeypatch.setenv("UPLOADS_DIR", str(tmp_path / "uploads"))
        settings = Settings()
        engine = make_engine(settings.database_url)
        init_db(engine)
        load_all(engine, synth_dir)
        app = create_app(settings, llm_transport=httpx.ASGITransport(app=create_mock()))
        return TestClient(app)

    return build


@pytest.fixture
def client(make_client):
    with make_client() as c:
        yield c
