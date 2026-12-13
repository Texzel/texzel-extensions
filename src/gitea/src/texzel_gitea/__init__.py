"""Gitea: opens, finds, comments on and closes issues on the owner's own Gitea server, and lists the owner's repositories.

It uses the REST API under `<server>/api/v1`, with the access token in the `Authorization: token <secret>` header that Gitea documents.
Gitea has no key for a repeated write, so each issue and comment that this extension makes carries a hidden marker. A repeat looks for the marker first.
"""

import datetime as dt
import re
import uuid
from urllib.parse import quote

from texzel_ext import Extension, Health, NeedsSignIn, Option, RateLimited, Refused, TryAgain

ext = Extension()

REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
UNREADABLE = "Gitea gave an answer that this extension cannot read. Check the server address in the settings."


def site(ctx) -> str:
    return ctx.settings["url"].strip().rstrip("/").removesuffix("/api/v1").rstrip("/")


def call(ctx, method: str, path: str, *, params: dict | None = None, body: dict | None = None):
    """One request. Gives the JSON answer and the headers."""
    r = ctx.http.request(method, site(ctx) + "/api/v1" + path, params=params, json=body)
    code = r.status_code
    if code == 401:
        raise NeedsSignIn("Gitea did not accept the access token. It may be wrong or revoked. Make a new token and sign in again.")
    if code == 429:
        after = r.headers.get("retry-after", "")
        raise RateLimited(after=int(after) if after.isdigit() else 60)
    if code >= 500:
        raise TryAgain(f"Gitea answered {code}.")
    try:
        data = r.json()
    except ValueError:
        data = None
    if 300 <= code < 400 or data is None:  # a redirect, or a page that is not JSON: not the Gitea API
        raise Refused(f"The answer did not come from Gitea ({code}). Check the server address in the settings.")
    if code >= 400:  # 403 is "not allowed to do this one thing" in Gitea, for example a token scope that is missing
        said = str(data.get("message") or "")[:300] if isinstance(data, dict) else ""
        raise Refused(f"Gitea refused this ({code}): {said}")
    return data, r.headers


def pages(ctx, path: str, params: dict, *, want: int = 0, cap: int = 20) -> list[dict]:
    """Follow the pages of a list while the Link header has a next page. The address in that header is not used: it may name a server that the owner does not reach."""
    rows, page = [], 1
    while True:
        data, headers = call(ctx, "GET", path, params={**params, "page": page})
        if not isinstance(data, list) or not all(isinstance(d, dict) for d in data):
            raise Refused(UNREADABLE)
        rows += data
        if want and len(rows) >= want:
            return rows[:want]
        if not data or 'rel="next"' not in headers.get("link", "") or page >= cap:
            return rows
        page += 1


def marker(key: str) -> str:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"texzel:{key}").hex


def repo_of(ctx, given: str | None) -> str:
    name = given or ctx.settings.get("repo") or ""
    if not name:
        raise Refused("Name a repository, or choose a default repository in the settings of the Gitea extension.")
    if not REPO.fullmatch(name) or ".." in name.split("/") or "." in name.split("/"):
        raise Refused("Give the repository as owner/name.")
    return quote(name, safe="/")


def issue_of(i) -> dict:
    if not isinstance(i, dict) or not isinstance(i.get("number"), int):
        raise Refused(UNREADABLE)
    return i


def due_of(i: dict) -> str:
    text = str(i.get("due_date") or "")
    return text[:10] if text and not text.startswith("0001") else ""


def names(i: dict) -> list[str]:
    return [str(x["name"]) for x in i.get("labels") or [] if isinstance(x, dict) and x.get("name")]


def full_name(i: dict) -> str:
    return str((i.get("repository") or {}).get("full_name") or "")


@ext.test
def check(ctx) -> Health:
    # Both calls need a signed in user, so a wrong token cannot pass as an anonymous reader of public data.
    try:
        call(ctx, "GET", "/user/repos", params={"limit": 1})
        call(ctx, "GET", "/repos/issues/search", params={"limit": 1, "type": "issues"})
    except Refused as e:
        return Health.misconfigured(f"Gitea accepts the token, but refused a call. The token may lack a permission that the README lists. {e}"[:400])
    return Health.ok("Gitea answered.")


def repo_rows(ctx, limit: int = 1000) -> list[dict]:
    # GET /user/repos gives the repositories that the user owns or works on, as Gitea decides.
    return pages(ctx, "/user/repos", {"limit": 50}, want=limit, cap=40)


@ext.options("repo")
def repo_menu(ctx) -> list[Option]:
    return [Option(value=str(r["full_name"]), label=str(r["full_name"])) for r in repo_rows(ctx)
            if isinstance(r.get("full_name"), str) and r.get("has_issues") and not r.get("archived")]


def label_ids(ctx, repo: str, wanted: list[str]) -> list[int]:
    if not wanted:
        return []
    have = [x for x in pages(ctx, f"/repos/{repo}/labels", {"limit": 50}, cap=20) if isinstance(x.get("id"), int) and isinstance(x.get("name"), str)]
    ids = []
    for name in wanted:
        hit = next((x for x in have if x["name"] == name), None) or next((x for x in have if x["name"].lower() == name.lower()), None)
        if not hit:
            raise Refused(f"The repository has no label named {name[:100]}. Make the label in Gitea first.")
        ids.append(hit["id"])
    return ids


def marked_issue(ctx, repo: str, mark: str) -> dict | None:
    """The search index of Gitea may be a moment late for a new issue, so the newest issues are read too."""
    for extra in ({"q": mark}, {}):
        rows = pages(ctx, f"/repos/{repo}/issues", {"state": "all", "type": "issues", "limit": 50} | extra, cap=2)
        hit = next((i for i in rows if f"texzel:{mark}" in str(i.get("body") or "")), None)
        if hit:
            return issue_of(hit)
    return None


@ext.action("create_issue")
def create_issue(ctx, inputs: dict) -> dict:
    repo = repo_of(ctx, inputs.get("repo"))
    mark = marker(ctx.idempotency_key)
    wanted = label_ids(ctx, repo, inputs.get("labels") or [])  # a missing label is refused before anything is made
    body = {"title": inputs["title"].strip(), "body": f"{inputs.get('body', '').strip()}\n\n<!--texzel:{mark}-->".strip(), "labels": wanted}
    if inputs.get("due"):
        try:
            body["due_date"] = f"{dt.date.fromisoformat(inputs['due']).isoformat()}T12:00:00Z"  # midday, so the day holds in most time zones
        except ValueError:
            raise Refused("Give the date as YYYY-MM-DD, like 2026-12-31.") from None
    old = marked_issue(ctx, repo, mark)
    made = old
    if not old:
        made, _ = call(ctx, "POST", f"/repos/{repo}/issues", body=body)
        issue_of(made)
    said = f"Opened issue {made['number']} in {repo}." if not old else "This issue was already in Gitea. Nothing was added."
    # Gitea drops labels and the due date, without an error, for an account that cannot triage issues in that repository.
    if not old and (len(names(made)) < len(wanted) or (inputs.get("due") and not due_of(made))):
        said += " Gitea left out the labels or the due date, because this account may not set them in this repository."
    return {"number": made["number"], "created": not old, "repo": repo, "url": str(made.get("html_url") or ""), "message": said}


@ext.action("find_issues")
def find_issues(ctx, inputs: dict) -> dict:
    params = {"state": inputs.get("state", "open"), "type": "issues", "limit": 50} | ({"q": inputs["text"]} if inputs.get("text") else {})
    path = f"/repos/{repo_of(ctx, inputs['repo'])}/issues" if inputs.get("repo") else "/repos/issues/search"  # no repository: every one that the token can see
    rows = pages(ctx, path, params, want=inputs.get("limit", 20), cap=4)
    return {"issues": [{"number": i["number"], "title": str(i.get("title") or ""), "state": str(i.get("state") or ""), "repo": full_name(i) or inputs.get("repo", ""),
                        "url": str(i.get("html_url") or ""), "labels": names(i), "due": due_of(i), "comments": i["comments"] if isinstance(i.get("comments"), int) else 0}
                       for i in map(issue_of, rows)]}


@ext.action("comment_issue")
def comment_issue(ctx, inputs: dict) -> dict:
    path = f"/repos/{repo_of(ctx, inputs.get('repo'))}/issues/{inputs['number']}/comments"
    mark = marker(ctx.idempotency_key)
    old, _ = call(ctx, "GET", path)  # Gitea gives every comment of an issue in one answer
    if not isinstance(old, list):
        raise Refused(UNREADABLE)
    seen = next((c for c in old if isinstance(c, dict) and f"texzel:{mark}" in str(c.get("body") or "")), None)
    if seen:
        return {"id": int(seen["id"]) if isinstance(seen.get("id"), int) else 0, "created": False, "url": str(seen.get("html_url") or ""),
                "message": "This comment was already on the issue. Nothing was added."}
    made, _ = call(ctx, "POST", path, body={"body": f"{inputs['comment'].strip()}\n\n<!--texzel:{mark}-->"})
    if not isinstance(made, dict):
        raise Refused(UNREADABLE)
    return {"id": int(made["id"]) if isinstance(made.get("id"), int) else 0, "created": True, "url": str(made.get("html_url") or ""),
            "message": f"Added the comment to issue {inputs['number']}."}


@ext.action("close_issue")
def close_issue(ctx, inputs: dict) -> dict:
    path = f"/repos/{repo_of(ctx, inputs.get('repo'))}/issues/{inputs['number']}"
    issue = issue_of(call(ctx, "GET", path)[0])
    url = str(issue.get("html_url") or "")
    if issue.get("pull_request"):
        raise Refused("This is a pull request, not an issue. Close it in Gitea.")
    if issue.get("state") == "closed":
        return {"number": issue["number"], "closed": False, "url": url, "message": "This issue was already closed. Nothing changed."}
    call(ctx, "PATCH", path, body={"state": "closed"})
    return {"number": issue["number"], "closed": True, "url": url, "message": f"Closed issue {issue['number']}."}


@ext.action("list_repos")
def list_repos(ctx, inputs: dict) -> dict:
    return {"repos": [{"name": str(r["full_name"]), "private": bool(r.get("private")), "description": str(r.get("description") or "")[:200], "issues": bool(r.get("has_issues")),
                       "archived": bool(r.get("archived")), "url": str(r.get("html_url") or "")}
                      for r in repo_rows(ctx, inputs.get("limit", 50)) if isinstance(r.get("full_name"), str)]}
