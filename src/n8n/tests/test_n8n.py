"""The n8n extension against a small stand-in for n8n. The answers have the shape that n8n's public API file and its source give."""

import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
from texzel_ext import NeedsSignIn, RateLimited, Refused, TryAgain
from texzel_ext.testing import Harness

from texzel_n8n import ext

ROOT = Path(__file__).resolve().parent.parent
HOST = "n8n.example.test"
URL = f"https://{HOST}"


def hook(path, *, method="POST", web_id="wid-1", auth="none", disabled=False, **more):
    params = {"path": path, "httpMethod": method} | ({"authentication": auth} if auth != "none" else {}) | more
    return {"id": "n-" + str(path), "name": "Webhook", "type": "n8n-nodes-base.webhook", "webhookId": web_id, "disabled": disabled, "parameters": params}


def workflow(wid, name, *, on=False, nodes=(), archived=False):
    return {"id": wid, "name": name, "active": not on, "activeVersionId": "v1" if on else None, "isArchived": archived, "nodes": list(nodes)}


class FakeN8n:
    def __init__(self, prefix: str = ""):
        self.calls, self.prefix, self.answer, self.fail = [], prefix, None, None  # the harness writes each request to `calls`
        self.workflows = [workflow("w1", "New orders", on=True, nodes=[hook("orders/new")]), workflow("w2", "Report", nodes=[hook("report", method="GET")])]
        self.runs = [{"id": "812", "status": "error", "workflowId": "w1", "mode": "webhook", "startedAt": "2026-12-01T09:00:00.000Z", "stoppedAt": "2026-12-01T09:00:02.000Z"},
                     {"id": "811", "status": "success", "workflowId": "w2", "mode": "trigger", "startedAt": "2026-12-01T08:00:00.000Z", "stoppedAt": "2026-12-01T08:00:01.000Z"},
                     {"id": "810", "status": "success", "workflowId": "w9", "mode": "manual", "startedAt": None, "stoppedAt": None}]
        self.page_cap = 100
        self.queries, self.exec_queries, self.hits, self.published, self.effects = [], [], [], [], []
        self.hooks = {("POST", "orders/new"): self.orders, ("PUT", "orders/new"): self.orders, ("POST", "echo"): lambda req, body: httpx.Response(200, text="done")}

    def orders(self, request, body):
        """A workflow that checks the key, as the README says to do: the same key gives the same answer and one effect."""
        key = request.headers.get("idempotency-key", "")
        if key not in {e[0] for e in self.effects}:
            self.effects.append((key, body))
        return httpx.Response(200, json={"ok": True, "order": body.get("order")})

    def match(self, request: httpx.Request) -> httpx.Response:
        if self.fail is not None:
            raise self.fail
        if self.answer is not None:
            return self.answer
        assert request.url.host == HOST
        path = request.url.path.removeprefix(self.prefix)
        assert request.headers["x-n8n-api-key"] == "key-123"  # the proxy adds it to every request to this host
        q = dict(request.url.params)
        if path.startswith("/webhook/"):
            name = path.removeprefix("/webhook/")
            self.hits.append((request.method, name, dict(request.headers), request.content))
            got = self.hooks.get((request.method, name))
            if got:
                return got(request, json.loads(request.content or b"{}"))
            other = [m for (m, n) in self.hooks if n == name]
            msg = f"This webhook is not registered for {request.method} requests. Did you mean to make a {other[0]} request?" if other else f'The requested webhook "{request.method} {name}" is not registered.'
            return httpx.Response(404, json={"code": 404, "message": msg, "hint": "" if other else "The workflow must be active for a production URL to run successfully."})
        assert path.startswith("/api/v1/"), path
        path = path.removeprefix("/api/v1")
        if path == "/workflows":
            self.queries.append(q)
            rows = [w for w in self.workflows if "active" not in q or (q["active"] == "true") == bool(w["activeVersionId"])]
            start = int(q["cursor"]) if "cursor" in q else 0
            size = min(int(q["limit"]), self.page_cap)
            end = start + size
            return httpx.Response(200, json={"data": rows[start:end], "nextCursor": str(end) if end < len(rows) else None})
        if path == "/executions":
            self.exec_queries.append(q)
            rows = [r for r in self.runs if ("status" not in q or r["status"] == q["status"]) and ("workflowId" not in q or r["workflowId"] == q["workflowId"])]
            return httpx.Response(200, json={"data": rows[:int(q["limit"])], "nextCursor": None})
        m = re.fullmatch(r"/workflows/([\w-]+)(?:/(publish|unpublish))?", path)
        assert m, path
        wf = next((w for w in self.workflows if w["id"] == m[1]), None)
        if wf is None:
            return httpx.Response(404, json={"message": "Not Found"})
        if m[2]:
            self.published.append((m[1], m[2]))
            wf["activeVersionId"] = "v2" if m[2] == "publish" else None
        return httpx.Response(200, json=wf)


@pytest.fixture
def n8n():
    return FakeN8n()


def harness(n8n, **settings) -> Harness:
    h = Harness(ext, root=ROOT, settings={"url": URL, "webhook_path": "orders/new", **settings}, secrets={"auth": "key-123"})
    h.http = n8n
    return h


def once(h, action: str, inputs: dict, key: str):
    ctx = h._ctx(key)
    out = ext.action_handlers[action](ctx, inputs)
    h._commit(ctx, True)
    return out


def test_run_workflow_posts_the_data_to_the_production_webhook(n8n):
    h = harness(n8n)
    out = h.action("run_workflow", {"data": {"order": 7}})
    assert out == {"status": 200, "answer": '{"ok":true,"order":7}', "cut": False, "data": {"ok": True, "order": 7}}
    method, name, headers, body = n8n.hits[0]
    assert (method, name, json.loads(body)) == ("POST", "orders/new", {"order": 7})
    assert n8n.calls[0].url == f"{URL}/webhook/orders/new" and h.logs == []


def test_a_path_in_the_input_wins_and_the_method_may_change(n8n):
    harness(n8n).action("run_workflow", {"path": "echo", "data": {}})
    harness(n8n).action("run_workflow", {"method": "PUT", "data": {"order": 1}})
    assert [(m, n) for m, n, *_ in n8n.hits] == [("POST", "echo"), ("PUT", "orders/new")]


def test_the_key_goes_to_the_workflow_in_a_header_and_a_second_try_does_one_thing(n8n):
    h = harness(n8n)
    first, second = (once(h, "run_workflow", {"data": {"order": 7}}, "run-1/step-1") for _ in range(2))
    assert first == second and len(n8n.effects) == 1
    assert {hit[2]["idempotency-key"] for hit in n8n.hits} == {"run-1/step-1"}
    once(h, "run_workflow", {"data": {"order": 7}}, "run-1/step-2")
    assert len(n8n.effects) == 2


def test_the_api_key_header_also_goes_to_the_webhook_because_it_is_the_same_host(n8n):
    harness(n8n).action("run_workflow", {})
    assert n8n.hits[0][2]["x-n8n-api-key"] == "key-123"


def test_a_plain_text_answer_has_no_data_and_an_empty_answer_is_fine(n8n):
    out = harness(n8n).action("run_workflow", {"path": "echo"})
    assert out == {"status": 200, "answer": "done", "cut": False}
    n8n.hooks[("POST", "echo")] = lambda req, body: httpx.Response(204)
    assert harness(n8n).action("run_workflow", {"path": "echo"}) == {"status": 204, "answer": "", "cut": False}


def test_a_long_answer_is_cut(n8n):
    n8n.hooks[("POST", "echo")] = lambda req, body: httpx.Response(200, json={"rows": ["x" * 100] * 80})
    out = harness(n8n).action("run_workflow", {"path": "echo"})
    assert len(out["answer"]) == 4000 and out["cut"] is True and "data" not in out
    n8n.hooks[("POST", "echo")] = lambda req, body: httpx.Response(200, text="y" * 4000)
    assert harness(n8n).action("run_workflow", {"path": "echo"})["cut"] is False


BAD_PATHS = ["../api/v1/workflows", "a/../b", "a//b", "api/v1/workflows", "API/v1", "/leading", "trailing/", "a b", "a?x=1", "a#x", "a%2e%2e/b", "a\\b", ".", "..", "a/./b", "a..b",
             "http://evil.example.test/x", "//evil.example.test/x", "a\nb", "x" * 201, "a:b", "a;b", "a@evil.example.test", "..%2f", "a/", ".hidden", "end."]


@pytest.mark.parametrize("path", BAD_PATHS)
def test_a_webhook_path_can_never_leave_the_webhook_area(n8n, path):
    h = harness(n8n)
    with pytest.raises(Exception):  # the schema refuses most, and the code refuses all of them
        h.action("run_workflow", {"path": path})
    with pytest.raises(Refused):
        ext.action_handlers["run_workflow"](h._ctx(), {"path": path})
    with pytest.raises(Refused):
        ext.action_handlers["run_workflow"](harness(n8n, webhook_path=path)._ctx(), {})
    assert n8n.calls == []


@pytest.mark.parametrize("path", ["orders/new", "a", "A-b_c", "v1.2/x", "a/b/c/d", "webhook/x", "apiary/x", "9"])
def test_a_good_path_always_stays_on_the_same_host_under_the_webhook_part(n8n, path):
    n8n.hooks[("POST", path)] = lambda req, body: httpx.Response(200, text="ok")
    harness(n8n).action("run_workflow", {"path": path})
    got = urlsplit(n8n.calls[0].url)
    assert (got.netloc, got.path, got.query, got.fragment) == (HOST, "/webhook/" + path, "", "")


def test_no_path_at_all_says_what_to_set(n8n):
    with pytest.raises(Refused, match="default webhook path"):
        harness(n8n, webhook_path="").action("run_workflow", {})
    assert n8n.calls == []


def test_the_address_may_end_with_a_slash_and_hold_a_path():
    n8n = FakeN8n(prefix="/automation")
    h = harness(n8n, url=URL + "/automation/")
    h.action("run_workflow", {})
    h.action("list_workflows", {})
    assert [c.url for c in n8n.calls] == [f"{URL}/automation/webhook/orders/new", f"{URL}/automation/api/v1/workflows?limit=50&excludePinnedData=true"]


def test_webhook_failures_say_what_to_do(n8n):
    h = harness(n8n)
    with pytest.raises(Refused, match=r"not registered.*must be active"):
        h.action("run_workflow", {"path": "nope"})
    n8n.hooks[("GET", "get-only")] = lambda req, body: httpx.Response(200)
    with pytest.raises(Refused, match="Did you mean to make a GET request"):
        h.action("run_workflow", {"path": "get-only"})
    for code in (401, 403):
        n8n.answer = httpx.Response(code, json={"message": "Authorization is required!"})
        with pytest.raises(Refused, match="own sign in") as e:
            h.action("run_workflow", {})
        assert not isinstance(e.value, NeedsSignIn)


@pytest.mark.parametrize("answer, error", [
    (httpx.Response(429, headers={"retry-after": "9"}), RateLimited), (httpx.Response(500, json={"code": 0, "message": "Workflow Webhook Error"}), Refused),
    (httpx.Response(502), Refused), (httpx.Response(302, headers={"location": "/signin"}), Refused), (httpx.Response(400, json={"message": "bad body"}), Refused),
    (httpx.Response(422, text="plain " * 300), Refused)])
def test_each_webhook_failure_class(n8n, answer, error):
    n8n.answer = answer
    with pytest.raises(error) as e:
        harness(n8n).action("run_workflow", {})
    assert len(str(e.value)) < 520


@pytest.mark.parametrize("failure, run", [(httpx.ReadTimeout("slow"), Refused), (httpx.RemoteProtocolError("cut off"), Refused), (httpx.ConnectError("refused"), TryAgain)])
def test_a_workflow_that_may_have_run_is_not_started_again(n8n, failure, run):
    n8n.fail = failure
    with pytest.raises(run) as e:
        harness(n8n).action("run_workflow", {})
    assert run is TryAgain or "may have run" in str(e.value)
    with pytest.raises(TryAgain):  # a look up is safe to repeat
        harness(n8n).action("list_workflows", {})


def test_list_workflows_gives_state_and_webhook_paths(n8n):
    out = harness(n8n).action("list_workflows", {})
    assert out == {"more": False, "workflows": [
        {"id": "w1", "name": "New orders", "active": True, "webhooks": [{"path": "orders/new", "methods": ["POST"], "authentication": "none"}]},
        {"id": "w2", "name": "Report", "active": False, "webhooks": [{"path": "report", "methods": ["GET"], "authentication": "none"}]}]}
    assert n8n.queries[0] == {"limit": "50", "excludePinnedData": "true"}


def test_the_webhook_paths_follow_how_n8n_builds_them(n8n):
    n8n.workflows = [workflow("w1", "Odd", nodes=[
        hook("/leading"), hook(""), hook("with/:param"), hook("={{ $json.path }}"), hook("off", disabled=True), hook("api/v1/x"), hook("a b"), hook("nowid", web_id=None),
        hook("multi", method=["GET", "POST"]), hook("signed", auth="headerAuth"), {"id": "x", "name": "Set", "type": "n8n-nodes-base.set", "parameters": {"path": "not-a-webhook"}},
        {"id": "y", "name": "Bare", "type": "n8n-nodes-base.webhook", "webhookId": "wid-2", "parameters": {}}, "junk"])]
    got = harness(n8n).action("list_workflows", {})["workflows"][0]["webhooks"]
    assert got == [{"path": "leading", "methods": ["POST"], "authentication": "none"}, {"path": "wid-1", "methods": ["POST"], "authentication": "none"},
                   {"path": "multi", "methods": ["GET", "POST"], "authentication": "none"}, {"path": "signed", "methods": ["POST"], "authentication": "headerAuth"},
                   {"path": "wid-2", "methods": ["GET"], "authentication": "none"}]


def test_every_listed_path_can_be_run(n8n):
    h = harness(n8n)
    for w in h.action("list_workflows", {})["workflows"]:
        for hk in w["webhooks"]:
            n8n.hooks[("POST", hk["path"])] = lambda req, body: httpx.Response(200, text="ok")
            assert h.action("run_workflow", {"path": hk["path"]})["status"] == 200


def test_list_workflows_filters_pages_and_leaves_out_archived_ones(n8n):
    n8n.workflows = [workflow(f"w{i}", f"W{i}", on=i % 2 == 0, archived=i == 3) for i in range(7)]
    n8n.page_cap = 2
    h = harness(n8n)
    out = h.action("list_workflows", {"limit": 5})
    assert [w["id"] for w in out["workflows"]] == ["w0", "w1", "w2", "w4", "w5"] and out["more"] is True
    assert [q.get("cursor") for q in n8n.queries] == [None, "2", "4"]
    n8n.queries.clear()
    assert [w["id"] for w in h.action("list_workflows", {"active": True, "limit": 10})["workflows"]] == ["w0", "w2", "w4", "w6"]
    assert n8n.queries[0]["active"] == "true"
    assert h.action("list_workflows", {"active": False})["workflows"][0]["active"] is False and n8n.queries[-1]["active"] == "false"


def test_list_workflows_stops_after_a_few_pages(n8n):
    n8n.workflows = [workflow(f"w{i}", f"W{i}") for i in range(40)]
    n8n.page_cap = 2
    out = harness(n8n).action("list_workflows", {"limit": 250})
    assert len(n8n.queries) == 5 and len(out["workflows"]) == 10 and out["more"] is True


def test_recent_runs_gives_status_workflow_and_time(n8n):
    out = harness(n8n).action("recent_runs", {})
    assert out["runs"][0] == {"id": "812", "status": "error", "workflow_id": "w1", "workflow": "New orders", "started": "2026-12-01T09:00:00.000Z", "stopped": "2026-12-01T09:00:02.000Z", "mode": "webhook"}
    assert out["runs"][2]["workflow"] == "" and out["runs"][2]["started"] == ""  # w9 is not listed, and the run has not started
    assert n8n.exec_queries[0] == {"limit": "20"}


def test_recent_runs_can_show_only_failed_runs_or_one_workflow(n8n):
    h = harness(n8n)
    assert [r["id"] for r in h.action("recent_runs", {"status": "error"})["runs"]] == ["812"] and n8n.exec_queries[0]["status"] == "error"
    assert [r["id"] for r in h.action("recent_runs", {"workflow_id": "w2", "limit": 5})["runs"]] == ["811"] and n8n.exec_queries[-1]["workflowId"] == "w2"
    assert h.action("recent_runs", {"status": "crashed"}) == {"runs": []}


def test_set_workflow_active_turns_a_workflow_on_and_off(n8n):
    h = harness(n8n)
    on = h.action("set_workflow_active", {"workflow_id": "w2", "active": True})
    assert on == {"id": "w2", "name": "Report", "active": True, "changed": True, "message": "Report is on."} and n8n.published == [("w2", "publish")]
    off = h.action("set_workflow_active", {"workflow_id": "w2", "active": False})
    assert off["active"] is False and off["changed"] is True and n8n.published[-1] == ("w2", "unpublish")


def test_a_workflow_that_is_already_in_that_state_is_left_alone_so_a_repeat_changes_nothing(n8n):
    h = harness(n8n)
    out = h.action("set_workflow_active", {"workflow_id": "w1", "active": True})
    assert out["changed"] is False and out["message"] == "New orders was already on. Nothing changed." and n8n.published == []
    assert h.action("set_workflow_active", {"workflow_id": "w2", "active": False})["changed"] is False and n8n.published == []


def test_set_workflow_active_for_a_missing_workflow_is_refused(n8n):
    with pytest.raises(Refused, match="Not Found"):
        harness(n8n).action("set_workflow_active", {"workflow_id": "nope", "active": True})
    assert n8n.published == []


def test_the_test_button(n8n):
    h = harness(n8n)
    assert h.test().state == "ok"
    n8n.answer = httpx.Response(401, json={"message": "unauthorized"})
    assert h.test().state == "needs_auth"


@pytest.mark.parametrize("answer, error", [
    (httpx.Response(401, json={"message": "unauthorized"}), NeedsSignIn), (httpx.Response(403, json={"message": "Forbidden"}), Refused),
    (httpx.Response(429, headers={"retry-after": "7"}), RateLimited), (httpx.Response(429), RateLimited), (httpx.Response(503), TryAgain),
    (httpx.Response(404, json={"message": "Not Found"}), Refused), (httpx.Response(400, json={"message": "m" * 900}), Refused), (httpx.Response(400, text="plain"), Refused),
    (httpx.Response(302, headers={"location": "/signin"}), Refused), (httpx.Response(200, text="<html>"), Refused), (httpx.Response(200, json=[]), Refused)])
def test_each_api_failure_says_what_to_do(n8n, answer, error):
    n8n.answer = answer
    with pytest.raises(error) as e:
        harness(n8n).action("list_workflows", {})
    assert len(str(e.value)) < 420
    if error is Refused and answer.status_code in (302, 200):
        assert "server address" in str(e.value)


def test_a_rate_limit_keeps_the_wait_time(n8n):
    n8n.answer = httpx.Response(429, headers={"retry-after": "7"})
    with pytest.raises(RateLimited) as e:
        harness(n8n).action("recent_runs", {})
    assert e.value.after == 7


def test_odd_answers_never_leak_a_key_error(n8n):
    for body in ({"data": [{"name": "no id"}, None, "x"]}, {"data": "x"}, {}, {"data": [{"id": "1"}]}):
        n8n.answer = httpx.Response(200, json=body)
        out = harness(n8n).action("list_workflows", {})
        assert len(out["workflows"]) == (1 if body == {"data": [{"id": "1"}]} else 0)
        assert harness(n8n).action("recent_runs", {})["runs"] is not None


@pytest.mark.parametrize("action, bad", [
    ("run_workflow", {"data": "text"}), ("run_workflow", {"data": []}), ("run_workflow", {"method": "GET"}), ("run_workflow", {"extra": 1}), ("run_workflow", {"path": ""}),
    ("list_workflows", {"limit": 0}), ("list_workflows", {"limit": 251}), ("list_workflows", {"active": "yes"}), ("list_workflows", {"extra": 1}),
    ("recent_runs", {"status": "failed"}), ("recent_runs", {"limit": 101}), ("recent_runs", {"workflow_id": "a/b"}), ("recent_runs", {"workflow_id": "../x"}),
    ("set_workflow_active", {"workflow_id": "w1"}), ("set_workflow_active", {"active": True}), ("set_workflow_active", {"workflow_id": "w1/publish", "active": True}),
    ("set_workflow_active", {"workflow_id": "", "active": True}), ("set_workflow_active", {"workflow_id": "w1", "active": "on"})])
def test_bad_inputs_never_reach_n8n(n8n, action, bad):
    with pytest.raises(Exception, match="do not match"):
        harness(n8n).action(action, bad)
    assert n8n.calls == []


def test_a_workflow_id_is_checked_in_the_code_too(n8n):
    with pytest.raises(Refused, match="letters, digits"):
        ext.action_handlers["set_workflow_active"](harness(n8n)._ctx(), {"workflow_id": "w1/publish", "active": True})
    assert n8n.calls == []
