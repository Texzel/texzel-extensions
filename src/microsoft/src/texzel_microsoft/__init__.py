"""Microsoft: To Do tasks both ways and the Outlook calendar for context, through Microsoft Graph, written with the Texzel Extension SDK.

* Sign in: the device code flow, declared in the manifest (`auth.type: oauth2_device`). Texzel runs it, keeps and rotates the tokens, and the egress proxy adds the access token
  to each request to Graph, so this code never sees a token.
* To Do: create once (the task carries `linkedResources.externalId` equal to a key made from the Texzel task, and a create looks for that key first), PATCH with `If-Match`
  (a 412 raises `Changed`), delete, and `tasks/delta` with the saved link (a 410 starts again). `list_items` returns `complete=False`: a delta has only what changed.
* Calendar: `calendarView/delta` for the window Texzel gives, with `$select` of the subject, the time, the people and the type only. The body, the preview and the place are
  never asked for, and `CalendarEvent` has no field for them. An event marked private or confidential, and a cancelled one, is not returned at all.

Good to know:

1. The tenant is the setting `tenant` (default `common`), in the path of `device_url` and `token_url`.
2. Several calendars: the setting `calendar` holds the ids with a comma between them (the Connectors API sets it from `calendar_ids`). The options list offers one at a time.
3. No calendar cursor. `CalendarEvent` has no deleted flag, so a removed event can only be told by its absence from a full list. `list_events` therefore reads the whole window
   each time.
4. The time zone is a setting, because `ctx.server` has no zone.
"""

from __future__ import annotations

import datetime as dt
import uuid

import httpx

from texzel_ext import CalendarEvent, CalendarSource, Changed, Health, Item, Items, NeedsSignIn, Option, RateLimited, Refused, TaskConnector, TryAgain

GRAPH = "https://graph.microsoft.com/v1.0"
SELECT = "id,subject,start,end,isAllDay,isCancelled,attendees,organizer,sensitivity"  # no body, no bodyPreview, no location
SLUG = "texzel"
NAME = "Texzel"


# ---------- the mapping ----------
def _day(it: dict) -> str:
    return ((it.get("dueDateTime") or {}).get("dateTime") or "")[:10]


def item_of(it: dict) -> Item:
    return Item(id=it["id"], title=(it.get("title") or "").strip(), due=_day(it), done=it.get("status") == "completed", version=it.get("@odata.etag", ""),
                updated=it.get("lastModifiedDateTime") or "", completed=(it.get("completedDateTime") or {}).get("dateTime", "") and (it["completedDateTime"]["dateTime"][:19] + "Z"),
                deleted="@removed" in it)


def fields(zone: str, body: dict) -> dict:
    out = {"title": body["title"], "status": "completed" if body.get("done") else "notStarted",
           "dueDateTime": {"dateTime": f"{body['due']}T00:00:00.0000000", "timeZone": zone} if body.get("due") else None}
    if body.get("notes") is not None:
        out["body"] = {"content": body.get("notes", ""), "contentType": "text"}
    return out


def utc(x: dict) -> dt.datetime:
    text = (x.get("dateTime") or "")[:19]
    return dt.datetime.fromisoformat(text).replace(tzinfo=dt.timezone.utc)


def event_of(e: dict, calendar: str) -> CalendarEvent | None:
    """The event Graph describes, or None when it must not be kept: removed, cancelled, private or confidential."""
    if "@removed" in e or e.get("isCancelled") or e.get("sensitivity") in ("private", "confidential"):
        return None
    people = [a.get("emailAddress") or {} for a in e.get("attendees") or []]
    return CalendarEvent(id=e["id"], title=(e.get("subject") or "")[:200], start=utc(e["start"]).isoformat(), end=utc(e.get("end") or e["start"]).isoformat(), all_day=bool(e.get("isAllDay")),
                         calendar=calendar, people=[p.get("name") or p.get("address", "") for p in people if p.get("name") or p.get("address")],
                         attendees=[{"name": p.get("name", ""), "email": p.get("address", "")} for p in people])


def stamp(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Microsoft(TaskConnector, CalendarSource):
    # ----- the calls to Graph -----
    def call(self, ctx, method: str, url: str, *, ok: tuple = (), **kw) -> httpx.Response:
        """One Graph call. Texzel keeps the sign in fresh and the proxy adds the token. 401, 429, 5xx and 4xx become the SDK errors; `ok` lists statuses the caller handles."""
        try:
            r = ctx.http.request(method, url if url.startswith("https://") else f"{GRAPH}{url}", **kw)
        except httpx.HTTPError as e:
            raise TryAgain(f"Could not reach Microsoft: {type(e).__name__}.") from e
        if r.status_code < 400 or r.status_code in ok:
            return r
        if r.status_code == 401:
            raise NeedsSignIn("Microsoft did not accept your saved sign in. Connect Microsoft again.")
        if r.status_code == 429:
            raise RateLimited(after=int(r.headers.get("retry-after", "30")))
        if r.status_code >= 500:
            raise TryAgain(f"Microsoft answered {r.status_code}.")
        raise Refused(f"Microsoft answered {r.status_code}.")

    def zone(self, ctx) -> str:
        return ctx.settings.get("timezone") or "UTC"

    def list_id(self, ctx) -> str:
        if ctx.settings.get("list"):
            return ctx.settings["list"]
        if not ctx.state.get("default_list"):
            lists = self.call(ctx, "GET", "/me/todo/lists").json().get("value", [])
            default = next((x for x in lists if x.get("wellknownListName") == "defaultList"), lists[0] if lists else None)
            if default is None:
                raise Refused("Microsoft To Do has no list.")
            ctx.state.set("default_list", default["id"])
        return ctx.state.get("default_list")

    # ----- To Do -----
    def create(self, ctx, task) -> Item:
        key = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{SLUG}:{ctx.server.url}:task:{task.id}:create"))
        lst = self.list_id(ctx)
        recent = self.call(ctx, "GET", f"/me/todo/lists/{lst}/tasks", params={"$top": "50", "$orderby": "createdDateTime desc", "$expand": "linkedResources"}).json().get("value", [])
        for t in recent:  # a try that came before may have made it and lost the answer
            if any(r.get("externalId") == key for r in t.get("linkedResources") or []):
                return item_of(t)
        body = {"id": task.id, "title": task.title, "due": task.due, "done": task.done, "notes": task.notes}
        payload = {**fields(self.zone(ctx), body), "linkedResources": [{"webUrl": task.notes or "", "applicationName": NAME, "displayName": task.title, "externalId": key}]}
        r = self.call(ctx, "POST", f"/me/todo/lists/{lst}/tasks", json={k: v for k, v in payload.items() if v is not None})
        return item_of(r.json())

    def update(self, ctx, item_id: str, task) -> Item:
        payload = fields(self.zone(ctx), {"title": task.title, "due": task.due, "done": task.done, "notes": None})
        if task.done:
            payload["completedDateTime"] = {"dateTime": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.0000000"), "timeZone": "UTC"}
        version = ctx.link.version if ctx.link else ""
        r = self.call(ctx, "PATCH", f"/me/todo/lists/{self.list_id(ctx)}/tasks/{item_id}", json=payload, headers={"if-match": version} if version else {}, ok=(404, 412))
        if r.status_code == 412:
            raise Changed("The task changed in Microsoft To Do since Texzel last looked.")
        if r.status_code == 404:
            raise Refused("The task is gone from Microsoft To Do.")
        return item_of(r.json())

    def delete(self, ctx, item_id: str) -> None:
        self.call(ctx, "DELETE", f"/me/todo/lists/{self.list_id(ctx)}/tasks/{item_id}", ok=(404,))  # already gone is what we wanted

    def list_items(self, ctx) -> Items:
        lst = self.list_id(ctx)
        saved = ctx.state.get("delta") or {}
        url = saved.get("link", "") if saved.get("list") == lst else ""  # a new list starts a full read of it
        link, items, fresh = "", [], not url
        url = url or f"{GRAPH}/me/todo/lists/{lst}/tasks/delta"
        while url:
            r = self.call(ctx, "GET", url, ok=(410,))
            if r.status_code == 410:  # Microsoft forgot where we were: read everything again
                if fresh:
                    raise Refused("Microsoft answered 410.")
                ctx.state.delete("delta")
                return self.list_items(ctx)
            got = r.json()
            items += [item_of(t) for t in got.get("value", [])]
            link = got.get("@odata.deltaLink", link)
            url = got.get("@odata.nextLink", "")
        if link:
            ctx.state.set("delta", {"list": lst, "link": link})
        return Items(items, complete=False)

    # ----- the calendar, for context -----
    def calendars_of(self, ctx) -> list[tuple[str, str]]:
        """The ids and the names of the calendars to read: the ids in the setting (comma between them), or the main calendar."""
        cals = ctx.state.get("calendars")
        want = [w.strip() for w in (ctx.settings.get("calendar") or "").split(",") if w.strip()]
        if cals is None or (want and not set(want) <= {c["id"] for c in cals}):
            got = self.call(ctx, "GET", "/me/calendars").json().get("value", [])
            cals = [{"id": x["id"], "name": x.get("name", ""), "main": bool(x.get("isDefaultCalendar"))} for x in got]
            ctx.state.set("calendars", cals)
        mine = [c for c in cals if c["id"] in want] if want else [next((c for c in cals if c["main"]), cals[0] if cals else None)]
        mine = [c for c in mine if c is not None]
        if not mine:
            raise Refused("That calendar is not in your Microsoft account." if want else "Your Microsoft account has no calendar.")
        return [(c["id"], c["name"]) for c in mine]

    def list_events(self, ctx, start: str, end: str) -> list[CalendarEvent]:
        now = dt.datetime.now(dt.timezone.utc)
        a = stamp(dt.datetime.fromisoformat(start) if start else now - dt.timedelta(days=7))
        b = stamp(dt.datetime.fromisoformat(end) if end else now + dt.timedelta(days=7))
        out = []
        for cid, name in self.calendars_of(ctx):
            url = f"{GRAPH}/me/calendars/{cid}/calendarView/delta"
            params = {"startDateTime": a, "endDateTime": b, "$select": SELECT}
            while url:
                got = self.call(ctx, "GET", url, params=params, headers={"prefer": 'outlook.timezone="UTC"'}).json()
                params = None  # a next link carries its own query
                out += [ev for ev in (event_of(e, name) for e in got.get("value", [])) if ev is not None]
                url = got.get("@odata.nextLink", "")
        return out


ext = Microsoft()


@ext.test
def check(ctx) -> Health:
    me = ext.call(ctx, "GET", "/me").json()
    return Health.ok(me.get("mail") or me.get("userPrincipalName") or me.get("displayName", ""))  # the account that the sign in belongs to


@ext.options("list")
def lists(ctx) -> list[Option]:
    got = ext.call(ctx, "GET", "/me/todo/lists").json().get("value", [])
    got.sort(key=lambda x: x.get("wellknownListName") != "defaultList")  # the default list comes first, so the first option is the one Texzel would choose
    return [Option(value=x["id"], label=x.get("displayName", "")) for x in got]


@ext.options("calendar")
def calendars(ctx) -> list[Option]:
    got = ext.call(ctx, "GET", "/me/calendars").json().get("value", [])
    got.sort(key=lambda x: not x.get("isDefaultCalendar"))  # the main calendar first
    return [Option(value=x["id"], label=x.get("name", "")) for x in got]
