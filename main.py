"""Serverless entrypoint for Vercel (and other WSGI/ASGI hosts).

Vercel's FastAPI builder looks for a module that exposes a module-level ``app``.
``pyproject.toml`` points Vercel at ``main:app``. Locally, keep using
``breezy serve`` (see README).

Serverless functions run from a read-only filesystem, so the writable data
directory defaults to ``/tmp``. Set the real settings in the host environment:
BREEZY_MASTER_KEY, BREEZY_API_SECRET, BREEZY_DATABASE_URL,
BREEZY_LLM_API_KEY, BREEZY_LLM_BASE_URL, BREEZY_LLM_MODEL, BREEZY_SMTP_* and
BREEZY_PUBLIC_URL.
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

from breezy_bot.api.app import create_app  # noqa: E402

app = create_app()
