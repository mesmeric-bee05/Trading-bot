"""Serverless entrypoint for Vercel (and other WSGI/ASGI hosts).

Vercel's FastAPI builder looks for a module that exposes a module-level ``app``.
``pyproject.toml`` points Vercel at ``main:app``. Locally, keep using
``breezy serve`` (see README).

Serverless functions run from a read-only filesystem, so the writable data
directory defaults to ``/tmp``. Set the real settings in the host environment:
BREEZY_MASTER_KEY, BREEZY_API_SECRET, BREEZY_DATABASE_URL,
BREEZY_LLM_API_KEY, BREEZY_LLM_BASE_URL, BREEZY_LLM_MODEL, BREEZY_SMTP_* and
BREEZY_PUBLIC_URL.

If a required secret is missing, the module must still import. It then serves a
small fail-closed page that names the missing setting instead of crashing with
a bare 500 error.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

os.environ.setdefault("BREEZY_DATA_DIR", "/tmp/breezy-data")
os.environ.setdefault("BREEZY_RISK_POLICY", str(ROOT / "configs" / "risk_policy.yaml"))

REQUIRED_ENV = ("BREEZY_MASTER_KEY", "BREEZY_API_SECRET")
SECRET_ENV = (
    "BREEZY_MASTER_KEY", "BREEZY_API_SECRET", "BREEZY_DATABASE_URL",
    "BREEZY_LLM_API_KEY", "BREEZY_SMTP_PASSWORD", "BREEZY_USERS",
)


def _mask(text: str) -> str:
    """Remove secret values from an error message before it is shown."""
    for name in SECRET_ENV:
        value = os.environ.get(name, "")
        if len(value) >= 6:
            text = text.replace(value, "***")
    return text[:300]


def _missing_settings() -> list[str]:
    return [name for name in REQUIRED_ENV if len(os.environ.get(name, "").strip()) < 16]


def _config_error_app(missing: list[str], error: str = ""):
    """Fail-closed FastAPI app that explains which setting is missing."""
    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse, JSONResponse

    api = FastAPI(title="Breezy Trading Bot", docs_url=None, redoc_url=None, openapi_url=None)
    lines = []
    if missing:
        lines.append("Missing or too short environment variables: " + ", ".join(missing))
    if error:
        lines.append("Startup error: " + error)
    detail = " | ".join(lines) or "Server is not configured."

    @api.get("/health")
    def health() -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"status": "not_configured", "missing": missing, "detail": detail},
        )

    @api.get("/{full_path:path}")
    def not_configured(full_path: str) -> HTMLResponse:
        items = "".join("<li><code>%s</code></li>" % name for name in missing)
        extra = "<p><code>%s</code></p>" % error if error else ""
        body = (
            "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width, initial-scale=1'>"
            "<title>Breezy Trading Bot - setup needed</title>"
            "<style>body{font-family:system-ui,sans-serif;max-width:640px;margin:60px auto;"
            "padding:0 20px;line-height:1.6;color:#111}h1{font-size:22px}"
            "code{background:#f1f5f9;padding:2px 6px;border-radius:4px}</style></head><body>"
            "<h1>This server needs its settings first</h1>"
            "<p>The app is online, but it cannot start until these secret values are set in "
            "the hosting panel (for Vercel: Settings, Environment Variables):</p>"
            "<ul>%s</ul>%s"
            "<p>After you add the values, press <strong>Redeploy</strong>. Then open this page "
            "again and sign in or create an account.</p>"
            "<p><code>GET /health</code> returns the same status as JSON.</p>"
            "</body></html>" % (items, extra)
        )
        return HTMLResponse(status_code=503, content=body)

    return api


def build_app_from_env():
    """Return the real app, or a fail-closed explanation app."""
    missing = _missing_settings()
    if missing:
        return _config_error_app(missing)
    try:
        from breezy_bot.api.app import create_app

        return create_app()
    except Exception as exc:  # noqa: BLE001 - keep the module importable
        return _config_error_app([], f"{type(exc).__name__}: {_mask(str(exc))}")


app = build_app_from_env()
