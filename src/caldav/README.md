# CalDAV for Texzel

Syncs your Texzel tasks with a CalDAV task list, and reads your calendar events so that Texzel knows which meeting a recording belongs to. CalDAV is the open calendar standard that Nextcloud, Radicale, Fastmail and many others speak.

This extension ships inside the Texzel server, so you do not install it from here.

## Set up

1. In your calendar server, make an app password. Do not use your main password.
2. In Texzel, enter the server address, then sign in with your user name and the app password.
3. Choose the task list, the calendar for events and your time zone.

## Settings

| Setting | Meaning |
|---|---|
| Server address | Your CalDAV server, or one calendar on it. Required |
| Why plain http is safe here | Needed only for a server on your home network that has no `https`. It never opens a server on the internet |
| Task list | The calendar that takes tasks (`VTODO`). Texzel picks one when you choose none |
| Calendar for events | The calendar whose events Texzel may read (`VEVENT`). Texzel picks one when you choose none |
| Time zone | Used for events with no zone and for whole day events. Default `UTC` |

## What it does

Tasks go both ways. A task that you finish, rename or move in another app changes in Texzel too. Before it writes, the extension checks that the entry is still the version it last saw, so it does not overwrite a change made elsewhere.

From an event it reads the title, the time and the people. It never reads the notes or the place. Private, confidential and cancelled events are left out completely.

It can also add a calendar entry when a memo asks for one. Nobody gets an invitation.

## Permissions

Read and write tasks, read and write the calendar, and connect to the server that you type.

## Limits

Turning on the extension turns on task sync. There is no switch for events only.

## Tests

Run `../../.venv/bin/texzel ext test` in this folder, after `tools/ci.sh` at the top of the repository has made `.venv`. No test calls a real server.
