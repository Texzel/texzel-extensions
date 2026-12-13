"""A stand-in for Microsoft sign in and Microsoft Graph (To Do and the Outlook calendar) as an httpx MockTransport. No test touches Microsoft.

* Sign in: the device code flow. It answers `authorization_pending` for `pending` polls, can say `slow_down`, `expired_token` or `authorization_declined`, and counts the polls
  and the seconds between them so a test can see that the interval was kept.
* Tokens: a refresh gives a new access token and a new refresh token (Microsoft rotates it), and the old one stops working. `revoke()` makes every refresh fail with `invalid_grant`.
* To Do: lists, tasks with an ETag, `linkedResources`, a delta link, `@removed`, a 412 on a stale `If-Match`, a 429 with `Retry-After`, and a switch that drops the reply
  after a create (the task is made and the caller sees a timeout).
* Calendar: `calendarView/delta`. Every event carries a `body` that holds `BODY_MARKER`. The fake records each request, so a test can check that no request asked for it and no
  request went to another host.
"""

from __future__ import annotations

import json
import re

import httpx

CLIENT_ID = "11111111-2222-3333-4444-555566667777"
BODY_MARKER = "SECRET-AGENDA-do-not-read"
LIST = "AAMk-list-tasks"
OTHER_LIST = "AAMk-list-work"
CAL = "AAMk-cal-main"
OTHER_CAL = "AAMk-cal-birthdays"


class FakeGraph:
    def __init__(self):
        self.pending = 0  # polls that still get authorization_pending
        self.device_mode = ""  # "", slow_down, expired, declined, blocked
        self.polls: list[float] = []
        self.refresh = "rt-0"
        self.n_refresh = 0
        self.access = ""
        self.revoked = False
        self.tasks: dict[str, dict] = {}
        self.v = 1
        self.n = 100
        self.limited = 0  # seconds of Retry-After for the next call, 0 for none
        self.drop_reply = False
        self.gone_delta = False
        self.events: dict[str, dict] = {}
        self.requests: list[httpx.Request] = []
        self.clock = 0.0

    # ----- the owner, using To Do on a phone -----
    def _bump(self, t: dict) -> None:
        self.v += 1
        t["v"] = self.v
        t["@odata.etag"] = f'W/"etag-{self.v}"'
        t["lastModifiedDateTime"] = "2026-11-21T12:00:00Z"

    def remote_add(self, title: str, due: str = "", status: str = "notStarted") -> str:
        self.n += 1
        t = {"id": f"task-{self.n}", "title": title, "status": status, "dueDateTime": {"dateTime": f"{due}T00:00:00.0000000", "timeZone": "Asia/Colombo"} if due else None,
             "linkedResources": [], "createdDateTime": f"2026-11-21T12:{self.n % 60:02d}:00Z", "removed": False}
        if status == "completed":
            t["completedDateTime"] = {"dateTime": "2026-11-21T12:00:00.0000000", "timeZone": "UTC"}
        self._bump(t)
        self.tasks[t["id"]] = t
        return t["id"]

    def remote_edit(self, tid: str, **kw) -> None:
        t = self.tasks[tid]
        if "due" in kw:
            d = kw.pop("due")
            t["dueDateTime"] = {"dateTime": f"{d}T00:00:00.0000000", "timeZone": "Asia/Colombo"} if d else None
        if kw.get("status") == "completed":
            t["completedDateTime"] = {"dateTime": "2026-11-21T12:30:00.0000000", "timeZone": "UTC"}
        t.update(kw)
        self._bump(t)

    def remote_delete(self, tid: str) -> None:
        self.tasks[tid]["removed"] = True
        self._bump(self.tasks[tid])

    def live(self) -> list[dict]:
        return [t for t in self.tasks.values() if not t["removed"]]

    def add_event(self, eid: str, subject: str, start: str, end: str, people: tuple = (), sensitivity: str = "normal", cal: str = CAL, cancelled: bool = False) -> None:
        self.events[eid] = {"id": eid, "subject": subject, "start": {"dateTime": start + ".0000000", "timeZone": "UTC"}, "end": {"dateTime": end + ".0000000", "timeZone": "UTC"},
                            "isAllDay": False, "isCancelled": cancelled, "sensitivity": sensitivity, "organizer": {"emailAddress": {"name": "Org", "address": "org@example.com"}},
                            "attendees": [{"emailAddress": {"name": n, "address": f"{n.lower().split()[0]}@example.com"}} for n in people], "body": {"content": BODY_MARKER},
                            "bodyPreview": BODY_MARKER, "location": {"displayName": BODY_MARKER}, "calendar": cal, "removed": False}

    def revoke(self) -> None:
        self.revoked = True
        self.access = ""

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    # ----- the service -----
    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        host = request.url.host
        path = request.url.path
        if host == "login.microsoftonline.com":
            return self._login(request, path)
        if host != "graph.microsoft.com":
            return httpx.Response(599, json={"error": "a host that Texzel may not call"})
        if not self.access or request.headers.get("authorization") != f"Bearer {self.access}":
            return httpx.Response(401, json={"error": {"code": "InvalidAuthenticationToken"}})
        if self.limited:
            wait, self.limited = self.limited, 0
            return httpx.Response(429, headers={"retry-after": str(wait)}, json={"error": {"code": "TooManyRequests"}})
        route = path.removeprefix("/v1.0")
        method = request.method
        if route == "/me":
            return httpx.Response(200, json={"displayName": "Alice", "mail": "alice@example.com", "userPrincipalName": "alice@example.com"})
        if route == "/me/todo/lists":
            return httpx.Response(200, json={"value": [{"id": OTHER_LIST, "displayName": "Work", "wellknownListName": "none"}, {"id": LIST, "displayName": "Tasks", "wellknownListName": "defaultList"}]})
        if route == "/me/calendars":
            return httpx.Response(200, json={"value": [{"id": CAL, "name": "Calendar", "isDefaultCalendar": True}, {"id": OTHER_CAL, "name": "Birthdays", "isDefaultCalendar": False}]})
        if re.fullmatch(r"/me/todo/lists/[^/]+/tasks/delta", route):
            return self._delta(request)
        m = re.fullmatch(r"/me/todo/lists/([^/]+)/tasks(?:/([^/]+))?", route)
        if m:
            return self._tasks(request, method, m.group(2))
        if re.fullmatch(r"/me/todo/lists/[^/]+/tasks/delta", route):
            return self._delta(request)
        m = re.fullmatch(r"/me/calendars/([^/]+)/calendarView/delta", route)
        if m:
            return self._calendar(request, m.group(1))
        return httpx.Response(404, json={"error": {"code": "NotFound", "url": url}})

    def _login(self, request: httpx.Request, path: str) -> httpx.Response:
        form = dict(httpx.QueryParams(request.content.decode()))
        if path.endswith("/devicecode"):
            if form.get("client_id") != CLIENT_ID:
                return httpx.Response(400, json={"error": "unauthorized_client", "error_description": "AADSTS700016: Application not found"})
            return httpx.Response(200, json={"device_code": "DEVICE-CODE-SECRET", "user_code": "ABCD1234", "verification_uri": "https://microsoft.com/devicelogin", "expires_in": 900, "interval": 5})
        if form.get("grant_type", "").endswith("device_code"):
            self.polls.append(self.clock)
            if self.device_mode == "blocked":
                return httpx.Response(400, json={"error": "invalid_grant", "error_description": "AADSTS50199: sign in with a code is blocked"})
            if self.device_mode == "expired":
                return httpx.Response(400, json={"error": "expired_token"})
            if self.device_mode == "declined":
                return httpx.Response(400, json={"error": "authorization_declined"})
            if self.device_mode == "slow_down":
                self.device_mode = ""
                return httpx.Response(400, json={"error": "slow_down"})
            if self.pending > 0:
                self.pending -= 1
                return httpx.Response(400, json={"error": "authorization_pending"})
            return self._tokens()
        if form.get("grant_type") == "refresh_token":
            if self.revoked or form.get("refresh_token") != self.refresh:
                return httpx.Response(400, json={"error": "invalid_grant", "error_description": "AADSTS70008: expired"})
            return self._tokens()
        return httpx.Response(400, json={"error": "unsupported_grant_type"})

    def _tokens(self) -> httpx.Response:
        self.n_refresh += 1
        self.refresh = f"rt-{self.n_refresh}"
        self.access = f"at-{self.n_refresh}"
        return httpx.Response(200, json={"access_token": self.access, "refresh_token": self.refresh, "expires_in": 3600, "token_type": "Bearer"})

    def _out(self, t: dict) -> dict:
        return {k: v for k, v in t.items() if k not in ("v", "removed")}

    def _tasks(self, request: httpx.Request, method: str, tid: str | None) -> httpx.Response:
        if method == "GET":
            rows = sorted(self.live(), key=lambda t: t["createdDateTime"], reverse=True)[:50]
            return httpx.Response(200, json={"value": [self._out(t) for t in rows]})
        if method == "POST":
            body = json.loads(request.content)
            iid = self.remote_add(body["title"], ((body.get("dueDateTime") or {}).get("dateTime") or "")[:10])
            self.tasks[iid]["linkedResources"] = body.get("linkedResources", [])
            self.tasks[iid]["body"] = body.get("body")
            if self.drop_reply:
                self.drop_reply = False
                raise httpx.ReadTimeout("the reply was lost", request=request)
            return httpx.Response(201, json=self._out(self.tasks[iid]))
        t = self.tasks.get(tid or "")
        if t is None or t["removed"]:
            return httpx.Response(404, json={"error": {"code": "ErrorItemNotFound"}})
        if method == "PATCH":
            want = request.headers.get("if-match")
            if want and want != t["@odata.etag"]:
                return httpx.Response(412, json={"error": {"code": "PreconditionFailed"}})
            body = json.loads(request.content)
            t["title"] = body.get("title", t["title"])
            t["dueDateTime"] = body.get("dueDateTime")
            if body.get("status"):
                t["status"] = body["status"]
                t["completedDateTime"] = body.get("completedDateTime") if body["status"] == "completed" else None
            self._bump(t)
            return httpx.Response(200, json=self._out(t))
        if method == "DELETE":
            self.remote_delete(t["id"])
            return httpx.Response(204)
        return httpx.Response(405)

    def _delta(self, request: httpx.Request) -> httpx.Response:
        if self.gone_delta and request.url.params.get("token"):
            self.gone_delta = False
            return httpx.Response(410, json={"error": {"code": "syncStateNotFound"}})
        floor = int(request.url.params.get("token", "0") or 0)
        rows = []
        for t in self.tasks.values():
            if t["v"] > floor and not (floor == 0 and t["removed"]):
                row = self._out(t)
                if t["removed"]:
                    row["@removed"] = {"reason": "deleted"}
                rows.append(row)
        link = f"https://graph.microsoft.com/v1.0{request.url.path.removeprefix('/v1.0')}?token={self.v}"
        return httpx.Response(200, json={"value": rows, "@odata.deltaLink": link})

    def _calendar(self, request: httpx.Request, cal: str) -> httpx.Response:
        floor = int(request.url.params.get("token", "0") or 0)
        wanted = {f.strip() for f in (request.url.params.get("$select") or "").split(",")}
        rows = []
        for e in self.events.values():
            if e["calendar"] != cal:
                continue
            row = {k: v for k, v in e.items() if k in wanted or k == "id"} if wanted != {""} else dict(e)  # a real server obeys $select
            if e["removed"]:
                row = {"id": e["id"], "@removed": {"reason": "deleted"}}
            rows.append(row)
        link = f"https://graph.microsoft.com/v1.0{request.url.path.removeprefix('/v1.0')}?token={self.v}"
        return httpx.Response(200, json={"value": rows, "@odata.deltaLink": link})
