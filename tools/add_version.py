#!/usr/bin/env python3
"""Add one version of an extension to extensions/<id>.yaml (makes the file for a new extension).

    tools/add_version.py dist/io.github.me.hello-0.1.0.tzx \\
        --artifact-url https://github.com/me/repo/releases/download/io.github.me.hello-v0.1.0/io.github.me.hello-0.1.0.tzx \\
        --signature-url https://github.com/me/repo/releases/download/io.github.me.hello-v0.1.0/io.github.me.hello-0.1.0.tzx.minisig \\
        --commit 0123456789abcdef0123456789abcdef01234567

The package is read here, so the SHA-256, the risk level and the permission list in the file are the ones of the package. The release workflow runs
this. Run it by hand for an extension whose source lives in another repository (give that repository's commit). The extension key is pinned at the
first version: it is --key (a minisign public key line), or the repo key from repo.yaml. Later versions must use the same key.
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import date
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_repo import ROOT, RepoError, load_repo_yaml, load_yaml, sha256_hex  # noqa: E402
from texzel_ext import index, package  # noqa: E402


def add_version(root: Path, tzx: Path, *, artifact_url: str, signature_url: str, commit: str, key: str | None, released: str) -> Path:
    data = tzx.read_bytes()
    try:
        man, _ = package.read(data)
    except package.PackageError as e:
        raise RepoError(f"{tzx.name}: {e}") from e
    if man.get("kind") != "remote" and not re.fullmatch(r"[0-9a-f]{40}", commit or ""):
        raise RepoError("--commit must be the full 40 character commit that the package was built from.")
    for name, url in (("--artifact-url", artifact_url), ("--signature-url", signature_url)):
        if not url.startswith("https://"):
            raise RepoError(f"{name} must be an https address.")
    path = root / "extensions" / f"{man['id']}.yaml"
    entry_doc = index.entry_for(sha256_hex(data), man, artifact=artifact_url, signature=signature_url, commit=commit, level="community", released=released)
    version = entry_doc["versions"][0]
    if path.is_file():
        doc = load_yaml(path)
        if key and doc.get("key") != key.strip():
            raise RepoError(f"{path.name} is pinned to another key. The key of a published extension never changes.")
        if any(v["version"] == version["version"] for v in doc["versions"]):
            raise RepoError(f"{man['id']} {version['version']} is already listed. A published version never changes. Release a new version number.")
        doc.update({k: v for k, v in entry_doc.items() if k not in ("versions", "key")})
        doc["versions"].append(version)
    else:
        doc = {**entry_doc, "key": (key or load_repo_yaml(root)["key"]).strip()}
        doc = {k: doc[k] for k in ("id", "name", "kind", "author", "source", "licence", "summary", "key", "versions") if k in doc}
    path.parent.mkdir(exist_ok=True)
    path.write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=200), encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Add a version to extensions/<id>.yaml.")
    ap.add_argument("tzx", type=Path, help="the signed package")
    ap.add_argument("--artifact-url", required=True)
    ap.add_argument("--signature-url", required=True)
    ap.add_argument("--commit", default="", help="the full commit of the source (not needed for a remote extension)")
    ap.add_argument("--key", help="the extension's minisign public key line (default: the repo key)")
    ap.add_argument("--released", default=date.today().isoformat(), help="YYYY-MM-DD (default: today)")
    ap.add_argument("--root", default=str(ROOT))
    args = ap.parse_args(argv)
    try:
        path = add_version(Path(args.root), args.tzx, artifact_url=args.artifact_url, signature_url=args.signature_url, commit=args.commit, key=args.key, released=args.released)
    except RepoError as e:
        for p in e.problems:
            print(f"Problem: {p}", file=sys.stderr)
        return 1
    print(f"Wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
