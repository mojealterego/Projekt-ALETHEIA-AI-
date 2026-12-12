#!/usr/bin/env sh
set -eu
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
cd "$ROOT"
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
python -m compileall -q src tests
if ! python -c 'import coverage' >/dev/null 2>&1; then
    echo "ERROR: coverage is required; install development dependencies with: python -m pip install -e '.[dev]'" >&2
    exit 2
fi
python -m coverage erase
python -m coverage run --branch --source=aletheia -m unittest discover -s tests -v
python -m coverage report --fail-under=100
