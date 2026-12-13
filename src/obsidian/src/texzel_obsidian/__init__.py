"""Obsidian: the rules for a Texzel note. The Texzel block and keys change, and every other byte of the note stays as the owner left it.

`render_note` merges the Texzel frontmatter keys and the Texzel block into the existing note text. `read_task_states` reads which task lines in the block are ticked.
This extension reads and writes no files. The Texzel server reads the note, calls `render_note`, and writes the answer.
"""

import re

from texzel_ext import Extension

START, END = "<!-- texzel:start -->", "<!-- texzel:end -->"
LINK_KEYS = ("texzel_class", "about", "linked")  # owned like the rest, but only present while they have a value
TASK_RE = re.compile(r"^\s*- \[([ xX])\] .*\^mt(\d+)\s*$", re.M)


def find_block(text: str) -> tuple[int, int, int]:
    """(start, end, length of the end marker) of the block Texzel owns in a note, or (-1, -1, 0)."""
    i, j = text.find(START), text.find(END)
    if i != -1 and j > i:
        return i, j, len(END)
    return -1, -1, 0


def hms(ms: int) -> str:
    s = max(0, int(ms)) // 1000
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def yaml_list(items) -> str:
    return "[" + ", ".join('"' + str(i).replace('"', "'") + '"' for i in items) + "]"


def task_line(t: dict) -> str:
    """The home line of a task in Obsidian Tasks format. `t` has id, text, owner, due, done, state_by, created and done_at (the dates as YYYY-MM-DD in the owner's zone)."""
    who = f" ({t['owner']})" if t.get("owner") else ""
    due = f" 📅 {t['due']}" if t.get("due") else ""
    dates = ""
    if t.get("state_by") != "migration":
        dates = f" ➕ {t['created']}"
        if t.get("done") and t.get("done_at"):
            dates += f" ✅ {t['done_at']}"
    return f"- [{'x' if t.get('done') else ' '}] {t['text']}{who}{due}{dates} ^mt{t['id']}"


def read_task_states(text: str) -> dict[int, bool]:
    """{task id: done} for the task lines inside the block of a note."""
    i, j, _ = find_block(text)
    if i == -1:
        return {}
    return {int(m.group(2)): m.group(1) != " " for m in TASK_RE.finditer(text[i:j])}


def merge_note(existing: str | None, owned: dict[str, str], block: str) -> str:
    """The note text after the owned keys and the block are put in. Only the owned keys and the block change."""
    if not existing:
        fm = "\n".join(f"{k}: {v}" for k, v in owned.items())
        return f"---\n{fm}\n---\n\n{block}\n"

    text = existing
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if m:
        out, seen = [], set()
        for line in m.group(1).split("\n"):
            key = line.split(":", 1)[0].strip()
            if key in owned and ":" in line and not line.startswith((" ", "\t")):
                out.append(f"{key}: {owned[key]}")
                seen.add(key)
            elif key in LINK_KEYS and ":" in line and not line.startswith((" ", "\t")):
                continue  # it had a value once and has none now
            else:
                out.append(line)
        out += [f"{k}: {v}" for k, v in owned.items() if k not in seen]
        text = "---\n" + "\n".join(out) + "\n---\n" + text[m.end():]
    else:
        text = "---\n" + "\n".join(f"{k}: {v}" for k, v in owned.items()) + "\n---\n\n" + text

    i, j, n = find_block(text)
    if i != -1 and j > i:
        return text[:i] + block + text[j + n:]
    return text.rstrip("\n") + "\n\n" + block + "\n"


ext = Extension()


@ext.action("render_note")
def render_note(ctx, inputs: dict) -> dict:
    return {"text": merge_note(inputs.get("existing"), inputs["frontmatter"], inputs["block"])}


@ext.action("read_task_states")
def task_states(ctx, inputs: dict) -> dict:
    return {"states": {str(k): v for k, v in read_task_states(inputs["text"]).items()}}
