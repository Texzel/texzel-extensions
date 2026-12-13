#!/usr/bin/env python3
"""Tries one extension against a real server. It only reads: a request that could change something is stopped before it leaves.

    .venv/bin/python tools/try_live.py gitea https://git.example.com

It works for gitea, mattermost, n8n, nocodb, vikunja and wordpress. It asks for the key, and shows nothing of what you type.
It prints counts and states only, never a title, a message or the key.
"""

import base64
import getpass
import importlib
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
from texzel_ext.errors import ExtError, RateLimited

SRC = Path(__file__).resolve().parent.parent / "src"
HEADERS = {"gitea": ("Authorization", "token {}"), "mattermost": ("Authorization", "Bearer {}"), "n8n": ("X-N8N-API-KEY", "{}"),
           "nocodb": ("xc-token", "{}"), "vikunja": ("Authorization", "Bearer {}"), "wordpress": ("Authorization", "Basic {}")}
READS_WITH_POST = ("/posts/search", "/users/ids")  # Mattermost asks for these two with POST. They change nothing.


class State(dict):
    def set(self, key, value):
        self[key] = value


def only_read(request: httpx.Request) -> None:
    if request.method != "GET" and not (request.method == "POST" and request.url.path.endswith(READS_WITH_POST)):
        raise SystemExit(f"Stopped: {request.method} could change something.")


def steps(ext_id: str, mod, ctx):
    """Each step: what to print, and a function that gives a count or a state."""
    def menu(setting, options):
        def run():
            got = options(ctx)
            if got:
                ctx.settings[setting] = got[0].value
            return len(got)
        return run

    def count(action, key, inputs=None):
        return lambda: len(getattr(mod, action)(ctx, inputs or {})[key])

    if ext_id == "gitea":
        return [("repositories in the menu", menu("repo", mod.repo_menu)), ("list_repos", count("list_repos", "repos")),
                ("find_issues, open", count("find_issues", "issues")), ("find_issues, all", count("find_issues", "issues", {"state": "all"}))]
    if ext_id == "mattermost":
        return [("teams in the menu", menu("team", mod.teams)), ("channels in the menu", menu("channel", mod.channel_menu)),
                ("list_channels", count("list_channels", "channels")), ("find_messages", count("find_messages", "messages", {"words": "the"}))]
    if ext_id == "n8n":
        return [("list_workflows", count("list_workflows", "workflows")), ("list_workflows, on", count("list_workflows", "workflows", {"active": True})),
                ("recent_runs", count("recent_runs", "runs")), ("recent_runs, failed", count("recent_runs", "runs", {"status": "error"}))]
    if ext_id == "nocodb":
        return [("bases in the menu", menu("base", mod.base_menu)), ("tables in the menu", menu("table", mod.table_menu)), ("list_tables", count("list_tables", "tables")),
                ("describe_table, columns", count("describe_table", "columns")), ("find_rows", count("find_rows", "rows")), ("find_rows, by text", count("find_rows", "rows", {"text": "a"}))]
    if ext_id == "vikunja":
        return [("projects in the menu", menu("project", mod.project_menu)), ("find_tasks", count("find_tasks", "tasks")), ("find_tasks, open", count("find_tasks", "tasks", {"done": False})),
                ("task sync, items", lambda: len(mod.ext.list_items(ctx).items)), ("task sync, changes only", lambda: len(mod.ext.list_items(ctx).items))]

    def first_post():
        found = mod.find_posts(ctx, {"limit": 1})["posts"]
        return "no post to read" if not found else "ok" if mod.get_post(ctx, {"id": found[0]["id"]})["id"] == found[0]["id"] else "wrong post"
    return [("find_posts", count("find_posts", "posts")), ("find_posts, drafts", count("find_posts", "posts", {"status": "draft"})), ("get_post", first_post)]


def attempt(run):
    for _ in range(5):
        try:
            return run()
        except RateLimited as e:
            print(f"(the server asks for a pause of {e.after} seconds)", flush=True)
            time.sleep(e.after + 1)
    return run()


def main(args: list[str], **client) -> int:
    if len(args) != 2 or args[0] not in HEADERS or not args[1].startswith("https://"):
        print(__doc__, file=sys.stderr)
        return 2
    ext_id, url = args
    if ext_id == "wordpress":
        user = input("User name: ").strip()
        key = base64.b64encode(f"{user}:{getpass.getpass('Application password: ').strip()}".encode()).decode()
    else:
        key = getpass.getpass("Key: ").strip()
    if not key:
        print("No key was typed.", file=sys.stderr)
        return 2
    sys.path.insert(0, str(SRC / ext_id / "src"))
    mod = importlib.import_module(f"texzel_{ext_id}")
    name, form = HEADERS[ext_id]
    bad = 0
    with httpx.Client(headers={name: form.format(key)}, timeout=30, event_hooks={"request": [only_read]}, **client) as http:
        ctx = SimpleNamespace(http=http, settings={"url": url}, state=State(), idempotency_key="try")
        test = mod.test if ext_id in ("nocodb", "n8n") else mod.check
        for label, run in [("test", lambda: test(ctx).state), *steps(ext_id, mod, ctx)]:
            try:
                print(f"{label}: {attempt(run)}", flush=True)
            except ExtError as e:
                bad += 1
                print(f"{label}: FAILED, {type(e).__name__}: {e}", flush=True)
                if label == "test":
                    break
    print("Everything answered. Nothing was changed." if not bad else f"{bad} failed. Nothing was changed.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
