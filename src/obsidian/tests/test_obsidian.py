"""The Obsidian extension: the note that it makes, and the owner's text that it must not touch."""

import sys
from pathlib import Path

import pytest

from texzel_ext.testing import Harness

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def mod():
    sys.path.insert(0, str(ROOT / "src"))
    import texzel_obsidian
    yield texzel_obsidian
    sys.path.remove(str(ROOT / "src"))
    sys.modules.pop("texzel_obsidian", None)


OWNED = {"texzel_id": "r1", "date": "2026-11-28T09:00:00+05:30", "duration": "00:12:30", "tags": '["call"]', "speakers": '["Priya"]', "people": '["[[Priya]]"]'}
BLOCK = "<!-- texzel:start -->\n\n## Summary\n\nWe agreed the plan.\n\n<!-- texzel:end -->"
OWNER_TEXT = "# My own heading\n\nMy thoughts, with é and trailing spaces   \n\n- [ ] my own task\n"
NOTES = {
    "none": None,
    "empty": "",
    "with block and owner text": f"---\ntexzel_id: old\ndate: x\ncustom: keep me\ntexzel_class: instruction\nabout: \"[[Old]]\"\n---\n\nintro by me\n\n<!-- texzel:start -->\nold\n<!-- texzel:end -->\n\n{OWNER_TEXT}",
    "no frontmatter": f"{OWNER_TEXT}\n<!-- texzel:start -->\nold\n<!-- texzel:end -->\n",
    "frontmatter, no block": f"---\ncustom: 1\ntags: [\"old\"]\n---\n{OWNER_TEXT}",
    "only an owner's note": OWNER_TEXT,
    "indented key and crlf-free text": "---\ntexzel_id: a\nlist:\n  texzel_id: nested\n---\nbody\n",
}


def test_a_new_note_has_the_keys_and_the_block(mod):
    keys = "\n".join(f"{k}: {v}" for k, v in OWNED.items())
    for nothing in (None, ""):
        assert mod.merge_note(nothing, dict(OWNED), BLOCK) == f"---\n{keys}\n---\n\n{BLOCK}\n"


@pytest.mark.parametrize("name", NOTES)
def test_a_second_write_changes_nothing(mod, name):
    once = mod.merge_note(NOTES[name], dict(OWNED), BLOCK)
    assert mod.merge_note(once, dict(OWNED), BLOCK) == once and once.count("<!-- texzel:start -->") == 1


def test_the_owner_text_outside_the_block_and_the_keys_stays_byte_for_byte(mod):
    existing = NOTES["with block and owner text"]
    out = mod.merge_note(existing, dict(OWNED), BLOCK)
    assert OWNER_TEXT in out and "custom: keep me" in out and "intro by me" in out
    assert out.count("<!-- texzel:start -->") == 1 and "old\n" not in out.split("<!-- texzel:start -->")[1].split("<!-- texzel:end -->")[0]
    assert "texzel_class" not in out and "about:" not in out  # the link keys had no value now
    assert mod.merge_note(out, dict(OWNED), BLOCK) == out  # a second write changes nothing


def test_task_states_are_read_from_the_block_only(mod):
    text = f"x\n{BLOCK[:25]}\n- [x] a ^mt1\n- [ ] b ^mt2\n{BLOCK[25:]}\n- [x] outside ^mt3\n"
    assert mod.read_task_states(text) == {1: True, 2: False}
    assert mod.read_task_states("no block") == {}


def test_times_and_lists(mod):
    assert [mod.hms(ms) for ms in (0, 999, 61000, 3_725_000, -5)] == ["00:00:00", "00:00:00", "00:01:01", "01:02:05", "00:00:00"]
    assert mod.yaml_list(['a"b', "c"]) == """["a'b", "c"]"""


def test_the_actions_run_in_the_harness_and_match_their_schemas(mod):
    h = Harness(mod.ext, root=ROOT)
    out = h.action("render_note", {"existing": NOTES["no frontmatter"], "frontmatter": OWNED, "block": BLOCK})
    assert out["text"] == mod.merge_note(NOTES["no frontmatter"], OWNED, BLOCK)
    assert h.action("render_note", {"frontmatter": OWNED, "block": BLOCK})["text"].startswith("---\ntexzel_id: r1\n")
    assert h.action("read_task_states", {"text": "<!-- texzel:start -->\n- [x] a ^mt4\n<!-- texzel:end -->"}) == {"states": {"4": True}}
    assert h.http.calls == [] and h.api.calls == []  # it asks for nothing outside
