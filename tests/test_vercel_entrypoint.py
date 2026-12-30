"""Serverless (Vercel) entrypoint: ``main:app`` must start and serve the dashboard."""

from __future__ import annotations

import importlib
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
MASTER = "test-master-key-0123456789abcdef"
SECRET = "test-api-secret-0123456789abcdef"


def _load_main():
    if str(ROOT) not in __import__("sys").path:
        __import__("sys").path.insert(0, str(ROOT))
    return importlib.import_module("main")


def test_vercel_entrypoint_exposes_working_app(monkeypatch, tmp_path):
    monkeypatch.setenv("BREEZY_MASTER_KEY", MASTER)
    monkeypatch.setenv("BREEZY_API_SECRET", SECRET)
    monkeypatch.setenv("BREEZY_DATABASE_URL", "")
    monkeypatch.setenv("BREEZY_USERS", "")
    monkeypatch.setenv("BREEZY_DATA_DIR", str(tmp_path / "data"))

    main = _load_main()
    app = main.build_app_from_env()
    client = TestClient(app)

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert health.json()["storage"] == "local-files"

    page = client.get("/")
    assert page.status_code == 200
    assert "Create account" in page.text
    assert client.get("/assets/dashboard.js").status_code == 200
    assert client.get("/assets/dashboard.css").status_code == 200


def test_missing_secrets_do_not_crash_import(monkeypatch):
    monkeypatch.delenv("BREEZY_MASTER_KEY", raising=False)
    monkeypatch.delenv("BREEZY_API_SECRET", raising=False)
    main = _load_main()
    client = TestClient(main.build_app_from_env())

    health = client.get("/health")
    assert health.status_code == 503
    assert health.json()["status"] == "not_configured"
    assert "BREEZY_MASTER_KEY" in health.json()["missing"]
    assert "BREEZY_API_SECRET" in health.json()["missing"]

    page = client.get("/")
    assert page.status_code == 503
    assert "BREEZY_MASTER_KEY" in page.text
    assert "Redeploy" in page.text


def test_startup_error_names_are_masked(monkeypatch):
    monkeypatch.setenv("BREEZY_MASTER_KEY", MASTER)
    monkeypatch.setenv("BREEZY_API_SECRET", SECRET)
    monkeypatch.setenv("BREEZY_USERS", "broken-entry")
    main = _load_main()
    client = TestClient(main.build_app_from_env())

    health = client.get("/health")
    assert health.status_code == 503
    body = health.text
    assert MASTER not in body
    assert SECRET not in body


def test_vercel_config_points_to_entrypoint():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "[tool.vercel]" in text
    assert 'entrypoint = "main:app"' in text
