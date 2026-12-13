#!/usr/bin/env bash
# Resolve a Python interpreter for local pre-commit hooks.
# GUI git clients often run without an activated virtualenv, and this
# machine provides `python3` while `python` is absent from PATH.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [[ -x "$root/.venv/bin/python" ]]; then
  exec "$root/.venv/bin/python" "$@"
fi

if command -v python >/dev/null 2>&1; then
  exec python "$@"
fi

if command -v python3 >/dev/null 2>&1; then
  exec python3 "$@"
fi

echo "No Python interpreter found. Create .venv or install Python 3." >&2
exit 1
