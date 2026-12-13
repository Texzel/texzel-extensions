"""The Gitea extension against a small stand-in for the Gitea API. The routes, fields and answers follow the Gitea 28.4.0 swagger file and source."""

import json
import re
from pathlib import Path

import httpx
import pytest
from texzel_ext import NeedsSignIn, RateLimited, Refused, TryAgain
from texzel_ext.testing import Harness

from texzel_gitea import ext

ROOT = Path(__file__).resolve().parent.parent
URL = "https://git.example.test"
APP = "https://internal.example.test"  # what ROOT_URL says. The Link header uses it, and the extension must not follow it
REPOS = [{"full_name": "alice/website", "private": False, "description": "My site", "has_issues": True, "archived": False, "html_url": f"{URL}/alice/website"},
         {"full_name": "alice/notes", "private": True, "description": None, "has_issues": True, "archived": False, "html_url": f"{URL}/alice/notes"},
         {"full_name": "work/api", "private": True, "description": "", "has_issues": False, "archived": False, "html_url": f"{URL}/work/api"},
         {"full_name": "alice/old", "private": False, "description": "", "has_issues": True, "archived": True, "html_url": f"{URL}/alice/old"}]


class FakeGitea:
    def __init__(self, prefix: str = ""):
        self.calls, self.prefix = [], prefix  # the harness writes each request to `calls`
        self.answer: httpx.Response | None = None
        self.scopes = {"read:issue", "write:issue", "read:repository", "read:user"}  # a write scope implies the read scope
        self.signed, self.can_triage, self.index_lag = True, True, False
        self.page_size = 50
        self.labels = {"alice/website": [{"id": 5, "name": "bug"}, {"id": 6, "name": "Help wanted"}]}
        self.issues: dict[str, list[dict]] = {"alice/website": [], "alice/notes": []}
        self.comments: dict[tuple[str, int], list[dict]] = {}
        self.clock = 0

    # ----- helpers for the tests -----
    def seed(self, repo: str, title: str, **extra) -> dict:
        self.clock += 1
        issue = {"id": 900 + self.clock, "number": len(self.issues[repo]) + 1, "title": title, "body": "", "state": "open", "comments": 0, "labels": [], "due_date": None,
                 "pull_request": None, "html_url": f"{URL}{self.prefix}/{repo}/issues/{len(self.issues[repo]) + 1}", "repository": {"full_name": repo}, "created": self.clock} | extra
        self.issues[repo].append(issue)
        return issue

    @staticmethod
    def reply(body, status=200, headers=None):
        return httpx.Response(status, json=body, headers=headers or {})

    def page(self, rows: list, q):
        per = min(int(q.get("limit") or 30), self.page_size)
        number = int(q.get("page") or 1)
        got = rows[(number - 1) * per: number * per]
        more = number * per < len(rows)
        link = {"link": f'<{APP}/api/v1/x?page={number + 1}>; rel="next", <{APP}/api/v1/x?page=9>; rel="last"'} if more else {}
        return self.reply(got, headers={"x-total-count": str(len(rows)), **link})

    # ----- the API -----
    def match(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "git.example.test", "the extension must stay on the server that the owner typed"
        if self.answer is not None:
            return self.answer
        assert request.headers["authorization"] == "token gt_test"
        assert request.url.path.startswith(self.prefix + "/api/v1/"), request.url.path
        route = request.url.path.removeprefix(self.prefix + "/api/v1")
        q, method = request.url.params, request.method
        body = json.loads(request.content) if request.content else {}
        # Gitea 28.4.0 asks /user/repos for read:user and read:repository, both (checked against a real server)
        needs = (["read:user", "read:repository"] if route.startswith("/user/repos") else ["read:issue"]) if method == "GET" else ["write:issue"]
        if not self.signed and route == "/user/repos":
            return self.reply({"message": "token is required"}, 401)
        need = next((n for n in needs if n not in self.scopes and not (n == "read:issue" and "write:issue" in self.scopes)), None)
        if need:
            return self.reply({"message": f"token does not have at least one of required scope(s), required=[{need}], token scope={sorted(self.scopes)}"}, 403)
        if route == "/user/repos":
            return self.page(REPOS, q)
        if route == "/repos/issues/search":
            rows = [i for r in self.issues for i in self.issues[r]]
            return self.page(self.filter(rows, q), q)
        if m := re.fullmatch(r"/repos/([^/]+/[^/]+)/labels", route):
            return self.page(self.labels.get(m[1], []), q) if m[1] in self.issues else self.reply({"message": "The target couldn't be found."}, 404)
        if m := re.fullmatch(r"/repos/([^/]+/[^/]+)/issues", route):
            if m[1] not in self.issues:
                return self.reply({"message": "The target couldn't be found.", "url": "x"}, 404)
            if method == "POST":
                return self.create(m[1], body)
            return self.page(self.filter(self.issues[m[1]], q, listing=True), q)
        if m := re.fullmatch(r"/repos/([^/]+/[^/]+)/issues/(\d+)(/comments)?", route):
            return self.issue_route(method, m[1], int(m[2]), m[3], body)
        raise AssertionError(f"The extension called a route that Gitea does not have: {method} {route}")

    def filter(self, rows: list[dict], q, listing: bool = False) -> list[dict]:
        state, word = q.get("state", "open"), q.get("q", "")
        rows = [i for i in rows if state == "all" or i["state"] == state]
        if q.get("type") == "issues":
            rows = [i for i in rows if not i["pull_request"]]
        if word:  # the search index: it finds words in the title and the body, but not while it lags
            rows = [] if self.index_lag and listing else [i for i in rows if word.lower() in (i["title"] + " " + i["body"]).lower()]
        return sorted(rows, key=lambda i: -i["created"])

    def create(self, repo: str, body: dict):
        if not body.get("title"):
            return self.reply({"message": "[Title]: Required"}, 422)
        issue = self.seed(repo, body["title"], body=body.get("body", ""))
        if self.can_triage:  # a user who cannot write issues has the labels and the due date dropped, with no error
            issue["labels"] = [x for x in self.labels.get(repo, []) if x["id"] in body.get("labels", [])]
            issue["due_date"] = body.get("due_date")
        return self.reply(issue, 201)

    def issue_route(self, method: str, repo: str, number: int, sub: str | None, body: dict):
        issue = next((i for i in self.issues.get(repo, []) if i["number"] == number), None)
        if issue is None:
            return self.reply({"message": "The target couldn't be found."}, 404)
        if sub:
            rows = self.comments.setdefault((repo, number), [])
            if method == "POST":
                rows.append({"id": 300 + len(rows), "body": body["body"], "html_url": f"{issue['html_url']}#issuecomment-{300 + len(rows)}"})
                return self.reply(rows[-1], 201)
            return self.reply(rows)
        if method == "PATCH":
            issue["state"] = body["state"]
            return self.reply(issue, 201)  # Gitea answers an edit with 201
        return self.reply(issue)


@pytest.fixture
def gt():
    return FakeGitea()


def harness(gt, url=URL, **settings) -> Harness:
    h = Harness(ext, root=ROOT, settings={"url": url, "repo": "alice/website", **settings}, secrets={"auth": "gt_test"})
    h.http = gt
    return h


def run(h: Harness, action: str, inputs: dict, key: str):
    return ext.action_handlers[action](h._ctx(key), inputs)


def writes(gt) -> list:
    return [c for c in gt.calls if c.method != "GET"]


# ----- the manifest -----
def test_it_validates_and_the_code_checks_pass():
    from texzel_ext import cli
    rep, code = cli.run_validate(ROOT)
    assert code == 0, rep


# ----- create_issue -----
def test_create_issue_with_every_field(gt):
    out = harness(gt).action("create_issue", {"title": "Fix the footer", "body": "The **logo** is off.", "labels": ["bug", "help wanted"], "due": "2026-12-01"})
    assert out == {"number": 1, "created": True, "repo": "alice/website", "url": f"{URL}/alice/website/issues/1", "message": "Opened issue 1 in alice/website."}
    sent = json.loads([c for c in gt.calls if c.method == "POST"][0].content)
    assert (sent["title"], sent["labels"], sent["due_date"]) == ("Fix the footer", [5, 6], "2026-12-01T12:00:00Z")
    assert sent["body"].startswith("The **logo** is off.\n\n<!--texzel:") and re.search(r"<!--texzel:[0-9a-f]{32}-->$", sent["body"])


def test_create_issue_names_the_repository_or_uses_the_default(gt):
    h = harness(gt)
    h.action("create_issue", {"title": "In notes", "repo": "alice/notes"})
    h.action("create_issue", {"title": "In the default"})
    assert [i["title"] for i in gt.issues["alice/notes"]] == ["In notes"] and [i["title"] for i in gt.issues["alice/website"]] == ["In the default"]


def test_a_second_try_of_the_same_step_opens_no_second_issue(gt):
    h = harness(gt)
    first = run(h, "create_issue", {"title": "Fix the footer", "labels": ["bug"]}, "run-1/open")
    posts = len(writes(gt))
    second = run(h, "create_issue", {"title": "Fix the footer", "labels": ["bug"]}, "run-1/open")
    other = run(h, "create_issue", {"title": "Fix the footer", "labels": ["bug"]}, "run-2/open")
    assert (first["created"], second["created"], other["created"]) == (True, False, True) and second["number"] == first["number"]
    assert len(writes(gt)) == posts + 1 and len(gt.issues["alice/website"]) == 2


def test_a_repeat_finds_the_issue_while_the_search_index_lags_and_when_it_is_closed(gt):
    h = harness(gt)
    first = run(h, "create_issue", {"title": "Fix the footer"}, "run-1/open")
    gt.index_lag = True
    gt.issues["alice/website"][0]["state"] = "closed"
    assert run(h, "create_issue", {"title": "Fix the footer"}, "run-1/open")["number"] == first["number"] and len(gt.issues["alice/website"]) == 1


def test_a_repeat_finds_the_issue_on_the_second_page(gt):
    gt.page_size = 2
    h = harness(gt)
    first = run(h, "create_issue", {"title": "First"}, "run-1/open")
    gt.index_lag = True
    for n in range(3):
        gt.seed("alice/website", f"Later {n}")
    assert run(h, "create_issue", {"title": "First"}, "run-1/open")["created"] is False and first["number"] == 1


def test_an_unknown_label_or_repository_is_refused_before_anything_is_made(gt):
    h = harness(gt)
    with pytest.raises(Refused, match="no label named nope"):
        h.action("create_issue", {"title": "x", "labels": ["bug", "nope"]})
    with pytest.raises(Refused, match="couldn't be found"):
        h.action("create_issue", {"title": "x", "repo": "alice/missing"})
    assert writes(gt) == []


def test_without_the_right_to_triage_the_answer_says_that_labels_and_the_due_date_were_left_out(gt):
    gt.can_triage = False
    out = harness(gt).action("create_issue", {"title": "x", "labels": ["bug"], "due": "2026-12-01"})
    assert out["created"] and "left out the labels or the due date" in out["message"]


def test_no_repository_at_all_is_refused_before_any_call(gt):
    with pytest.raises(Refused, match="Name a repository"):
        harness(gt, repo="").action("create_issue", {"title": "x"})
    assert gt.calls == []


@pytest.mark.parametrize("bad", ["alice", "a/b/c", "../etc", "alice/..", "./x", "al ice/x", "alice/x?y", "alice/x#y"])
def test_a_bad_repository_name_never_reaches_gitea(gt, bad):
    with pytest.raises(Exception, match="do not match|owner/name"):
        harness(gt).action("create_issue", {"title": "x", "repo": bad})
    assert gt.calls == []


def test_a_bad_default_repository_in_the_settings_is_refused(gt):
    with pytest.raises(Refused, match="owner/name"):
        harness(gt, repo="../x").action("create_issue", {"title": "x"})
    assert gt.calls == []


# ----- find_issues -----
def test_find_issues_in_a_repository_by_words_and_state(gt):
    gt.seed("alice/website", "Fix the footer", labels=[{"id": 5, "name": "bug"}], due_date="2026-12-01T12:00:00Z", comments=2)
    gt.seed("alice/website", "Old footer bug", state="closed")
    gt.seed("alice/website", "Add a pull request", pull_request={"merged": False})
    h = harness(gt)
    out = h.action("find_issues", {"repo": "alice/website", "text": "footer"})
    assert out["issues"] == [{"number": 1, "title": "Fix the footer", "state": "open", "repo": "alice/website", "url": f"{URL}/alice/website/issues/1", "labels": ["bug"],
                              "due": "2026-12-01", "comments": 2}]
    assert [i["number"] for i in h.action("find_issues", {"repo": "alice/website", "state": "all"})["issues"]] == [2, 1]
    sent = dict(httpx.URL(gt.calls[0].url).params)
    assert sent["type"] == "issues" and sent["q"] == "footer" and sent["state"] == "open"


def test_find_issues_without_a_repository_searches_every_repository(gt):
    gt.seed("alice/website", "Footer")
    gt.seed("alice/notes", "Footer notes")
    out = harness(gt).action("find_issues", {"text": "footer"})["issues"]
    assert sorted(i["repo"] for i in out) == ["alice/notes", "alice/website"] and "/repos/issues/search" in gt.calls[0].url


def test_find_issues_follows_the_pages_to_the_limit_and_never_leaves_the_server(gt):
    gt.page_size = 2
    for n in range(7):
        gt.seed("alice/website", f"Issue {n}")
    h = harness(gt)
    assert len(h.action("find_issues", {"repo": "alice/website", "limit": 5})["issues"]) == 5
    assert len(h.action("find_issues", {"repo": "alice/website", "limit": 50})["issues"]) == 7  # the fake asserts that every call goes to the typed host


# ----- comment_issue -----
def test_comment_issue_and_a_second_try_adds_nothing(gt):
    gt.seed("alice/website", "Fix the footer")
    h = harness(gt)
    first = run(h, "comment_issue", {"number": 1, "comment": "Fixed in **v2**."}, "run-1/c")
    second = run(h, "comment_issue", {"number": 1, "comment": "Fixed in **v2**."}, "run-1/c")
    other = run(h, "comment_issue", {"number": 1, "comment": "Another"}, "run-2/c")
    assert (first["created"], second["created"], other["created"]) == (True, False, True) and second["id"] == first["id"]
    assert gt.comments[("alice/website", 1)][0]["body"].startswith("Fixed in **v2**.\n\n<!--texzel:") and len(gt.comments[("alice/website", 1)]) == 2


def test_comment_issue_on_a_missing_issue_is_refused(gt):
    with pytest.raises(Refused, match="couldn't be found"):
        run(harness(gt), "comment_issue", {"number": 9, "comment": "Hello"}, "k")


# ----- close_issue -----
def test_close_issue_and_closing_again_changes_nothing(gt):
    gt.seed("alice/website", "Fix the footer")
    h = harness(gt)
    assert h.action("close_issue", {"number": 1}) == {"number": 1, "closed": True, "url": f"{URL}/alice/website/issues/1", "message": "Closed issue 1."}
    assert gt.issues["alice/website"][0]["state"] == "closed"
    assert h.action("close_issue", {"number": 1})["closed"] is False and len(writes(gt)) == 1


def test_close_issue_refuses_a_pull_request(gt):
    gt.seed("alice/website", "A change", pull_request={"merged": False})
    with pytest.raises(Refused, match="pull request"):
        harness(gt).action("close_issue", {"number": 1})
    assert gt.issues["alice/website"][0]["state"] == "open" and writes(gt) == []


# ----- list_repos and the menu -----
def test_list_repos(gt):
    out = harness(gt).action("list_repos", {})
    assert [r["name"] for r in out["repos"]] == ["alice/website", "alice/notes", "work/api", "alice/old"]
    assert out["repos"][1] == {"name": "alice/notes", "private": True, "description": "", "issues": True, "archived": False, "url": f"{URL}/alice/notes"}
    assert [r["name"] for r in harness(gt).action("list_repos", {"limit": 2})["repos"]] == ["alice/website", "alice/notes"]


def test_the_repository_menu_leaves_out_archived_repositories_and_those_without_issues_and_follows_pages(gt):
    gt.page_size = 1
    assert [(o.value, o.label) for o in harness(gt).options("repo")] == [("alice/website", "alice/website"), ("alice/notes", "alice/notes")]
    assert len([c for c in gt.calls if "/user/repos" in c.url]) == 4


# ----- inputs -----
@pytest.mark.parametrize("action, bad", [
    ("create_issue", {"title": "   "}), ("create_issue", {"title": "x" * 256}), ("create_issue", {"title": "x", "labels": ["a", "a"]}), ("create_issue", {"title": "x", "labels": [""]}),
    ("create_issue", {"title": "x", "due": "soon"}), ("create_issue", {"title": "x", "extra": 1}), ("create_issue", {}),
    ("find_issues", {"state": "everything"}), ("find_issues", {"limit": 0}), ("find_issues", {"limit": 51}), ("find_issues", {"text": ""}),
    ("comment_issue", {"number": 0, "comment": "hi"}), ("comment_issue", {"number": "1", "comment": "hi"}), ("comment_issue", {"number": 1, "comment": "  "}), ("comment_issue", {"number": 1}),
    ("close_issue", {"number": -1}), ("close_issue", {"number": 1.5}), ("close_issue", {}), ("list_repos", {"limit": 201}), ("list_repos", {"limit": 0})])
def test_bad_inputs_never_reach_gitea(gt, action, bad):
    with pytest.raises(Exception, match="do not match"):
        harness(gt).action(action, bad)
    assert gt.calls == []


def test_a_day_that_the_calendar_does_not_have_is_refused_before_any_write(gt):
    with pytest.raises(Refused, match="YYYY-MM-DD"):
        harness(gt).action("create_issue", {"title": "x", "due": "2026-13-45"})
    assert writes(gt) == []


# ----- the Test button -----
def test_the_test_button(gt):
    h = harness(gt)
    assert h.test().state == "ok"
    gt.scopes = {"read:repository"}  # the token has no issue scope
    got = h.test()
    assert got.state == "misconfigured" and "required scope" in got.detail
    gt.scopes = {"write:issue", "read:repository"}  # Gitea 28.4.0 also wants read:user for /user/repos
    assert h.test().state == "misconfigured" and "read:user" in h.test().detail
    gt.scopes = {"read:repository", "read:issue"}
    gt.signed = False  # a wrong token is an anonymous reader to Gitea, and /user/repos needs a signed in user
    assert h.test().state == "needs_auth"
    gt.answer = httpx.Response(401, json={"message": "token is required"})
    assert h.test().state == "needs_auth"


def test_a_missing_scope_is_refused_with_the_message_of_gitea(gt):
    gt.seed("alice/website", "Fix the footer")
    gt.scopes = {"read:issue", "read:repository"}
    with pytest.raises(Refused, match=r"403.*required scope"):
        run(harness(gt), "comment_issue", {"number": 1, "comment": "x"}, "k")
    assert gt.comments == {("alice/website", 1): []}


# ----- the address -----
@pytest.mark.parametrize("url, prefix", [(URL + "/", ""), (URL + "/api/v1", ""), (URL + "/api/v1/", ""), (URL + "/gitea", "/gitea"), (URL + "/gitea/api/v1", "/gitea")])
def test_a_trailing_slash_a_path_prefix_and_an_api_suffix_all_work(url, prefix):
    gt = FakeGitea(prefix)
    gt.seed("alice/website", "Fix the footer")
    h = harness(gt, url=url)
    assert h.action("find_issues", {"repo": "alice/website"})["issues"][0]["url"] == f"{URL}{prefix}/alice/website/issues/1"
    assert h.action("create_issue", {"title": "Another"})["number"] == 2


# ----- failures -----
@pytest.mark.parametrize("answer, error", [
    (httpx.Response(401, json={"message": "token is required"}), NeedsSignIn), (httpx.Response(403, json={"message": "You do not have permission."}), Refused),
    (httpx.Response(404, json={"message": "The target couldn't be found."}), Refused), (httpx.Response(422, json={"message": "[Title]: Required"}), Refused),
    (httpx.Response(423, json={"message": "The repository is archived."}), Refused), (httpx.Response(409, json={"message": "conflict"}), Refused),
    (httpx.Response(429, headers={"retry-after": "9"}), RateLimited), (httpx.Response(429, headers={"retry-after": "soon"}), RateLimited),
    (httpx.Response(502), TryAgain), (httpx.Response(500, json={"message": "Internal"}), TryAgain),
    (httpx.Response(404, text="<html>Not found</html>"), Refused), (httpx.Response(302, headers={"location": "/user/login"}), Refused),
    (httpx.Response(200, text="<html>Gitea</html>"), Refused), (httpx.Response(200, json={"issues": []}), Refused), (httpx.Response(200, json=[1, 2]), Refused),
    (httpx.Response(200, json=[{"title": "no number"}]), Refused)])
def test_each_failure_says_what_to_do(gt, answer, error):
    gt.answer = answer
    with pytest.raises(error) as got:
        harness(gt).action("find_issues", {"repo": "alice/website"})
    assert len(str(got.value)) < 450


def test_retry_after_is_kept_and_the_service_message_is_cut_to_300_characters(gt):
    gt.answer = httpx.Response(429, headers={"retry-after": "9"})
    with pytest.raises(RateLimited) as limited:
        harness(gt).action("list_repos", {})
    assert limited.value.after == 9
    gt.answer = httpx.Response(422, json={"message": "y" * 600})
    with pytest.raises(Refused) as got:
        harness(gt).action("list_repos", {})
    assert "y" * 300 in str(got.value) and "y" * 301 not in str(got.value)


def test_an_odd_answer_to_a_create_is_refused_and_not_a_key_error():
    class Odd(FakeGitea):
        def match(self, request):
            if request.method == "POST":
                return httpx.Response(201, json={"title": "no number"})
            return super().match(request)

    with pytest.raises(Refused, match="cannot read"):
        harness(Odd()).action("create_issue", {"title": "x"})


def test_the_secret_never_appears_in_a_log_or_an_error(gt):
    h = harness(gt)
    h.action("list_repos", {})
    gt.answer = httpx.Response(401)
    with pytest.raises(NeedsSignIn) as got:
        h.action("list_repos", {})
    assert "gt_test" not in str(got.value) and all("gt_test" not in text for _, text in h.logs)
