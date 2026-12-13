# Vikunja for Texzel

Syncs your confirmed tasks with a project on your own [Vikunja](https://vikunja.io) server, and adds, finds, completes and comments on tasks. Vikunja is a self-hosted to-do app. This was built against Vikunja 2.8.0.

## Set up

[Build](../../README.md#build) and [install](../../README.md#install) the extension first.

1. In Vikunja, open Settings, then API Tokens, and make a token. Give it the [permissions below](#permissions) and no more. Vikunja shows the token once.
2. In Texzel, enter the address of your Vikunja server and sign in with the token.
3. Choose the Project that gets your tasks.

## Settings

| Setting | Meaning |
|---|---|
| Server address | Your Vikunja server. It must use `https`. A path in front is fine, for example `https://example.com/vikunja`. Required |
| Project | The project that gets your tasks. Without a choice, Texzel uses your default project in Vikunja, or the project called Inbox |

## Actions

You can use these in workflows, and in chat after you switch on Use in Chat for the extension. In chat, an action that changes data asks you first each time.

| Action | Changes data | What it does |
|---|---|---|
| `add_task` | Yes | Adds one task, with a title, project, description, due day, priority and labels (by name). Labels must already exist |
| `find_tasks` | No | Looks up tasks by words, project, done state or due day |
| `complete_task` | Yes | Marks one task done. A task that repeats is refused |
| `comment_task` | Yes | Adds a comment to a task. People who can see the task can read it |

Besides the actions, the extension is a task connector. It sends each task that you confirm in Texzel to the project, and it marks the task done in Texzel when you finish it in Vikunja.

A workflow step that adds a task:

```yaml
- id: add
  action: vikunja/add_task
  with: {title: Send Priya the budget report, due: "2026-12-01", priority: 3, labels: [Work]}
```

`find_tasks` gives each task's `id`. Give that id to `complete_task` or `comment_task`.

## How it works

* **Changes.** Texzel changes only the title, the done state and the due day of a task in Vikunja. The description, priority, labels and assignees stay as they are.
* **Timing.** It looks for changes every 2 minutes. Once a day it reads the whole project, and then it also notices tasks that you deleted in Vikunja.
* **Repeats.** Each task and comment that it makes holds a hidden marker. If Texzel tries a step again, it finds the marker and adds nothing twice.
* **Text and dates.** Your words are saved as plain text. A due day is saved at 12:00 UTC, so the day holds in most time zones.

## Permissions

Texzel permissions: it reads and writes Texzel tasks (`tasks:read`, `tasks:write`, which every task connector needs) and connects to the server that you type. Nothing else.

Permissions of the token in Vikunja. If one is missing, Texzel shows "Needs sign in", and the Test button tells you that a permission is missing.

| Group | Permissions | Used for |
|---|---|---|
| `projects` | `read_all` | The Project menu, and finding a project by name |
| `tasks` | `create`, `read_all`, `read_one`, `update_bulk`, `delete` | Adding, listing, reading, changing and deleting tasks. `delete` is only for a task that you dismiss in Texzel before it is done |
| `tasks_comments` | `create`, `read_all` | `comment_task` (it reads the comments first, to find its own marker) |
| `labels` | `read_all` | Finding a label by name in `add_task` |
| `tasks_labels` | `create` | Adding a label to a task in `add_task` |
| `other` | `user` | Optional. Reads your default project. Without it, the extension uses the project called Inbox |

If you only want the connector, give `projects`, `tasks` and `other` and leave out the rest. A token can also have an end date. Make a new one before it ends.

## Limits

* A task deleted in Vikunja is noticed by the daily full read, not at once.
* One read has at most 3,000 tasks. A project with more is read in parts.
* A task that repeats goes to its next date when you finish it. `complete_task` refuses such a task. The connector does not, so finishing a repeating task in Texzel moves it to its next date in Vikunja.
* Labels must exist already. `add_task` refuses an unknown label and makes nothing.
* Priority is 1 (low) to 5 (do now), as in the Vikunja app. Vikunja stores any whole number.

## Tests

Run `../../.venv/bin/texzel ext test` in this folder, after `tools/ci.sh` at the top of the repository has made `.venv`.
