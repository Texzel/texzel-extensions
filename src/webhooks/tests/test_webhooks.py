"""The Webhooks extension: the signature, the event that is sent, and what each answer means."""

import base64
import hashlib
import hmac
import json
import sys
from pathlib import Path

import pytest

from texzel_ext.testing import Harness

ROOT = Path(__file__).resolve().parent.parent
URL = "https://hooks.example.com/texzel"
SECRET = "whsec_" + base64.b64encode(b"0123456789abcdef0123456789abcdef").decode()  # a test value
EV = {"id": "01JD0000000000000000000001", "type": "task.completed", "v": 1, "entity": "task:412", "occurred_at": "2026-11-28T09:00:00Z", "actor": "owner",
      "correlation_id": None, "payload": {"text": "Send Priya the budget report", "n": 3, "name": "பிரியா"}, "replay": False}


@pytest.fixture
def mod(monkeypatch):
    sys.path.insert(0, str(ROOT / "src"))
    import texzel_webhooks
    monkeypatch.setattr(texzel_webhooks.time, "time", lambda: 1_790_000_000.0)
    yield texzel_webhooks
    sys.path.remove(str(ROOT / "src"))
    sys.modules.pop("texzel_webhooks", None)


def harness(mod, secret):
    return Harness(mod.ext, root=ROOT, settings={"url": URL}, secrets={"secret": secret})


def standard_signature(msg_id: str, timestamp: str, body: bytes) -> str:
    """The signature as the Standard Webhooks specification says it, written on its own here."""
    mac = hmac.new(b"0123456789abcdef0123456789abcdef", msg_id.encode() + b"." + timestamp.encode() + b"." + body, hashlib.sha256)
    return "v1," + base64.b64encode(mac.digest()).decode()


def test_a_signed_message_is_accepted_and_a_changed_or_old_one_is_not(mod):
    body = mod.body_of(mod.envelope(EV))
    h = mod.headers_for(SECRET, EV["id"], 1_790_000_000, body)
    assert h["webhook-signature"] == standard_signature(EV["id"], "1790000000", body.encode())
    assert mod.verify(SECRET, h, body.encode(), 1_790_000_100)
    assert not mod.verify(SECRET, h, body.encode(), 1_790_000_000 + mod.TOLERANCE_S + 1)
    assert not mod.verify(SECRET, h, body.encode() + b" ", 1_790_000_000)
    assert not mod.verify(SECRET, {**h, "webhook-signature": "v1,AAAA"}, body.encode(), 1_790_000_000)
    assert not mod.verify(SECRET, {}, b"", 0)


def test_a_delivered_event_has_the_headers_and_the_signature(mod):
    h = harness(mod, SECRET)
    h.http.post(URL).respond(200)
    assert h.action("send", {"event": EV}) == {"status": 200}
    call = h.http.calls[0]
    sent = json.loads(call.content)
    assert (sent["id"], sent["type"], sent["payload"]) == (EV["id"], EV["type"], EV["payload"])
    assert call.headers["webhook-id"] == EV["id"] and call.headers["webhook-timestamp"] == "1790000000"
    assert call.headers["webhook-signature"] == standard_signature(EV["id"], "1790000000", call.content)
    assert call.headers["content-type"] == "application/json" and call.headers["user-agent"] == "texzel-webhooks/1"


def test_the_event_handlers_send_the_event_and_a_second_delivery_has_the_same_id(mod):
    h = harness(mod, SECRET)
    h.http.post(URL).respond(204)
    first, second = h.fire_twice("task.completed")
    assert first.ok and second.ok
    a, b = h.http.calls
    assert a.headers["webhook-id"] == b.headers["webhook-id"]  # the receiver dedupes by it
    assert a.headers["webhook-signature"] == b.headers["webhook-signature"]
    assert json.loads(a.content)["type"] == "task.completed"


def test_each_answer_becomes_the_error_the_bus_would_use(mod):
    expect = {300: mod.Refused, 302: mod.Refused, 400: mod.Refused, 404: mod.Refused, 422: mod.Refused, 401: mod.NeedsSignIn, 429: mod.RateLimited,
              500: mod.TryAgain, 503: mod.TryAgain, 409: mod.TryAgain}
    for status, exc in expect.items():
        h = harness(mod, SECRET)
        h.http.post(URL).respond(status, headers={"retry-after": "7"} if status == 429 else {})
        with pytest.raises(exc):
            h.action("send", {"event": EV})


def test_it_will_not_send_without_an_address_and_a_secret_and_never_to_another_host(mod):
    h = Harness(mod.ext, root=ROOT, settings={}, secrets={})
    with pytest.raises(mod.Refused):
        h.action("send", {"event": EV})
    from texzel_ext.testing import BlockedHost
    h = harness(mod, SECRET)
    with pytest.raises(BlockedHost):
        h._ctx().http.post("https://evil.example.net/x")
