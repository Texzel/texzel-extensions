# Todoist for Texzel

Sends your confirmed Texzel tasks to a Todoist project, and marks them done in Texzel when you finish them in Todoist.

This extension ships inside the Texzel server, so you do not install it from here.

## Set up

1. In Todoist, open Settings, then Integrations, then Developer, and copy the API token.
2. Sign in with it in Texzel. The Test button shows the account that the token belongs to.
3. Choose the project.

## Settings

| Setting | Meaning |
|---|---|
| Project | The project that gets your tasks. Your Inbox when you choose none |

## What it does

Only tasks that you confirmed are sent. Title, notes and due date go to Todoist when the task is made. Later changes to the title, the due date and the done state follow.

In the other direction, Texzel reads the changes in that project only. When Texzel repeats a request, Todoist does not make a second item.

## Permissions

Read and write tasks, and connect to `api.todoist.com`.

## Limits

* Notes are sent once. A later change to the notes does not reach Todoist.
* A due date has no time of day.
* A Todoist API token gives access to the whole account. Todoist has no narrower one for this use.

## Tests

Run `../../.venv/bin/texzel ext test` in this folder, after `tools/ci.sh` at the top of the repository has made `.venv`. No test calls a real server.
