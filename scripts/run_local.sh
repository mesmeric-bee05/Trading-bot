#!/usr/bin/env bash
# Start Breezy Trading Bot locally with the dashboard.
# First run installs dependencies, creates secrets, and prints a login.
set -euo pipefail
cd "$(dirname "$0")/.."

PYTHON="${PYTHON:-python3}"
if [ ! -d .venv ]; then
  echo "Creating Python virtual environment..."
  "$PYTHON" -m venv .venv
fi
if ! .venv/bin/python -c "import fastapi, uvicorn, ccxt" >/dev/null 2>&1; then
  echo "Installing dependencies (first run only)..."
  .venv/bin/pip install -q --upgrade pip
  .venv/bin/pip install -q -e ".[api,live]"
fi

if [ ! -f .env.local ]; then
  echo "Creating .env.local with fresh secrets..."
  .venv/bin/python - <<'PY'
import secrets, pathlib
master = secrets.token_urlsafe(48)
api_secret = secrets.token_urlsafe(48)
password = secrets.token_urlsafe(12)
pathlib.Path(".env.local").write_text(
    f"BREEZY_MASTER_KEY={master}\n"
    f"BREEZY_API_SECRET={api_secret}\n"
    f"BREEZY_USERS=admin:tenant-demo:admin:{password}\n"
    f"BREEZY_DATA_DIR=data\n"
)
PY
  chmod 600 .env.local
fi

set -a
# shellcheck disable=SC1091
source .env.local
set +a
PORT="${PORT:-8000}"
ADMIN_PASSWORD="$(.venv/bin/python - <<'PY'
import os
for part in os.environ.get("BREEZY_USERS", "").split(";"):
    bits = part.strip().split(":", 3)
    if len(bits) == 4 and bits[0] == "admin":
        print(bits[3])
        break
PY
)"
echo
echo "Breezy Trading Bot is starting."
echo "Dashboard:  http://127.0.0.1:${PORT}/"
echo "API docs:   http://127.0.0.1:${PORT}/docs"
echo "Username:   admin"
echo "Password:   ${ADMIN_PASSWORD}"
echo "Secrets are stored only in .env.local (not committed)."
echo "Press Ctrl+C to stop."
echo
exec .venv/bin/breezy serve --host 127.0.0.1 --port "${PORT}"
