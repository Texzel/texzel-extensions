#!/usr/bin/env bash
# Runs everything that must pass before a push: the tests of tools/build_repo.py and its helpers, then `texzel ext test` for every
# extension under src/. Makes .venv with the pinned tools on first run. Run it from anywhere: tools/ci.sh
set -euo pipefail

cd "$(dirname "$0")/.."

if [ ! -x .venv/bin/python ]; then
    if command -v uv >/dev/null 2>&1; then
        uv venv --python 3.12 .venv
        uv pip install --no-sources --python .venv/bin/python -r requirements.txt
    else
        python3 -m venv .venv
        .venv/bin/python -m pip install -r requirements.txt
    fi
fi

echo "== repo tool tests"
.venv/bin/python -m pytest tests -q

echo "== extension tests"
found=0
for dir in src/*/; do
    [ -f "${dir}texzel-extension.yaml" ] || continue
    found=1
    echo "-- ${dir}"
    (cd "$dir" && "../../.venv/bin/texzel" ext test)
done
if [ "$found" -eq 0 ]; then
    echo "no extension under src/ (fine for a repo that only lists packages built elsewhere)"
fi

echo "== all checks passed"
