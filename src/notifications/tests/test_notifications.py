"""The Notifications extension: what it posts to ntfy and Apprise, and what each answer means."""

import sys
from pathlib import Path

import pytest

from texzel_ext.testing import Harness

ROOT = Path(__file__).resolve().parent.parent
NTFY, APPRISE = "https://ntfy.example.com", "https://apprise.example.com/notify"
SETTINGS = {"ntfy_url": NTFY + "/", "ntfy_topic": "texzel-test", "apprise_url": APPRISE}


@pytest.fixture
def mod():
    sys.path.insert(0, str(ROOT / "src"))
    import texzel_notifications
    yield texzel_notifications
    sys.path.remove(str(ROOT / "src"))
    sys.modules.pop("texzel_notifications", None)


def test_the_title_and_the_message_are_cut_and_have_a_default(mod):
    assert mod.payload_of("Call ended", "Priya called", "Texzel") == {"title": "Call ended", "message": "Priya called"}
    assert mod.payload_of(None, "No title here", "Texzel") == {"title": "Texzel", "message": "No title here"}
    assert mod.payload_of("T" * 300, "M" * 3000) == {"title": "T" * 120, "message": "M" * 2000}


def test_the_action_posts_to_ntfy_and_apprise_in_the_harness(mod):
    h = Harness(mod.ext, root=ROOT, settings=SETTINGS)
    h.http.post(f"{NTFY}/texzel-test").respond(200)
    h.http.post(APPRISE).respond(200)
    assert h.action("send", {"title": "Call ended", "message": "Priya called"}) == {"sent": True, "via": ["ntfy", "apprise"]}
    ntfy, apprise = h.http.calls
    assert ntfy.content == b"Priya called" and ntfy.headers["title"] == "Call ended"
    assert apprise.json == {"title": "Call ended", "body": "Priya called"}


def test_with_no_channel_the_notice_makes_no_request(mod):
    h = Harness(mod.ext, root=ROOT, settings={})
    assert h.action("send", {"message": "Only in Activity"}) == {"sent": False, "via": ["activity"]}
    assert h.http.calls == []


def test_the_default_title_comes_from_the_settings(mod):
    h = Harness(mod.ext, root=ROOT, settings={**SETTINGS, "default_title": "Home"})
    h.http.post(f"{NTFY}/texzel-test").respond(200)
    h.http.post(APPRISE).respond(200)
    h.action("send", {"message": "hi"})
    assert h.http.calls[0].headers["title"] == "Home"


def test_each_failure_becomes_the_error_the_step_would_use(mod):
    for status, exc in ((429, mod.RateLimited), (401, mod.NeedsSignIn), (403, mod.NeedsSignIn), (500, mod.TryAgain), (400, mod.Refused), (404, mod.Refused)):
        h = Harness(mod.ext, root=ROOT, settings=SETTINGS)
        h.http.post(f"{NTFY}/texzel-test").respond(status, headers={"retry-after": "7"} if status == 429 else {})
        with pytest.raises(exc):
            h.action("send", {"message": "x"})
