from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import add_version
import build_repo
from conftest import EXT_ID, add, make_package

TOOLS = Path(__file__).resolve().parent.parent / "tools"


def test_add_version_refuses_a_version_that_is_already_listed(repo):
    tzx, _ = make_package(repo.tmp / "again", repo.ext_key, "1.0.0")
    with pytest.raises(build_repo.RepoError, match="already listed"):
        add(repo.root, tzx, repo.ext_key)


def test_add_version_refuses_another_key_for_a_published_extension(repo):
    tzx, _ = make_package(repo.tmp / "next", repo.ext_key, "1.2.0")
    with pytest.raises(build_repo.RepoError, match="another key"):
        add(repo.root, tzx, repo.repo_key)


def test_add_version_needs_a_full_commit(repo):
    tzx, _ = make_package(repo.tmp / "next", repo.ext_key, "1.2.0")
    with pytest.raises(build_repo.RepoError, match="40 character"):
        add_version.add_version(repo.root, tzx, artifact_url="https://x.invalid/a", signature_url="https://x.invalid/a.minisig", commit="abc", key=None, released="2026-12-01")


def test_a_new_extension_defaults_to_the_repo_key(repo):
    other = repo.root / "extensions" / f"{EXT_ID}.yaml"
    other.unlink()
    tzx, _ = make_package(repo.tmp / "fresh", repo.repo_key, "1.0.0")
    add(repo.root, tzx)
    assert yaml.safe_load(other.read_text())["key"] == repo.repo_key.public


def run_tag_info(tag):
    return subprocess.run([sys.executable, str(TOOLS / "tag_info.py"), tag], capture_output=True, text=True)


PLACEHOLDER = TOOLS.parent / "src" / "io.github.your-account.hello"


@pytest.mark.skipif(not PLACEHOLDER.is_dir(), reason="the placeholder extension was replaced")
def test_tag_info_reads_the_placeholder_tag():
    ok = run_tag_info("io.github.your-account.hello-v0.1.0")
    assert ok.returncode == 0 and "id=io.github.your-account.hello" in ok.stdout and "version=0.1.0" in ok.stdout


def test_tag_info_refuses_a_wrong_version_and_a_wrong_shape():
    if PLACEHOLDER.is_dir():
        assert run_tag_info("io.github.your-account.hello-v9.9.9").returncode == 1
    assert run_tag_info("v1.0.0").returncode == 1
    assert run_tag_info("io.github.nobody.nothing-v1.0.0").returncode == 1
