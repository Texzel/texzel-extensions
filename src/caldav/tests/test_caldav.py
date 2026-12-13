"""The CalDAV extension against a stand-in for a CalDAV server."""

import datetime as dt
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from texzel_ext import manifest as mf
from texzel_ext.errors import UnexpectedRequest
from texzel_ext.models import Link
from texzel_ext.testing import Harness, SyncRig

from fakecaldav import PERSONAL, TASKS, FakeCalDav

ROOT = Path(__file__).resolve().parent.parent
BASE = "https://dav.example.test/dav/"
AT = dt.datetime(2026, 11, 27, 9, 30, 15, tzinfo=dt.timezone.utc)


@pytest.fixture
def caldav():
    sys.path.insert(0, str(ROOT / "src"))
    import texzel_caldav
    yield texzel_caldav
    sys.path.remove(str(ROOT / "src"))
    sys.modules.pop("texzel_caldav", None)


class Wire:
    """The harness's fake network, with a CalDAV server behind it. `force` makes every answer one status."""

    def __init__(self, fake: FakeCalDav):
        self.fake, self.calls, self.force = fake, [], None

    def match(self, request: httpx.Request) -> httpx.Response:
        if self.force:
            return httpx.Response(self.force[0], headers=self.force[1])
        return self.fake.handle(request)


def harness(mod, fake: FakeCalDav | None = None, **settings):
    fake = fake or FakeCalDav()
    base = {"url": BASE, "tasks_calendar": "https://dav.example.test" + TASKS, "events_calendar": "https://dav.example.test" + PERSONAL}
    h = Harness(mod.ext, root=ROOT, settings={**base, **settings}, secrets={"auth": f"{fake.user}:{fake.password}"})
    h.http = Wire(fake)
    return h, fake


# ---------- the manifest ----------
def test_it_validates_and_the_code_checks_pass(caldav):
    from texzel_ext import cli
    rep, code = cli.run_validate(ROOT)
    assert code == 0 and rep["level"] == "moderate", rep  # moderate: the owner types the host ({settings.url})
    man = mf.load(ROOT)
    assert man["auth"]["type"] == "basic" and man["auth"]["inject"]["host"] == "{settings.url}"
    assert man["permissions"]["network"] == ["{settings.url}"] and set(man["permissions"]["data"]) == {"tasks:read", "tasks:write", "calendar:read", "calendar:write"}
    assert man["connector"] == {"does": "Tasks both ways, and events", "sync": ["tasks"], "calendar": True}


def test_it_is_a_task_connector_and_a_calendar_source_at_once(caldav):
    assert caldav.ext.connector_calls() == {"create", "update", "delete", "list_items", "list_events", "create_event", "delete_event"}


# ---------- reading and writing iCalendar ----------


def ics_of(*lines: str) -> str:
    return "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "BEGIN:VEVENT", *lines, "END:VEVENT", "END:VCALENDAR"]) + "\r\n"


EVENTS = {
    "timed with a zone and people": ics_of("UID:1", "SUMMARY:Review with Priya\\, Sam", "DTSTART;TZID=Asia/Colombo:20261127T140000", "DTEND;TZID=Asia/Colombo:20261127T150000", 'ATTENDEE;CN="Priya N":mailto:priya@example.com',
                                           "ATTENDEE:mailto:sam@example.com", "DESCRIPTION:SECRET-AGENDA", "LOCATION:SECRET-ROOM"),
    "whole day": ics_of("UID:2", "SUMMARY:Poya day", "DTSTART;VALUE=DATE:20261201"),
    "utc": ics_of("UID:3", "SUMMARY:Call", "DTSTART:20261127T040000Z", "DTEND:20261127T043000Z"),
    "unknown zone": ics_of("UID:4", "SUMMARY:Odd", "DTSTART;TZID=Mars/Base:20261127T100000", "DTEND;TZID=Mars/Base:20261127T110000"),
    "no zone": ics_of("UID:5", "SUMMARY:Floating", "DTSTART:20261127T100000"),
    "private": ics_of("UID:6", "SUMMARY:Doctor", "DTSTART:20261127T040000Z", "CLASS:PRIVATE"),
    "confidential": ics_of("UID:7", "SUMMARY:HR", "DTSTART:20261127T040000Z", "CLASS:CONFIDENTIAL"),
    "cancelled": ics_of("UID:8", "SUMMARY:Off", "DTSTART:20261127T040000Z", "STATUS:CANCELLED"),
    "no start": ics_of("UID:9", "SUMMARY:No time"),
    "an override": ics_of("UID:10", "SUMMARY:Moved", "RECURRENCE-ID:20261127T040000Z", "DTSTART:20261127T050000Z"),
}


def test_event_of_reads_the_zone_the_day_and_what_to_skip(caldav):
    assert caldav.event_of(EVENTS["private"], "UTC")["skip"] and caldav.event_of(EVENTS["cancelled"], "UTC")["skip"]
    assert caldav.event_of(EVENTS["whole day"], "Asia/Colombo")["all_day"]


# ---------- the UID keeps the host of the server (I4) ----------
def test_the_uid_has_the_host_of_the_texzel_server(caldav):
    h, fake = harness(caldav)
    item = h.create(h.task(text="Send Priya the budget report", due="2026-12-01"))
    assert item.id == "texzel-task-1@texzel.test.ics"  # the harness's server is texzel.test
    assert "UID:texzel-task-1@texzel.test" in fake.raw(item.id)
    ctx = h._ctx(key="k")
    ctx.server.host = "box.example.org"
    got = caldav.ext.create(ctx, h.task(text="Call Priya"))
    assert got.id == "texzel-task-1@box.example.org.ics"  # the UID a stored link already holds
    assert "UID:texzel-task-1@box.example.org" in fake.raw(got.id)


# ---------- tasks, against the fake server ----------
def test_create_is_once_update_keeps_the_owners_properties_and_a_changed_item_is_changed(caldav):
    h, fake = harness(caldav)
    item = h.create(h.task(text="Send Priya the budget report", due="2026-12-01", notes="https://box.example.org/r/1"))
    again = h.create(h.task(text="Send Priya the budget report", due="2026-12-01"))  # a second delivery finds the item
    assert again.id == item.id and fake.names() == [item.id] and item.version == again.version
    assert [c for c in fake.calls if c[0] == "PUT"][0][2]["if-none-match"] == "*"
    fake.remote_edit(item.id, summary="Send Priya the budget report", due="2026-12-01")  # the owner's other app adds CATEGORIES and PRIORITY, and moves the ETag
    with pytest.raises(caldav.Changed):  # Texzel stored the old ETag
        h.update(item.id, h.task(text="Send Priya the budget report v2", due="2026-12-02"), link=Link(item_id=item.id, version=item.version))
    have = fake.cals[TASKS]["items"][item.id]["etag"]
    got = h.update(item.id, h.task(text="Send Priya the budget report v2", due="2026-12-02", done=True), link=Link(item_id=item.id, version=have))
    props = fake.props(item.id)
    assert props["SUMMARY"] == "Send Priya the budget report v2" and props["STATUS"] == "COMPLETED" and props["CATEGORIES"] == "home" and props["PRIORITY"] == "5"
    assert [c for c in fake.calls if c[0] == "PUT"][-1][2]["if-match"] == f'"{have}"' and got.done and got.version == fake.cals[TASKS]["items"][item.id]["etag"]
    h.delete(item.id)
    h.delete(item.id)  # already gone is what we wanted
    assert fake.names() == []


def test_a_server_that_does_not_send_the_etag_back_is_read_again(caldav):
    fake = FakeCalDav()
    fake.etags_on_put = False
    h, _ = harness(caldav, fake)
    item = h.create(h.task(text="Call Priya"))
    assert item.version == fake.cals[TASKS]["items"][item.id]["etag"]


def test_list_items_is_complete_and_skips_while_the_ctag_has_not_moved(caldav):
    h, fake = harness(caldav)
    name = fake.remote_todo("Pick up the keys", due="2026-12-03")
    first = h.list_items()
    assert first.complete and [i.id for i in first.items] == [name] and first.items[0].title == "Pick up the keys" and first.items[0].due == "2026-12-03" and first.items[0].version
    assert h.list_items() is None  # the same ctag: nothing changed
    fake.remote_edit(name, status="COMPLETED")
    again = h.list_items()
    assert again.items[0].done and again.items[0].completed.startswith("2026-11-21")


def test_the_whole_flow_with_the_sync_rig_has_no_echo_and_done_comes_back(caldav):
    h, fake = harness(caldav)
    rig = SyncRig(h)
    tid = rig.confirm_task("Call Priya", due="2026-12-01")
    rig.deliver()
    puts = len([c for c in fake.calls if c[0] == "PUT"])
    rig.deliver()  # a second delivery finds the link
    assert len([c for c in fake.calls if c[0] == "PUT"]) == puts == 1
    rig.poll()
    assert rig.writes_after_poll == 0 and not rig.task(tid).done and len([c for c in fake.calls if c[0] == "PUT"]) == 1
    name = rig.links[tid]["item_id"]
    fake.remote_edit(name, status="COMPLETED")
    rig.poll()
    assert rig.task(tid).done and len([c for c in fake.calls if c[0] == "PUT"]) == 1  # no write back
    other = fake.remote_todo("Added in the other app")
    rig.poll()
    assert any(t.title == "Added in the other app" for t in rig.tasks.values())
    fake.remote_delete(other)
    rig.poll()
    assert other not in {l["item_id"] for l in rig.links.values()}  # complete=True: a missing item is unlinked


# ---------- events ----------
def test_events_have_names_and_times_and_never_notes_place_or_body_and_a_private_one_is_not_returned(caldav):
    h, fake = harness(caldav, timezone="Asia/Colombo")
    for i, (name, ics) in enumerate(EVENTS.items()):
        fake._put(PERSONAL, f"e{i}.ics", ics)
    got = h._call("list_events", "2026-11-20T00:00:00+00:00", "2026-12-04T00:00:00+00:00")
    titles = sorted(e.title for e in got)
    assert titles == sorted(["Review with Priya, Sam", "Poya day", "Call", "Odd", "Floating"])  # private, confidential, cancelled, no start and the override are not there
    rev = next(e for e in got if e.title.startswith("Review"))
    assert rev.people == ["Priya N", "sam"] and rev.calendar == "Personal" and not rev.all_day and not rev.private
    assert rev.start == "2026-11-27T14:00:00+05:30" and rev.end == "2026-11-27T15:00:00+05:30"
    assert next(e for e in got if e.title == "Poya day").all_day
    assert set(rev.to_dict()) == {"id", "title", "start", "end", "people", "calendar", "all_day", "private", "attendees"}
    assert rev.attendees == [{"name": "Priya N", "email": "priya@example.com"}, {"name": "sam", "email": "sam@example.com"}]  # the e-mail addresses are kept, as before
    assert "SECRET" not in repr(got)
    body = [c for c in fake.calls if c[0] == "REPORT"][-1]
    assert body[1].startswith(PERSONAL)
    same = [e for e in got if e.title == "Call"][0]
    assert (same.start, same.end) == ("2026-11-27T04:00:00+00:00", "2026-11-27T04:30:00+00:00")


def test_an_entry_is_a_vevent_with_an_alarm_and_no_invitee_made_once_and_removed(caldav):
    h, fake = harness(caldav)
    entry = caldav.CalendarEntry(summary="Email Priya; budget, now", start="2026-12-01T09:00:00+05:30", description="Line one\nline two", minutes_before=15, key="run1:s1")
    got = h.create_event(entry)
    assert got.id.startswith("texzel-event-") and got.id.endswith("@texzel.test.ics") and got.calendar == "Personal"
    assert (got.start, got.end) == ("2026-12-01T03:30:00+00:00", "2026-12-01T04:30:00+00:00")  # in UTC, and one hour long when the entry has no end
    raw = fake.raw(got.id, PERSONAL)
    assert "SUMMARY:Email Priya\\; budget\\, now" in raw and "DTSTART:20261201T033000Z" in raw and "TRIGGER:-PT15M" in raw and "BEGIN:VALARM" in raw and "DESCRIPTION:Line one\\nline two" in raw
    assert "ATTENDEE" not in raw
    assert [c for c in fake.calls if c[0] == "PUT"][-1][2]["if-none-match"] == "*"
    again = h.create_event(entry)  # a second try with the same key finds the entry
    assert again.id == got.id and fake.names(PERSONAL) == [got.id]
    assert h.create_event(caldav.CalendarEntry(summary="Email Priya; budget, now", start="2026-12-01T09:00:00+05:30", key="run2:s1")).id != got.id
    h.delete_event(got.id)
    h.delete_event(got.id)  # already gone is not an error
    assert got.id not in fake.names(PERSONAL)


def test_an_entry_has_no_calendar_to_go_to_when_none_takes_events(caldav):
    fake = FakeCalDav()
    del fake.cals[PERSONAL]
    h, _ = harness(caldav, fake, tasks_calendar="", events_calendar="")
    with pytest.raises(caldav.Refused):
        h.create_event()


def test_the_ctag_is_kept_with_its_calendar_so_another_calendar_never_matches_it(caldav):
    h, fake = harness(caldav, tasks_calendar="", events_calendar="")
    fake.remote_todo("Pick up the keys")
    first = h.list_items()
    assert first is not None and h.state["ctag"].startswith("https://dav.example.test" + TASKS + "|")


def test_the_calendars_are_found_when_the_owner_chooses_none(caldav):
    fake = FakeCalDav()
    h, _ = harness(caldav, fake, tasks_calendar="", events_calendar="")
    fake._put(PERSONAL, "x.ics", EVENTS["utc"])
    assert [e.title for e in h._call("list_events", "", "")] == ["Call"]  # the events calendar is the one that takes VEVENT
    item = h.create(h.task(text="Call Priya"))
    assert item.id in fake.names(TASKS) and h.state["auto"]["tasks"].endswith(TASKS)  # the task list is the one that takes VTODO, and the choice is kept
    n = len([c for c in fake.calls if c[0] == "PROPFIND"])
    h.create(h.task(text="Call Sam"))
    assert len([c for c in fake.calls if c[0] == "PROPFIND"]) == n  # no new look for the calendars


def test_the_options_list_the_calendars_that_fit_the_setting(caldav):
    h, _ = harness(caldav, url=BASE)
    assert [(o.label, o.value.endswith(TASKS)) for o in h.options("tasks_calendar")] == [("Tasks", True)]
    assert [o.label for o in h.options("events_calendar")] == ["Personal"]


# ---------- errors ----------
def test_each_failure_becomes_the_error_that_tells_texzel_what_to_do(caldav):
    for status, exc in ((401, caldav.NeedsSignIn), (429, caldav.RateLimited), (503, caldav.TryAgain), (400, caldav.Refused), (404, caldav.Refused)):
        h, fake = harness(caldav)
        h.http.force = (status, {"retry-after": "7"} if status == 429 else {})
        with pytest.raises(exc):
            h.list_items()
    h, fake = harness(caldav)
    fake.revoked = True
    assert h.test().state == "needs_auth"
    h, _ = harness(caldav)
    assert h.test().state == "ok"
    h, _ = harness(caldav)
    h.http.force = (503, {})
    assert h.test().state == "unreachable"


def test_the_harness_acts_as_the_proxy_and_the_host_is_the_one_the_owner_typed(caldav):
    h, fake = harness(caldav)
    h.list_items()
    assert h.http.calls[0].headers["authorization"].startswith("Basic ")
    bad, _ = harness(caldav, url="https://other.example.test/dav/", tasks_calendar="https://dav.example.test" + TASKS)
    from texzel_ext.errors import BlockedHost
    with pytest.raises(BlockedHost):
        bad.list_items()
