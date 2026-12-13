"""Todoist: confirmed tasks out with the Sync API, and items finished in Todoist back as done."""

import json
import uuid

from texzel_ext import Health, Item, Items, NeedsSignIn, Option, RateLimited, Refused, TaskConnector, TryAgain

SYNC = "https://api.todoist.com/api/v1/sync"
GONE = (20, 22)  # Todoist error codes: the project or the item is not there any more


class Gone(Refused):
    """The item is already deleted in Todoist."""


def item_of(it: dict) -> Item:
    return Item(
        id=str(it["id"]),
        title=(it.get("content") or "").strip(),
        due=((it.get("due") or {}).get("date") or "")[:10],
        done=bool(it.get("checked")),
        updated=it.get("updated_at") or "",
        completed=it.get("completed_at") or "",
        deleted=bool(it.get("is_deleted")),
    )


class Todoist(TaskConnector):
    def sync_call(self, ctx, *, sync_token: str = "*", resources: tuple = (), commands: tuple = ()) -> dict:
        data = {"sync_token": sync_token, "resource_types": json.dumps(list(resources))}
        if commands:
            data["commands"] = json.dumps(list(commands))
        r = ctx.http.post(SYNC, data=data)
        if r.status_code in (401, 403):
            raise NeedsSignIn("Todoist did not accept your saved API token. Connect Todoist again.")
        if r.status_code == 429:
            raise RateLimited(after=int(r.headers.get("retry-after", "60")))
        if r.status_code >= 500:
            raise TryAgain(f"Todoist answered {r.status_code}.")
        if r.status_code >= 400:
            raise Refused(f"Todoist answered {r.status_code}.")
        out = r.json()
        for cmd in commands:
            state = (out.get("sync_status") or {}).get(cmd["uuid"], "ok")
            if state == "ok":
                continue
            if isinstance(state, dict) and state.get("error_code") in GONE:
                raise Gone("The item is not in Todoist any more.")
            raise Refused(f"Todoist refused the change: {state}")
        return out

    def project(self, ctx) -> str:
        if ctx.settings.get("project"):
            return ctx.settings["project"]
        if ctx.state.get("inbox"):
            return ctx.state.get("inbox")
        projects = self.sync_call(ctx, resources=("projects",))["projects"]
        inbox = str(next((p for p in projects if p.get("inbox_project")), projects[0] if projects else {"id": ""})["id"])
        if not inbox:
            raise Refused("Todoist has no project in this account.")
        ctx.state.set("inbox", inbox)
        return inbox

    def create(self, ctx, task) -> Item:
        temp = uuid.uuid4().hex
        args = {"content": task.title, "description": task.notes, "project_id": self.project(ctx)}
        if task.due:
            args["due"] = {"date": task.due}
        cmd = {"type": "item_add", "temp_id": temp, "uuid": str(uuid.uuid5(uuid.NAMESPACE_URL, ctx.idempotency_key)), "args": args}
        out = self.sync_call(ctx, commands=(cmd,))
        new = (out.get("temp_id_mapping") or {}).get(temp)
        if not new:
            raise Refused("Todoist did not say which item it made.")
        return Item(id=str(new), title=task.title, due=task.due, done=False)

    def update(self, ctx, item_id: str, task) -> Item:
        cmds = [{"type": "item_update", "uuid": str(uuid.uuid4()),
                 "args": {"id": item_id, "content": task.title, "due": {"date": task.due} if task.due else None}}]
        if task.done and not ctx.link.done:
            cmds.append({"type": "item_complete", "uuid": str(uuid.uuid4()), "args": {"id": item_id}})
        elif not task.done and ctx.link.done:
            cmds.append({"type": "item_uncomplete", "uuid": str(uuid.uuid4()), "args": {"id": item_id}})
        self.sync_call(ctx, commands=tuple(cmds))
        return Item(id=item_id, title=task.title, due=task.due, done=task.done)

    def delete(self, ctx, item_id: str) -> None:
        try:
            self.sync_call(ctx, commands=({"type": "item_delete", "uuid": str(uuid.uuid4()), "args": {"id": item_id}},))
        except Gone:
            pass  # already deleted is what we wanted

    def list_items(self, ctx) -> Items:
        got = self.sync_call(ctx, sync_token=ctx.state.get("sync_token", "*"), resources=("items",))
        ctx.state.set("sync_token", got.get("sync_token", ""))
        project = self.project(ctx)
        return Items([item_of(i) for i in got.get("items") or [] if str(i.get("project_id")) == project], complete=False)


ext = Todoist()


@ext.test
def check(ctx) -> Health:
    got = ext.sync_call(ctx, resources=("user",))
    return Health.ok((got.get("user") or {}).get("email", ""))  # the account that the token belongs to


@ext.options("project")
def projects(ctx) -> list[Option]:
    return [Option(value=str(p["id"]), label=p["name"]) for p in ext.sync_call(ctx, resources=("projects",))["projects"]]
