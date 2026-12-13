"""A stand-in for a CalDAV server (Radicale, Nextcloud) as an httpx MockTransport. No test touches a real server.

It keeps what a real account has: a principal, a calendar home, two calendars (a task list that takes VTODO and a calendar that takes VEVENT), and in each calendar the
resources with an ETag and a ctag that moves at every change. It answers PROPFIND, REPORT (`calendar-query`), GET, PUT with `If-None-Match` and `If-Match` (412 when they
fail), and DELETE, and it checks the Basic sign in. Tests change it from the side (`remote_*`) to play the owner using another app, and read `calls` to see what Texzel sent.
"""

from __future__ import annotations

import base64
import re
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

import httpx

import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
sys.path.insert(0, _SRC)
try:
    from texzel_caldav import parse_props  # the extension's reader of iCalendar text
finally:
    sys.path.remove(_SRC)
    sys.modules.pop("texzel_caldav", None)

ROOT = "/dav/"
PRINCIPAL = "/dav/principals/alice/"
HOME = "/dav/calendars/alice/"
TASKS = HOME + "tasks/"
PERSONAL = HOME + "personal/"


class FakeCalDav:
    def __init__(self, user: str = "alice", password: str = "app-password-1"):
        self.user, self.password = user, password
        self.cals = {TASKS: {"name": "Tasks", "comps": ["VTODO"], "items": {}, "ctag": 1}, PERSONAL: {"name": "Personal", "comps": ["VEVENT"], "items": {}, "ctag": 1}}
        self.n = 0
        self.revoked = False  # the app password was revoked: every call answers 401
        self.etags_on_put = True  # False: a server that does not send the ETag back on PUT
        self.discover = True  # False: the server has no principal (the address must be a calendar)
        self.calls: list[tuple[str, str, dict]] = []  # (method, path, the headers Texzel cared about)

    # ---- the owner, using another app ----
    def _etag(self) -> str:
        self.n += 1
        return f"e{self.n}"

    def _put(self, cal: str, name: str, data: str) -> str:
        c = self.cals[cal]
        c["items"][name] = {"etag": self._etag(), "data": data}
        c["ctag"] += 1
        return c["items"][name]["etag"]

    def remote_todo(self, summary: str, due: str = "", status: str = "NEEDS-ACTION", uid: str | None = None) -> str:
        uid = uid or f"remote-{self.n + 1}@example.test"
        lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Other//EN", "BEGIN:VTODO", f"UID:{uid}", "DTSTAMP:20261121T120000Z", f"SUMMARY:{summary}", f"STATUS:{status}",
                 "CATEGORIES:home", "PRIORITY:5"]
        if due:
            lines.insert(5, f"DUE;VALUE=DATE:{due.replace('-', '')}")
        if status == "COMPLETED":
            lines.append("COMPLETED:20261121T120000Z")
        lines += ["END:VTODO", "END:VCALENDAR"]
        name = f"{uid}.ics"
        self._put(TASKS, name, "\r\n".join(lines) + "\r\n")
        return name

    def remote_edit(self, name: str, summary: str | None = None, due: str | None = None, status: str | None = None) -> None:
        item = self.cals[TASKS]["items"][name]
        out = []
        for line in item["data"].splitlines():
            key = line.split(":", 1)[0].split(";", 1)[0]
            if key == "SUMMARY" and summary is not None:
                line = f"SUMMARY:{summary}"
            if key == "DUE" and due is not None:
                continue
            if key == "STATUS" and status is not None:
                line = f"STATUS:{status}"
            if key in ("COMPLETED", "PERCENT-COMPLETE") and status is not None and status != "COMPLETED":
                continue
            out.append(line)
            if key == "STATUS" and due:
                out.append(f"DUE;VALUE=DATE:{due.replace('-', '')}")
        if not any(x.startswith("CATEGORIES") for x in out):  # the other app's own properties
            out.insert(out.index("END:VTODO"), "CATEGORIES:home")
            out.insert(out.index("END:VTODO"), "PRIORITY:5")
        if status == "COMPLETED":
            out.insert(out.index("END:VTODO"), "COMPLETED:20261121T120000Z")
        if due and not any(x.startswith("DUE") for x in out):
            out.insert(out.index("END:VTODO"), f"DUE;VALUE=DATE:{due.replace('-', '')}")
        self._put(TASKS, name, "\r\n".join(out) + "\r\n")

    def remote_delete(self, name: str) -> None:
        del self.cals[TASKS]["items"][name]
        self.cals[TASKS]["ctag"] += 1

    def props(self, name: str) -> dict:
        """The VTODO of a resource as a dict of property name to value."""
        return {k: v[1] for k, v in parse_props(self.cals[TASKS]["items"][name]["data"], "VTODO")[0].items()}

    def names(self, cal: str = TASKS) -> list[str]:
        return sorted(self.cals[cal]["items"])

    def raw(self, name: str, cal: str = TASKS) -> str:
        return self.cals[cal]["items"][name]["data"]

    # ---- the transport ----
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def _ms(self, entries: list[str]) -> httpx.Response:
        body = '<?xml version="1.0" encoding="utf-8"?><d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" xmlns:cs="http://calendarserver.org/ns/">' + "".join(entries) + "</d:multistatus>"
        return httpx.Response(207, content=body.encode(), headers={"content-type": "application/xml; charset=utf-8"})

    @staticmethod
    def _resp(href: str, ok: str, missing: str = "") -> str:
        out = f"<d:response><d:href>{href}</d:href><d:propstat><d:prop>{ok}</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>"
        if missing:
            out += f"<d:propstat><d:prop>{missing}</d:prop><d:status>HTTP/1.1 404 Not Found</d:status></d:propstat>"
        return out + "</d:response>"

    def _calendar_props(self, href: str) -> str:
        c = self.cals[href]
        comps = "".join(f'<c:comp name="{x}"/>' for x in c["comps"])
        return (f"<d:resourcetype><d:collection/><c:calendar/></d:resourcetype><d:displayname>{escape(c['name'])}</d:displayname>"
                f"<c:supported-calendar-component-set>{comps}</c:supported-calendar-component-set><cs:getctag>ctag-{c['ctag']}</cs:getctag>")

    def _authorised(self, request: httpx.Request) -> bool:
        if self.revoked:
            return False
        got = request.headers.get("authorization", "")
        return got == "Basic " + base64.b64encode(f"{self.user}:{self.password}".encode()).decode()

    def handle(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        self.calls.append((method, path, {k: request.headers[k] for k in ("if-match", "if-none-match", "depth") if k in request.headers}))
        if not self._authorised(request):
            return httpx.Response(401, headers={"www-authenticate": 'Basic realm="dav"'})
        body = request.content.decode() if request.content else ""
        if method == "PROPFIND":
            return self._propfind(path, body, request.headers.get("depth", "0"))
        cal = next((c for c in self.cals if path.startswith(c)), None)
        if cal is None:
            return httpx.Response(404)
        if method == "REPORT":
            return self._report(cal, body)
        name = path[len(cal):]
        items = self.cals[cal]["items"]
        if method == "GET":
            if name not in items:
                return httpx.Response(404)
            return httpx.Response(200, content=items[name]["data"].encode(), headers={"etag": f'"{items[name]["etag"]}"', "content-type": "text/calendar"})
        if method == "PUT":
            if request.headers.get("if-none-match") == "*" and name in items:
                return httpx.Response(412)
            if "if-match" in request.headers and (name not in items or request.headers["if-match"].strip('"') != items[name]["etag"]):
                return httpx.Response(412)
            etag = self._put(cal, name, body)
            return httpx.Response(201, headers={"etag": f'"{etag}"'} if self.etags_on_put else {})
        if method == "DELETE":
            if name not in items:
                return httpx.Response(404)
            del items[name]
            self.cals[cal]["ctag"] += 1
            return httpx.Response(204)
        return httpx.Response(405)

    def _propfind(self, path: str, body: str, depth: str) -> httpx.Response:
        if path in self.cals:
            return self._ms([self._resp(path, self._calendar_props(path))])
        if path == HOME:
            entries = [self._resp(HOME, "<d:resourcetype><d:collection/></d:resourcetype>")]
            if depth == "1":
                entries += [self._resp(h, self._calendar_props(h)) for h in self.cals]
            return self._ms(entries)
        if path == PRINCIPAL:
            return self._ms([self._resp(PRINCIPAL, f"<d:resourcetype><d:principal/></d:resourcetype><c:calendar-home-set><d:href>{HOME}</d:href></c:calendar-home-set>")])
        if path in (ROOT, "/dav"):
            if not self.discover:
                return self._ms([self._resp(ROOT, "<d:resourcetype><d:collection/></d:resourcetype>")])
            return self._ms([self._resp(ROOT, f"<d:resourcetype><d:collection/></d:resourcetype><d:current-user-principal><d:href>{PRINCIPAL}</d:href></d:current-user-principal>")])
        return httpx.Response(404)

    def _report(self, cal: str, body: str) -> httpx.Response:
        root = ET.fromstring(body)
        if not root.tag.endswith("calendar-query"):
            return httpx.Response(400)
        want = "VTODO" if "VTODO" in body else "VEVENT"
        entries = []
        for name, it in sorted(self.cals[cal]["items"].items()):
            if f"BEGIN:{want}" in it["data"]:
                entries.append(self._resp(cal + name, f'<d:getetag>"{it["etag"]}"</d:getetag><c:calendar-data>{escape(it["data"])}</c:calendar-data>'))
        return self._ms(entries)


def unfolded(text: str) -> str:
    return re.sub(r"\r?\n[ \t]", "", text)
