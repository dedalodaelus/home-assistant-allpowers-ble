#!/usr/bin/env bash
set -euo pipefail

export PYTHONDONTWRITEBYTECODE=1

recreate=false
if [[ "${1:-}" == "--recreate" && "$#" -eq 1 ]]; then
  recreate=true
elif [[ "$#" -gt 0 ]]; then
  printf 'Usage: %s [--recreate]\n' "$0" >&2
  exit 2
fi

repository_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repository_root"

virtual_env="$HOME/.venvs/allpowers-test"
uv_bin=/opt/uv/bin/uv
if [[ ! -x "$uv_bin" ]]; then
  printf 'Required uv executable is missing: %s\n' "$uv_bin" >&2
  exit 1
fi

export VIRTUAL_ENV="$virtual_env"
export PATH="$VIRTUAL_ENV/bin:$PATH"
base_python="$(python -c 'import sys; print(sys._base_executable)')"

mkdir -p "$(dirname "$VIRTUAL_ENV")"
if [[ "$recreate" == true ]]; then
  "$uv_bin" venv --clear --python "$base_python" "$VIRTUAL_ENV"
elif [[ ! -x "$VIRTUAL_ENV/bin/python" ]]; then
  "$uv_bin" venv --python "$base_python" "$VIRTUAL_ENV"
fi

"$uv_bin" pip install --python "$VIRTUAL_ENV/bin/python" -r requirements_test.txt -r requirements_hil.txt
python scripts/sync_ha_test_deps.py --check
python scripts/validate_ha_candidate.py
"$uv_bin" pip check --python "$VIRTUAL_ENV/bin/python"
pre-commit install --install-hooks
