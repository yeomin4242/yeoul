#!/bin/zsh -f
# Convenience wrapper: starts Yeoul with smart defaults, .env loading, and idle-sleep prevention.
set -eu

yeoul_root="${0:A:h:h}"
cd "$yeoul_root"

if [[ -n "${YEOUL_SERVER_PYTHON:-}" ]]; then
  exec "$YEOUL_SERVER_PYTHON" -m server.cli start "$@"
elif command -v uv >/dev/null 2>&1; then
  exec uv run yeoul start "$@"
elif [[ -x "$yeoul_root/.venv/bin/python" ]]; then
  exec "$yeoul_root/.venv/bin/python" -m server.cli start "$@"
elif [[ -x "$yeoul_root/work/bench-env/bin/python" ]]; then
  exec "$yeoul_root/work/bench-env/bin/python" -m server.cli start "$@"
else
  print -u2 -- 'uv를 설치하거나 `uv sync`를 실행한 뒤 다시 시도해 주세요.'
  exit 1
fi
