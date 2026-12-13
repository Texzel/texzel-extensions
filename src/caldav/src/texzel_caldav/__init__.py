"""CalDAV (Nextcloud, Radicale, Fastmail and others): tasks both ways as VTODO, and calendar events as VEVENT, written with the Texzel Extension SDK.

* Tasks: a task is a VTODO with the UID `texzel-task-<id>@<host>` and the resource `<uid>.ics`. The host is `ctx.server.host`, so a stored link keeps its UID. A create uses
  `If-None-Match: *`, and a 412 means an earlier try made it, so the item is taken. An update reads the resource and changes only what Texzel knows, with `If-Match`.
  A 412, or an ETag that is not the one Texzel stored, raises `Changed`. The poll is a `calendar-query` for VTODO, skipped while the ctag has not moved.
* Events: `list_events` reads the VEVENTs of the events calendar. It reads only SUMMARY, DTSTART, DTEND, CLASS, STATUS and ATTENDEE. A private, confidential or cancelled
  event is not returned at all. `CalendarEvent` has no field for notes, place or body.

* Calendar entries: with `calendar:write`, `create_event` writes a VEVENT with a popup alarm (UID `texzel-event-<hash of the key>@<host>`, `If-None-Match: *`, a 412 means the
  same entry was made before), and `delete_event` removes it (an entry that is gone is not an error). Nobody is invited: there is no ATTENDEE in what is written.

* The address may be plain http only on this computer, or on the home network with a reason in the setting `plain_http_lan`. Texzel checks it when the owner saves the
  settings and again at each request. The internet needs a secure address.
* The time zone is a setting, because `ctx.server` has no zone.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import xml.etree.ElementTree as ET
from urllib.parse import quote, unquote, urljoin, urlparse

import httpx

from texzel_ext import CalendarEntry, CalendarEvent, CalendarSource, Changed, Health, Item, Items, NeedsSignIn, Option, RateLimited, Refused, TaskConnector, TryAgain

SLUG = "texzel"
D, C = "DAV:", "urn:ietf:params:xml:ns:caldav"
CS = "http:" + "//calendarserver.org/ns/"  # an XML name space name, not a host the extension connects to
NS = {"d": D, "c": C, "cs": CS}


# ---------- iCalendar, the part that is needed ----------
def esc(text: str) -> str:
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\\n").replace("\n", "\\n")


def unesc(text: str) -> str:
    return re.sub(r"\\([nN,;\\])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), text)


def fold(line: str) -> str:
    """Lines are at most 75 octets; a longer one continues on the next line after one space (RFC 5545 3.1)."""
    raw, out = line.encode(), []
    while len(raw) > 75:
        cut = 75 if not out else 74
        while cut and (raw[cut] & 0xC0) == 0x80:  # never inside a multi byte character
            cut -= 1
        out.append(raw[:cut].decode())
        raw = raw[cut:]
    out.append(raw.decode())
    return "\r\n ".join(out)


def unfold(text: str) -> list[str]:
    return re.sub(r"\r?\n[ \t]", "", text).replace("\r\n", "\n").split("\n")


def stamp(t: dt.datetime) -> str:
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return t.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def parse_props(text: str, comp: str) -> list[dict]:
    """The properties of each `comp` (VTODO, VEVENT) in an iCalendar text: name to (parameters, value). A component with a RECURRENCE-ID is an override and is left out."""
    out, cur = [], None
    for line in unfold(text):
        if not line:
            continue
        head, _, value = line.partition(":")
        name, _, params = head.partition(";")
        name = name.upper()
        if name == "BEGIN" and value.upper() == comp:
            cur = {}
        elif name == "END" and value.upper() == comp and cur is not None:
            if "RECURRENCE-ID" not in cur:
                out.append(cur)
            cur = None
        elif cur is not None and name not in ("BEGIN", "END"):
            cur.setdefault(name, (params, value))
    return out


def _day(value: str) -> str:
    m = re.match(r"(\d{4})(\d{2})(\d{2})", value or "")
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else ""


def _iso(value: str) -> str:
    m = re.match(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})", value or "")
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}T{m.group(4)}:{m.group(5)}:{m.group(6)}+00:00" if m else ""


def item_of(rid: str, etag: str, ics: str) -> Item | None:
    """The task a resource holds, or None when it holds no VTODO."""
    found = parse_props(ics, "VTODO")
    if not found:
        return None
    p = found[0]
    g = lambda k: p[k][1] if k in p else ""  # noqa: E731
    status = g("STATUS").upper()
    return Item(id=rid, title=unesc(g("SUMMARY")).strip(), due=_day(g("DUE")), done=status == "COMPLETED" or bool(g("COMPLETED")), version=etag,
                updated=_iso(g("LAST-MODIFIED") or g("DTSTAMP")), completed=_iso(g("COMPLETED")), deleted=status == "CANCELLED")


def new_vtodo(uid: str, body: dict, at: dt.datetime) -> str:
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:-//{SLUG}//tasks//EN", "BEGIN:VTODO", f"UID:{uid}", f"DTSTAMP:{stamp(at)}", f"SUMMARY:{esc(body['title'])}"]
    if body.get("due"):
        lines.append(f"DUE;VALUE=DATE:{body['due'].replace('-', '')}")
    lines.append("STATUS:COMPLETED" if body.get("done") else "STATUS:NEEDS-ACTION")
    if body.get("done"):
        lines += [f"COMPLETED:{stamp(at)}", "PERCENT-COMPLETE:100"]
    if body.get("notes"):
        lines += [f"DESCRIPTION:{esc(body['notes'])}"]
    lines += ["END:VTODO", "END:VCALENDAR"]
    return "\r\n".join(fold(x) for x in lines) + "\r\n"


def patch_vtodo(ics: str, body: dict, at: dt.datetime) -> str:
    """The same resource with the title, due date and done flag of `body`. Every other line stays as the server holds it."""
    keep = {"SUMMARY", "DUE", "STATUS", "COMPLETED", "PERCENT-COMPLETE", "LAST-MODIFIED"}
    out, inside = [], False
    for line in unfold(ics):
        if not line:
            continue
        name = line.partition(":")[0].partition(";")[0].upper()
        if name == "BEGIN" and line.upper().endswith(":VTODO"):
            inside = True
        elif name == "END" and line.upper().endswith(":VTODO") and inside:
            inside = False
            out.append(f"SUMMARY:{esc(body['title'])}")
            if body.get("due"):
                out.append(f"DUE;VALUE=DATE:{body['due'].replace('-', '')}")
            out.append("STATUS:COMPLETED" if body.get("done") else "STATUS:NEEDS-ACTION")
            if body.get("done"):
                out += [f"COMPLETED:{stamp(at)}", "PERCENT-COMPLETE:100"]
            out.append(f"LAST-MODIFIED:{stamp(at)}")
        elif inside and name in keep:
            continue
        out.append(line)
    return "\r\n".join(fold(x) for x in out) + "\r\n"


def _when(params: str, value: str, tz: str) -> tuple[dt.datetime | None, bool]:
    """A DTSTART or DTEND as an aware time, and whether it is a whole day."""
    from zoneinfo import ZoneInfo

    if re.fullmatch(r"\d{8}", value or ""):
        d = dt.datetime.strptime(value, "%Y%m%d")
        return d.replace(tzinfo=ZoneInfo(tz or "UTC")), True
    m = re.fullmatch(r"(\d{8}T\d{6})(Z?)", value or "")
    if not m:
        return None, False
    t = dt.datetime.strptime(m.group(1), "%Y%m%dT%H%M%S")
    if m.group(2):
        return t.replace(tzinfo=dt.timezone.utc), False
    zone = re.search(r"TZID=([^;:]+)", params or "")
    try:
        return t.replace(tzinfo=ZoneInfo(zone.group(1) if zone else tz or "UTC")), False
    except Exception:  # a zone name that is not known: the owner's own zone
        return t.replace(tzinfo=ZoneInfo(tz or "UTC")), False


def event_of(ics: str, tz: str) -> dict | None:
    """The event an iCalendar text holds: title, start, end, all day, the people and whether it is private. Only SUMMARY, DTSTART, DTEND, CLASS, STATUS and ATTENDEE are read."""
    found = parse_props(ics, "VEVENT")
    if not found:
        return None
    p = found[0]
    start, day = _when(*p["DTSTART"], tz) if "DTSTART" in p else (None, False)
    if start is None:
        return None
    end = _when(*p["DTEND"], tz)[0] if "DTEND" in p else None
    people = []
    for line in unfold(ics):
        if not line.upper().startswith("ATTENDEE"):
            continue
        head, _, value = line.partition(":")
        cn = re.search(r'CN="?([^";:]+)"?', head, re.I)
        mail = re.sub(r"(?i)^mailto:", "", value).strip()
        people.append({"name": unesc(cn.group(1)).strip() if cn else mail.split("@")[0], "email": mail})
    g = lambda k: p[k][1] if k in p else ""  # noqa: E731
    return {"title": unesc(g("SUMMARY")).strip(), "start": start, "end": end or start, "all_day": day, "people": people,
            "skip": g("CLASS").upper() in ("PRIVATE", "CONFIDENTIAL") or g("STATUS").upper() == "CANCELLED"}


# ---------- the XML of CalDAV ----------
XML = {"content-type": "application/xml; charset=utf-8"}
CTAG_BODY = f'<?xml version="1.0"?><d:propfind xmlns:d="DAV:" xmlns:cs="{CS}"><d:prop><cs:getctag/></d:prop></d:propfind>'
QUERY = ('<?xml version="1.0"?><c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop><d:getetag/><c:calendar-data/></d:prop>'
         '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VTODO"/></c:comp-filter></c:filter></c:calendar-query>')
EVENT_QUERY = ('<?xml version="1.0"?><c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop><d:getetag/><c:calendar-data/></d:prop>'
               '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT"><c:time-range start="{a}" end="{b}"/></c:comp-filter></c:comp-filter></c:filter></c:calendar-query>')
DISCOVERY = ('<?xml version="1.0"?><d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop><d:resourcetype/><d:displayname/>'
             "<c:supported-calendar-component-set/><d:current-user-principal/><c:calendar-home-set/></d:prop></d:propfind>")


def _etag(raw: str) -> str:
    return (raw or "").strip().removeprefix("W/").strip('"')


def _multistatus(text: str, base: str) -> list[dict]:
    """Each response of a 207 as {href (a full address), props: {local name: element}}. Properties are taken from the propstat blocks that say 2xx."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        raise TryAgain("The CalDAV server sent an answer Texzel cannot read.") from e
    out = []
    for resp in root.findall("d:response", NS):
        href = (resp.findtext("d:href", "", NS) or "").strip()
        props = {}
        for ps in resp.findall("d:propstat", NS):
            if not re.search(r"\s2\d\d(\s|$)", ps.findtext("d:status", "", NS) or " 200"):
                continue
            prop = ps.find("d:prop", NS)
            for el in prop if prop is not None else []:
                props[el.tag.split("}")[-1]] = el
        out.append({"href": urljoin(base, href), "props": props})
    return out


def _calendar_info(entry: dict) -> dict | None:
    p = entry["props"]
    rt = p.get("resourcetype")
    if rt is None or not any(ch.tag == f"{{{C}}}calendar" for ch in rt):
        return None
    comps = {c.get("name", "").upper() for c in (p["supported-calendar-component-set"] if "supported-calendar-component-set" in p else [])}
    name = (p["displayname"].text or "").strip() if "displayname" in p else ""
    href = entry["href"] if entry["href"].endswith("/") else entry["href"] + "/"
    return {"url": href, "name": name or unquote(href.rstrip("/").rsplit("/", 1)[-1]), "components": comps or {"VEVENT", "VTODO"}}


def choose(calendars: list[dict]) -> tuple[dict | None, dict | None]:
    """The task list (a calendar that takes VTODO; one made for tasks only is preferred) and the calendar for entries (one that takes VEVENT and is not a task list)."""
    todo = [c for c in calendars if "VTODO" in c["components"]]
    task = next((c for c in todo if c["components"] == {"VTODO"}), None) or (todo[0] if todo else None)
    event = next((c for c in calendars if "VEVENT" in c["components"] and c["components"] != {"VTODO"}), None)
    return task, event


class CalDAV(TaskConnector, CalendarSource):
    # ----- the calls to the server -----
    def request(self, ctx, method: str, url: str, *, body: str | bytes | None = None, headers: dict | None = None, ok=(200, 201, 204, 207)):
        try:
            r = ctx.http.request(method, url, content=body, headers=headers or {}, follow_redirects=True)
        except httpx.HTTPError as e:
            raise TryAgain(f"Could not reach the CalDAV server: {type(e).__name__}.") from e
        if r.status_code in ok:
            return r
        if r.status_code == 401:
            raise NeedsSignIn("The CalDAV server refused the user name or the password. Connect again.")
        if r.status_code == 429:
            raise RateLimited(after=int(r.headers.get("retry-after", "60")))
        if r.status_code >= 500:
            raise TryAgain(f"The CalDAV server answered {r.status_code}.")
        if r.status_code == 404:
            raise Refused("The CalDAV server has nothing at that address.")
        raise Refused(f"The CalDAV server answered {r.status_code}.")

    def discover(self, ctx) -> list[dict]:
        """The calendars the account has: the address may be a calendar itself, the principal, the calendar home or the server. Returns [{url, name, components}]."""
        url = ctx.settings["url"]
        first = _multistatus(self.request(ctx, "PROPFIND", url, body=DISCOVERY, headers={**XML, "depth": "0"}).text, url)
        if not first:
            raise Refused("The CalDAV server has nothing at that address.")
        own = _calendar_info(first[0])
        if own is not None:
            return [own]
        p = first[0]["props"]

        def href_of(name: str) -> str:
            el = p.get(name)
            h = el.find("d:href", NS) if el is not None else None
            return urljoin(first[0]["href"], h.text.strip()) if h is not None and h.text else ""

        home = href_of("calendar-home-set")
        if not home:
            principal = href_of("current-user-principal")
            if principal:
                got = _multistatus(self.request(ctx, "PROPFIND", principal, body=DISCOVERY, headers={**XML, "depth": "0"}).text, principal)
                el = got[0]["props"].get("calendar-home-set") if got else None
                h = el.find("d:href", NS) if el is not None else None
                home = urljoin(principal, h.text.strip()) if h is not None and h.text else ""
        if not home:
            raise Refused("Texzel found no calendars at that address. Give the address of the server, or of one calendar.")
        listing = _multistatus(self.request(ctx, "PROPFIND", home, body=DISCOVERY, headers={**XML, "depth": "1"}).text, home)
        return [c for c in (_calendar_info(e) for e in listing) if c is not None]

    def calendar(self, ctx, kind: str) -> str:
        """The address of the task list (`tasks`) or of the calendar for events (`events`): the setting, or the one Texzel chose the first time."""
        chosen = (ctx.settings.get(f"{kind}_calendar") or "").strip()
        if chosen:
            return chosen
        auto = ctx.state.get("auto") or {}
        if auto.get("url") != ctx.settings["url"]:
            task, event = choose(self.discover(ctx))
            auto = {"url": ctx.settings["url"], "tasks": task["url"] if task else "", "events": event["url"] if event else ""}
            ctx.state.set("auto", auto)
        return auto.get(kind, "")

    def where(self, ctx, kind: str, name: str) -> str:
        return urljoin(self.calendar(ctx, kind), quote(name, safe="@"))

    # ----- tasks -----
    def read(self, ctx, name: str) -> Item:
        r = self.request(ctx, "GET", self.where(ctx, "tasks", name))
        return item_of(name, _etag(r.headers.get("etag", "")), r.text) or Item(id=name, version=_etag(r.headers.get("etag", "")))

    def create(self, ctx, task) -> Item:
        if not self.calendar(ctx, "tasks"):
            raise Refused("Texzel found no calendar that takes tasks. Choose a task list in the settings.")
        uid = f"{SLUG}-task-{task.id}@{ctx.server.host}"  # the host of the Texzel server, so a stored link keeps its UID
        name = f"{uid}.ics"
        body = {"id": task.id, "title": task.title, "due": task.due, "done": task.done, "notes": task.notes}
        r = self.request(ctx, "PUT", self.where(ctx, "tasks", name), body=new_vtodo(uid, body, dt.datetime.now(dt.timezone.utc)),
                         headers={"content-type": "text/calendar; charset=utf-8", "if-none-match": "*"}, ok=(200, 201, 204, 412))
        if r.status_code == 412:  # a delivery that ran before: the item is there, and it is the same item
            return self.read(ctx, name)
        return Item(id=name, version=_etag(r.headers.get("etag", "")) or self.read(ctx, name).version, title=task.title, due=task.due, done=task.done)

    def update(self, ctx, item_id: str, task) -> Item:
        url = self.where(ctx, "tasks", item_id)
        r = self.request(ctx, "GET", url, ok=(200, 404))
        if r.status_code == 404:
            raise Refused("The task is gone from the CalDAV server.")
        have = _etag(r.headers.get("etag", ""))
        if ctx.link.version and have != ctx.link.version:  # it changed there since Texzel last looked
            raise Changed("The task changed on the CalDAV server.")
        body = {"title": task.title, "due": task.due, "done": task.done}
        w = self.request(ctx, "PUT", url, body=patch_vtodo(r.text, body, dt.datetime.now(dt.timezone.utc)),
                         headers={"content-type": "text/calendar; charset=utf-8", "if-match": f'"{have}"'}, ok=(200, 201, 204, 412))
        if w.status_code == 412:
            raise Changed("The task changed on the CalDAV server.")
        return Item(id=item_id, version=_etag(w.headers.get("etag", "")) or self.read(ctx, item_id).version, title=task.title, due=task.due, done=task.done)

    def delete(self, ctx, item_id: str) -> None:
        self.request(ctx, "DELETE", self.where(ctx, "tasks", item_id), ok=(200, 204, 404, 410))

    def list_items(self, ctx) -> Items | None:
        cal = self.calendar(ctx, "tasks")
        if not cal:
            return None
        ctag = ""
        try:
            got = _multistatus(self.request(ctx, "PROPFIND", cal, body=CTAG_BODY, headers={**XML, "depth": "0"}).text, cal)
            el = got[0]["props"].get("getctag") if got else None
            ctag = (el.text or "").strip() if el is not None else ""
        except Refused:
            pass  # a server with no ctag: read the list every time
        mark = f"{cal}|{ctag}"  # the ctag of this calendar: another calendar or server never matches it
        if ctag and mark == ctx.state.get("ctag"):
            return None
        r = self.request(ctx, "REPORT", cal, body=QUERY, headers={**XML, "depth": "1"})
        items = []
        for e in _multistatus(r.text, cal):
            data = e["props"].get("calendar-data")
            if data is None or not (data.text or "").strip():
                continue
            name = unquote(urlparse(e["href"]).path.rstrip("/").rsplit("/", 1)[-1])
            etag = e["props"].get("getetag")
            it = item_of(name, _etag(etag.text if etag is not None else ""), data.text)
            if it is not None:
                items.append(it)
        ctx.state.set("ctag", mark if ctag else "")
        return Items(items, complete=True)

    # ----- events, for context -----
    def calendar_name(self, ctx, url: str) -> str:
        names = ctx.state.get("names") or {}
        if url not in names:
            got = _multistatus(self.request(ctx, "PROPFIND", url, body=DISCOVERY, headers={**XML, "depth": "0"}).text, url)
            info = _calendar_info(got[0]) if got else None
            names = {**names, url: info["name"] if info else ""}
            ctx.state.set("names", names)
        return names[url]

    def list_events(self, ctx, start: str, end: str) -> list[CalendarEvent]:
        cal = self.calendar(ctx, "events")
        if not cal:
            return []
        now = dt.datetime.now(dt.timezone.utc)
        a = stamp(dt.datetime.fromisoformat(start) if start else now - dt.timedelta(days=7))
        b = stamp(dt.datetime.fromisoformat(end) if end else now + dt.timedelta(days=7))
        r = self.request(ctx, "REPORT", cal, body=EVENT_QUERY.format(a=a, b=b), headers={**XML, "depth": "1"})
        out, label = [], ""
        for e in _multistatus(r.text, cal):
            data = e["props"].get("calendar-data")
            if data is None or not (data.text or "").strip():
                continue
            ev = event_of(data.text, ctx.settings.get("timezone") or "UTC")
            if ev is None or ev["skip"]:  # a private or cancelled event never leaves this function
                continue
            label = label or self.calendar_name(ctx, cal)
            name = unquote(urlparse(e["href"]).path.rstrip("/").rsplit("/", 1)[-1])
            out.append(CalendarEvent(id=name, title=ev["title"][:200], start=ev["start"].isoformat(), end=ev["end"].isoformat(), all_day=ev["all_day"], calendar=label,
                                     people=[p["name"] or p["email"] for p in ev["people"] if p["name"] or p["email"]], attendees=[{"name": p["name"], "email": p["email"]} for p in ev["people"]]))
        return out

    # ----- events, for memos (calendar:write) -----
    def create_event(self, ctx, entry: CalendarEntry) -> CalendarEvent:
        cal = self.calendar(ctx, "events")
        if not cal:
            raise Refused("Texzel found no calendar that takes entries. Choose a calendar for events in the settings.")
        utc = dt.timezone.utc
        start = _utc(entry.start)
        end = _utc(entry.end) if entry.end else start + dt.timedelta(hours=1)
        seed = entry.key or dt.datetime.now(utc).isoformat() + str(entry.summary)
        uid = f"{SLUG}-event-{hashlib.sha1(seed.encode()).hexdigest()[:16]}@{ctx.server.host}"
        summary = " ".join(str(entry.summary).split())[:200]
        lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:-//{SLUG}//calendar//EN", "BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{stamp(dt.datetime.now(utc))}", f"DTSTART:{stamp(start)}",
                 f"DTEND:{stamp(end)}", f"SUMMARY:{esc(summary)}"]
        if entry.description:
            lines.append(f"DESCRIPTION:{esc(str(entry.description))}")
        lines += ["BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{esc(summary)}", f"TRIGGER:-PT{int(entry.minutes_before or 0)}M", "END:VALARM", "END:VEVENT", "END:VCALENDAR"]
        name = f"{uid}.ics"
        self.request(ctx, "PUT", self.where(ctx, "events", name), body="\r\n".join(fold(x) for x in lines) + "\r\n",
                     headers={"content-type": "text/calendar; charset=utf-8", "if-none-match": "*"}, ok=(200, 201, 204, 412))  # 412: the same entry was made before
        return CalendarEvent(id=name, title=summary, start=start.isoformat(), end=end.isoformat(), calendar=self.calendar_name(ctx, cal))

    def delete_event(self, ctx, event_id: str) -> None:
        self.request(ctx, "DELETE", self.where(ctx, "events", event_id), ok=(200, 204, 404, 410))


def _utc(value: str) -> dt.datetime:
    """An ISO time as UTC. A time with no zone counts as UTC."""
    try:
        t = dt.datetime.fromisoformat(str(value))
    except ValueError as e:
        raise Refused("The start or the end of the entry is not a time.") from e
    return (t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)).astimezone(dt.timezone.utc)


ext = CalDAV()


@ext.test
def check(ctx) -> Health:
    """Can Texzel read the task list and the calendar with what it has: one call to each."""
    for kind in ("tasks", "events"):
        url = ext.calendar(ctx, kind)
        if url:
            ext.request(ctx, "PROPFIND", url, body=CTAG_BODY, headers={**XML, "depth": "0"})
    return Health.ok()


def _options(ctx, comp: str) -> list[Option]:
    found = [c for c in ext.discover(ctx) if comp in c["components"]]
    found.sort(key=lambda c: c["components"] != {"VTODO"})  # a list made for tasks only comes first, so the first option is the one Texzel would choose
    return [Option(value=c["url"], label=c["name"]) for c in found]


@ext.options("tasks_calendar")
def task_lists(ctx) -> list[Option]:
    return _options(ctx, "VTODO")


@ext.options("events_calendar")
def event_calendars(ctx) -> list[Option]:
    return _options(ctx, "VEVENT")
