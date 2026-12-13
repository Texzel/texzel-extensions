"""Mattermost: posts messages to the owner's own Mattermost server, finds messages, lists channels, and tells a channel about finished recordings.

It uses the REST API (`<server>/api/v4`). Mattermost keeps a `pending_post_id` for 30 seconds in memory and answers a repeat with the first post. That is too short for a
retry of Texzel, so each post also carries a `texzel_key` in its `props`, and the extension looks for that key in the recent posts of the channel before it posts.
"""

import re
import uuid
from datetime import datetime, timedelta, timezone

from texzel_ext import Extension, Health, NeedsSignIn, Option, RateLimited, Refused, TryAgain

ext = Extension()

ID = re.compile(r"^[a-z0-9]{26}$")
MASS = re.compile(r"(?<![^\W_@])@(all|channel|here)(?![^\W_])", re.IGNORECASE)  # an underscore is no word character here: Mattermost alerts on `_@all_`
CHECK_ADDRESS = "Check the server address in the settings."


def root(ctx) -> str:
    base = ctx.settings["url"].strip().rstrip("/")
    return base.removesuffix("/api/v4") + "/api/v4"


def call(ctx, method: str, path: str, *, json=None, params=None):
    r = ctx.http.request(method, root(ctx) + path, json=json, params=params)
    code = r.status_code
    if code == 401:
        raise NeedsSignIn("Mattermost did not accept your access token. Make a new token and sign in again.")
    if code == 429:
        after = r.headers.get("retry-after", "")
        raise RateLimited(after=int(after) if after.isdigit() else 60)
    if code >= 500:
        raise TryAgain(f"Mattermost answered {code}.")
    if 300 <= code < 400:
        raise Refused(f"The server sent us somewhere else. {CHECK_ADDRESS}")
    try:
        body = r.json()
    except ValueError:
        body = None
    if code >= 400:
        if not isinstance(body, dict) or not body.get("message"):
            raise Refused(f"Mattermost answered {code}, and the answer is not from Mattermost. {CHECK_ADDRESS}")
        raise Refused(f"Mattermost refused this: {str(body['message'])[:300]}")
    if not isinstance(body, (dict, list)):
        raise Refused(f"The answer did not come from Mattermost. {CHECK_ADDRESS}")
    return body


def rows(body, key: str = "") -> list:
    got = body.get(key) if key and isinstance(body, dict) else body
    return [x for x in got if isinstance(x, dict)] if isinstance(got, list) else []


def need(body, key: str) -> str:
    got = body.get(key) if isinstance(body, dict) else None
    if not got or not isinstance(got, str):
        raise Refused(f"Mattermost did not send the field {key}.")
    return got


def quiet(text: str) -> str:
    """A zero width space breaks @all, @channel and @here, so that a message cannot alert a whole channel."""
    return MASS.sub(lambda m: "@​" + m.group(1), text)


def team(ctx) -> str:
    if not ctx.settings.get("team"):
        raise Refused("Choose a team in the settings of the Mattermost extension.")
    return ctx.settings["team"]


def channel_record(ctx, value: str) -> dict:
    value = value.strip().lstrip("~")
    path = f"/channels/{value}" if ID.match(value) else f"/teams/{team(ctx)}/channels/name/{value}"
    return call(ctx, "GET", path)


def channel_id(ctx, value: str | None) -> str:
    value = value or ctx.settings.get("channel")
    if not value:
        raise Refused("Name a channel, or choose a default channel in the settings of the Mattermost extension.")
    return value if ID.match(value) else need(channel_record(ctx, value), "id")


def seen(ctx, channel: str, key: str) -> dict | None:
    """The post that an earlier try made, found by the key in its props. Without the right to read the channel, there is nothing to find."""
    try:
        got = call(ctx, "GET", f"/channels/{channel}/posts", params={"per_page": 100})
    except Refused:
        return None
    for post in (got.get("posts") or {}).values() if isinstance(got, dict) else []:
        if isinstance(post, dict) and not post.get("delete_at") and (post.get("props") or {}).get("texzel_key") == key:
            return post
    return None


def post(ctx, channel: str, text: str, thread: str = "") -> dict:
    key = str(uuid.uuid5(uuid.NAMESPACE_URL, f"texzel:{ctx.idempotency_key}"))
    earlier = seen(ctx, channel, key)
    if earlier:
        return {"id": need(earlier, "id"), "channel_id": channel, "saved": False, "message": "This message was already in the channel. Nothing was added."}
    body = {"channel_id": channel, "message": quiet(text), "pending_post_id": key.replace("-", "")[:26], "props": {"texzel_key": key}}
    if thread:  # Mattermost takes only the first post of a thread as root_id, and refuses the id of a reply
        if not ID.match(thread):
            raise Refused("The thread must be the id of a post: 26 small letters and digits.")
        first = call(ctx, "GET", f"/posts/{thread}")
        body["root_id"] = str(first.get("root_id") or thread) if isinstance(first, dict) else thread
    made = call(ctx, "POST", "/posts", json=body)
    return {"id": need(made, "id"), "channel_id": channel, "saved": True, "message": "Posted the message."}


@ext.test
def check(ctx) -> Health:
    me = call(ctx, "GET", "/users/me")
    return Health.ok(f"Signed in as {me.get('username', '')}.")


@ext.options("team")
def teams(ctx) -> list[Option]:
    return [Option(value=t["id"], label=t.get("display_name") or t.get("name") or t["id"]) for t in rows(call(ctx, "GET", "/users/me/teams")) if t.get("id")]


@ext.options("channel")
@ext.options("notify_channel")
def channel_menu(ctx) -> list[Option]:
    if not ctx.settings.get("team"):
        return []
    return [Option(value=c["id"], label=c.get("display_name") or c.get("name") or c["id"]) for c in joined(ctx) if c.get("id")]


def joined(ctx) -> list[dict]:
    """The public and private channels of the team that the account is in. Mattermost sends them all in one answer."""
    got = rows(call(ctx, "GET", f"/users/me/teams/{team(ctx)}/channels"))
    return sorted((c for c in got if c.get("type") in ("O", "P") and not c.get("delete_at")), key=lambda c: str(c.get("display_name") or c.get("name")).lower())


@ext.action("send_message")
def send_message(ctx, inputs: dict) -> dict:
    return post(ctx, channel_id(ctx, inputs.get("channel")), inputs["text"], inputs.get("thread", ""))


@ext.action("send_to_me")
def send_to_me(ctx, inputs: dict) -> dict:
    me = need(call(ctx, "GET", "/users/me"), "id")
    owner = ctx.settings.get("owner")
    other = need(call(ctx, "GET", f"/users/username/{owner}"), "id") if owner else me
    direct = call(ctx, "POST", "/channels/direct", json=[me] if other == me else [me, other])  # one id is the chat with yourself
    out = post(ctx, need(direct, "id"), inputs["text"])
    return out | {"message": "Sent the message to you." if out["saved"] else "This message was already there. Nothing was added."}


@ext.action("find_messages")
def find_messages(ctx, inputs: dict) -> dict:
    words = re.findall(r"[\w']+", inputs["words"])
    if not words:
        raise Refused("Give at least one word to search for.")
    terms, where = " ".join(words), team(ctx)
    if inputs.get("channel"):
        found = channel_record(ctx, inputs["channel"])
        terms += f" in:{need(found, 'name')}"  # a search names the channel by its name in the address
        where = found.get("team_id") or where
    limit, hits = inputs.get("limit", 20), []
    for page in range(5):
        got = call(ctx, "POST", f"/teams/{where}/posts/search", json={"terms": terms, "is_or_search": False, "page": page, "per_page": limit})
        posts = got.get("posts") if isinstance(got, dict) else None
        batch = [posts[i] for i in got.get("order") or [] if isinstance(posts, dict) and isinstance(posts.get(i), dict) and not posts[i].get("delete_at")]
        hits += batch
        if len(hits) >= limit or not batch:
            break
    hits = hits[:limit]
    names = {}
    if hits:
        try:
            names = {u["id"]: u.get("username", "") for u in rows(call(ctx, "POST", "/users/ids", json=sorted({str(h.get("user_id")) for h in hits}))) if u.get("id")}
        except Refused:
            pass  # the ids stay as they are
    return {"messages": [{"id": str(h.get("id") or ""), "channel_id": str(h.get("channel_id") or ""), "user": names.get(h.get("user_id")) or str(h.get("user_id") or ""),
                          "time": datetime.fromtimestamp((h.get("create_at") or 0) / 1000, tz=timezone.utc).isoformat(), "text": str(h.get("message") or "")[:1000],
                          **({"thread": str(h["root_id"])} if h.get("root_id") else {})} for h in hits]}


@ext.action("list_channels")
def list_channels(ctx, inputs: dict) -> dict:
    return {"channels": [{"id": c["id"], "name": str(c.get("name") or ""), "title": str(c.get("display_name") or ""), "type": "public" if c["type"] == "O" else "private",
                          "purpose": str(c.get("purpose") or "")} for c in joined(ctx) if c.get("id")][: inputs.get("limit", 100)]}


def summary_of(ctx, rid: str, when: str) -> str:
    """The summary of a recording, from the list of recordings of the last days. It is not in the event, and one recording is read only with the right to read transcripts."""
    params = {}
    try:
        params["start"] = (datetime.fromisoformat(when) - timedelta(days=2)).isoformat()
    except ValueError:
        pass
    r = ctx.api.get("/api/v1/recordings", params=params)
    if r.status_code >= 500 or r.status_code == 429:
        raise TryAgain(f"Texzel answered {r.status_code}.")
    try:
        got = r.json() if r.status_code == 200 else []
    except ValueError:
        got = []
    return next((str(x.get("summary") or "") for x in rows(got) if str(x.get("id")) == rid), "")


@ext.on("recording.processed")
def tell(ctx, event) -> None:
    channel = ctx.settings.get("notify_channel")
    if not channel:
        return
    title = str(event.payload.get("title") or "Untitled recording")
    summary = summary_of(ctx, event.entity.split(":", 1)[-1], event.occurred_at)
    post(ctx, channel, f"**{title}**\n\n{summary}".strip())
