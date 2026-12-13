"""The Microsoft extension against a stand-in for Microsoft Graph."""

import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from texzel_ext import manifest as mf
from texzel_ext.models import Link
from texzel_ext.testing import Harness, SyncRig

from fakegraph import BODY_MARKER, CAL, LIST, OTHER_CAL, OTHER_LIST, FakeGraph

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def ms():
    sys.path.insert(0, str(ROOT / "src"))
    import texzel_microsoft
    yield texzel_microsoft
    sys.path.remove(str(ROOT / "src"))
    sys.modules.pop("texzel_microsoft", None)


class Wire:
    """The harness's fake network, with Graph behind it. `force` makes every answer one status."""

    def __init__(self, fake: FakeGraph):
        self.fake, self.calls, self.force = fake, [], None

    def match(self, request: httpx.Request) -> httpx.Response:
        if self.force:
            return httpx.Response(self.force[0], headers=self.force[1])
        return self.fake.handle(request)


def harness(mod, fake: FakeGraph | None = None, **settings):
    fake = fake or FakeGraph()
    fake.access = "at-test"
    h = Harness(mod.ext, root=ROOT, settings={"timezone": "Asia/Colombo", **settings}, secrets={"auth": "at-test"})
    h.http = Wire(fake)
    return h, fake


# ---------- the manifest ----------
def test_it_validates_and_the_code_checks_pass(ms):
    from texzel_ext import cli
    rep, code = cli.run_validate(ROOT)
    assert code == 0 and rep["level"] == "moderate", rep
    man = mf.load(ROOT)
    assert man["permissions"]["oauth_device"] is True and "{settings.tenant}" in man["auth"]["device_url"]
    assert man["auth"]["type"] == "oauth2_device" and man["auth"]["inject"] == {"host": "graph.microsoft.com", "header": "Authorization", "format": "Bearer {secret}"}
    assert set(man["permissions"]["network"]) == {"login.microsoftonline.com", "graph.microsoft.com"}
    assert set(man["permissions"]["data"]) == {"tasks:read", "tasks:write", "calendar:read"}
    assert set(man["auth"]["scopes"]) == {"Tasks.ReadWrite", "Calendars.Read", "User.Read", "offline_access"}
    assert man["connector"] == {"does": "Tasks both ways, and events", "sync": ["tasks"], "calendar": True}


def test_it_is_a_task_connector_and_a_calendar_source_at_once(ms):
    assert ms.ext.connector_calls() == {"create", "update", "delete", "list_items", "list_events"}
    assert ms.SELECT == "id,subject,start,end,isAllDay,isCancelled,attendees,organizer,sensitivity"


# ---------- the mapping ----------
TASKS = [
    {"id": "t1", "title": " Call Priya ", "status": "notStarted", "dueDateTime": {"dateTime": "2026-12-01T00:00:00.0000000", "timeZone": "Asia/Colombo"}, "@odata.etag": 'W/"e1"', "lastModifiedDateTime": "2026-11-21T12:00:00Z"},
    {"id": "t2", "title": "Done", "status": "completed", "completedDateTime": {"dateTime": "2026-11-21T12:30:00.0000000", "timeZone": "UTC"}, "dueDateTime": None},
    {"id": "t3", "@removed": {"reason": "deleted"}},
    {"id": "t4", "title": None, "status": "inProgress"},
    {"id": "t5", "title": "No completed time", "status": "completed", "completedDateTime": {}},
]




# ---------- To Do, against the fake Graph ----------
def test_create_is_once_with_the_key_and_a_lost_reply_finds_the_task(ms):
    h, fake = harness(ms, list=LIST)
    fake.drop_reply = True
    with pytest.raises(ms.TryAgain):
        h.create(h.task(text="Send Priya the budget report", due="2026-12-01", notes="https://box.example.org/r/1"))
    assert len(fake.live()) == 1  # Microsoft made it and the answer was lost
    item = h.create(h.task(text="Send Priya the budget report", due="2026-12-01", notes="https://box.example.org/r/1"))  # a new try
    assert len(fake.live()) == 1 and item.id == fake.live()[0]["id"] and item.title == "Send Priya the budget report" and item.due == "2026-12-01" and item.version
    key = str(uuid.uuid5(uuid.NAMESPACE_URL, "texzel:https://texzel.test:task:1:create"))
    assert fake.live()[0]["linkedResources"][0]["externalId"] == key and fake.live()[0]["linkedResources"][0]["applicationName"] == "Texzel"
    assert fake.live()[0]["dueDateTime"]["timeZone"] == "Asia/Colombo"
    assert fake.live()[0]["body"] == {"content": "https://box.example.org/r/1", "contentType": "text"}


def test_update_uses_if_match_and_a_stale_version_is_changed(ms):
    h, fake = harness(ms, list=LIST)
    item = h.create(h.task(text="Call Priya"))
    got = h.update(item.id, h.task(text="Call Priya now", due="2026-12-02", done=True), link=Link(item_id=item.id, version=item.version, done=False))
    assert got.title == "Call Priya now" and got.done and got.due == "2026-12-02" and got.completed
    patch = [r for r in fake.requests if r.method == "PATCH"][-1]
    assert patch.headers["if-match"] == item.version and b"completedDateTime" in patch.content and b'"body"' not in patch.content  # notes are not sent on an update
    fake.remote_edit(item.id, title="Changed in To Do")
    with pytest.raises(ms.Changed):
        h.update(item.id, h.task(text="Call Priya again"), link=Link(item_id=item.id, version=item.version))
    with pytest.raises(ms.Refused):
        h.update("nope", h.task(text="x"), link=Link(item_id="nope"))
    h.delete(item.id)
    h.delete(item.id)  # already gone is what we wanted
    assert fake.live() == []


def test_list_items_follows_the_delta_and_starts_again_on_a_410(ms):
    h, fake = harness(ms, list=LIST)
    a = fake.remote_add("Pick up the keys", due="2026-12-03")
    first = h.list_items()
    assert not first.complete and [i.id for i in first.items] == [a] and first.items[0].due == "2026-12-03"
    assert h.state["delta"]["list"] == LIST and h.state["delta"]["link"].endswith("tasks/delta?token=" + str(fake.v))
    assert h.list_items().items == []  # nothing changed
    fake.remote_edit(a, status="completed")
    changed = h.list_items()
    assert [(i.id, i.done) for i in changed.items] == [(a, True)]
    fake.remote_delete(a)
    assert h.list_items().items[0].deleted
    fake.gone_delta = True
    again = h.list_items()  # a 410 starts again
    assert not again.complete and h.state["delta"]["link"]
    fake.remote_add("Other")
    h2, _ = harness(ms, fake, list=OTHER_LIST)  # another list starts a full read
    assert h2.list_items() is not None


def test_the_whole_flow_with_the_sync_rig_has_no_echo_and_done_comes_back(ms):
    h, fake = harness(ms, list=LIST)
    rig = SyncRig(h)
    tid = rig.confirm_task("Call Priya", due="2026-12-01")
    rig.deliver()
    rig.deliver()
    assert len(fake.live()) == 1
    writes = len([r for r in fake.requests if r.method in ("POST", "PATCH")])
    rig.poll()
    assert rig.writes_after_poll == 0 and len([r for r in fake.requests if r.method in ("POST", "PATCH")]) == writes
    fake.remote_edit(rig.links[tid]["item_id"], status="completed")
    rig.poll()
    assert rig.task(tid).done and len([r for r in fake.requests if r.method in ("POST", "PATCH")]) == writes
    other = fake.remote_add("Added on the phone")
    rig.poll()
    assert any(t.title == "Added on the phone" for t in rig.tasks.values())
    fake.remote_delete(other)
    rig.poll()
    assert other not in {l["item_id"] for l in rig.links.values()}


def test_the_default_list_is_found_once_when_the_owner_chooses_none(ms):
    h, fake = harness(ms)
    item = h.create(h.task(text="Call Priya"))
    assert h.state["default_list"] == LIST and item.id in {t["id"] for t in fake.live()}
    n = len([r for r in fake.requests if r.url.path.endswith("/me/todo/lists")])
    h.create(h.task(text="Call Sam"))
    assert len([r for r in fake.requests if r.url.path.endswith("/me/todo/lists")]) == n == 1


# ---------- the calendar ----------
def test_events_have_titles_times_and_names_and_never_the_body_the_place_or_a_private_event(ms):
    h, fake = harness(ms)
    fake.add_event("e1", "Review with Priya", "2026-11-27T04:00:00", "2026-11-27T05:00:00", people=("Priya N", "Sam"))
    fake.add_event("e2", "Doctor", "2026-11-27T06:00:00", "2026-11-27T07:00:00", sensitivity="private")
    fake.add_event("e3", "HR", "2026-11-27T06:00:00", "2026-11-27T07:00:00", sensitivity="confidential")
    fake.add_event("e4", "Off", "2026-11-27T06:00:00", "2026-11-27T07:00:00", cancelled=True)
    fake.add_event("e5", "Birthdays", "2026-11-28T06:00:00", "2026-11-28T07:00:00", cal=OTHER_CAL)
    fake.add_event("e6", "Gone", "2026-11-28T06:00:00", "2026-11-28T07:00:00")
    fake.events["e6"]["removed"] = True
    got = h._call("list_events", "2026-11-20T00:00:00+00:00", "2026-12-04T00:00:00+00:00")
    assert [e.title for e in got] == ["Review with Priya"]  # only the main calendar, and nothing private, cancelled or removed
    ev = got[0]
    assert ev.people == ["Priya N", "Sam"] and ev.calendar == "Calendar" and ev.start == "2026-11-27T04:00:00+00:00" and ev.end == "2026-11-27T05:00:00+00:00" and not ev.private
    assert set(ev.to_dict()) == {"id", "title", "start", "end", "people", "calendar", "all_day", "private", "attendees"}
    assert [a["email"] for a in ev.attendees] and all(set(a) == {"name", "email"} for a in ev.attendees)
    assert BODY_MARKER not in repr(got)
    ask = [r for r in fake.requests if "calendarView" in r.url.path][-1]
    assert ask.url.params["$select"] == ms.SELECT and "body" not in ask.url.params["$select"] and "location" not in ask.url.params["$select"]
    assert ask.url.params["startDateTime"] == "2026-11-20T00:00:00Z" and ask.url.params["endDateTime"] == "2026-12-04T00:00:00Z" and ask.headers["prefer"] == 'outlook.timezone="UTC"'
    assert {r.url.host for r in fake.requests} == {"graph.microsoft.com"}  # the extension never calls login itself: Texzel does the sign in
    other = harness(ms, fake, calendar=OTHER_CAL)[0]
    assert [e.title for e in other._call("list_events", "", "")] == ["Birthdays"]


def test_a_calendar_that_is_not_in_the_account_is_refused_in_plain_words(ms):
    h, _ = harness(ms, calendar="not-mine")
    with pytest.raises(ms.Refused, match="not in your Microsoft account"):
        h._call("list_events", "", "")


# ---------- errors, options, test ----------
def test_each_failure_becomes_the_error_that_tells_texzel_what_to_do(ms):
    for status, exc in ((401, ms.NeedsSignIn), (429, ms.RateLimited), (503, ms.TryAgain), (400, ms.Refused), (404, ms.Refused)):
        h, _ = harness(ms, list=LIST)
        h.http.force = (status, {"retry-after": "7"} if status == 429 else {})
        with pytest.raises(exc) as err:
            h.list_items()
        if status == 429:
            assert err.value.after == 7
    h, fake = harness(ms)
    assert h.test().state == "ok"
    h.http.force = (401, {})
    assert h.test().state == "needs_auth"
    h.http.force = (429, {"retry-after": "3"})
    assert h.test().state == "rate_limited"
    h.http.force = (503, {})
    assert h.test().state == "unreachable"
    h2, fake2 = harness(ms)
    fake2.access = "another-token"
    h2.http = Wire(fake2)
    h2.sign_in = "at-test"
    assert h2.test().state == "needs_auth"  # Graph refused the token the proxy added


def test_the_options_list_the_lists_and_the_calendars(ms):
    h, _ = harness(ms)
    assert [(o.value, o.label) for o in h.options("list")] == [(LIST, "Tasks"), (OTHER_LIST, "Work")]
    assert [(o.value, o.label) for o in h.options("calendar")] == [(CAL, "Calendar"), (OTHER_CAL, "Birthdays")]


def test_a_host_that_is_not_in_the_manifest_is_blocked(ms):
    from texzel_ext.errors import BlockedHost
    h, _ = harness(ms)
    ctx = h._ctx()
    with pytest.raises(BlockedHost):
        ctx.http.get("https://example.com/")
