#!/usr/bin/env bash
# Download the repo.json and repo.json.minisig that are published now, so the next build can keep the version growing and pin the extension keys.
#   tools/fetch_previous.sh SITE_URL FOLDER
# A 404 means nothing was published yet: it exits 0 and writes nothing, and the build is a first publish.
# Any other failure (a network error, a 5xx) exits 1, because building as a "first publish" by mistake would send the version back to 1.
set -euo pipefail

if [ "$#" -ne 2 ]; then
    echo "usage: fetch_previous.sh SITE_URL FOLDER" >&2
    exit 2
fi
base="${1%/}"
dir="$2"
mkdir -p "$dir"

code=$(curl -sS -L -o "$dir/repo.json" -w '%{http_code}' "$base/repo.json" || true)
case "$code" in
    200)
        sig=$(curl -sS -L -o "$dir/repo.json.minisig" -w '%{http_code}' "$base/repo.json.minisig" || true)
        if [ "$sig" != "200" ]; then
            echo "Found $base/repo.json but its signature answered $sig. Stopping." >&2
            exit 1
        fi
        echo "Found the published repo.json."
        ;;
    404)
        rm -f "$dir/repo.json"
        echo "Nothing published at $base yet. This will be the first publish."
        ;;
    *)
        echo "Could not read $base/repo.json (answer: $code). Stopping so the version does not restart at 1." >&2
        exit 1
        ;;
esac
