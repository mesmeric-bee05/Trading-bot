"""Serverless (Vercel) entrypoint: ``main:app`` must start and serve the dashboard."""

from __future__ import annotations

import importlib
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
MASTER = "test-master-key-0123456789abcdef"
SECRET = "test-api-secret-0123456789abcdef"


def test_vercel_entrypoint_exposes_working_app(monkeypatch, tmp_path):
    monkeypatch.setenv("BREEZY_MASTER_KEY", MASTER)
    monkeypatch.setenv("BREEZY_API_SECRET", SECRET)
    monkeypatch.setenv("BREEZY_DATABASE_URL", "")
    monkeypatch.setenv("BREEZY_USERS", "")
    monkeypatch.setenv("BREEZY_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.syspath_prepend(str(ROOT))

    main = importlib.import_module("main")
    client = TestClient(main.app)

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert health.json()["storage"] == "local-files"

    page = client.get("/")
    assert page.status_code == 200
    assert "Create account" in page.text
    assert client.get("/assets/dashboard.js").status_code == 200
    assert client.get("/assets/dashboard.css").status_code == 200


def test_vercel_config_points_to_entrypoint():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "[tool.vercel]" in text
    assert 'entrypoint = "main:app"' in text
