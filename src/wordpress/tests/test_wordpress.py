"""The WordPress extension against a small stand-in for the WordPress REST API. The routes, the fields and the errors are the ones in the WordPress 6.9 source."""

import base64
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from texzel_ext import NeedsSignIn, RateLimited, Refused, TryAgain
from texzel_ext.testing import Harness

from texzel_wordpress import ext

ROOT = Path(__file__).resolve().parent.parent
URL = "https://blog.example.test"
ROLES = {"editor": {"edit_posts", "publish_posts", "edit_others_posts", "manage_categories"}, "author": {"edit_posts", "publish_posts"}, "contributor": {"edit_posts"}, "subscriber": set()}


def failure(status, code, message, **data):
    return httpx.Response(status, json={"code": code, "message": message, "data": {"status": status, **data}})


class FakeWordPress:
    def __init__(self, role="editor", prefix=""):
        self.calls, self.prefix, self.role = [], prefix, role  # the harness writes each request to `calls`
        self.answer: httpx.Response | None = None
        self.posts: dict[int, dict] = {}
        self.terms = {"categories": {1: "Uncategorized", 2: "Q&amp;A"}, "tags": {}}
        self.written: list[dict] = []  # the body of each write
        self.others = {99}  # ids of posts of another author
        self.signed = True

    def can(self, cap):
        return cap in ROLES[self.role]

    def add(self, **kw) -> dict:
        n = max(self.posts, default=40) + 1
        post = {"id": n, "title": {"raw": "Weekly notes"}, "content": {"raw": "<p>Hello</p>"}, "excerpt": {"raw": "Short"}, "status": "draft", "slug": f"weekly-{n}", "link": f"{URL}/?p={n}",
                "date_gmt": "2026-12-01T09:30:00", "categories": [1], "tags": []} | kw
        self.posts[n] = post
        return post

    def match(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path.startswith(self.prefix + "/wp-json/wp/v2/"), request.url
        path = request.url.path.removeprefix(self.prefix + "/wp-json/wp/v2")
        if self.answer is not None:
            return self.answer
        body = json.loads(request.content) if request.content else None
        if not self.signed:  # a wrong or revoked application password is a visit without a sign in, on WordPress 6.9.4 and 7.2 (checked on real sites)
            if path == "/posts" and "status" in request.url.params:
                return failure(400, "rest_invalid_param", "Invalid parameter(s): status", params={"status": "Status is forbidden."})
            return failure(401, "rest_not_logged_in", "You are not currently logged in.")
        if request.method != "GET":
            self.written.append(body)
        for method, pattern, fn in [("GET", "/users/me", self.me), ("GET", "/posts", self.list_posts), ("POST", "/posts", self.create), ("GET", r"/posts/(\d+)", self.read),
                                    ("POST", r"/posts/(\d+)", self.update), ("GET", "/(categories|tags)", self.find_term), ("POST", "/(categories|tags)", self.make_term)]:
            m = re.fullmatch(pattern, path)
            if m and method == request.method:
                got = fn(body, dict(request.url.params), *m.groups())
                return got if isinstance(got, httpx.Response) else httpx.Response(200, json=got)
        return failure(404, "rest_no_route", "No route was found matching the URL and request method.")

    def me(self, body, q):
        return {"id": 3, "name": "Alice", "capabilities": {c: True for c in ROLES[self.role]}}

    def list_posts(self, body, q):
        rows = [p for p in self.posts.values() if (q.get("status", "publish") == "any" and p["status"] != "trash") or p["status"] == q.get("status", "publish")]
        if "slug" in q:
            rows = [p for p in rows if p["slug"] in q["slug"].split(",")]
        if "search" in q:
            rows = [p for p in rows if q["search"].lower() in (p["title"]["raw"] + p["content"]["raw"] + p["excerpt"]["raw"]).lower()]
        size, page = int(q.get("per_page", 10)), int(q.get("page", 1))
        pages = max(1, -(-len(rows) // size))
        if page > pages:
            return failure(400, "rest_post_invalid_page_number", "The page number requested is larger than the number of pages available.")
        return httpx.Response(200, json=rows[(page - 1) * size:page * size], headers={"X-WP-Total": str(len(rows)), "X-WP-TotalPages": str(pages)})

    def create(self, body, q):
        status = body.get("status", "draft")
        if status in ("publish", "future") and not self.can("publish_posts"):
            return failure(403, "rest_cannot_publish", "Sorry, you are not allowed to publish posts in this post type.")
        slug = body.get("slug", "")
        if slug and status in ("draft", "pending"):  # the REST controller makes the slug unique, as for a published post (class-wp-rest-posts-controller.php)
            taken = {p["slug"] for p in self.posts.values()}
            n = slug
            while n in taken:
                n = f"{slug}-{int(n.rsplit('-', 1)[-1]) + 1 if n != slug else 2}"
            slug = n
        if status == "pending" and not self.can("publish_posts"):
            slug = ""  # wp_insert_post drops the slug of a pending post when the author may not publish
        return httpx.Response(201, json=self.add(**{k: ({"raw": v} if k in ("title", "content", "excerpt") else v) for k, v in body.items()} | {"slug": slug, "status": status}))

    def read(self, body, q, pid):
        post = self.posts.get(int(pid))
        if not post:
            return failure(404, "rest_post_invalid_id", "Invalid post ID.")
        if q.get("context") == "edit" and int(pid) in self.others and not self.can("edit_others_posts"):
            return failure(403, "rest_forbidden_context", "Sorry, you are not allowed to edit this post.")
        if q.get("context") != "edit":
            return {**post, "title": {"rendered": "Weekly &#8217;notes"}, "content": {"rendered": "<p>Hello</p>"}, "excerpt": {"rendered": "<p>Short</p>"}}
        return post

    def update(self, body, q, pid):
        post = self.posts.get(int(pid))
        if not post:
            return failure(404, "rest_post_invalid_id", "Invalid post ID.")
        if body.get("status") in ("publish", "future") and not self.can("publish_posts"):
            return failure(403, "rest_cannot_publish", "Sorry, you are not allowed to publish posts in this post type.")
        for k, v in body.items():
            if k == "date_gmt":
                post["date_gmt"] = v
                if body.get("status") == "publish" and datetime.fromisoformat(v).replace(tzinfo=timezone.utc) - datetime.now(timezone.utc) >= timedelta(minutes=1):
                    post["status"] = "future"
            elif k == "status" and post["status"] == "future" and v == "publish":
                continue
            else:
                post[k] = {"raw": v} if k in ("title", "content", "excerpt") else v
        return post

    def find_term(self, body, q, kind):
        if "include" in q:
            return [{"id": i, "name": n} for i, n in self.terms[kind].items() if str(i) in q["include"].split(",")]
        return [{"id": i, "name": n} for i, n in self.terms[kind].items() if q["search"].lower() in n.lower()]

    def make_term(self, body, q, kind):
        if kind == "categories" and not self.can("manage_categories"):
            return failure(403, "rest_cannot_create", "Sorry, you are not allowed to create terms in this taxonomy.")
        for i, n in self.terms[kind].items():
            if n.lower() == body["name"].lower():
                return failure(400, "term_exists", "A term with the name provided already exists in this taxonomy.", term_id=i)
        i = max(self.terms[kind], default=0) + 1
        self.terms[kind][i] = body["name"]
        return httpx.Response(201, json={"id": i, "name": body["name"]})


@pytest.fixture
def wp():
    return FakeWordPress()


def harness(wp, **settings) -> Harness:
    h = Harness(ext, root=ROOT, settings={"url": URL} | settings, secrets={"auth": "alice:abcd efgh ijkl"})
    h.http = wp
    return h


def run(h, action, inputs, key="run-1/step-1"):
    return ext.action_handlers[action](h._ctx(key), inputs)


NOTES = {"title": "Weekly notes", "content": "# Hello\n\nA **new** week."}


def test_a_draft_is_made_with_html_from_markdown_and_the_sign_in(wp):
    out = harness(wp).action("create_draft", NOTES | {"excerpt": "Short"})
    post = wp.posts[out["id"]]
    assert out["saved"] is True and out["status"] == "draft" and out["message"] == "Saved the draft Weekly notes."
    assert post["content"]["raw"] == "<h1>Hello</h1>\n<p>A <strong>new</strong> week.</p>\n" and post["excerpt"]["raw"] == "Short"
    assert re.fullmatch(r"weekly-notes-[0-9a-f]{10}", post["slug"]) and out["slug"] == post["slug"]
    assert wp.calls[0].headers["authorization"] == "Basic " + base64.b64encode(b"alice:abcd efgh ijkl").decode()  # the harness acts as the proxy


def test_markdown_cannot_carry_html_or_a_script_link(wp):
    out = harness(wp).action("create_draft", NOTES | {"content": '<script>alert(1)</script> <img src=x onerror=alert(1)> [a](javascript:alert(1)) [b](https://example.com)'})
    html = wp.posts[out["id"]]["content"]["raw"]
    assert "<script" not in html and "<img" not in html and 'href="javascript' not in html and 'href="https://example.com"' in html


def test_html_is_cleaned_and_the_good_parts_stay(wp):
    dirty = ('<p onclick="x()">Hi <b>there</b> <a href="javascript:alert(1)">bad</a> <a href="https://example.com/a?b=1&c=2" target="_blank" onmouseover="x()">good</a></p>'
             '<script>alert(1)</script><iframe src="https://evil.example"></iframe><style>p{}</style><img src="data:text/html,x" alt="a"><img src="/x.png" alt="ok" onerror="x()">'
             '<form action="/x"><input name="a"></form><!-- note --><ul><li>one</li><li>two</li></ul><unknown>kept text</unknown><p>open')
    out = harness(wp).action("create_draft", NOTES | {"content": dirty, "content_format": "html"})
    html = wp.posts[out["id"]]["content"]["raw"]
    assert html == ('<p>Hi <b>there</b> <a>bad</a> <a href="https://example.com/a?b=1&amp;c=2">good</a></p><img alt="a"><img src="/x.png" alt="ok">'
                    '<ul><li>one</li><li>two</li></ul>kept text<p>open</p>')


def test_terms_are_found_by_name_or_made(wp):
    out = harness(wp).action("create_draft", NOTES | {"categories": ["q&a", "News"], "tags": ["weekly", "Weekly"]})
    post = wp.posts[out["id"]]
    assert post["categories"] == [2, 3] and post["tags"] == [1] and wp.terms["categories"][3] == "News" and wp.terms["tags"] == {1: "Weekly"}


def test_a_term_that_someone_made_a_moment_ago_is_used(wp):
    h = harness(wp)
    original = wp.find_term
    wp.find_term = lambda body, q, kind: []  # the search does not see the term, but making it says that it exists
    out = h.action("create_draft", NOTES | {"categories": ["News"]})
    wp.find_term = original
    out2 = ext.action_handlers["create_draft"](h._ctx("other"), NOTES | {"categories": ["News"]})
    assert wp.posts[out["id"]]["categories"] == wp.posts[out2["id"]]["categories"]


def test_an_author_cannot_make_a_category_and_is_told_so(wp):
    wp.role = "author"
    with pytest.raises(Refused, match="category Brand new does not exist"):
        harness(wp).action("create_draft", NOTES | {"categories": ["Brand new"]})
    assert harness(wp).action("create_draft", NOTES | {"tags": ["brand new"]})["saved"] is True  # tags may be made by an Author
    assert len(wp.posts) == 1


def test_a_pending_draft(wp):
    assert harness(wp).action("create_draft", NOTES | {"status": "pending"})["status"] == "pending"


def test_a_second_try_of_the_same_step_adds_nothing(wp):
    h = harness(wp)
    first, second = run(h, "create_draft", NOTES), run(h, "create_draft", NOTES)
    assert first["saved"] is True and second["saved"] is False and len(wp.posts) == 1 and second["id"] == first["id"] and second["slug"] == first["slug"]
    assert [c.method for c in wp.calls].count("POST") == 1


def test_a_second_try_does_not_make_the_terms_again(wp):
    h = harness(wp)
    run(h, "create_draft", NOTES | {"categories": ["News"]})
    wp.written.clear()
    run(h, "create_draft", NOTES | {"categories": ["News"]})
    assert wp.written == []


def test_another_step_with_the_same_title_makes_another_draft(wp):
    h = harness(wp)
    run(h, "create_draft", NOTES, key="run-1/a")
    run(h, "create_draft", NOTES, key="run-1/b")
    assert len(wp.posts) == 2 and len({p["slug"] for p in wp.posts.values()}) == 2


def test_the_slug_still_works_for_a_title_in_another_script(wp):
    h = harness(wp)
    a, b = run(h, "create_draft", {"title": "வாராந்திர குறிப்புகள்"}), run(h, "create_draft", {"title": "வாராந்திர குறிப்புகள்"})
    assert a["slug"].startswith("post-") and b["saved"] is False


def test_an_update_changes_only_the_given_fields(wp):
    post = wp.add(tags=[7])
    out = harness(wp).action("update_draft", {"id": post["id"], "title": "Weekly notes 2"})
    assert wp.written == [{"title": "Weekly notes 2"}] and out["message"] == "Changed the draft."
    after = wp.posts[post["id"]]
    assert (after["content"], after["excerpt"], after["tags"], after["categories"], after["slug"]) == ({"raw": "<p>Hello</p>"}, {"raw": "Short"}, [7], [1], post["slug"])


def test_an_update_of_content_and_categories(wp):
    post = wp.add()
    harness(wp).action("update_draft", {"id": post["id"], "content": "New *text*", "categories": ["News"], "status": "pending"})
    assert wp.written[-1] == {"content": "<p>New <em>text</em></p>\n", "categories": [3], "status": "pending"}  # the write before it makes the category


@pytest.mark.parametrize("status", ["publish", "future", "private", "trash"])
def test_a_post_that_is_public_or_scheduled_is_not_changed(wp, status):
    post = wp.add(status=status)
    with pytest.raises(Refused, match="Change it in WordPress"):
        harness(wp).action("update_draft", {"id": post["id"], "title": "New"})
    assert wp.written == []


def test_an_update_of_a_missing_post_and_an_update_with_nothing_to_change(wp):
    with pytest.raises(Refused, match="Invalid post ID"):
        harness(wp).action("update_draft", {"id": 5, "title": "x"})
    with pytest.raises(Refused, match="at least one field"):
        harness(wp).action("update_draft", {"id": wp.add()["id"], "content_format": "html"})


def test_publish_now_and_a_repeat(wp):
    post = wp.add()
    h = harness(wp)
    first = h.action("publish_post", {"id": post["id"]})
    second = h.action("publish_post", {"id": post["id"]})
    assert first["status"] == "publish" and first["saved"] is True and second["saved"] is False and second["status"] == "publish"
    assert wp.written == [{"status": "publish"}]


def test_publish_at_a_time_in_the_future_schedules_the_post_in_utc(wp):
    post = wp.add()
    when = (datetime.now(timezone.utc) + timedelta(days=3)).astimezone(timezone(timedelta(hours=5, minutes=30)))
    out = harness(wp).action("publish_post", {"id": post["id"], "date": when.isoformat(timespec="seconds")})
    assert out["status"] == "future" and out["message"] == "Scheduled the post."
    assert wp.written[0]["date_gmt"] == when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    assert harness(wp).action("publish_post", {"id": post["id"]})["saved"] is False  # a scheduled post is not published again


def test_a_trashed_post_is_not_published_and_a_contributor_is_refused(wp):
    with pytest.raises(Refused, match="is trash"):
        harness(wp).action("publish_post", {"id": wp.add(status="trash")["id"]})
    wp.role = "contributor"
    with pytest.raises(Refused, match="not allowed to publish"):
        harness(wp).action("publish_post", {"id": wp.add()["id"]})


def test_find_posts_with_words_and_the_status(wp):
    wp.add(title={"raw": "Budget plan"})
    wp.add(title={"raw": "Holiday"}, status="publish")
    h = harness(wp)
    assert [p["title"] for p in h.action("find_posts", {})["posts"]] == ["Budget plan", "Holiday"]
    out = h.action("find_posts", {"text": "budget", "status": "draft"})["posts"]
    assert out == [{"id": 41, "title": "Budget plan", "status": "draft", "slug": "weekly-41", "link": f"{URL}/?p=41", "date": "2026-12-01T09:30:00+00:00", "excerpt": "Short"}]
    assert wp.calls[-1].url.endswith("context=edit&status=draft&per_page=20&search=budget&page=1")


def test_find_posts_follows_the_pages_and_stops(wp):
    for n in range(7):
        wp.add(title={"raw": f"Post {n}"})
    h = harness(wp)
    assert len(h.action("find_posts", {"limit": 3})["posts"]) == 3 and len(wp.calls) == 1
    wp.calls.clear()
    assert len(h.action("find_posts", {"limit": 50})["posts"]) == 7 and len(wp.calls) == 1  # the header says that there is one page
    wp.calls.clear()
    wp.posts = {}
    assert h.action("find_posts", {}) == {"posts": []} and len(wp.calls) == 1


def test_find_posts_goes_to_the_next_page_when_one_page_is_full(wp):
    for n in range(120):
        wp.add(title={"raw": f"Post {n}"})
    out = harness(wp).action("find_posts", {"limit": 50})
    assert len(out["posts"]) == 50 and len(wp.calls) == 1
    # a second page is asked for only when a page holds fewer than the limit
    wp.calls.clear()
    wp.list_posts_original = wp.list_posts
    wp.list_posts = lambda body, q: wp.list_posts_original(body, q | {"per_page": "20"})
    out = harness(wp).action("find_posts", {"limit": 50})
    assert len(out["posts"]) == 50 and len(wp.calls) == 3


def test_get_post_gives_the_text_and_the_names_of_the_terms(wp):
    wp.terms["tags"][5] = "weekly"
    post = wp.add(categories=[1, 2], tags=[5])
    out = harness(wp).action("get_post", {"id": post["id"]})
    assert out["content"] == "<p>Hello</p>" and out["categories"] == ["Uncategorized", "Q&A"] and out["tags"] == ["weekly"] and out["title"] == "Weekly notes"


def test_an_author_reads_the_post_of_another_person_in_the_view_that_is_allowed(wp):
    wp.role = "author"
    wp.add(id=99, status="publish")
    wp.posts[99] = wp.posts.pop(41) | {"id": 99}
    out = harness(wp).action("get_post", {"id": 99})
    assert out["title"] == "Weekly ’notes" and out["excerpt"] == "Short" and out["content"] == "<p>Hello</p>"
    with pytest.raises(Refused, match="Invalid post ID"):
        harness(wp).action("get_post", {"id": 1234})


@pytest.mark.parametrize("action, bad", [
    ("create_draft", {"title": ""}), ("create_draft", NOTES | {"status": "publish"}), ("create_draft", NOTES | {"content_format": "rtf"}), ("create_draft", NOTES | {"tags": [""]}),
    ("create_draft", NOTES | {"categories": ["a"] * 11}), ("create_draft", NOTES | {"content": "x" * 50001}), ("create_draft", {"content": "no title"}), ("create_draft", NOTES | {"slug": "x"}),
    ("update_draft", {"id": 5}), ("update_draft", {"id": 0, "title": "x"}), ("update_draft", {"id": 5, "status": "publish"}),
    ("publish_post", {"id": 5, "date": "2026-12-20T09:00:00"}), ("publish_post", {"id": "5"}), ("publish_post", {}),
    ("find_posts", {"status": "trash"}), ("find_posts", {"limit": 0}), ("find_posts", {"text": ""}), ("get_post", {"id": -1})])
def test_bad_inputs_never_reach_wordpress(wp, action, bad):
    with pytest.raises(Exception, match="do not match"):
        harness(wp).action(action, bad)
    assert wp.calls == []


def test_the_test_button(wp):
    h = harness(wp)
    assert h.test().state == "ok" and "Alice" in h.test().detail and "cannot publish" not in h.test().detail
    wp.role = "contributor"
    assert "cannot publish" in h.test().detail
    wp.role = "subscriber"
    assert h.test().state == "misconfigured"
    wp.answer = failure(401, "incorrect_password", "The provided password is an invalid application password.")
    assert h.test().state == "needs_auth"


@pytest.mark.parametrize("address", [URL + "/", URL + "/wp-json", URL + "/wp-json/wp/v2/"])
def test_the_address_may_end_in_a_slash_or_in_the_api_path(wp, address):
    harness(wp, url=address).action("find_posts", {})
    assert wp.calls[0].url.startswith(URL + "/wp-json/wp/v2/posts")


def test_a_site_in_a_folder_works():
    wp = FakeWordPress(prefix="/blog")
    harness(wp, url=URL + "/blog/").action("find_posts", {})
    harness(wp, url=URL + "/blog/wp-json").action("create_draft", NOTES)
    assert len(wp.posts) == 1


@pytest.mark.parametrize("answer, error", [
    (failure(401, "incorrect_password", "The provided password is an invalid application password."), NeedsSignIn),
    (failure(401, "rest_cannot_create", "Sorry, you are not allowed to create posts as this user."), NeedsSignIn),
    (failure(403, "rest_cannot_create", "Sorry, you are not allowed to create posts as this user."), Refused),
    (failure(404, "rest_no_route", "No route was found matching the URL and request method."), Refused),
    (httpx.Response(404, text="<html>Not found</html>"), Refused),
    (httpx.Response(429, headers={"retry-after": "9"}), RateLimited), (httpx.Response(429), RateLimited),
    (httpx.Response(500, text="boom"), TryAgain), (httpx.Response(503), TryAgain),
    (httpx.Response(301, headers={"location": "https://other.example/"}), Refused),
    (httpx.Response(200, text="<html>"), Refused), (httpx.Response(200, json=None), Refused), (httpx.Response(200, json="text"), Refused)])
def test_each_failure_says_what_to_do(wp, answer, error):
    wp.answer = answer
    with pytest.raises(error):
        harness(wp).action("find_posts", {})


@pytest.mark.parametrize("action, inputs", [("find_posts", {}), ("create_draft", NOTES)])
def test_a_wrong_application_password_asks_for_a_new_sign_in(wp, action, inputs):
    wp.signed = False
    with pytest.raises(NeedsSignIn):
        harness(wp).action(action, inputs)
    assert wp.posts == {}


def test_a_refusal_has_the_message_without_markup_cut_to_300_characters(wp):
    wp.answer = failure(400, "rest_invalid_param", "<strong>Error:</strong> " + "n" * 500)
    with pytest.raises(Refused) as e:
        harness(wp).action("find_posts", {})
    assert "<strong>" not in str(e.value) and "Error: " + "n" * 292 in str(e.value) and "n" * 300 not in str(e.value)


def test_an_odd_answer_never_gives_a_raw_key_error(wp):
    wp.answer = httpx.Response(200, json={"unexpected": True})
    for action, inputs in (("create_draft", NOTES), ("update_draft", {"id": 5, "title": "x"}), ("publish_post", {"id": 5}), ("find_posts", {}), ("get_post", {"id": 5})):
        try:
            harness(wp).action(action, inputs)
        except Refused:
            pass
    wp.answer = httpx.Response(200, json=[{"no": "id"}, 5, None])
    assert harness(wp).action("find_posts", {}) == {"posts": []}
