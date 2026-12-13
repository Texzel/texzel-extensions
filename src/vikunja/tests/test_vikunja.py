"""The Vikunja extension against a small stand-in for the Vikunja API. The routes, fields and answers follow the Vikunja 2.8.0 source."""

import datetime as dt
import json
import math
import re
from pathlib import Path

import httpx
import pytest
from texzel_ext import NeedsSignIn, RateLimited, Refused, TryAgain
from texzel_ext.testing import Harness, SyncRig

from texzel_vikunja import ZERO, ext

ROOT = Path(__file__).resolve().parent.parent
URL = "https://tasks.example.test"
NOW = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def z(when: dt.datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def at(text: str) -> dt.datetime:
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00"))


class FakeVikunja:
    def __init__(self, prefix: str = ""):
        self.calls, self.prefix = [], prefix  # the harness writes each request to `calls`
        self.answer: httpx.Response | None = None
        self.denied: set[str] = set()  # route groups that answer 401, as a token without the permission does
        self.page_size, self.default_project = 50, 2
        self.projects = [{"id": 1, "title": "Inbox"}, {"id": 2, "title": "Work"}, {"id": -1, "title": "Favorites"}, {"id": 3, "title": "Home"}]
        self.labels = [{"id": 10, "title": "Work"}, {"id": 11, "title": "Urgent"}]
        self.tasks: dict[int, dict] = {}
        self.comments: dict[int, list[dict]] = {}
        self.clock = NOW - dt.timedelta(hours=2)
        self.next_id = 1

    # ----- helpers for the tests -----
    def tick(self) -> str:
        self.clock += dt.timedelta(seconds=1)
        return z(self.clock)

    def seed(self, title: str, project: int = 2, **extra) -> dict:
        task = {"id": self.next_id, "title": title, "description": "", "done": False, "done_at": ZERO, "due_date": ZERO, "priority": 0, "repeat_after": 0, "repeat_mode": 0,
                "project_id": project, "labels": None, "assignees": None, "created": self.tick(), "updated": self.tick()} | extra
        self.tasks[self.next_id] = task
        self.next_id += 1
        return task

    @staticmethod
    def reply(body, status=200, headers=None):
        return httpx.Response(status, json=body, headers=headers or {})

    def page(self, rows: list, q):
        per = min(int(q.get("per_page") or 50), self.page_size)
        number = int(q.get("page") or 1)
        pages = math.ceil(len(rows) / per) if rows else 0
        got = rows[(number - 1) * per: number * per]
        return self.reply(got, headers={"x-pagination-total-pages": str(pages), "x-pagination-result-count": str(len(got))})

    def missing(self):
        return self.reply({"code": 4002, "message": "This task does not exist"}, 404)

    # ----- the API -----
    def match(self, request: httpx.Request) -> httpx.Response:
        if self.answer is not None:
            return self.answer
        assert request.url.path.startswith(self.prefix + "/api/v1/"), request.url.path
        route = request.url.path.removeprefix(self.prefix + "/api/v1")
        q, method = request.url.params, request.method
        body = json.loads(request.content) if request.content else {}
        if route == "/token/test":
            return self.reply({"message": "ok"})
        if route.split("/")[1] in self.denied:
            return self.reply({"message": "Unauthorized"}, 401)
        if route == "/user":
            return self.reply({"id": 1, "username": "alice", "settings": {"default_project_id": self.default_project}})
        if route == "/projects":
            return self.page(self.projects, q)
        if route == "/labels":
            return self.page([x for x in self.labels if q.get("s", "").lower() in x["title"].lower()], q)
        if route == "/tasks/bulk":
            return self.bulk(body)
        if m := re.fullmatch(r"/projects/(\d+)/tasks", route):
            if method == "PUT":
                return self.create(int(m[1]), body)
            return self.page(self.search(q, int(m[1])), q)
        if route == "/tasks":
            return self.page(self.search(q, None), q)
        if m := re.fullmatch(r"/tasks/(\d+)(/labels|/comments)?", route):
            return self.task_route(method, int(m[1]), m[2], body, q)
        raise AssertionError(f"The extension called a route that Vikunja does not have: {method} {route}")

    def create(self, project: int, body: dict):
        if not str(body.get("title", "")).strip():
            return self.reply({"code": 4001, "message": "You must provide at least a task title."}, 400)
        task = self.seed(body["title"], project)
        task |= {k: body[k] for k in ("description", "due_date", "priority") if k in body}
        return self.reply(task, 201)

    def bulk(self, body: dict):
        if not body.get("fields"):
            return self.reply({"code": 4017, "message": "Need at least one field to do bulk editing."}, 400)
        found = [self.tasks[i] for i in body["task_ids"] if i in self.tasks]
        if not found:
            return self.reply({"code": 4016, "message": "Need at least one tasks to do bulk editing."}, 400)
        for task in found:  # only the named fields are written
            task |= {f: body["values"][f] for f in body["fields"]}
            task["updated"] = self.tick()
            if "done" in body["fields"]:
                task["done_at"] = self.tick() if task["done"] else ZERO
        return self.reply(body | {"tasks": found})

    def task_route(self, method: str, tid: int, sub: str | None, body: dict, q):
        task = self.tasks.get(tid)
        if task is None:
            return self.missing()
        if sub == "/labels":
            if any(x["id"] == body["label_id"] for x in task["labels"] or []):
                return self.reply({"code": 7002, "message": "The label already exists on this task"}, 400)
            task["labels"] = (task["labels"] or []) + [next(x for x in self.labels if x["id"] == body["label_id"])]
            return self.reply({"label_id": body["label_id"]}, 201)
        if sub == "/comments":
            rows = self.comments.setdefault(tid, [])
            if method == "PUT":
                rows.append({"id": 100 + len(rows), "comment": body["comment"], "created": self.tick()})
                return self.reply(rows[-1], 201)
            return self.page([c for c in rows if q.get("s", "").lower() in c["comment"].lower()], q)
        if method == "DELETE":
            del self.tasks[tid]
            return self.reply({"message": "Successfully deleted."})
        return self.reply(task)

    def search(self, q, project: int | None) -> list[dict]:
        rows = [t for t in self.tasks.values() if project is None or t["project_id"] == project]
        word = q.get("s", "").lower()
        rows = [t for t in rows if word in (t["title"] + t["description"]).lower()]
        rows = [t for t in rows if self.keeps(t, q.get("filter", ""))]
        return sorted(rows, key=lambda t: (t["updated"], t["id"]) if q.get_list("sort_by") == ["updated", "id"] else t["id"])

    @staticmethod
    def keeps(task: dict, flt: str) -> bool:
        """A small reader for the filters that the extension sends: clauses joined by && and ||."""
        for group in filter(None, flt.split(" && ")):
            for clause in group.split(" || "):
                field, op, value = clause.split(" ", 2)
                if field == "done":
                    ok = task["done"] == (value == "true")
                else:
                    have = at(task["updated" if field == "updated" else "due_date"])
                    # Vikunja 2.8.0 on SQLite compares text, so `updated >= T` drops a task that was updated in the second T (seen on a real server)
                    ok = (have > at(value) if field == "updated" else have >= at(value)) if op == ">=" else have < at(value)
                if ok:
                    break
            else:
                return False
        return True


@pytest.fixture
def vk():
    return FakeVikunja()


def harness(vk, url=URL, state=None, **settings) -> Harness:
    h = Harness(ext, root=ROOT, settings={"url": url, "project": "2", **settings}, secrets={"auth": "tk_test"}, state=state)
    h.http = vk
    return h


def bodies(vk, method: str, tail: str) -> list[dict]:
    return [json.loads(c.content) for c in vk.calls if c.method == method and c.url.split("?")[0].endswith(tail)]


def writes(vk) -> list:
    return [c for c in vk.calls if c.method != "GET"]


def run(h: Harness, action: str, inputs: dict, key: str):
    return ext.action_handlers[action](h._ctx(key), inputs)


# ----- the manifest -----
def test_it_validates_and_the_code_checks_pass():
    from texzel_ext import cli
    rep, code = cli.run_validate(ROOT)
    assert code == 0, rep


# ----- the connector -----
def test_create_makes_one_task_with_a_marker_and_the_due_day(vk):
    h = harness(vk)
    item = h.create(h.task(text="Send Priya the budget report", due="2026-12-01", notes="https://texzel.example.test/m/9?t=30&x=1"))
    task = vk.tasks[int(item.id)]
    assert (item.title, item.due, item.done) == ("Send Priya the budget report", "2026-12-01", False)
    assert task["project_id"] == 2 and task["due_date"] == "2026-12-01T12:00:00Z"
    assert '<a href="https://texzel.example.test/m/9?t=30&amp;x=1">' in task["description"]  # escaped, and a link
    assert re.search(r"<!--texzel:[0-9a-f]{32}-->$", task["description"])
    assert h.http.calls[0].headers["authorization"] == "Bearer tk_test"  # the harness acts as the proxy


def test_a_second_try_of_the_same_create_makes_no_second_task(vk):
    h = harness(vk)
    first = ext.create(h._ctx("conn:7"), h.task(text="Call Priya"))
    second = ext.create(h._ctx("conn:7"), h.task(text="Call Priya"))
    other = ext.create(h._ctx("conn:8"), h.task(text="Call Priya"))
    assert first.id == second.id != other.id and len(vk.tasks) == 2 and len(bodies(vk, "PUT", "/tasks")) == 2


def test_a_repeated_create_finds_a_task_that_is_done_or_on_a_later_page(vk):
    vk.page_size = 1
    h = harness(vk)
    first = ext.create(h._ctx("conn:7"), h.task(text="Call Priya"))
    vk.tasks[int(first.id)]["done"] = True
    assert ext.create(h._ctx("conn:7"), h.task(text="Call Priya")).id == first.id and len(vk.tasks) == 1


def test_the_default_project_is_the_one_in_the_user_settings(vk):
    vk.default_project = 3
    h = harness(vk, project="")
    assert vk.tasks[int(h.create(h.task(text="Call Priya")).id)]["project_id"] == 3
    assert h.state["default"][0] == "3"
    before = len(vk.calls)
    h2 = harness(vk, project="", state=h.state)
    h2.create(h2.task(text="Call Priya again"))
    assert not [c for c in vk.calls[before:] if c.url.endswith("/user")]  # the choice is kept for the day


def test_without_the_permission_to_read_the_user_the_project_called_inbox_is_used(vk):
    vk.denied = {"user"}
    h = harness(vk, project="")
    assert vk.tasks[int(h.create(h.task(text="Call Priya")).id)]["project_id"] == 1


def test_update_writes_only_the_three_fields_and_keeps_the_rest(vk):
    h = harness(vk)
    task = vk.seed("Call Priya", description="<p>Agenda</p>", priority=4, labels=[{"id": 10, "title": "Work"}], assignees=[{"id": 5}], due_date="2026-12-01T12:00:00Z")
    item = h.update(str(task["id"]), h.task(text="Call Priya today", due="2026-12-02", done=False))
    sent = bodies(vk, "POST", "/tasks/bulk")[0]
    assert sent["fields"] == ["title", "done", "due_date"] and sent["task_ids"] == [task["id"]]
    assert (item.title, item.due) == ("Call Priya today", "2026-12-02")
    assert (task["description"], task["priority"], task["labels"], task["assignees"]) == ("<p>Agenda</p>", 4, [{"id": 10, "title": "Work"}], [{"id": 5}])


def test_an_empty_due_date_is_sent_as_the_zero_date_and_reads_back_empty(vk):
    h = harness(vk)
    task = vk.seed("Call Priya", due_date="2026-12-01T12:00:00Z")
    item = h.update(str(task["id"]), h.task(text="Call Priya", due=""))
    assert bodies(vk, "POST", "/tasks/bulk")[0]["values"]["due_date"] == "0001-01-01T00:00:00Z" and item.due == "" and task["due_date"] == ZERO


def test_update_can_finish_and_reopen_a_task(vk):
    h = harness(vk)
    task = vk.seed("Call Priya")
    done = h.update(str(task["id"]), h.task(text="Call Priya", done=True))
    assert done.done and done.completed
    assert not h.update(str(task["id"]), h.task(text="Call Priya", done=False)).done


def test_update_of_a_task_that_is_gone_is_refused_and_a_bad_id_never_reaches_vikunja(vk):
    h = harness(vk)
    with pytest.raises(Refused, match="no task with this id"):
        h.update("999", h.task(text="x"))
    with pytest.raises(Refused, match="no Vikunja id"):
        h.update("abc", h.task(text="x"))
    assert len(bodies(vk, "POST", "/tasks/bulk")) == 1


def test_delete_and_delete_of_a_task_that_is_already_gone(vk):
    h = harness(vk)
    task = vk.seed("Call Priya")
    h.delete(str(task["id"]))
    h.delete(str(task["id"]))  # a 404 is what we wanted
    assert vk.tasks == {}


def test_the_first_list_is_complete_with_open_tasks_and_recent_done_tasks_only(vk):
    old = z(NOW - dt.timedelta(days=90))
    vk.seed("Open one")
    vk.seed("Done last week", done=True, updated=z(NOW - dt.timedelta(days=7)))
    vk.seed("Done long ago", done=True, updated=old)
    vk.seed("Other project", project=3)
    h = harness(vk)
    got = h.list_items()
    assert got.complete and sorted(i.title for i in got.items) == ["Done last week", "Open one"]
    assert h.state["sync"]["project"] == "2" and h.state["sync"]["since"] and h.state["sync"]["full_at"]


def test_the_next_list_asks_only_for_what_changed_and_is_not_complete(vk):
    vk.seed("A")
    b = vk.seed("B")
    h = harness(vk)
    h.list_items()
    h.update(str(b["id"]), h.task(text="B changed"))
    vk.calls.clear()
    got = h.list_items()
    assert not got.complete and [i.title for i in got.items] == ["B changed"]
    sent = httpx.URL(vk.calls[-1].url).params
    assert re.fullmatch(r"updated >= 20\d\d-\d\d-\d\dT\d\d:\d\d:\d\dZ", sent["filter"]) and sent.get_list("sort_by") == ["updated", "id"]


def test_a_task_changed_in_the_second_of_the_last_read_is_not_missed(vk):
    vk.seed("A")
    h = harness(vk)
    h.list_items()
    vk.seed("Late", updated=h.state["sync"]["since"])  # changed in the same second, but after the read
    assert "Late" in [i.title for i in h.list_items().items]


def test_a_task_deleted_in_vikunja_is_noticed_by_the_full_list_of_the_next_day(vk):
    vk.seed("A")
    h = harness(vk)
    h.list_items()
    old = dict(h.state["sync"], full_at=z(NOW - dt.timedelta(days=2)))
    h2 = harness(vk, state={"sync": old})
    got = h2.list_items()
    assert got.complete and h2.state["sync"]["full_at"] > old["full_at"]


def test_another_project_starts_with_a_full_list(vk):
    vk.seed("A")
    vk.seed("In home", project=3)
    h = harness(vk)
    h.list_items()
    h2 = harness(vk, state=h.state, project="3")
    got = h2.list_items()
    assert got.complete and [i.title for i in got.items] == ["In home"]


def test_the_list_follows_every_page(vk):
    vk.page_size = 2
    for n in range(5):
        vk.seed(f"Task {n}")
    got = harness(vk).list_items()
    assert [i.title for i in got.items] == [f"Task {n}" for n in range(5)] and got.complete
    assert len([c for c in vk.calls if c.url.split("?")[0].endswith("/projects/2/tasks")]) == 3


def test_the_pages_stop_at_the_cap(vk):
    vk.page_size = 1
    for n in range(4):
        vk.seed(f"Task {n}")
    rows, cut = ext.pages(harness(vk)._ctx(), "/projects/2/tasks", {"per_page": 1}, cap=2)
    assert len(rows) == 2 and cut


def test_no_echo_and_a_task_done_in_vikunja_comes_back_done(vk):
    rig = SyncRig(harness(vk))
    tid = rig.confirm_task("Call Priya", due="2026-12-01")
    rig.deliver()
    rig.poll()
    assert rig.writes_after_poll == 0 and not rig.task(tid).done
    next(iter(vk.tasks.values()))["done"] = True
    next(iter(vk.tasks.values()))["updated"] = z(NOW)
    rig.poll()
    assert rig.task(tid).done


# ----- the actions -----
def test_add_task_with_every_field(vk):
    out = run(harness(vk), "add_task", {"title": "Send Priya the budget report", "description": "Use the <b>new</b> sheet\nThanks", "due": "2026-12-01", "priority": 3,
                                          "labels": ["urgent", "Work"], "project": "home"}, "run-1/add")
    task = vk.tasks[int(out["id"])]
    assert out == {"id": "1", "created": True, "link": f"{URL}/tasks/1", "message": "Added the task Send Priya the budget report."}
    assert (task["project_id"], task["priority"], task["due_date"]) == (3, 3, "2026-12-01T12:00:00Z")
    assert task["description"].startswith("<p>Use the &lt;b&gt;new&lt;/b&gt; sheet</p><p>Thanks</p><!--texzel:")
    assert [x["title"] for x in task["labels"]] == ["Urgent", "Work"]


def test_add_task_uses_the_project_from_the_settings(vk):
    assert vk.tasks[int(run(harness(vk), "add_task", {"title": "Call Priya"}, "k")["id"])]["project_id"] == 2


def test_a_second_try_of_add_task_adds_nothing(vk):
    h = harness(vk)
    first = run(h, "add_task", {"title": "Call Priya", "labels": ["Work"]}, "run-1/add")
    writes_before = len(writes(vk))
    second = run(h, "add_task", {"title": "Call Priya", "labels": ["Work"]}, "run-1/add")
    assert (first["created"], second["created"], second["id"]) == (True, False, first["id"])
    assert len(writes(vk)) == writes_before and len(vk.tasks) == 1


def test_a_try_that_stopped_before_the_labels_adds_them_the_next_time(vk):
    h = harness(vk)
    task = run(h, "add_task", {"title": "Call Priya"}, "run-1/add")
    assert vk.tasks[int(task["id"])]["labels"] is None
    run(h, "add_task", {"title": "Call Priya", "labels": ["Work"]}, "run-1/add")
    assert [x["title"] for x in vk.tasks[int(task["id"])]["labels"]] == ["Work"]


def test_an_unknown_label_or_project_is_refused_before_anything_is_made(vk):
    h = harness(vk)
    with pytest.raises(Refused, match="no label named Nope"):
        run(h, "add_task", {"title": "x", "labels": ["Work", "Nope"]}, "k")
    with pytest.raises(Refused, match="no project named Nowhere"):
        run(h, "add_task", {"title": "x", "project": "Nowhere"}, "k")
    vk.projects.append({"id": 4, "title": "work"})
    with pytest.raises(Refused, match="Several projects"):
        run(h, "add_task", {"title": "x", "project": "Work"}, "k")
    assert writes(vk) == []


def test_a_saved_filter_is_not_a_project(vk):
    with pytest.raises(Refused, match="no project named Favorites"):
        run(harness(vk), "add_task", {"title": "x", "project": "Favorites"}, "k")


def test_find_tasks_by_words_project_and_done(vk):
    vk.seed("Send Priya the budget report", priority=3, labels=[{"id": 10, "title": "Work"}], due_date="2026-12-01T12:00:00Z")
    vk.seed("Send the invoice", done=True)
    vk.seed("Send flowers", project=3)
    h = harness(vk)
    out = h.action("find_tasks", {"text": "send", "project": "Work", "done": False})
    assert out["tasks"] == [{"id": "1", "title": "Send Priya the budget report", "done": False, "due": "2026-12-01", "link": f"{URL}/tasks/1", "priority": 3, "project_id": "2", "labels": ["Work"]}]
    assert len(h.action("find_tasks", {"text": "send"})["tasks"]) == 3
    assert [t["title"] for t in h.action("find_tasks", {"done": True})["tasks"]] == ["Send the invoice"]


def test_find_tasks_due_before_leaves_out_tasks_with_no_due_date_and_text_never_enters_the_filter(vk):
    vk.seed("Soon", due_date="2026-12-01T12:00:00Z")
    vk.seed("Later", due_date="2027-02-01T12:00:00Z")
    vk.seed("No date")
    h = harness(vk)
    assert [t["title"] for t in h.action("find_tasks", {"due_before": "2026-12-31"})["tasks"]] == ["Soon"]
    h.action("find_tasks", {"text": "a && done = true || x"})
    assert "filter" not in dict(httpx.URL(vk.calls[-1].url).params)


def test_find_tasks_limit_and_pages(vk):
    vk.page_size = 2
    for n in range(7):
        vk.seed(f"Task {n}")
    h = harness(vk)
    assert len(h.action("find_tasks", {"limit": 5})["tasks"]) == 5
    assert len(h.action("find_tasks", {"limit": 50})["tasks"]) == 7
    assert len([c for c in vk.calls if "page=3" in c.url]) == 2  # three pages for five tasks, then four for seven


def test_complete_task(vk):
    task = vk.seed("Call Priya")
    h = harness(vk)
    assert h.action("complete_task", {"task_id": "1"}) == {"id": "1", "completed": True, "message": "Marked the task Call Priya as done."}
    assert task["done"] and bodies(vk, "POST", "/tasks/bulk")[0]["fields"] == ["done"]
    again = h.action("complete_task", {"task_id": "1"})
    assert again["completed"] is False and len(bodies(vk, "POST", "/tasks/bulk")) == 1


@pytest.mark.parametrize("extra", [{"repeat_after": 86400}, {"repeat_mode": 1}])
def test_a_task_that_repeats_is_refused(vk, extra):
    task = vk.seed("Water the plants", **extra)
    with pytest.raises(Refused, match="repeats"):
        harness(vk).action("complete_task", {"task_id": "1"})
    assert not task["done"]


def test_complete_task_of_a_missing_task_is_refused(vk):
    with pytest.raises(Refused, match="does not exist"):
        harness(vk).action("complete_task", {"task_id": "99"})


def test_comment_task_escapes_the_words_and_a_second_try_adds_nothing(vk):
    vk.seed("Call Priya")
    h = harness(vk)
    first = run(h, "comment_task", {"task_id": "1", "comment": "Thanks <script>alert(1)</script> & @bob"}, "run-1/c")
    second = run(h, "comment_task", {"task_id": "1", "comment": "Thanks <script>alert(1)</script> & @bob"}, "run-1/c")
    other = run(h, "comment_task", {"task_id": "1", "comment": "Another"}, "run-2/c")
    assert (first["created"], second["created"], other["created"]) == (True, False, True) and second["id"] == first["id"]
    text = vk.comments[1][0]["comment"]
    assert text.startswith("<p>Thanks &lt;script&gt;alert(1)&lt;/script&gt; &amp; @bob</p><!--texzel:") and len(vk.comments[1]) == 2


def test_comment_task_on_a_missing_task_is_refused(vk):
    with pytest.raises(Refused, match="does not exist"):
        run(harness(vk), "comment_task", {"task_id": "99", "comment": "Hello"}, "k")


@pytest.mark.parametrize("action, bad", [
    ("add_task", {"title": "   "}), ("add_task", {"title": "x" * 1001}), ("add_task", {"title": "x", "priority": 6}), ("add_task", {"title": "x", "due": "tomorrow"}),
    ("add_task", {"title": "x", "labels": ["a", "a"]}), ("add_task", {"title": "x", "extra": 1}), ("add_task", {"title": "x", "labels": [""]}),
    ("find_tasks", {"limit": 0}), ("find_tasks", {"limit": 51}), ("find_tasks", {"done": "yes"}), ("find_tasks", {"due_before": "2026-13-01"}),
    ("complete_task", {"task_id": "12/labels"}), ("complete_task", {"task_id": "-1"}), ("complete_task", {}),
    ("comment_task", {"task_id": "1", "comment": " "}), ("comment_task", {"task_id": "x", "comment": "hi"}), ("comment_task", {"task_id": "1"})])
def test_bad_inputs_never_reach_vikunja(vk, action, bad):
    with pytest.raises(Exception, match="do not match|YYYY-MM-DD"):  # the second one: a day that the schema allows but the calendar does not
        harness(vk).action(action, bad)
    assert vk.calls == []


# ----- the menu and the Test button -----
def test_the_project_menu_leaves_out_saved_filters(vk):
    vk.page_size = 2
    assert [(o.value, o.label) for o in harness(vk).options("project")] == [("1", "Inbox"), ("2", "Work"), ("3", "Home")]


def test_the_test_button(vk):
    h = harness(vk)
    assert h.test().state == "ok"
    vk.denied = {"projects"}  # the token is real but has no permission for the projects
    assert h.test().state == "misconfigured"
    vk.answer = httpx.Response(401, json={"code": 11, "message": "missing, malformed, expired or otherwise invalid token provided"})
    assert h.test().state == "needs_auth"


# ----- the address -----
@pytest.mark.parametrize("url, prefix", [(URL + "/", ""), (URL + "/api/v1", ""), (URL + "/api/v1/", ""), (URL + "/vk", "/vk"), (URL + "/vk/api/v1", "/vk")])
def test_a_trailing_slash_a_path_prefix_and_an_api_suffix_all_work(url, prefix):
    vk = FakeVikunja(prefix)
    vk.seed("Call Priya")
    h = harness(vk, url=url)
    assert h.list_items().items[0].title == "Call Priya" and h.action("find_tasks", {})["tasks"][0]["link"] == f"{URL}{prefix}/tasks/1"


# ----- failures -----
@pytest.mark.parametrize("answer, error", [
    (httpx.Response(401, json={"message": "Unauthorized"}), NeedsSignIn), (httpx.Response(403, json={"code": 3004, "message": "You're not allowed to do this."}), Refused),
    (httpx.Response(429, headers={"retry-after": "9"}), RateLimited), (httpx.Response(429, headers={"retry-after": "soon"}), RateLimited),
    (httpx.Response(502), TryAgain), (httpx.Response(503, json={"message": "Down"}), TryAgain),
    (httpx.Response(404, text="<html>Not found</html>"), Refused), (httpx.Response(404, json={"message": "This task does not exist"}), Refused),
    (httpx.Response(302, headers={"location": "/login"}), Refused), (httpx.Response(200, text="<html>Vikunja</html>"), Refused),
    (httpx.Response(200, json={"tasks": []}), Refused), (httpx.Response(200, json=[1, 2]), Refused), (httpx.Response(400, json={"message": "x" * 600}), Refused),
    (httpx.Response(200, json=[{"title": "No id"}]), Refused)])
def test_each_failure_says_what_to_do(vk, answer, error):
    vk.answer = answer
    with pytest.raises(error) as got:
        harness(vk).list_items()
    assert len(str(got.value)) < 400


def test_retry_after_is_kept_and_the_service_message_is_cut(vk):
    vk.answer = httpx.Response(429, headers={"retry-after": "9"})
    with pytest.raises(RateLimited) as limited:
        harness(vk).list_items()
    assert limited.value.after == 9
    vk.answer = httpx.Response(400, json={"message": "y" * 600})
    with pytest.raises(Refused) as got:
        harness(vk).list_items()
    assert "y" * 300 in str(got.value) and "y" * 301 not in str(got.value)


def test_an_odd_answer_to_a_create_is_refused_and_not_a_key_error(vk):
    vk.answer = httpx.Response(201, json={"title": "no id"})
    with pytest.raises(Refused, match="cannot read"):
        harness(vk).create(harness(vk).task(text="x"))


def test_the_secret_never_appears_in_a_log_or_an_error(vk):
    h = harness(vk)
    h.list_items()
    vk.answer = httpx.Response(401)
    with pytest.raises(NeedsSignIn) as got:
        h.list_items()
    assert "tk_test" not in str(got.value) and all("tk_test" not in text for _, text in h.logs)
