"""Notifications: the notice a workflow sends to the owner's own ntfy topic or Apprise server, made with the SDK.

What this extension does. `payload_of` builds the title and message (title cut to 120 characters, message to 2000, the default title when none is given). `requests_for`
makes the ntfy and Apprise requests, and the `send` action posts them and maps an error answer to the SDK errors (429 slowed down with the seconds that the service asked for,
401 and 403 needs sign in, 5xx tried again, other 4xx refused). Each call also makes one notice with `ctx.notice`, so the line in Activity comes from the extension and not
from a special case in the server. With `hold` true, nothing is sent and only the notice is made, which is what the owner sees when a `notification.before_send` hook
holds a notice back, or when no channel is set.

What stays in the server. The workflow step runs the `action.before_external` and `notification.before_send` checks before it asks for `send`, because a check may
stop or change a notice, and it writes its own event (`workflow.notified`, from the notice that `send` made).
"""

from texzel_ext import Extension, NeedsSignIn, RateLimited, Refused, TryAgain

ext = Extension()


def payload_of(title, message, default_title: str = "Texzel") -> dict:
    return {"title": str(title or default_title)[:120], "message": str(message or "")[:2000]}


def requests_for(payload: dict, ntfy_url: str = "", ntfy_topic: str = "", apprise_url: str = "") -> list[dict]:
    """The requests to make, in order: {via, url, kwargs}."""
    out = []
    if ntfy_url and ntfy_topic:
        out.append({"via": "ntfy", "url": f"{ntfy_url.rstrip('/')}/{ntfy_topic}", "kwargs": {"content": payload["message"].encode(), "headers": {"Title": payload["title"]}}})
    if apprise_url:
        out.append({"via": "apprise", "url": apprise_url, "kwargs": {"json": {"title": payload["title"], "body": payload["message"]}}})
    return out


def _failed(who: str, r):
    code = r.status_code
    if code == 429:
        try:
            after = int(float(r.headers.get("retry-after", 0)))
        except (TypeError, ValueError):
            after = 0
        return RateLimited(f"{who} answered 429.", after=after)
    if code in (401, 403):
        return NeedsSignIn(f"{who} answered {code}.")
    if code >= 500:
        return TryAgain(f"{who} answered {code}.")
    return Refused(f"{who} answered {code}.")


@ext.action("send")
def send(ctx, inputs: dict) -> dict:
    s = ctx.settings
    payload = payload_of(inputs.get("title"), inputs.get("message"), s.get("default_title") or "Texzel")
    via = []
    if not inputs.get("hold"):
        for req in requests_for(payload, s.get("ntfy_url", ""), s.get("ntfy_topic", ""), s.get("apprise_url", "")):
            r = ctx.http.post(req["url"], **req["kwargs"])
            if r.status_code >= 400:
                raise _failed("ntfy" if req["via"] == "ntfy" else "Apprise", r)
            via.append(req["via"])
    ctx.notice(payload["title"], payload["message"])
    return {"sent": bool(via), "via": via or ["activity"]}
