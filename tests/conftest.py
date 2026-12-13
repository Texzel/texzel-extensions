"""Test helpers. Every key here is made fresh in a temporary folder and thrown away. No real key is used."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import add_version  # noqa: E402
from texzel_ext import package, signing  # noqa: E402

EXT_ID = "io.github.test.demo"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
BASE = f"https://example.invalid/releases/{EXT_ID}"

MANIFEST = """schema: 1
id: {id}
name: Demo
version: {version}
summary: A test extension.
kind: code
texzel: ">=0.2"
author: {{name: Test, url: "https://github.com/test"}}
licence: Apache-2.0
source: https://github.com/test/demo
entry: demo:ext
events:
  task.confirmed: 1
permissions:
  data: [tasks:read]
"""


@dataclass
class Key:
    secret: Path
    public: str


def make_key(folder: Path, name: str) -> Key:
    folder.mkdir(parents=True, exist_ok=True)
    signing.keygen(folder / f"{name}.key", folder / f"{name}.pub", "")
    return Key(folder / f"{name}.key", signing.key_text_for_index(folder / f"{name}.pub"))


def make_package(folder: Path, key: Key, version: str, *, extra_permission: str | None = None) -> tuple[Path, Path]:
    """Build and sign a small extension package in `folder`/dist. Returns (tzx, minisig)."""
    project = folder / f"project-{version}"
    (project / "src" / "demo").mkdir(parents=True, exist_ok=True)
    text = MANIFEST.format(id=EXT_ID, version=version)
    if extra_permission:
        text = text.replace("data: [tasks:read]", f"data: [tasks:read, {extra_permission}]")
    (project / "texzel-extension.yaml").write_text(text)
    (project / "src" / "demo" / "__init__.py").write_text("from texzel_ext import Extension\n\next = Extension()\n")
    tzx, digest = package.build(project, folder / "dist")
    sig = signing.sign_file(tzx, key.secret, "", signing.trusted_comment(EXT_ID, version, digest))
    return tzx, sig


def add(root: Path, tzx: Path, key: Key | None = None) -> None:
    add_version.add_version(root, tzx, artifact_url=f"{BASE}/{tzx.name}", signature_url=f"{BASE}/{tzx.name}.minisig", commit=COMMIT,
                            key=key.public if key else None, released="2026-12-01")


@dataclass
class Repo:
    root: Path
    artifacts: Path
    repo_key: Key
    ext_key: Key
    tmp: Path

    def build(self, *args: str, previous: Path | None = None, now: str | None = None) -> int:
        import build_repo
        argv = ["--root", str(self.root), "--out", str(self.tmp / "site"), "--artifacts", str(self.artifacts), "--secret-key", str(self.repo_key.secret)]
        if previous:
            argv += ["--previous", str(previous)]
        if now:
            argv += ["--now", now]
        return build_repo.main(argv + list(args))

    @property
    def site(self) -> Path:
        return self.tmp / "site"

    def write_repo_yaml(self, key: str | None = None, expires_days: int | None = 30) -> None:
        """repo.yaml as the template ships it (`expires_days: 30`). `expires_days=None` leaves the field out: a repo with no expiry."""
        (self.root / "repo.yaml").write_text(yaml.safe_dump({
            "format": 1, "name": "Test repo", "description": "A repo for tests.", "maintainer": {"name": "Test", "url": "https://github.com/test"},
            "homepage": "https://example.invalid/", "key": key or self.repo_key.public, **({"expires_days": expires_days} if expires_days is not None else {})}, sort_keys=False))


@pytest.fixture(autouse=True)
def no_password_prompt(monkeypatch):
    monkeypatch.setenv("TEXZEL_REPO_KEY_PASSWORD", "")
    for name in ("TEXZEL_REPO_SECRET_KEY", "TEXZEL_REPO_SECRET_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def repo(tmp_path) -> Repo:
    """A repo with one extension (the demo, version 1.0.0) signed by its own key, and a repo key that is a different key."""
    keys = tmp_path / "keys"
    repo_key, ext_key = make_key(keys, "repo"), make_key(keys, "ext")
    root, artifacts = tmp_path / "repo", tmp_path / "artifacts"
    (root / "extensions").mkdir(parents=True)
    artifacts.mkdir()
    r = Repo(root, artifacts, repo_key, ext_key, tmp_path)
    r.write_repo_yaml()
    tzx, sig = make_package(tmp_path / "build1", ext_key, "1.0.0")
    for f in (tzx, sig):
        (artifacts / f.name).write_bytes(f.read_bytes())
    add(root, tzx, ext_key)
    return r


def sign_repo_json(repo: Repo, *, expires: str | None) -> None:
    """Rewrite site/repo.json with another `expires` (None removes it) and sign it again with the repo key, the way a different tool could."""
    import json

    import build_repo
    path = repo.site / "repo.json"
    doc = json.loads(path.read_text())
    doc.pop("expires", None)
    if expires:
        doc["expires"] = expires
    text = json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8")
    signing.sign_file(path, repo.repo_key.secret, "", build_repo.repo_comment(doc["version"], build_repo.sha256_hex(text.encode("utf-8"))))
