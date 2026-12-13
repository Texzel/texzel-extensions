"""The Todoist extension against fake answers of the Todoist Sync API."""

import json
import sys
from pathlib import Path

import pytest

from texzel_ext.testing import Harness, SyncRig

ROOT = Path(__file__).resolve().parent.parent
SYNC = "https://api.todoist.com/api/v1/sync"


@pytest.fixture
def todoist():
    sys.path.insert(0, str(ROOT / "src"))
    import texzel_todoist
    yield texzel_todoist
    sys.path.remove(str(ROOT / "src"))
    sys.modules.pop("texzel_todoist", None)


def harness(mod, **kw):
    return Harness(mod.ext, root=ROOT, settings={"project": "p1"}, secrets={"auth": "tok-123"}, **kw)


def test_it_validates_as_safe_and_the_code_checks_pass(todoist):
    from texzel_ext import cli
    rep, code = cli.run_validate(ROOT)
    assert code == 0 and rep["level"] == "safe", rep


def test_a_confirmed_task_becomes_one_todoist_item_with_the_stable_uuid(todoist):
    h = harness(todoist)
    h.http.post(SYNC).respond(200, json={"sync_status": {}, "temp_id_mapping": {}})
    with pytest.raises(todoist.Refused):  # Todoist did not say which item it made
        h.create(h.task(text="Send Priya the budget report", due="2026-12-01"))
    cmd = json.loads(__import__("urllib.parse").parse.parse_qs(h.http.calls[0].content.decode())["commands"][0])[0]
    uuid_first = cmd["uuid"]
    h2 = harness(todoist)
    h2.http.post(SYNC).respond(200, json={"sync_status": {}, "temp_id_mapping": {}})
    with pytest.raises(todoist.Refused):
        h2.create(h2.task(text="Send Priya the budget report", due="2026-12-01"))
    cmd2 = json.loads(__import__("urllib.parse").parse.parse_qs(h2.http.calls[0].content.decode())["commands"][0])[0]
    assert cmd["type"] == "item_add" and cmd["args"]["due"] == {"date": "2026-12-01"} and uuid_first == cmd2["uuid"]  # the same try gives the same uuid
    assert h.http.calls[0].headers["authorization"] == "Bearer tok-123"  # the harness acts as the proxy


def test_create_returns_the_new_id(todoist):
    h = harness(todoist)

    def answer(request):
        temp = json.loads(__import__("urllib.parse").parse.parse_qs(request.content.decode())["commands"][0])[0]["temp_id"]
        return {"sync_status": {}, "temp_id_mapping": {temp: "999"}}
    h.http.post(SYNC).respond(200, json={"sync_status": {}, "temp_id_mapping": {}})
    # one answer with the real temp id: build it from the request the extension makes
    import httpx
    def handler(request: httpx.Request) -> httpx.Response:
        body = answer(request)
        return httpx.Response(200, json=body)
    ctx = h._ctx(key="k1")
    ctx.http = httpx.Client(transport=httpx.MockTransport(handler))
    item = todoist.ext.create(ctx, h.task(text="Call Priya"))
    assert item.id == "999" and item.title == "Call Priya"


def test_each_failure_becomes_the_error_that_tells_texzel_what_to_do(todoist):
    for status, exc in ((401, todoist.NeedsSignIn), (429, todoist.RateLimited), (503, todoist.TryAgain), (400, todoist.Refused)):
        h = harness(todoist)
        h.http.post(SYNC).respond(status, headers={"retry-after": "7"} if status == 429 else {})
        with pytest.raises(exc):
            h.list_items()


def test_list_items_asks_only_for_changes_and_keeps_the_token_only_on_success(todoist):
    h = harness(todoist)
    h.http.post(SYNC).respond(200, json={"sync_token": "t2", "items": [{"id": 1, "content": "Call Priya", "checked": True, "project_id": "p1", "due": {"date": "2026-12-01"}},
                                                                       {"id": 2, "content": "Other project", "project_id": "zz"}]})
    items = h.list_items()
    assert [i.id for i in items.items] == ["1"] and items.items[0].done and not items.complete
    assert h.state["sync_token"] == "t2"


def test_no_echo_and_the_item_done_in_todoist_comes_back_done(todoist):
    h = harness(todoist)
    h.http.post(SYNC).respond(200, json={"sync_token": "t3", "items": [{"id": 77, "content": "Call Priya", "checked": True, "project_id": "p1", "due": {"date": "2026-12-01"}}]})
    rig = SyncRig(h)
    tid = rig.confirm_task("Call Priya", due="2026-12-01")
    h.create = lambda task: todoist.Item(id="77", title=task.title, due=task.due)  # the create answer is covered above
    rig.deliver()
    rig.remote_done(tid)
    rig.poll()
    assert rig.task(tid).done and rig.writes_after_poll == 0


def test_the_test_button_maps_a_refused_key_to_needs_sign_in(todoist):
    h = harness(todoist)
    h.http.post(SYNC).respond(403)
    assert h.test().state == "needs_auth"
