#!/usr/bin/env python3
"""Build, sign and check a Texzel extension repo (repo format 1).

Build (the default), run from the repo folder or with --root:

    tools/build_repo.py --previous https://you.github.io/your-repo/repo.json

  Reads repo.yaml, extensions/*.yaml and revoked.yaml. Checks every version of every extension the way a Texzel server checks an install
  (SHA-256, signature against the key pinned for the extension, permissions snapshot, computed risk). Refuses a change of extension key and a
  change of a published version compared with the previous repo.json. Writes site/repo.json, site/repo.json.minisig and site/index.html, signed
  with the repo secret key. The secret key comes from --secret-key FILE, or the environment variable TEXZEL_REPO_SECRET_KEY_FILE (a path),
  or TEXZEL_REPO_SECRET_KEY (the file text). The password comes from TEXZEL_REPO_KEY_PASSWORD (an empty value is a key with no password) or a prompt.
  The secret key is never printed and never written inside the repo.

Validate only (no secret key needed, used by the pull request check):

    tools/build_repo.py --validate-only

Check a published repo the way a server does:

    tools/build_repo.py --check https://you.github.io/your-repo/repo.json --cache ~/.cache/my-repo-cache.json

  Verifies the signature with the repo key (pinned in the cache file, or given with --pin, or trusted on first use), that the version is not lower
  than the cached one, and that the list has not expired (a repo with no `expires` passes with a notice) and is not set for more than 90 days. With --deep it also downloads and verifies every package.

Exit codes: 0 fine, 1 a check failed, 2 bad usage or an input that could not be read.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import html
import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from texzel_ext import index, manifest as mf, package, signing

FORMAT = 1
DEFAULT_DAYS = 30
MAX_DAYS = 90
NO_EXPIRY_NOTICE = ("This repo does not prove its list is current. repo.json has no `expires`, so a mirror or host can keep serving an old copy and a revocation would not reach a server. "
                    f"Set `expires_days` in repo.yaml ({DEFAULT_DAYS} is the default of the template).")
MAX_DOWNLOAD = 64 * 1024 * 1024
ROOT = Path(__file__).resolve().parent.parent


class RepoError(Exception):
    """One or more problems, each a plain sentence. `problems` holds them all."""

    def __init__(self, problems: list[str] | str):
        self.problems = [problems] if isinstance(problems, str) else list(problems)
        super().__init__("; ".join(self.problems))


class _Loader(yaml.SafeLoader):
    """A YAML loader that leaves dates as text, so `released: 2026-12-02` stays a string like the index schema wants."""


_Loader.yaml_implicit_resolvers = {k: [(t, r) for t, r in v if t != "tag:yaml.org,2002:timestamp"] for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()}


def load_yaml(path: Path) -> object:
    try:
        return yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader)
    except (OSError, yaml.YAMLError) as e:
        raise RepoError(f"{path.name}: cannot be read as YAML ({str(e).splitlines()[0] if str(e) else type(e).__name__}).") from e


def utc(value: str, field: str) -> datetime:
    """Parse a UTC time written like 2026-12-30T00:00:00Z. A date alone, or a time with no Z or offset, is refused."""
    if not isinstance(value, str) or "T" not in value:
        raise RepoError(f"`{field}` must be a UTC date and time like 2026-12-30T00:00:00Z.")
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise RepoError(f"`{field}` is {value!r}. Write it like 2026-12-30T00:00:00Z.") from None
    if when.tzinfo is None:
        raise RepoError(f"`{field}` has no time zone. Write it like 2026-12-30T00:00:00Z.")
    return when.astimezone(timezone.utc)


def stamp(when: datetime) -> str:
    return when.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fingerprint(key_line: str) -> str:
    """The fingerprint a server shows for a repo key: SHA-256 of the 42 key bytes, in upper case groups of 8 hex characters."""
    signing.public_key_text(key_line)  # raises for a bad key
    digest = hashlib.sha256(base64.b64decode(key_line.strip())).hexdigest().upper()
    return " ".join(digest[i:i + 8] for i in range(0, 64, 8))


def repo_comment(version: int, sha: str) -> str:
    """The signed (trusted) comment of repo.json.minisig. It ties the signature to one version of one file."""
    return f"texzel-repo {version} {sha}"


def fetch(src: str, *, what: str = "file") -> bytes:
    """Read a local path, or an https address (http only for localhost, for tests). Never more than 64 MiB."""
    if "://" not in src:
        try:
            return Path(src).read_bytes()
        except OSError as e:
            raise RepoError(f"Cannot read {what} {src}: {e.strerror or e}.") from e
    parts = urllib.parse.urlsplit(src)
    local = parts.hostname in ("localhost", "127.0.0.1", "::1")
    if parts.scheme != "https" and not (parts.scheme == "http" and local):
        raise RepoError(f"{what} {src} must be an https address.")
    req = urllib.request.Request(src, headers={"User-Agent": "texzel-repo-tool"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read(MAX_DOWNLOAD + 1)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RepoError(f"Cannot download {what} {src}: {getattr(e, 'reason', e)}.") from e
    if len(data) > MAX_DOWNLOAD:
        raise RepoError(f"{what} {src} is larger than 64 MiB.")
    return data


def locate(src: str) -> str:
    """The address or path of repo.json for a folder, a site address or a file."""
    if "://" in src:
        return src if src.endswith(".json") else src.rstrip("/") + "/repo.json"
    p = Path(src).expanduser()
    return str(p / "repo.json" if p.is_dir() else p)


# ---------------------------------------------------------------------------------------------------------------------------------
# Source files


def days_problems(days: object, what: str) -> list[str]:
    if not _is_int(days) or days < 1:
        return [f"{what} must be a whole number of days from 1 to {MAX_DAYS}."]
    if days > MAX_DAYS:
        return [f"{what} is {days}. A repo list is valid for {MAX_DAYS} days at most ({DEFAULT_DAYS} is the default), because a server cannot tell a long gap from a mirror that holds back a newer list."]
    return []


def load_repo_yaml(root: Path) -> dict:
    path = root / "repo.yaml"
    if not path.is_file():
        raise RepoError("repo.yaml is missing.")
    doc = load_yaml(path)
    if not isinstance(doc, dict):
        raise RepoError("repo.yaml must be a mapping with format, name, description, maintainer, homepage and key.")
    problems = []
    allowed = {"format", "name", "description", "maintainer", "homepage", "key", "expires_days"}
    for k in sorted(set(doc) - allowed):
        problems.append(f"repo.yaml: unknown field `{k}`.")
    if doc.get("format") != FORMAT:
        problems.append(f"repo.yaml: `format` must be {FORMAT}.")
    for k in ("name", "description"):
        if not isinstance(doc.get(k), str) or not doc[k].strip():
            problems.append(f"repo.yaml: `{k}` is required.")
    if isinstance(doc.get("name"), str) and len(doc["name"]) > 60:
        problems.append("repo.yaml: `name` is longer than 60 characters.")
    m = doc.get("maintainer")
    if not isinstance(m, dict) or not isinstance(m.get("name"), str) or not m["name"].strip():
        problems.append("repo.yaml: `maintainer` needs a `name`.")
    elif m.get("url") is not None and not (isinstance(m["url"], str) and m["url"].startswith("https://")):
        problems.append("repo.yaml: `maintainer.url` must be an https address.")
    elif set(m) - {"name", "url"}:
        problems.append("repo.yaml: `maintainer` has only `name` and `url`.")
    if not (isinstance(doc.get("homepage"), str) and doc["homepage"].startswith("https://")):
        problems.append("repo.yaml: `homepage` must be an https address.")
    if doc.get("expires_days") is not None:
        problems.extend(days_problems(doc["expires_days"], "repo.yaml: `expires_days`"))
    try:
        signing.public_key_text(str(doc.get("key", "")))
        if not str(doc["key"]).startswith("RW"):
            raise signing.SignatureError("x")
    except Exception:
        problems.append("repo.yaml: `key` is not a minisign public key line. Paste the second line of your minisign.pub file (it starts with RW).")
    if problems:
        raise RepoError(problems)
    doc["key"] = doc["key"].strip()
    return doc


def load_extensions(root: Path) -> list[dict]:
    folder = root / "extensions"
    docs, problems = [], []
    for path in sorted(folder.glob("*.yaml")) if folder.is_dir() else []:
        doc = load_yaml(path)
        if not isinstance(doc, dict):
            problems.append(f"{path.name}: must be a mapping.")
            continue
        for p in index.validate_file(doc):
            problems.append(f"{path.name}: {p.path} {p.message}")
        if doc.get("id") != path.stem:
            problems.append(f"{path.name}: the file name must be the extension id ({doc.get('id')}.yaml).")
        if not doc.get("key"):
            problems.append(f"{path.name}: `key` is required in a repo. Add the public key that signs this extension.")
        docs.append(doc)
    if problems:
        raise RepoError(problems)
    return docs


REVOKED_FIELDS = {"id", "version", "sha256", "reason", "at"}


def check_revoked(entries: object) -> list[dict]:
    if not isinstance(entries, list):
        raise RepoError("revoked must be a list.")
    out, problems = [], []
    for i, e in enumerate(entries):
        if not isinstance(e, dict):
            problems.append(f"revoked[{i}] must be a mapping.")
            continue
        for k in ("id", "version", "sha256", "reason", "at"):
            if not isinstance(e.get(k), str) or not e[k].strip():
                problems.append(f"revoked[{i}]: `{k}` is required and must be text (put the version in quotes).")
        if isinstance(e.get("sha256"), str) and not (len(e["sha256"]) == 64 and all(c in "0123456789abcdef" for c in e["sha256"])):
            problems.append(f"revoked[{i}]: `sha256` must be 64 lower case hex characters.")
        for k in sorted(set(e) - REVOKED_FIELDS):
            problems.append(f"revoked[{i}]: unknown field `{k}`.")
        out.append({k: e[k] for k in ("id", "version", "sha256", "reason", "at") if k in e})
    if problems:
        raise RepoError(problems)
    return out


def load_revoked(root: Path) -> list[dict]:
    path = root / "revoked.yaml"
    if not path.is_file():
        return []
    doc = load_yaml(path)
    if doc is None:
        return []
    if not isinstance(doc, dict) or set(doc) - {"revoked"}:
        raise RepoError("revoked.yaml has one key, `revoked`, with a list of entries.")
    return check_revoked(doc.get("revoked") or [])


# ---------------------------------------------------------------------------------------------------------------------------------
# Checks of one extension version


def _artifact_bytes(url: str, artifacts: Path | None, what: str) -> bytes:
    name = Path(urllib.parse.urlsplit(url).path).name
    if artifacts is not None and (artifacts / name).is_file():
        return (artifacts / name).read_bytes()
    return fetch(url, what=what)


def check_version_entry(doc: dict, entry: dict, artifacts: Path | None) -> list[str]:
    """The checks a server runs for one version: SHA-256, signature by the pinned key, manifest, permissions snapshot, computed risk."""
    tag = f"{doc['id']} {entry.get('version')}"
    if entry.get("level") != "community":
        return [f"{tag}: `level` must be community. Only Texzel can make a version Verified, and it does not review a community repo."]
    try:
        data = _artifact_bytes(entry["artifact"], artifacts, "package")
        sig = _artifact_bytes(entry["signature"], artifacts, "signature").decode("utf-8", "replace")
    except RepoError as e:
        return [f"{tag}: {m}" for m in e.problems]
    try:
        index.verify_artifact(data, entry, doc, sig)
    except signing.SignatureError as e:
        return [f"{tag}: {e}"]
    except Exception as e:  # a damaged signature file can raise from the base64 or struct code
        return [f"{tag}: the signature file cannot be read ({type(e).__name__})."]
    try:
        man, _ = package.read(data)
    except package.PackageError as e:
        return [f"{tag}: {e}"]
    out = [f"{tag}: manifest {p.path} {p.message}" for p in mf.errors_only(mf.validate(man))]
    for p in index.check_version(doc, entry, man):
        out.append(f"{tag}: {p.path} {p.message} {p.fix}".strip())
    return out


def check_extension_docs(docs: list[dict], previous: dict | None, artifacts: Path | None) -> list[str]:
    problems: list[str] = []
    prev_docs = {d["id"]: d for d in (previous or {}).get("extensions", [])}
    seen = set()
    for doc in docs:
        if doc["id"] in seen:
            problems.append(f"{doc['id']}: listed twice.")
        seen.add(doc["id"])
        old = prev_docs.get(doc["id"])
        pin = index.pin_key(doc, old)
        if pin:
            problems.append(f"{doc['id']}: the extension key changed from the one in the published repo.json. {pin.fix} A repo never changes the key of a published extension.")
        versions = [v.get("version") for v in doc["versions"]]
        if len(set(versions)) != len(versions):
            problems.append(f"{doc['id']}: a version is listed twice.")
        if old:
            now_by = {v["version"]: v for v in doc["versions"]}
            for v in old["versions"]:
                cur = now_by.get(v["version"])
                if cur is None:
                    problems.append(f"{doc['id']} {v['version']}: this version was published and is now missing. Never delete a published version, add it to revoked.yaml instead.")
                elif cur["sha256"] != v["sha256"]:
                    problems.append(f"{doc['id']} {v['version']}: this version was published with another SHA-256. A published version never changes, release a new version.")
        for entry in doc["versions"]:
            problems.extend(check_version_entry(doc, entry, artifacts))
    return problems


# ---------------------------------------------------------------------------------------------------------------------------------
# Reading and checking a published repo.json


def read_published(src: str) -> tuple[bytes, str]:
    where = locate(src)
    return fetch(where, what="repo.json"), fetch(where + ".minisig", what="repo.json.minisig").decode("utf-8", "replace")


def _is_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def check_published(src: str, *, cache: Path | None = None, pin: str | None = None, now: datetime | None = None, deep: bool = False,
                    artifacts: Path | None = None, write_cache: bool = True) -> dict:
    """What a server does with a repo address. Returns a summary. Raises RepoError with every problem found."""
    now = now or datetime.now(timezone.utc)
    raw, sig = read_published(src)
    try:
        doc = json.loads(raw)
    except ValueError:
        raise RepoError("repo.json is not valid JSON.") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("key"), str):
        raise RepoError("repo.json has no `key`.")
    cached = None
    if cache is not None and cache.is_file():
        try:
            cached = json.loads(cache.read_text())
        except ValueError:
            raise RepoError(f"The cache file {cache} is damaged. Delete it to trust this repo again on first use.") from None
    pinned = pin or (cached or {}).get("key")
    if pinned and pinned.strip() != doc["key"].strip():
        raise RepoError(f"The repo key changed. Pinned {fingerprint(pinned)}, repo.json now says {fingerprint(doc['key'])}. "
                        "A server asks its owner before it accepts a new key, and so does this check: give --pin with the new key, or delete the cache file.")
    trusted = pinned or doc["key"]
    try:
        comment = signing.verify_file(raw, sig, trusted.strip())
    except signing.SignatureError as e:
        raise RepoError(f"The signature of repo.json is not valid: {e}") from e
    except Exception as e:
        raise RepoError(f"The signature file cannot be read ({type(e).__name__}).") from e
    problems = []
    if doc.get("format") != FORMAT:
        raise RepoError(f"repo.json has format {doc.get('format')!r}. This tool reads format {FORMAT}.")
    for k in ("name", "description", "homepage"):
        if not isinstance(doc.get(k), str):
            problems.append(f"`{k}` is missing.")
    if not isinstance(doc.get("maintainer"), dict) or not doc["maintainer"].get("name"):
        problems.append("`maintainer` is missing.")
    version = doc.get("version")
    if not _is_int(version) or version < 1:
        raise RepoError("`version` must be a whole number from 1.")
    sha = sha256_hex(raw)
    if comment != repo_comment(version, sha):
        problems.append("The signature is for another version of repo.json.")
    notices = []
    try:
        generated = utc(doc.get("generated"), "generated")
        if generated > now + timedelta(days=1):
            problems.append("`generated` is in the future.")
        if "expires" not in doc:
            notices.append(NO_EXPIRY_NOTICE)
        else:
            expires = utc(doc.get("expires"), "expires")
            if now >= expires:
                problems.append(f"repo.json ran out on {expires:%Y-%m-%d %H:%M} UTC. A server does not use an expired list. The maintainer must publish a fresh one.")
            if expires <= generated:
                problems.append("`expires` is not after `generated`.")
            if expires - generated > timedelta(days=MAX_DAYS):
                problems.append(f"`expires` is more than {MAX_DAYS} days after `generated`. A server refuses it. Publish with `expires_days` of {MAX_DAYS} or less.")
    except RepoError as e:
        problems.extend(e.problems)
    if cached:
        if version < cached["version"]:
            problems.append(f"The repo went back from version {cached['version']} to {version}. It is not used.")
        elif version == cached["version"] and sha != cached.get("sha256"):
            problems.append(f"Version {version} of repo.json changed since it was last seen.")
    exts = doc.get("extensions")
    if not isinstance(exts, list) or not isinstance(doc.get("revoked"), list):
        problems.append("`extensions` and `revoked` must be lists.")
    else:
        try:
            check_revoked(doc["revoked"])
        except RepoError as e:
            problems.extend(e.problems)
        ids = set()
        for d in exts:
            if not isinstance(d, dict) or not d.get("key"):
                problems.append("An extension entry has no `key`.")
                continue
            problems.extend(f"{d.get('id')}: {p.path} {p.message}" for p in index.validate_file(d))
            if d.get("id") in ids:
                problems.append(f"{d.get('id')}: listed twice.")
            ids.add(d.get("id"))
        if deep and not problems:
            for d in exts:
                for entry in d["versions"]:
                    problems.extend(check_version_entry(d, entry, artifacts))
    if problems:
        raise RepoError(problems)
    summary = {"name": doc["name"], "key": doc["key"], "fingerprint": fingerprint(doc["key"]), "version": version, "expires": doc.get("expires"),
               "extensions": len(exts), "revoked": len(doc["revoked"]), "first_use": cached is None and not pin, "sha256": sha, "notices": notices}
    if cache is not None and write_cache:
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_name(cache.name + ".tmp")
        tmp.write_text(json.dumps({"format": FORMAT, "key": doc["key"], "name": doc["name"], "version": version, "sha256": sha, "expires": doc.get("expires")}, indent=2) + "\n")
        os.replace(tmp, cache)
    return summary


# ---------------------------------------------------------------------------------------------------------------------------------
# Build


class secret_file:
    """The repo secret key as a path. From --secret-key, TEXZEL_REPO_SECRET_KEY_FILE, or the text in TEXZEL_REPO_SECRET_KEY (a 0600 temp file outside the repo)."""

    def __init__(self, path: str | None):
        self.path, self.tmp = path or os.environ.get("TEXZEL_REPO_SECRET_KEY_FILE"), None

    def __enter__(self) -> Path:
        if self.path:
            p = Path(self.path).expanduser()
            if not p.is_file():
                raise RepoError("The secret key file does not exist.")
            return p
        text = os.environ.get("TEXZEL_REPO_SECRET_KEY")
        if not text:
            raise RepoError("No secret key. Give --secret-key FILE, or set TEXZEL_REPO_SECRET_KEY_FILE or TEXZEL_REPO_SECRET_KEY.")
        fd, name = tempfile.mkstemp(prefix="texzel-repo-key-")
        self.tmp = Path(name)
        with os.fdopen(fd, "w") as f:
            f.write(text if text.endswith("\n") else text + "\n")
        return self.tmp

    def __exit__(self, *exc) -> None:
        if self.tmp:
            self.tmp.unlink(missing_ok=True)


def key_password() -> str:
    env = os.environ.get("TEXZEL_REPO_KEY_PASSWORD")
    if env is not None:
        return env
    if sys.stdin.isatty():
        return getpass.getpass("Password for the repo secret key: ")
    raise RepoError("No password. Set TEXZEL_REPO_KEY_PASSWORD (an empty value for a key with no password).")


def load_previous(src: str | None, repo_key: str, accept_key_change: bool) -> dict | None:
    if not src:
        return None
    raw, sig = read_published(src)
    try:
        doc = json.loads(raw)
        signing.verify_file(raw, sig, doc["key"])
    except (ValueError, KeyError, TypeError, signing.SignatureError) as e:
        raise RepoError(f"The previous repo.json does not verify against its own key ({e}). Fix --previous, or leave it out for a first publish.") from e
    if doc["key"].strip() != repo_key and not accept_key_change:
        raise RepoError(f"repo.yaml has key {fingerprint(repo_key)} but the published repo.json has {fingerprint(doc['key'])}. "
                        "That is a rotation of the repo key. Servers ask their owners to accept it. If you mean it, run again with --accept-repo-key-change.")
    return doc


def build(args) -> int:
    root = Path(args.root).resolve()
    repo = load_repo_yaml(root)
    docs = load_extensions(root)
    revoked = load_revoked(root)
    days = args.days if args.days is not None else repo.get("expires_days")
    if days is not None and (problems := days_problems(days, "--days" if args.days is not None else "repo.yaml: `expires_days`")):
        raise RepoError(problems)
    previous = load_previous(args.previous, repo["key"], args.accept_repo_key_change)
    artifacts = Path(args.artifacts) if args.artifacts else None
    problems = check_extension_docs(docs, previous, artifacts)
    if problems:
        raise RepoError(problems)
    now = utc(args.now, "--now") if args.now else datetime.now(timezone.utc)
    version = (previous["version"] + 1) if previous else 1
    doc = {"format": FORMAT, "name": repo["name"], "description": repo["description"], "maintainer": repo["maintainer"], "homepage": repo["homepage"], "key": repo["key"],
           "version": version, "generated": stamp(now), **({"expires": stamp(now + timedelta(days=days))} if days is not None else {}), "extensions": docs, "revoked": revoked}
    text = json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
    print(f"Checked {len(docs)} extension(s), {sum(len(d['versions']) for d in docs)} version(s), {len(revoked)} revoked entr{'y' if len(revoked) == 1 else 'ies'}.")
    if args.validate_only:
        print("Valid. Nothing was written (--validate-only).")
        return 0
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    target = out / "repo.json"
    target.write_text(text, encoding="utf-8")
    with secret_file(args.secret_key) as secret:
        password = key_password()
        try:
            key_id, key = signing.load_secret(secret, password)
        except signing.SignatureError as e:
            raise RepoError(str(e)) from e
        want_id, want_pk = signing.public_key_text(repo["key"])
        if key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw) != want_pk or key_id != want_id:
            raise RepoError("The secret key is not the key in repo.yaml. Use the secret key that goes with `key`.")
        signing.sign_file(target, secret, password, repo_comment(version, sha256_hex(text.encode("utf-8"))))
    (out / "index.html").write_text(render_index(doc, args.url), encoding="utf-8")
    (out / ".nojekyll").write_text("")
    summary = check_published(str(target), pin=repo["key"], now=now, deep=False, write_cache=False)
    print(f"Wrote {target} and {target}.minisig (version {version}, {'expires ' + doc['expires'] if 'expires' in doc else 'no expiry'}).")
    for notice in summary["notices"]:
        print(f"Notice: {notice}")
    print(f"Repo key fingerprint: {summary['fingerprint']}")
    return 0


def render_index(doc: dict, url: str | None) -> str:
    e = html.escape
    rows = "".join(f"<li><strong>{e(d['name'])}</strong> <code>{e(d['id'])}</code>, latest {e(d['versions'][-1]['version'])}</li>" for d in doc["extensions"]) or "<li>No extensions yet.</li>"
    address = e(url.rstrip("/") + "/repo.json") if url else "the address of repo.json on this site"
    return (f"<!doctype html><html lang=\"en\"><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            f"<title>{e(doc['name'])}</title><body style=\"font:16px/1.5 system-ui;max-width:42rem;margin:2rem auto;padding:0 1rem\">"
            f"<h1>{e(doc['name'])}</h1><p>{e(doc['description'])}</p><p>Maintainer: {e(doc['maintainer']['name'])}. "
            f"<a href=\"{e(doc['homepage'])}\">Homepage</a>.</p><h2>Add this repo to a Texzel server</h2>"
            f"<p>Address: <code>{address}</code></p><p>Key fingerprint (compare it with the one the maintainer gave you):<br><code>{e(fingerprint(doc['key']))}</code></p>"
            f"<p>This is a community repo. Texzel does not review it. Add it only if you trust the maintainer.</p>"
            f"<h2>Extensions</h2><ul>{rows}</ul><p>Version {doc['version']}, {'expires ' + e(doc['expires']) if 'expires' in doc else 'no expiry'}.</p></body></html>\n")


def check(args) -> int:
    summary = check_published(args.check, cache=Path(args.cache).expanduser() if args.cache else None, pin=args.pin,
                              now=utc(args.now, "--now") if args.now else None, deep=args.deep, artifacts=Path(args.artifacts) if args.artifacts else None)
    print(f"OK: {summary['name']}, version {summary['version']}, {summary['extensions']} extension(s), {summary['revoked']} revoked, "
          f"{'expires ' + summary['expires'] if summary['expires'] else 'no expiry'}.")
    for notice in summary["notices"]:
        print(f"Notice: {notice}")
    print(f"Repo key fingerprint: {summary['fingerprint']}")
    if summary["first_use"]:
        print("First use: this key was trusted because nothing was pinned. Compare the fingerprint with the one the maintainer published." + (" It is now saved in the cache file." if args.cache else " Use --cache to remember it."))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build, sign and check a Texzel extension repo (format 1).")
    ap.add_argument("--root", default=str(ROOT), help="the repo folder (default: the folder that holds tools/)")
    ap.add_argument("--out", default="site", help="where to write repo.json and the site (default: site, relative to the current folder)")
    ap.add_argument("--artifacts", help="a folder with .tzx and .minisig files, used before any download")
    ap.add_argument("--previous", help="the published repo.json (address or path). Leave it out for a first publish")
    ap.add_argument("--secret-key", help="the repo secret key file (or set TEXZEL_REPO_SECRET_KEY_FILE or TEXZEL_REPO_SECRET_KEY)")
    ap.add_argument("--days", type=int, help=f"days until repo.json expires, 1 to {MAX_DAYS} (default: `expires_days` of repo.yaml; with neither, repo.json has no expiry)")
    ap.add_argument("--now", help="override the current UTC time, like 2026-12-30T00:00:00Z (for tests)")
    ap.add_argument("--url", help="the address of the published site, for index.html")
    ap.add_argument("--validate-only", action="store_true", help="run every check, write nothing, need no secret key")
    ap.add_argument("--accept-repo-key-change", action="store_true", help="allow repo.yaml to hold a different repo key than the published repo.json (key rotation)")
    ap.add_argument("--check", metavar="URL_OR_PATH", help="verify a published repo.json the way a server does, instead of building")
    ap.add_argument("--cache", help="with --check: a file that remembers the pinned key and the newest version seen")
    ap.add_argument("--pin", help="with --check: the repo public key to require (the RW... line)")
    ap.add_argument("--deep", action="store_true", help="with --check: also download and verify every package")
    args = ap.parse_args(argv)
    try:
        return check(args) if args.check else build(args)
    except RepoError as e:
        print("Problems:" if len(e.problems) > 1 else "Problem:", file=sys.stderr)
        for p in e.problems:
            print(f"  {p}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
