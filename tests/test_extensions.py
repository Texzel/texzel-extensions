"""Every extension in src/: it validates, its risk level is the one we expect, and its package passes the checks of the index and of a server."""

from pathlib import Path

import pytest
from texzel_ext import cli, index, manifest, package, signing

SRC = Path(__file__).resolve().parent.parent / "src"
LEVELS = {"caldav": "moderate", "finlynq": "moderate", "gitea": "moderate", "mattermost": "moderate", "microsoft": "moderate", "n8n": "moderate",
          "nocodb": "moderate", "notifications": "moderate", "obsidian": "safe", "todoist": "safe", "vikunja": "moderate", "webhooks": "moderate", "wordpress": "moderate"}


def test_each_extension_is_listed_here():
    assert {p.name for p in SRC.iterdir() if p.is_dir()} == set(LEVELS)


@pytest.mark.parametrize("ext_id", sorted(LEVELS))
def test_it_validates_and_the_signed_package_is_accepted(ext_id, tmp_path):
    root = SRC / ext_id
    report, code = cli.run_validate(root)
    assert code == 0 and report["level"] == LEVELS[ext_id], report
    man = manifest.load(root)
    assert man["id"] == ext_id and man["source"] == "https://github.com/Texzel/texzel-extensions" and (root / "LICENSE").is_file()
    pkg, sha = package.build(root, tmp_path)
    secret, public = tmp_path / "t.key", tmp_path / "t.pub"
    signing.keygen(secret, public, "", limits=(32768, 8 * 1024 * 1024))
    sig = signing.sign_file(pkg, secret, "", signing.trusted_comment(ext_id, man["version"], sha))
    address = f"https://x.example/{ext_id}.tzx"
    doc = index.entry_for(sha, man, artifact=address, signature=address + ".minisig", commit="4" * 40, level="verified")
    assert index.validate_file(doc) == [] and index.check_version(doc, doc["versions"][0], man) == []
    comment = index.verify_artifact(pkg.read_bytes(), doc["versions"][0], doc, sig.read_text(), signing.key_text_for_index(public))
    assert comment.startswith(f"{ext_id} {man['version']}")


@pytest.mark.parametrize("ext_id", sorted(LEVELS))
def test_its_readme_names_every_setting_and_action(ext_id):
    man, text = manifest.load(SRC / ext_id), (SRC / ext_id / "README.md").read_text(encoding="utf-8")
    for s in (man.get("settings") or {}).values():
        assert s["title"].lower() in text.lower(), s["title"]
    for a in man.get("actions") or []:
        assert a["id"] in text, a["id"]
    assert f"src/{ext_id}" in (SRC.parent / "README.md").read_text(encoding="utf-8")
