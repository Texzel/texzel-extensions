"""Webhooks: posts Texzel events to an address of the owner, signed the Standard Webhooks way.

The event handlers and the `send` action post one signed event to the address in the settings. 2xx is done. 400, 404, 422 and redirects are refused at once, 401 asks for a
new sign in, 429 slows down, and 5xx and the rest are tried again. The extension has one address. More subscribers, and incoming webhooks, are a part of the Texzel server.
"""

import base64
import hashlib
import hmac
import json
import time

from texzel_ext import Extension, NeedsSignIn, RateLimited, Refused, TryAgain

TOLERANCE_S = 300
DEAD_AT_ONCE = (400, 404, 422)


def _key(secret: str) -> bytes:
    return base64.b64decode(secret.removeprefix("whsec_"))


def sign(secret: str, msg_id: str, timestamp: int | str, body: bytes | str) -> str:
    raw = body if isinstance(body, bytes) else body.encode()
    mac = hmac.new(_key(secret), f"{msg_id}.{timestamp}.".encode() + raw, hashlib.sha256).digest()
    return "v1," + base64.b64encode(mac).decode()


def verify(secret: str, headers, body: bytes, now: float) -> bool:
    """Is this message signed with the secret, within the tolerance of the clock? `headers` is read case blind."""
    h = {k.lower(): v for k, v in headers.items()}
    msg_id, ts, given = h.get("webhook-id", ""), h.get("webhook-timestamp", ""), h.get("webhook-signature", "")
    if not (msg_id and ts.isdigit() and given):
        return False
    if abs(now - int(ts)) > TOLERANCE_S:
        return False
    want = sign(secret, msg_id, ts, body)
    return any(hmac.compare_digest(want, g) for g in given.split())


def envelope(ev: dict) -> dict:
    return {"id": ev["id"], "type": ev["type"], "v": ev.get("v", 1), "entity": ev["entity"], "occurred_at": ev["occurred_at"], "actor": ev["actor"],
            "correlation_id": ev.get("correlation_id"), "payload": ev.get("payload") or {}, "replay": bool(ev.get("replay"))}


def body_of(env: dict) -> str:
    return json.dumps(env, separators=(",", ":"), sort_keys=True, default=str)


def headers_for(secret: str, msg_id: str, ts: int, body: str) -> dict:
    return {"content-type": "application/json", "user-agent": "texzel-webhooks/1", "webhook-id": msg_id, "webhook-timestamp": str(ts),
            "webhook-signature": sign(secret, msg_id, ts, body)}


ext = Extension()


def post(ctx, ev: dict, ts: int) -> int:
    url, secret = ctx.settings.get("url", ""), ctx.secrets.get("secret", "")
    if not url or not secret:
        raise Refused("Set the address and the signing secret first.")
    body = body_of(envelope(ev))
    r = ctx.http.post(url, content=body.encode(), headers=headers_for(secret, ev["id"], ts, body), follow_redirects=False)
    code = r.status_code
    if 200 <= code < 300:
        return code
    if 300 <= code < 400:
        raise Refused(f"The address redirects ({code}). Redirects are not followed.")
    if code in (401, 403):
        raise NeedsSignIn(f"The address answered {code}.")
    if code == 429:
        raise RateLimited(after=int(float(r.headers.get("retry-after", "60") or 60)))
    if code in DEAD_AT_ONCE:
        raise Refused(f"The address answered {code}.")
    raise TryAgain(f"The address answered {code}.")


@ext.on("recording.processed", "task.confirmed", "task.completed")
def forward(ctx, event) -> None:
    post(ctx, event.to_dict(), int(time.time()))


@ext.action("send")
def send(ctx, inputs: dict) -> dict:
    return {"status": post(ctx, inputs["event"], int(time.time()))}
