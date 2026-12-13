# Obsidian for Texzel

Holds the rules for a Texzel note in [Obsidian](https://obsidian.md): Texzel changes its own block and its own keys, and every other byte of the note stays as you left it.

This extension ships inside the Texzel server, so you do not install it from here.

## How a note is built

Texzel owns two parts of a note:

* the keys it writes in the frontmatter, such as `texzel_id`, `date` and `tags`
* the text between `<!-- texzel:start -->` and `<!-- texzel:end -->`

Text above and below the block is yours, and so are keys that you add yourself. Writing the same note twice changes nothing.

## Actions

| Action | What it does |
|---|---|
| `render_note` | Takes the note as it is, the keys and the new block, and gives back the whole note |
| `read_task_states` | Reads which tasks in the block are ticked. Ticks outside the block are ignored |

## Settings and permissions

None. The extension reads and writes no files and connects to nothing. The Texzel server reads the note, calls `render_note` and writes the answer. You choose the vault folder in Texzel's own settings.

## Limits

Do not edit inside the block, apart from ticking tasks. Texzel replaces that text when it writes the note again.

## Tests

Run `../../.venv/bin/texzel ext test` in this folder, after `tools/ci.sh` at the top of the repository has made `.venv`. No test calls a real server.
