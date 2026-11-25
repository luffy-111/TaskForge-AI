#!/usr/bin/env bash
# Run backend quality gates: lint, type-check, tests.
set -euo pipefail
cd "$(dirname "$0")/../backend"

echo "== ruff =="
uv run ruff check .

echo "== ruff format --check =="
uv run ruff format --check .

echo "== mypy =="
uv run mypy app

echo "== pytest =="
uv run pytest "$@"