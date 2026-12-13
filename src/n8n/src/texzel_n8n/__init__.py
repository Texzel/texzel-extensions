"""n8n: starts workflows through their production webhooks, lists workflows and recent runs, and turns a workflow on or off.

The public API is at `<server>/api/v1`. A production webhook is at `<server>/webhook/<path>`. Both use the one address that the owner typed.
The proxy adds the API key to every request to that address, so the key also goes to the webhook. The README says what that means.
"""

import json
import re
from urllib.parse import quote

import httpx
from texzel_ext import Extension, Health, NeedsSignIn, RateLimited, Refused, TryAgain

ext = Extension()

WEBHOOK_NODE = "n8n-nodes-base.webhook"
SEGMENT = r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*"  # a dot only between two letters or digits, so there is no `.` or `..` part
SAFE_PATH = re.compile(rf"{SEGMENT}(?:/{SEGMENT})*")
SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
ANSWER_LIMIT = 4000
MAX_PAGES = 5


class NoAnswer(TryAgain):
    """The request may have reached n8n, so the workflow may have run."""


def base_url(ctx) -> str:
    return ctx.settings["url"].strip().rstrip("/")


def webhook_path(text: str) -> str:
    """A path that can only name a webhook of this server. It never reaches another address or the API."""
    path = (text or "").strip()
    if not path:
        raise Refused("Name the webhook path, or set a default webhook path in the settings of the n8n extension.")
    if len(path) > 200 or not SAFE_PATH.fullmatch(path) or path.split("/")[0].lower() == "api":
        raise Refused("The webhook path may hold letters, digits, dash, underscore and dot, with / between parts. It may not start or end with a slash, have an empty part, a part with only dots, or start with api.")
    return path


def send(ctx, method: str, url: str, **kw) -> httpx.Response:
    try:
        return ctx.http.request(method, url, **kw)
    except httpx.TimeoutException:
        raise NoAnswer("n8n did not answer in time.") from None
    except httpx.ConnectError:
        raise TryAgain("n8n could not be reached. Check the server address in the settings, and that n8n is running.") from None
    except httpx.HTTPError:
        raise NoAnswer("The connection to n8n broke.") from None


def said(r: httpx.Response) -> str:
    try:
        got = r.json()
    except ValueError:
        return ""
    if not isinstance(got, dict):
        return ""
    return " ".join(str(got[k]) for k in ("message", "hint") if got.get(k))[:300]


def check(r: httpx.Response) -> None:
    """The errors that every call shares. 401 and 403 are left to the caller, because they mean different things for the API and for a webhook."""
    if r.status_code == 429:
        after = r.headers.get("retry-after", "")
        raise RateLimited(after=int(after) if after.isdigit() else 60)
    if r.status_code >= 500:
        raise TryAgain(f"n8n answered {r.status_code}.")
    if 300 <= r.status_code < 400:
        raise Refused("n8n answered with a redirect. Check the server address in the settings.")


def api(ctx, method: str, path: str, **kw) -> dict:
    r = send(ctx, method, f"{base_url(ctx)}/api/v1{path}", **kw)
    if r.status_code == 401:
        raise NeedsSignIn("n8n did not accept your API key. Make a new key in n8n and sign in again.")
    check(r)
    if r.status_code == 403:
        raise Refused(f"n8n says this API key may not do this. {said(r)}".strip())
    if r.status_code >= 400:
        raise Refused(f"n8n refused this ({r.status_code}): {said(r) or 'it gave no reason'}")
    try:
        got = r.json()
    except ValueError:
        got = None
    if not isinstance(got, dict):
        raise Refused("The answer did not come from the n8n API. Check the server address in the settings.")
    return got


def pages(ctx, path: str, params: dict):
    """The `data` rows of a list, page by page, with n8n's cursor. It stops after a few pages."""
    cursor = None
    for _ in range(MAX_PAGES):
        got = api(ctx, "GET", path, params=params | ({"cursor": cursor} if cursor else {}))
        yield got.get("data") if isinstance(got.get("data"), list) else [], got.get("nextCursor")
        cursor = got.get("nextCursor")
        if not cursor:
            return


def webhooks_of(wf: dict) -> list[dict]:
    """The production paths of the Webhook nodes that n8n lists, in the way that n8n builds them (getNodeWebhookPath in n8n's node-helpers.ts)."""
    out = []
    for node in wf.get("nodes") or []:
        if not isinstance(node, dict) or node.get("type") != WEBHOOK_NODE or node.get("disabled") or not node.get("webhookId"):
            continue
        params = node.get("parameters") or {}
        raw = params.get("path")
        path = (raw[1:] if isinstance(raw, str) and raw.startswith("/") else raw) or node["webhookId"]
        if not isinstance(path, str) or not SAFE_PATH.fullmatch(path) or path.split("/")[0].lower() == "api":
            continue  # an expression, a ':' part that the caller must fill in, or a path that run_workflow would refuse
        methods = params.get("httpMethod") or "GET"
        out.append({"path": path, "methods": [str(m) for m in (methods if isinstance(methods, list) else [methods])],
                    "authentication": str(params.get("authentication") or "none")})
    return out


@ext.test
def test(ctx) -> Health:
    api(ctx, "GET", "/workflows", params={"limit": 1})
    return Health.ok("n8n answered. The API key works.")


@ext.action("list_workflows")
def list_workflows(ctx, inputs: dict) -> dict:
    limit = inputs.get("limit", 50)
    params = {"limit": min(limit, 250), "excludePinnedData": "true"}
    if "active" in inputs:
        params["active"] = "true" if inputs["active"] else "false"
    rows, more = [], False
    for page, cursor in pages(ctx, "/workflows", params):
        rows += [w for w in page if isinstance(w, dict) and w.get("id") and not w.get("isArchived")]
        more = bool(cursor)
        if len(rows) >= limit:
            break
    more = more or len(rows) > limit
    # `active` is marked as old in n8n's API file. A workflow is on when it has an active version.
    return {"workflows": [{"id": str(w["id"]), "name": str(w.get("name") or ""), "active": bool(w.get("activeVersionId")), "webhooks": webhooks_of(w)} for w in rows[:limit]], "more": more}


def names_of(ctx, ids: set[str]) -> dict[str, str]:
    names: dict[str, str] = {}
    if ids:
        for page, _ in pages(ctx, "/workflows", {"limit": 250, "excludePinnedData": "true"}):
            names |= {str(w["id"]): str(w.get("name") or "") for w in page if isinstance(w, dict) and w.get("id")}
            if ids <= names.keys():
                break
    return names


@ext.action("recent_runs")
def recent_runs(ctx, inputs: dict) -> dict:
    limit = inputs.get("limit", 20)
    params = {"limit": limit}
    if inputs.get("status"):
        params["status"] = inputs["status"]
    if inputs.get("workflow_id"):
        params["workflowId"] = inputs["workflow_id"]
    got = api(ctx, "GET", "/executions", params=params).get("data")
    rows = [r for r in got if isinstance(r, dict) and r.get("id")][:limit] if isinstance(got, list) else []
    names = names_of(ctx, {str(r["workflowId"]) for r in rows if r.get("workflowId")})
    return {"runs": [{"id": str(r["id"]), "status": str(r.get("status") or ""), "workflow_id": str(r.get("workflowId") or ""), "workflow": names.get(str(r.get("workflowId")), ""),
                      "started": str(r.get("startedAt") or ""), "stopped": str(r.get("stoppedAt") or ""), "mode": str(r.get("mode") or "")} for r in rows]}


@ext.action("set_workflow_active")
def set_workflow_active(ctx, inputs: dict) -> dict:
    if not SAFE_ID.fullmatch(inputs["workflow_id"]):
        raise Refused("A workflow id has letters, digits, dash and underscore only.")
    wid = quote(inputs["workflow_id"], safe="")
    # Read first. Publishing a workflow that is already on would put its newest saved draft live.
    wf = api(ctx, "GET", f"/workflows/{wid}")
    name, on = str(wf.get("name") or ""), bool(wf.get("activeVersionId"))
    if on == inputs["active"]:
        return {"id": inputs["workflow_id"], "name": name, "active": on, "changed": False, "message": f"{name} was already {'on' if on else 'off'}. Nothing changed."}
    done = api(ctx, "POST", f"/workflows/{wid}/{'publish' if inputs['active'] else 'unpublish'}", json={})
    now = bool(done.get("activeVersionId"))
    return {"id": inputs["workflow_id"], "name": name, "active": now, "changed": True, "message": f"{name} is {'on' if now else 'off'}."}


@ext.action("run_workflow")
def run_workflow(ctx, inputs: dict) -> dict:
    path = webhook_path(inputs.get("path") or ctx.settings.get("webhook_path") or "")
    # n8n does not check this key. The workflow can, because the Webhook node shows the header (in lower case) in `headers`.
    headers = {"Idempotency-Key": ctx.idempotency_key} if ctx.idempotency_key else {}
    # Texzel repeats a TryAgain for days. A workflow that may have run must not start again by itself, so these stop.
    try:
        r = send(ctx, inputs.get("method", "POST"), f"{base_url(ctx)}/webhook/{path}", json=inputs.get("data", {}), headers=headers)
    except NoAnswer as e:
        raise Refused(f"{e} The workflow may have run. Look at its runs in n8n before you start it again.") from None
    if r.status_code >= 500:
        raise Refused(f"n8n answered {r.status_code}. The workflow may have run in part. Look at its runs in n8n before you start it again. {said(r)}".strip())
    check(r)
    if r.status_code in (401, 403):  # the Webhook node's own sign in. The API key does not open it.
        raise Refused(f"The webhook asks for its own sign in ({r.status_code}). This extension cannot give one. Set Authentication to None on the Webhook node. {said(r)}".strip())
    if r.status_code >= 400:
        raise Refused(f"n8n refused the webhook call ({r.status_code}): {said(r) or 'it gave no reason'}")
    text = r.text
    out = {"status": r.status_code, "answer": text[:ANSWER_LIMIT], "cut": len(text) > ANSWER_LIMIT}
    if not out["cut"]:
        try:
            whole = json.loads(text)
        except ValueError:
            whole = None
        if isinstance(whole, (dict, list)):
            out["data"] = whole
    return out
