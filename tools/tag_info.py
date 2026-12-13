#!/usr/bin/env python3
"""Read a release tag `<id>-v<version>` and print `id=...`, `version=...` and `path=src/<id>` (one per line, for $GITHUB_OUTPUT).

Fails when src/<id> does not exist or its manifest has another version than the tag. Needs only PyYAML.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: tag_info.py TAG", file=sys.stderr)
        return 2
    m = re.fullmatch(r"(?P<id>.+)-v(?P<version>[0-9][0-9A-Za-z.+-]*)", argv[1])
    if not m:
        print(f"Problem: the tag {argv[1]!r} is not <id>-v<version>, for example io.github.me.hello-v0.1.0.", file=sys.stderr)
        return 1
    ext_id, version = m["id"], m["version"]
    folder = Path(__file__).resolve().parent.parent / "src" / ext_id
    manifest = folder / "texzel-extension.yaml"
    if not manifest.is_file():
        print(f"Problem: there is no src/{ext_id}/texzel-extension.yaml. For an extension whose source is elsewhere, add it with tools/add_version.py instead of a tag.", file=sys.stderr)
        return 1
    have = yaml.safe_load(manifest.read_text(encoding="utf-8")).get("version")
    if str(have) != version:
        print(f"Problem: the tag says {version} but src/{ext_id}/texzel-extension.yaml says {have}. Change the manifest, commit, and tag again.", file=sys.stderr)
        return 1
    print(f"id={ext_id}")
    print(f"version={version}")
    print(f"path=src/{ext_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
