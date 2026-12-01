#!/usr/bin/env bash
set -euo pipefail

export PYTHONDONTWRITEBYTECODE=1

repository_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repository_root"

virtual_env="${VIRTUAL_ENV:-$HOME/.venvs/allpowers-test}"
export VIRTUAL_ENV="$virtual_env"
export PATH="$VIRTUAL_ENV/bin:$PATH"

mkdir -p "$(dirname "$VIRTUAL_ENV")"
if [[ ! -x "$VIRTUAL_ENV/bin/python" ]]; then
  uv venv --python "$(command -v python)" "$VIRTUAL_ENV"
fi

uv pip install --python "$VIRTUAL_ENV/bin/python" -r requirements_test.txt
python scripts/sync_ha_test_deps.py --check
python scripts/validate_ha_candidate.py
uv pip check --python "$VIRTUAL_ENV/bin/python"
pre-commit install --install-hooks
