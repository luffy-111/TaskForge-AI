#!/usr/bin/env bash
# Apply database migrations.
set -euo pipefail
cd "$(dirname "$0")/../backend"
uv run alembic upgrade head