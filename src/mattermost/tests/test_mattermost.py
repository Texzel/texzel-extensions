"""The Mattermost extension against a small stand-in for Mattermost's REST API. The paths, the fields and the errors are the ones in the Mattermost source (v10.11)."""

import json
import re
from pathlib import Path

import httpx
import pytest
from texzel_ext import NeedsSignIn, RateLimited, Refused, TryAgain
from texzel_ext.testing import Harness

from texzel_mattermost import ext

ROOT = Path(__file__).resolve().parent.parent
URL = "https://chat.example.test"
ME, PRIYA, TEAM, TOWN, PRIVATE, DIRECT = ("u" + "1" * 25, "u" + "2" * 25, "t" + "1" * 25, "c" + "1" * 25, "c" + "2" * 25, "c" + "3" * 25)
CHANNELS = [{"id": TOWN, "team_id": TEAM, "type": "O", "name": "town-square", "display_name": "Town Square", "purpose": "Everyone", "delete_at": 0},
            {"id": PRIVATE, "team_id": TEAM, "type": "P", "name": "budget", "display_name": "Budget", "purpose": "", "delete_at": 0},
            {"id": DIRECT, "team_id": "", "type": "D", "name": f"{ME}__{PRIYA}", "display_name": "", "purpose": "", "delete_at": 0},
            {"id": "c" + "4" * 25, "team_id": TEAM, "type": "O", "name": "old", "display_name": "Old", "purpose": "", "delete_at": 5}]


def failure(status, id_, message):
    return httpx.Response(status, json={"id": id_, "message": message, "detailed_error": "", "request_id": "r1", "status_code": status})


class FakeMattermost:
    def __init__(self, prefix=""):
        self.calls, self.prefix = [], prefix  # the harness writes each request to `calls`
        self.answer: httpx.Response | None = None
        self.posts: list[dict] = []
        self.pending: dict[str, str] = {}  # Mattermost keeps a pending_post_id for 30 seconds, in memory
        self.hits: list[dict] = []
        self.can_read = True

    def expire_pending(self):
        self.pending.clear()

    def match(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path.startswith(self.prefix + "/api/v4/"), request.url
        path = request.url.path.removeprefix(self.prefix + "/api/v4")
        if self.answer is not None:
            return self.answer
        body = json.loads(request.content) if request.content else None
        query = dict(request.url.params)
        for method, pattern, fn in self.routes():
            m = re.fullmatch(pattern, path)
            if m and method == request.method:
                got = fn(body, query, *m.groups())
                return got if isinstance(got, httpx.Response) else httpx.Response(200, json=got)
        return failure(404, "api.context.404.app_error", "Sorry, we could not find the page.")

    def routes(self):
        return [("GET", "/users/me", lambda b, q: {"id": ME, "username": "alice"}),
                ("GET", "/users/username/([a-z.]+)", self.by_name),
                ("GET", "/users/me/teams", lambda b, q: [{"id": TEAM, "name": "main", "display_name": "Main Team"}]),
                ("GET", f"/users/me/teams/{TEAM}/channels", lambda b, q: CHANNELS),
                ("GET", "/channels/([a-z0-9]{26})", self.channel),
                ("GET", f"/teams/{TEAM}/channels/name/([A-Za-z0-9_-]+)", self.channel_by_name),
                ("POST", "/channels/direct", self.direct),
                ("GET", "/channels/([a-z0-9]{26})/posts", self.channel_posts),
                ("POST", "/posts", self.create),
                ("GET", "/posts/([a-z0-9]{26})", self.one_post),
                ("POST", f"/teams/{TEAM}/posts/search", self.search),
                ("POST", "/users/ids", lambda b, q: [{"id": i, "username": "priya"} for i in b if i == PRIYA])]

    @staticmethod
    def by_name(body, query, name):
        return {"id": PRIYA, "username": name} if name == "priya" else failure(404, "app.user.get_by_username.app_error", "Unable to find an existing account matching your username.")

    @staticmethod
    def channel(body, query, cid):
        return next((c for c in CHANNELS if c["id"] == cid), None) or failure(404, "app.channel.get.existing.app_error", f"Unable to find the existing channel {cid}.")

    @staticmethod
    def channel_by_name(body, query, name):
        return next((c for c in CHANNELS if c["name"] == name), None) or failure(404, "app.channel.get_by_name.missing.app_error", "Channel does not exist.")

    @staticmethod
    def direct(body, query):
        return httpx.Response(201, json={"id": DIRECT, "type": "D"})

    def channel_posts(self, body, query, cid):
        if not self.can_read:
            return failure(403, "api.context.permissions.app_error", "You do not have the appropriate permissions.")
        mine = [p for p in self.posts if p["channel_id"] == cid][-int(query["per_page"]):]
        return {"order": [p["id"] for p in mine], "posts": {p["id"]: p for p in mine}}

    def one_post(self, body, query, pid):
        return next((p for p in self.posts if p["id"] == pid), None) or failure(404, "app.post.get.app_error", "Unable to get post.")

    def create(self, body, query):
        if body.get("root_id") and not any(p["id"] == body["root_id"] and not p["root_id"] for p in self.posts):  # a real server takes only the first post of a thread
            return failure(400, "api.post.create_post.root_id.app_error", "Invalid RootId parameter.")
        if body["channel_id"] not in {c["id"] for c in CHANNELS}:
            return failure(400, "api.context.invalid_param.app_error", "Invalid post.channel_id parameter.")
        if body["pending_post_id"] in self.pending:  # the same request again inside the 30 seconds: the first post comes back
            return httpx.Response(201, json=next(p for p in self.posts if p["id"] == self.pending[body["pending_post_id"]]))
        made = {"id": f"p{len(self.posts) + 1:025d}", "user_id": ME, "channel_id": body["channel_id"], "message": body["message"], "root_id": body.get("root_id", ""),
                "props": body.get("props") or {}, "delete_at": 0, "create_at": 1_764_581_400_000}
        self.posts.append(made)
        self.pending[body["pending_post_id"]] = made["id"]
        return httpx.Response(201, json=made)

    def search(self, body, query=None):
        self.searched = getattr(self, "searched", []) + [body]
        page, size = body["page"], body["per_page"]
        part = self.hits[page * size:(page + 1) * size]
        return {"order": [h["id"] for h in part], "posts": {h["id"]: h for h in part}, "matches": {}}


def hit(n, **extra):
    return {"id": f"h{n:025d}", "user_id": PRIYA, "channel_id": TOWN, "message": f"Budget note {n}", "root_id": "", "create_at": 1_764_581_400_000, "delete_at": 0} | extra


@pytest.fixture
def mm():
    return FakeMattermost()


def harness(mm, **settings) -> Harness:
    h = Harness(ext, root=ROOT, settings={"url": URL, "team": TEAM, "channel": TOWN} | settings, secrets={"auth": "tok-123"})
    h.http = mm
    return h


def test_a_message_goes_to_the_default_channel_with_the_sign_in(mm):
    out = harness(mm).action("send_message", {"text": "The budget report is ready"})
    assert out["saved"] is True and out["channel_id"] == TOWN and out["id"] == mm.posts[0]["id"]
    assert mm.posts[0]["message"] == "The budget report is ready"
    assert all(c.headers["authorization"] == "Bearer tok-123" for c in mm.calls)  # the harness acts as the proxy


def test_a_channel_name_and_a_thread_are_used(mm):
    thread = "p" + "9" * 25
    mm.posts.append({"id": thread, "channel_id": PRIVATE, "root_id": "", "message": "First", "props": {}, "delete_at": 0})
    harness(mm, channel="").action("send_message", {"text": "Done", "channel": "~budget", "thread": thread})
    assert (mm.posts[-1]["channel_id"], mm.posts[-1]["root_id"]) == (PRIVATE, thread)


def test_the_id_of_a_reply_answers_in_the_thread_of_its_first_post(mm):
    first, reply = "p" + "8" * 25, "p" + "9" * 25
    mm.posts += [{"id": first, "channel_id": PRIVATE, "root_id": "", "message": "First", "props": {}, "delete_at": 0},
                 {"id": reply, "channel_id": PRIVATE, "root_id": first, "message": "Reply", "props": {}, "delete_at": 0}]
    harness(mm, channel="").action("send_message", {"text": "Done", "channel": "~budget", "thread": reply})
    assert mm.posts[-1]["root_id"] == first


@pytest.mark.parametrize("thread", ["../users/me", "p" * 25, "P" * 26])
def test_a_thread_that_is_no_post_id_is_refused(mm, thread):
    with pytest.raises(Refused, match="id of a post"):
        harness(mm).action("send_message", {"text": "Done", "thread": thread})
    assert mm.posts == []


def test_a_channel_id_is_used_without_a_lookup(mm):
    harness(mm, channel="").action("send_message", {"text": "Done", "channel": PRIVATE})
    assert [c.url.split("?")[0].removeprefix(URL) for c in mm.calls if c.method == "GET"] == [f"/api/v4/channels/{PRIVATE}/posts"]


def test_a_message_cannot_alert_the_whole_channel(mm):
    harness(mm).action("send_message", {"text": "@channel and @all and @here, but hello@here.example and @alice stay. Also _@all_ and @ALL_"})
    text = mm.posts[0]["message"]
    assert "@​channel" in text and "@​all" in text and "@​here," in text and "hello@here.example" in text and "@alice" in text
    assert "_@​all_" in text and "@​ALL_" in text  # Mattermost alerts the channel for these, checked on a real server


def test_a_second_try_of_the_same_step_adds_nothing(mm):
    h = harness(mm)
    first, second = (ext.action_handlers["send_message"](h._ctx("run-1/step-1"), {"text": "Hello"}) for _ in range(2))
    assert first["saved"] is True and second["saved"] is False and len(mm.posts) == 1 and second["id"] == first["id"]
    assert mm.posts[0]["props"]["texzel_key"]


def test_a_try_after_the_30_seconds_finds_the_post_by_its_key(mm):
    h = harness(mm)
    ext.action_handlers["send_message"](h._ctx("run-1/step-1"), {"text": "Hello"})
    mm.expire_pending()
    second = ext.action_handlers["send_message"](h._ctx("run-1/step-1"), {"text": "Hello"})
    assert second["saved"] is False and len(mm.posts) == 1


def test_a_channel_that_cannot_be_read_still_has_the_30_second_guard(mm):
    mm.can_read = False
    h = harness(mm)
    for _ in range(2):
        ext.action_handlers["send_message"](h._ctx("run-1/step-1"), {"text": "Hello"})
    assert len(mm.posts) == 1


def test_another_step_makes_another_post(mm):
    h = harness(mm)
    for step in ("a", "b"):
        ext.action_handlers["send_message"](h._ctx(f"run-1/{step}"), {"text": "Hello"})
    assert len(mm.posts) == 2


def test_send_to_me_opens_the_chat_with_yourself_for_a_personal_token(mm):
    out = harness(mm).action("send_to_me", {"text": "Remember the budget"})
    direct = next(c for c in mm.calls if c.url.split("?")[0].endswith("/channels/direct"))
    assert direct.json == [ME] and out["channel_id"] == DIRECT and out["message"] == "Sent the message to you."


def test_send_to_me_reaches_the_named_person_for_a_bot_token(mm):
    harness(mm, owner="priya").action("send_to_me", {"text": "Remember the budget"})
    assert next(c for c in mm.calls if c.url.split("?")[0].endswith("/channels/direct")).json == [ME, PRIYA]


def test_send_to_me_is_safe_to_repeat_and_names_an_unknown_person(mm):
    h = harness(mm)
    first, second = (ext.action_handlers["send_to_me"](h._ctx("k"), {"text": "Hi"}) for _ in range(2))
    assert second["saved"] is False and len(mm.posts) == 1 and first["id"] == second["id"]
    with pytest.raises(Refused, match="Unable to find"):
        harness(mm, owner="nobody").action("send_to_me", {"text": "Hi"})


def test_find_messages_cleans_the_words_and_names_the_people(mm):
    mm.hits = [hit(1), hit(2, delete_at=9), hit(3, root_id="p" + "7" * 25)]
    out = harness(mm).action("find_messages", {"words": 'budget -secret from:bob in:other "report" #tag'})
    assert mm.searched[0] == {"terms": "budget secret from bob in other report tag", "is_or_search": False, "page": 0, "per_page": 20}
    assert [m["id"] for m in out["messages"]] == [hit(1)["id"], hit(3)["id"]]
    assert out["messages"][0] == {"id": hit(1)["id"], "channel_id": TOWN, "user": "priya", "time": "2025-12-01T09:30:00+00:00", "text": "Budget note 1"}
    assert out["messages"][1]["thread"] == "p" + "7" * 25


def test_find_messages_in_one_channel(mm):
    harness(mm).action("find_messages", {"words": "budget", "channel": PRIVATE})
    assert mm.searched[0]["terms"] == "budget in:budget"


def test_find_messages_follows_the_pages_and_stops_at_the_limit(mm):
    mm.hits = [hit(n) for n in range(1, 8)]
    out = harness(mm).action("find_messages", {"words": "budget", "limit": 3})
    assert len(out["messages"]) == 3 and len(mm.searched) == 1
    mm.searched = []
    mm.hits[0]["delete_at"] = 1  # one of the first page is deleted, so a second page is needed
    assert len(harness(mm).action("find_messages", {"words": "budget", "limit": 3})["messages"]) == 3 and len(mm.searched) == 2


def test_find_messages_stops_when_there_is_nothing_more(mm):
    assert harness(mm).action("find_messages", {"words": "budget"}) == {"messages": []} and len(mm.searched) == 1


def test_words_with_no_letters_are_refused_before_any_call(mm):
    with pytest.raises(Refused, match="at least one word"):
        harness(mm).action("find_messages", {"words": '- "" :'})
    assert mm.calls == []


def test_list_channels_leaves_out_chats_and_archived_channels(mm):
    out = harness(mm).action("list_channels", {})
    assert out["channels"] == [{"id": PRIVATE, "name": "budget", "title": "Budget", "type": "private", "purpose": ""},
                               {"id": TOWN, "name": "town-square", "title": "Town Square", "type": "public", "purpose": "Everyone"}]
    assert len(harness(mm).action("list_channels", {"limit": 1})["channels"]) == 1


def test_the_menus(mm):
    h = harness(mm)
    assert [(o.value, o.label) for o in h.options("team")] == [(TEAM, "Main Team")]
    assert [o.label for o in h.options("channel")] == ["Budget", "Town Square"] == [o.label for o in h.options("notify_channel")]
    assert harness(mm, team="").options("channel") == []


def test_no_channel_or_no_team_is_refused_before_any_call(mm):
    with pytest.raises(Refused, match="Name a channel"):
        harness(mm, channel="").action("send_message", {"text": "Hi"})
    with pytest.raises(Refused, match="Choose a team"):
        harness(mm, team="").action("send_message", {"text": "Hi", "channel": "budget"})
    assert mm.calls == []


@pytest.mark.parametrize("bad", [{"text": ""}, {"text": "x" * 16384}, {"text": "Hi", "thread": "short"}, {"text": "Hi", "channel": ""}, {"text": "Hi", "extra": 1}, {}])
def test_bad_inputs_never_reach_mattermost(mm, bad):
    with pytest.raises(Exception, match="do not match"):
        harness(mm).action("send_message", bad)
    assert mm.calls == []


def test_the_test_button_names_the_account(mm):
    h = harness(mm)
    assert h.test().state == "ok" and "alice" in h.test().detail
    mm.answer = failure(401, "api.context.session_expired.app_error", "Invalid or expired session, please login again.")
    assert h.test().state == "needs_auth"
    mm.answer = httpx.Response(200, text="<html>")
    assert h.test().state != "ok"


def test_an_address_with_a_path_prefix_and_a_trailing_slash_works():
    mm = FakeMattermost(prefix="/chat")
    harness(mm, url=URL + "/chat/").action("list_channels", {})
    harness(mm, url=URL + "/chat/api/v4").action("list_channels", {})
    assert len(mm.calls) == 2


@pytest.mark.parametrize("answer, error", [
    (failure(401, "api.context.session_expired.app_error", "Invalid or expired session, please login again."), NeedsSignIn),
    (failure(403, "api.context.permissions.app_error", "You do not have the appropriate permissions."), Refused),
    (failure(404, "app.channel.get_by_name.missing.app_error", "Channel does not exist."), Refused),
    (httpx.Response(404, text="<html>not here</html>"), Refused),
    (httpx.Response(429, text="limit exceeded", headers={"retry-after": "9"}), RateLimited),
    (httpx.Response(429, text="limit exceeded"), RateLimited),
    (failure(500, "x", "boom"), TryAgain), (httpx.Response(502), TryAgain),
    (httpx.Response(302, headers={"location": "/login"}), Refused),
    (httpx.Response(200, text="<html>"), Refused), (httpx.Response(200, json=None), Refused), (httpx.Response(200, json=7), Refused)])
def test_each_failure_says_what_to_do(mm, answer, error):
    mm.answer = answer
    with pytest.raises(error):
        harness(mm).action("list_channels", {})


def test_a_refusal_carries_the_message_cut_to_300_characters(mm):
    mm.answer = failure(400, "x", "n" * 500)
    with pytest.raises(Refused) as e:
        harness(mm).action("send_message", {"text": "Hi"})
    assert "n" * 300 in str(e.value) and "n" * 301 not in str(e.value)


def test_an_odd_answer_never_gives_a_raw_key_error(mm):
    mm.answer = httpx.Response(200, json={"unexpected": True})
    for action, inputs in (("send_message", {"text": "Hi"}), ("send_to_me", {"text": "Hi"}), ("find_messages", {"words": "a"}), ("list_channels", {})):
        try:
            harness(mm).action(action, inputs)
        except Refused:
            pass


def test_a_finished_recording_is_told_to_the_channel_with_its_title_and_summary(mm):
    h = harness(mm, notify_channel=PRIVATE)
    h.api.get("https://texzel.test/api/v1/recordings").respond(200, json=[{"id": "other", "summary": "No"}, {"id": "r1", "summary": "Priya will send the budget report by Friday."}])
    assert h.fire("recording.processed", fixture="call-with-priya").ok
    assert mm.posts[0]["channel_id"] == PRIVATE and mm.posts[0]["message"] == "**Call with Priya**\n\nPriya will send the budget report by Friday."
    assert "start=2026-11-25" in h.api.calls[0].url


def test_a_delivery_of_the_same_event_twice_posts_once(mm):
    h = harness(mm, notify_channel=PRIVATE)
    h.api.get("https://texzel.test/api/v1/recordings").respond(200, json=[])
    first, second = h.fire_twice("recording.processed", fixture="call-with-priya")
    assert first.ok and second.ok and len(mm.posts) == 1 and mm.posts[0]["message"] == "**Call with Priya**"


def test_with_no_channel_chosen_a_finished_recording_does_nothing(mm):
    h = harness(mm, notify_channel="")
    assert h.fire("recording.processed", fixture="call-with-priya").ok
    assert mm.calls == [] and h.api.calls == []


def test_a_recording_list_that_fails_is_tried_again_or_skipped(mm):
    h = harness(mm, notify_channel=PRIVATE)
    h.api.get("https://texzel.test/api/v1/recordings").respond(503)
    assert h.fire("recording.processed", fixture="call-with-priya").error == "try_again" and mm.posts == []
    h2 = harness(mm, notify_channel=PRIVATE)
    h2.api.get("https://texzel.test/api/v1/recordings").respond(403, json={"error": "missing_scope"})
    assert h2.fire("recording.processed", fixture="call-with-priya").ok and mm.posts[0]["message"] == "**Call with Priya**"
