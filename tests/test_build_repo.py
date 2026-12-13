from __future__ import annotations

import json
import shutil

import pytest
import yaml

import build_repo
from conftest import EXT_ID, add, make_key, make_package

NOW = "2026-12-01T00:00:00Z"


def run_check(site, *extra, now=NOW):
    return build_repo.main(["--check", str(site), "--now", now, *extra])


def read_json(site):
    return json.loads((site / "repo.json").read_text())


def test_a_good_repo_builds_and_checks(repo, capsys):
    assert repo.build(now=NOW) == 0
    doc = read_json(repo.site)
    assert doc["format"] == 1 and doc["version"] == 1
    assert doc["key"] == repo.repo_key.public
    assert doc["extensions"][0]["id"] == EXT_ID and doc["extensions"][0]["key"] == repo.ext_key.public
    assert doc["expires"] == "2026-12-31T00:00:00Z"
    assert (repo.site / "repo.json.minisig").is_file()
    assert run_check(repo.site, "--deep", "--artifacts", str(repo.artifacts)) == 0
    assert "OK:" in capsys.readouterr().out


def test_the_secret_key_is_never_printed_or_written_to_the_repo(repo, capsys):
    secret_text = repo.repo_key.secret.read_text().splitlines()[-1]
    assert repo.build(now=NOW) == 0
    out = capsys.readouterr()
    assert secret_text not in out.out + out.err
    for path in list(repo.root.rglob("*")) + list(repo.site.rglob("*")):
        if path.is_file():
            assert secret_text not in path.read_text(errors="ignore")


def test_the_secret_key_can_come_from_the_environment(repo, monkeypatch):
    monkeypatch.setenv("TEXZEL_REPO_SECRET_KEY", repo.repo_key.secret.read_text())
    import build_repo as b
    argv = ["--root", str(repo.root), "--out", str(repo.site), "--artifacts", str(repo.artifacts), "--now", NOW]
    assert b.main(argv) == 0


def test_a_secret_key_that_is_not_the_repo_key_is_refused(repo, capsys):
    other = make_key(repo.tmp / "other", "other")
    repo.repo_key = other
    assert repo.build(now=NOW) == 1
    assert "not the key in repo.yaml" in capsys.readouterr().err


def test_a_tampered_package_is_refused(repo, capsys):
    name = f"{EXT_ID}-1.0.0.tzx"
    data = bytearray((repo.artifacts / name).read_bytes())
    data[-30] ^= 0xFF
    (repo.artifacts / name).write_bytes(bytes(data))
    assert repo.build(now=NOW) == 1
    assert "SHA-256" in capsys.readouterr().err
    assert not (repo.site / "repo.json").exists()


def test_a_package_signed_by_another_key_is_refused(repo, capsys):
    stranger = make_key(repo.tmp / "stranger", "stranger")
    tzx, sig = make_package(repo.tmp / "forged", stranger, "1.0.0")
    # the entry in the file is rewritten to the forged package, so the SHA-256 matches and only the signature can fail
    path = repo.root / "extensions" / f"{EXT_ID}.yaml"
    doc = yaml.safe_load(path.read_text())
    doc["versions"][0]["sha256"] = build_repo.sha256_hex(tzx.read_bytes())
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    for f in (tzx, sig):
        (repo.artifacts / f.name).write_bytes(f.read_bytes())
    assert repo.build(now=NOW) == 1
    assert "another key" in capsys.readouterr().err


def test_a_permissions_snapshot_that_does_not_match_the_package_is_refused(repo, capsys):
    path = repo.root / "extensions" / f"{EXT_ID}.yaml"
    doc = yaml.safe_load(path.read_text())
    doc["versions"][0]["permissions"]["data"] = ["tasks:read", "tasks:write"]
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    assert repo.build(now=NOW) == 1
    assert "does not match the index" in capsys.readouterr().err


def test_a_version_marked_verified_is_refused(repo, capsys):
    path = repo.root / "extensions" / f"{EXT_ID}.yaml"
    doc = yaml.safe_load(path.read_text())
    doc["versions"][0]["level"] = "verified"
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    assert repo.build(now=NOW) == 1
    assert "Only Texzel can make a version Verified" in capsys.readouterr().err


def test_a_tampered_repo_json_fails_the_check(repo, capsys):
    assert repo.build(now=NOW) == 0
    target = repo.site / "repo.json"
    target.write_text(target.read_text().replace("A repo for tests.", "A repo for crooks."))
    assert run_check(repo.site) == 1
    assert "signature" in capsys.readouterr().err


def test_a_changed_extension_key_is_refused(repo, capsys):
    assert repo.build(now=NOW) == 0
    previous = repo.site / "repo.json"
    new_key = make_key(repo.tmp / "newext", "newext")
    tzx, sig = make_package(repo.tmp / "build2", new_key, "1.1.0")
    for f in (tzx, sig):
        (repo.artifacts / f.name).write_bytes(f.read_bytes())
    path = repo.root / "extensions" / f"{EXT_ID}.yaml"
    doc = yaml.safe_load(path.read_text())
    doc["key"] = new_key.public
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    assert repo.build(previous=previous, now=NOW) == 1
    assert "extension key changed" in capsys.readouterr().err


def test_a_new_version_with_the_pinned_key_builds_and_the_version_grows(repo):
    assert repo.build(now=NOW) == 0
    previous = repo.tmp / "previous"
    shutil.copytree(repo.site, previous)
    tzx, sig = make_package(repo.tmp / "build2", repo.ext_key, "1.1.0")
    for f in (tzx, sig):
        (repo.artifacts / f.name).write_bytes(f.read_bytes())
    add(repo.root, tzx, repo.ext_key)
    assert repo.build(previous=previous, now="2026-12-02T00:00:00Z") == 0
    doc = read_json(repo.site)
    assert doc["version"] == 2
    assert [v["version"] for v in doc["extensions"][0]["versions"]] == ["1.0.0", "1.1.0"]


def test_a_published_version_cannot_be_removed_or_changed(repo, capsys):
    assert repo.build(now=NOW) == 0
    previous = repo.tmp / "previous"
    shutil.copytree(repo.site, previous)
    tzx, sig = make_package(repo.tmp / "build2", repo.ext_key, "1.1.0")
    for f in (tzx, sig):
        (repo.artifacts / f.name).write_bytes(f.read_bytes())
    add(repo.root, tzx, repo.ext_key)
    path = repo.root / "extensions" / f"{EXT_ID}.yaml"
    full = yaml.safe_load(path.read_text())
    path.write_text(yaml.safe_dump({**full, "versions": full["versions"][1:]}, sort_keys=False))
    assert repo.build(previous=previous, now=NOW) == 1
    assert "now missing" in capsys.readouterr().err
    changed = {**full, "versions": [{**full["versions"][0], "sha256": "cd" * 32}, full["versions"][1]]}
    path.write_text(yaml.safe_dump(changed, sort_keys=False))
    assert repo.build(previous=previous, now=NOW) == 1
    assert "another SHA-256" in capsys.readouterr().err


def test_an_expired_repo_is_refused(repo, capsys):
    assert repo.build("--days", "5", now=NOW) == 0
    assert run_check(repo.site, now="2026-12-05T23:59:59Z") == 0
    capsys.readouterr()
    assert run_check(repo.site, now="2026-12-06T00:00:00Z") == 1
    assert "ran out" in capsys.readouterr().err


def test_an_older_version_is_refused_by_the_cache(repo, capsys, tmp_path):
    cache = tmp_path / "cache.json"
    assert repo.build(now=NOW) == 0
    old = repo.tmp / "old"
    shutil.copytree(repo.site, old)
    assert repo.build(previous=old, now="2026-12-02T00:00:00Z") == 0  # version 2
    assert run_check(repo.site, "--cache", str(cache), now="2026-12-02T00:00:00Z") == 0
    assert json.loads(cache.read_text())["version"] == 2
    capsys.readouterr()
    assert run_check(old, "--cache", str(cache), now="2026-12-02T00:00:00Z") == 1
    assert "went back from version 2 to 1" in capsys.readouterr().err


def test_a_changed_repo_key_is_refused_by_the_cache_and_by_pin(repo, capsys, tmp_path):
    cache = tmp_path / "cache.json"
    assert repo.build(now=NOW) == 0
    assert run_check(repo.site, "--cache", str(cache)) == 0
    # the maintainer rotates the repo key and publishes a fresh repo (version 1 again, no previous)
    new = make_key(repo.tmp / "rot", "rot")
    repo.repo_key = new
    repo.write_repo_yaml()
    shutil.rmtree(repo.site)
    assert repo.build(now=NOW) == 0
    capsys.readouterr()
    assert run_check(repo.site, "--cache", str(cache)) == 1
    assert "repo key changed" in capsys.readouterr().err
    assert run_check(repo.site, "--pin", repo.tmp.joinpath("keys", "repo.pub").read_text().splitlines()[-1]) == 1


def test_a_repo_key_rotation_needs_the_flag_at_build_time(repo, capsys):
    assert repo.build(now=NOW) == 0
    previous = repo.tmp / "previous"
    shutil.copytree(repo.site, previous)
    new = make_key(repo.tmp / "rot", "rot")
    repo.repo_key = new
    repo.write_repo_yaml()
    assert repo.build(previous=previous, now=NOW) == 1
    assert "rotation of the repo key" in capsys.readouterr().err
    assert repo.build("--accept-repo-key-change", previous=previous, now="2026-12-02T00:00:00Z") == 0
    assert read_json(repo.site)["version"] == 2


def test_the_placeholder_repo_yaml_gives_a_clear_message(tmp_path, capsys):
    (tmp_path / "repo.yaml").write_text(yaml.safe_dump({"format": 1, "name": "x", "description": "y", "maintainer": {"name": "z"},
                                                          "homepage": "https://example.invalid/", "key": "PASTE_YOUR_PUBLIC_KEY_HERE"}))
    assert build_repo.main(["--root", str(tmp_path), "--validate-only"]) == 1
    assert "second line of your minisign.pub" in capsys.readouterr().err


def test_validate_only_needs_no_secret_key_and_writes_nothing(repo):
    assert build_repo.main(["--root", str(repo.root), "--artifacts", str(repo.artifacts), "--out", str(repo.site), "--validate-only"]) == 0
    assert not repo.site.exists()


def test_revoked_entries_are_checked_and_published(repo, capsys):
    (repo.root / "revoked.yaml").write_text(yaml.safe_dump({"revoked": [{"id": EXT_ID, "version": "1.0.0", "sha256": "ab" * 32, "reason": "Test.", "at": "2026-12-01"}]}))
    assert repo.build(now=NOW) == 0
    assert read_json(repo.site)["revoked"][0]["reason"] == "Test."
    (repo.root / "revoked.yaml").write_text(yaml.safe_dump({"revoked": [{"id": EXT_ID, "version": "1.0.0", "sha256": "nothex", "reason": "Test.", "at": "2026-12-01"}]}))
    assert repo.build(now=NOW) == 1
    assert "sha256" in capsys.readouterr().err


# ---- the expiry is optional, and never more than 90 days


def test_the_template_repo_yaml_has_an_expiry_of_30_days():
    template = yaml.safe_load((build_repo.ROOT / "repo.yaml").read_text())
    assert template["expires_days"] == 30


def test_a_repo_without_an_expiry_builds_and_checks_with_a_notice(repo, capsys):
    repo.write_repo_yaml(expires_days=None)
    assert repo.build(now=NOW) == 0
    out = capsys.readouterr().out
    assert "no expiry" in out and "does not prove its list is current" in out
    assert "expires" not in read_json(repo.site)
    assert run_check(repo.site, "--deep", "--artifacts", str(repo.artifacts)) == 0
    out = capsys.readouterr().out
    assert "OK:" in out and "no expiry" in out and "Notice: This repo does not prove its list is current" in out
    # a later check long after the build still passes: nothing says the list is old, which is exactly the notice
    assert run_check(repo.site, now="2030-01-01T00:00:00Z") == 0


def test_the_command_line_can_set_or_override_the_expiry(repo, capsys):
    repo.write_repo_yaml(expires_days=None)
    assert repo.build("--days", "10", now=NOW) == 0
    assert read_json(repo.site)["expires"] == "2026-12-11T00:00:00Z"
    repo.write_repo_yaml(expires_days=60)
    assert repo.build("--days", "10", now=NOW) == 0
    assert read_json(repo.site)["expires"] == "2026-12-11T00:00:00Z"
    assert repo.build(now=NOW) == 0
    assert read_json(repo.site)["expires"] == "2027-01-30T00:00:00Z"


def test_an_expiry_of_120_days_is_refused_at_build_time(repo, capsys):
    repo.write_repo_yaml(expires_days=120)
    assert repo.build(now=NOW) == 1
    assert "90 days at most" in capsys.readouterr().err
    repo.write_repo_yaml(expires_days=30)
    assert repo.build("--days", "120", now=NOW) == 1
    assert "90 days at most" in capsys.readouterr().err
    repo.write_repo_yaml(expires_days=90)
    assert repo.build(now=NOW) == 0
    for bad in (0, -5, True, "30"):
        repo.write_repo_yaml(expires_days=bad)
        assert build_repo.main(["--root", str(repo.root), "--artifacts", str(repo.artifacts), "--validate-only"]) == 1
        assert "whole number of days" in capsys.readouterr().err


def test_a_published_repo_json_with_a_120_day_expiry_is_refused_by_check(repo, capsys):
    from conftest import sign_repo_json
    assert repo.build(now=NOW) == 0
    sign_repo_json(repo, expires="2027-04-01T00:00:00Z")  # 120 days after `generated`
    capsys.readouterr()
    assert run_check(repo.site) == 1
    assert "more than 90 days after `generated`" in capsys.readouterr().err
    sign_repo_json(repo, expires="2027-02-28T00:00:00Z")  # exactly 89 days
    assert run_check(repo.site) == 0
