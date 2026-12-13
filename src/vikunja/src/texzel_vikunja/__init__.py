"""Vikunja: confirmed tasks out to one project of the owner's own Vikunja server, and items finished there back as done.

It also adds, finds, completes and comments on tasks. It uses the REST API under `<server>/api/v1`.
Vikunja has no key for a repeated write, so each task and comment that this extension makes carries a hidden marker. A repeat looks for the marker first.
"""

import datetime as dt
import html
import re
import uuid

from texzel_ext import Health, Item, Items, NeedsSignIn, Option, RateLimited, Refused, TaskConnector, TryAgain

ZERO = "0001-01-01T00:00:00Z"  # how Vikunja writes and reads "no date"
TITLE_MAX = 1000  # MaxTaskTitleLength in the Vikunja source
FULL_EVERY = dt.timedelta(days=1)  # a deleted task shows only in a full list
DONE_WINDOW = dt.timedelta(days=30)  # a full list holds open tasks and the tasks finished in this time


class Gone(Refused):
    """Vikunja answered 404: the task is not there."""


def utc(text) -> dt.datetime | None:
    try:
        got = dt.datetime.fromisoformat(str(text))
        return got.astimezone(dt.timezone.utc) if got.tzinfo else got.replace(tzinfo=dt.timezone.utc)
    except (ValueError, OverflowError):  # the second one: year 1 with an offset
        return None


def stamp(when: dt.datetime) -> str:
    return when.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def moment(text) -> str:
    """A date that Vikunja gave, as ISO text. Empty for "no date"."""
    got = utc(text)
    return "" if got is None or got.year < 2 else stamp(got)  # year 1 is the zero date


def due_of(text) -> str:
    return moment(text)[:10]


def day(text: str) -> str:
    """A day that the owner gave. Only a checked date goes into a request or a filter."""
    try:
        return dt.date.fromisoformat(text).isoformat()
    except ValueError:
        raise Refused("Give the date as YYYY-MM-DD, like 2026-12-31.") from None


def marker(key: str) -> str:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"texzel:{key}").hex


def paragraphs(text: str, mark: str = "") -> str:
    """Vikunja keeps a description and a comment as HTML, so the owner's words are escaped. A line that is only an address becomes a link."""
    out = []
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        safe = html.escape(line.strip())
        out.append(f'<p><a href="{safe}">{safe}</a></p>' if re.fullmatch(r"https?://\S+", line.strip()) else f"<p>{safe}</p>")
    return "".join(out) + (f"<!--texzel:{mark}-->" if mark else "")


def item_of(t) -> Item:
    if not isinstance(t, dict) or not str(t.get("id") or "").isdigit():
        raise Refused("Vikunja gave an answer that this extension cannot read. Check the server address in the settings.")
    done = bool(t.get("done"))
    return Item(id=str(t["id"]), title=str(t.get("title") or "").strip(), due=due_of(t.get("due_date")), done=done,
                updated=moment(t.get("updated")), completed=moment(t.get("done_at")) if done else "")


class Vikunja(TaskConnector):
    def site(self, ctx) -> str:
        base = ctx.settings["url"].strip().rstrip("/")
        return base.removesuffix("/api/v1").rstrip("/")

    def call(self, ctx, method: str, path: str, *, params: dict | None = None, body: dict | None = None):
        """One request. Gives the JSON answer and the headers."""
        r = ctx.http.request(method, self.site(ctx) + "/api/v1" + path, params=params, json=body)
        code = r.status_code
        if code == 401:  # Vikunja also answers 401, not 403, for a token that lacks the permission for this call
            raise NeedsSignIn("Vikunja did not accept the API token. It may be wrong or expired, or it may lack a permission. Make a new token with the permissions in the README.")
        if code == 429:
            after = r.headers.get("retry-after", "")
            raise RateLimited(after=int(after) if after.isdigit() else 60)
        if code >= 500:
            raise TryAgain(f"Vikunja answered {code}.")
        try:
            data = r.json()
        except ValueError:
            data = None
        if 300 <= code < 400 or data is None:  # a redirect, or a page that is not JSON: not the Vikunja API
            raise Refused(f"The answer did not come from Vikunja ({code}). Check the server address in the settings.")
        said = str(data.get("message") or "")[:300] if isinstance(data, dict) else ""
        if code == 404 and said:
            raise Gone(said)
        if code >= 400:
            raise Refused(f"Vikunja refused this ({code}): {said}")
        return data, r.headers

    def pages(self, ctx, path: str, params: dict, *, want: int = 0, cap: int = 60) -> tuple[list[dict], bool]:
        """Follow the pages of a list, as the x-pagination-total-pages header says. Stops at `want` rows or at `cap` pages. The second value is true when `cap` cut the list."""
        rows, page = [], 1
        while True:
            data, headers = self.call(ctx, "GET", path, params={**params, "page": page})
            if not isinstance(data, list) or not all(isinstance(d, dict) for d in data):
                raise Refused("Vikunja gave an answer that this extension cannot read. Check the server address in the settings.")
            rows += data
            total = headers.get("x-pagination-total-pages", "")
            if want and len(rows) >= want:
                return rows[:want], False
            if not data or page >= (int(total) if total.isdigit() else 1):
                return rows, False
            if page >= cap:
                return rows, True
            page += 1

    def projects(self, ctx) -> list[dict]:
        rows, _ = self.pages(ctx, "/projects", {"per_page": 50}, cap=20)
        return [p for p in rows if isinstance(p.get("id"), int) and p["id"] > 0 and p.get("title")]  # a saved filter has an id below zero

    def default_project(self, ctx) -> str:
        try:
            me, _ = self.call(ctx, "GET", "/user")
            pid = (((me or {}).get("settings") or {}).get("default_project_id")) if isinstance(me, dict) else None
            if isinstance(pid, int) and pid > 0:
                return str(pid)
        except NeedsSignIn:
            pass  # a token without the permission to read the user: use the name Inbox
        rows = self.projects(ctx)
        found = next((p for p in rows if p["title"].strip().lower() == "inbox"), rows[0] if rows else None)
        if not found:
            raise Refused("Vikunja has no project that this token may use.")
        return str(found["id"])

    def project(self, ctx) -> str:
        if ctx.settings.get("project"):
            return str(ctx.settings["project"])
        today = stamp(dt.datetime.now(dt.timezone.utc))[:10]
        saved = ctx.state.get("default") or []
        if len(saved) == 2 and saved[1] == today:
            return str(saved[0])
        pid = self.default_project(ctx)
        ctx.state.set("default", [pid, today])
        return pid

    def project_named(self, ctx, name: str) -> str:
        same = [p for p in self.projects(ctx) if p["title"].strip().lower() == name.strip().lower()]
        if not same:
            raise Refused(f"Vikunja has no project named {name[:100]}.")
        if len(same) > 1:
            raise Refused(f"Several projects in Vikunja are named {name[:100]}. Use the Project setting instead.")
        return str(same[0]["id"])

    def label_ids(self, ctx, names: list[str]) -> list[int]:
        ids = []
        for name in names:
            rows, _ = self.pages(ctx, "/labels", {"s": name, "per_page": 50}, cap=5)
            hit = next((x for x in rows if str(x.get("title") or "").strip().lower() == name.strip().lower() and isinstance(x.get("id"), int)), None)
            if not hit:
                raise Refused(f"Vikunja has no label named {name[:100]}. Make the label in Vikunja first.")
            ids.append(hit["id"])
        return ids

    def marked_task(self, ctx, pid: str, mark: str) -> dict | None:
        rows, _ = self.pages(ctx, f"/projects/{pid}/tasks", {"s": mark, "per_page": 50}, cap=2)
        return next((t for t in rows if f"texzel:{mark}" in str(t.get("description") or "")), None)

    def make_task(self, ctx, pid: str, body: dict, mark: str) -> tuple[dict, bool]:
        """Adds the task, unless a task with this marker is already there. Gives the task and if it is new."""
        old = self.marked_task(ctx, pid, mark)
        if old:
            return old, False
        made, _ = self.call(ctx, "PUT", f"/projects/{pid}/tasks", body=body)
        item_of(made)
        return made, True

    # ----- the connector -----
    def create(self, ctx, task) -> Item:
        mark = marker(ctx.idempotency_key)
        body = {"title": task.title[:TITLE_MAX], "description": paragraphs(task.notes, mark)}
        if task.due:
            body["due_date"] = f"{day(task.due)}T12:00:00Z"  # midday, so the day holds in most time zones
        return item_of(self.make_task(ctx, self.project(ctx), body, mark)[0])

    def update(self, ctx, item_id: str, task) -> Item:
        # Vikunja's plain update replaces the whole task. The bulk update writes only the fields that it names, so nothing else is lost.
        if not item_id.isdigit():
            raise Refused("This item has no Vikunja id.")
        values = {"title": task.title[:TITLE_MAX], "done": task.done, "due_date": f"{day(task.due)}T12:00:00Z" if task.due else ZERO}
        try:
            data, _ = self.call(ctx, "POST", "/tasks/bulk", body={"task_ids": [int(item_id)], "fields": ["title", "done", "due_date"], "values": values})
        except Refused as e:
            if "bulk editing" in str(e):  # Vikunja answers 400 "Need at least one tasks to do bulk editing" for a task that is gone or that it may not change
                raise Gone("Vikunja has no task with this id that this token may change. It may have been deleted in Vikunja.") from None
            raise
        rows = data.get("tasks") if isinstance(data, dict) else data
        return item_of(rows[0] if isinstance(rows, list) and rows else None)

    def delete(self, ctx, item_id: str) -> None:
        try:
            self.call(ctx, "DELETE", f"/tasks/{int(item_id)}")
        except Gone:
            pass  # already gone is what we wanted

    def list_items(self, ctx) -> Items:
        pid = self.project(ctx)
        now = dt.datetime.now(dt.timezone.utc)
        saved = ctx.state.get("sync") or {}
        full_at = utc(saved.get("full_at"))
        full = saved.get("project") != pid or not saved.get("since") or full_at is None or now - full_at > FULL_EVERY
        # `updated` is Vikunja's own clock, so the next read starts from the newest `updated` that we saw. On SQLite, Vikunja 2.8.0 compares the text, and `>=` drops a task
        # that shares the second of the date. So the read starts one second before it.
        since = utc(saved.get("since"))
        flt = f"done = false || updated >= {stamp(now - DONE_WINDOW)}" if full or since is None else f"updated >= {stamp(since - dt.timedelta(seconds=1))}"
        rows, cut = self.pages(ctx, f"/projects/{pid}/tasks", {"filter": flt, "sort_by": ["updated", "id"], "order_by": ["asc", "asc"], "per_page": 50})
        items = [item_of(t) for t in rows]
        newest = max([i.updated for i in items] + [saved.get("since", "")])
        complete = full and not cut
        ctx.state.set("sync", {"project": pid, "since": newest or stamp(now), "full_at": stamp(now) if full else saved["full_at"]})
        return Items(items, complete=complete)


ext = Vikunja()


@ext.test
def check(ctx) -> Health:
    ext.call(ctx, "GET", "/token/test")  # needs no permission, so it proves only that the token is real
    try:
        ext.call(ctx, "GET", "/projects", params={"per_page": 1})
    except NeedsSignIn:
        return Health.misconfigured("Vikunja accepts the token, but the token lacks a permission. Make a new token with the permissions in the README.")
    return Health.ok("Vikunja answered.")


@ext.options("project")
def project_menu(ctx) -> list[Option]:
    return [Option(value=str(p["id"]), label=str(p["title"])[:100]) for p in ext.projects(ctx)]


def link(ctx, task_id) -> str:
    return f"{ext.site(ctx)}/tasks/{task_id}"


@ext.action("add_task")
def add_task(ctx, inputs: dict) -> dict:
    mark = marker(ctx.idempotency_key)
    pid = ext.project_named(ctx, inputs["project"]) if inputs.get("project") else ext.project(ctx)
    wanted = ext.label_ids(ctx, inputs.get("labels") or [])  # a missing label is refused before anything is made
    body = {"title": inputs["title"].strip(), "description": paragraphs(inputs.get("description", ""), mark)}
    if inputs.get("due"):
        body["due_date"] = f"{day(inputs['due'])}T12:00:00Z"
    if inputs.get("priority"):
        body["priority"] = inputs["priority"]
    task, created = ext.make_task(ctx, pid, body, mark)
    have = {x.get("id") for x in task.get("labels") or [] if isinstance(x, dict)}
    for label_id in wanted:  # also repairs a try that stopped before the labels
        if label_id not in have:
            ext.call(ctx, "PUT", f"/tasks/{task['id']}/labels", body={"label_id": label_id})
    return {"id": str(task["id"]), "created": created, "link": link(ctx, task["id"]),
            "message": f"Added the task {body['title'][:100]}." if created else "This task was already in Vikunja. Nothing was added."}


@ext.action("find_tasks")
def find_tasks(ctx, inputs: dict) -> dict:
    parts = []
    if inputs.get("done") is not None:
        parts.append(f"done = {'true' if inputs['done'] else 'false'}")
    if inputs.get("due_before"):
        parts.append(f"due_date < {day(inputs['due_before'])}T00:00:00Z")
    params = {"per_page": 50} | ({"filter": " && ".join(parts)} if parts else {}) | ({"s": inputs["text"]} if inputs.get("text") else {})
    path = f"/projects/{ext.project_named(ctx, inputs['project'])}/tasks" if inputs.get("project") else "/tasks"
    limit, tasks = inputs.get("limit", 20), []
    # A task with no due date may come back from a "due before" filter, so each row is checked here. Then the pages must go on, so a few are read.
    rows, _ = ext.pages(ctx, path, params, want=0 if inputs.get("due_before") else limit, cap=5)
    for t in rows:
        item = item_of(t)
        if inputs.get("due_before") and not item.due:
            continue
        tasks.append({"id": item.id, "title": item.title, "done": item.done, "due": item.due, "link": link(ctx, item.id),
                      "priority": t["priority"] if isinstance(t.get("priority"), int) else 0, "project_id": str(t.get("project_id") or ""),
                      "labels": [str(x["title"]) for x in t.get("labels") or [] if isinstance(x, dict) and x.get("title")]})
        if len(tasks) >= limit:
            break
    return {"tasks": tasks}


@ext.action("complete_task")
def complete_task(ctx, inputs: dict) -> dict:
    task, _ = ext.call(ctx, "GET", f"/tasks/{inputs['task_id']}")
    item = item_of(task)
    if item.done:
        return {"id": item.id, "completed": False, "message": "This task was already done. Nothing changed."}
    after = task.get("repeat_after")
    if (isinstance(after, int) and after > 0) or task.get("repeat_mode") == 1:  # the same test as isRepeating in the Vikunja source
        raise Refused("This task repeats. Finishing it moves it to its next date, so finish it in Vikunja.")
    ext.call(ctx, "POST", "/tasks/bulk", body={"task_ids": [int(item.id)], "fields": ["done"], "values": {"done": True}})
    return {"id": item.id, "completed": True, "message": f"Marked the task {item.title[:100]} as done."}


@ext.action("comment_task")
def comment_task(ctx, inputs: dict) -> dict:
    mark = marker(ctx.idempotency_key)
    rows, _ = ext.pages(ctx, f"/tasks/{inputs['task_id']}/comments", {"s": mark, "per_page": 50}, cap=2)
    old = next((c for c in rows if f"texzel:{mark}" in str(c.get("comment") or "")), None)
    if old:
        return {"id": str(old.get("id") or ""), "created": False, "message": "This comment was already on the task. Nothing was added."}
    made, _ = ext.call(ctx, "PUT", f"/tasks/{inputs['task_id']}/comments", body={"comment": paragraphs(inputs["comment"], mark)})
    if not isinstance(made, dict):
        raise Refused("Vikunja gave an answer that this extension cannot read. Check the server address in the settings.")
    return {"id": str(made.get("id") or ""), "created": True, "message": "Added the comment."}
