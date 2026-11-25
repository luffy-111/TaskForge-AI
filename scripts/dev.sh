#!/usr/bin/env bash
# Run the backend dev server (single instance, single worker — see ARCHITECTURE.md 5.x).
set -euo pipefail
cd "$(dirname "$0")/../backend"
exec uv run uvicorn app.main:app --host "${HOST:-0.0.0.0}" --port "${PORT:-8000}" --reload