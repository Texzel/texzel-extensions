# Microsoft for Texzel

Syncs your Texzel tasks with Microsoft To Do, and reads your Outlook calendar so that Texzel knows which meeting a recording belongs to. It uses Microsoft Graph, Microsoft's API for both.

This extension ships inside the Texzel server, so you do not install it from here.

## Set up

Texzel has no shared Microsoft app, so you register your own. It is free.

1. In Microsoft Entra, register an app as a public client that allows the device code flow.
2. Paste its application (client) ID in Texzel.
3. Start the sign in. Texzel shows a code, and you type it on a Microsoft page.
4. Choose the task list, the calendar and your time zone.

## Settings

| Setting | Meaning |
|---|---|
| Application (client) ID | The ID of your own app. Required |
| Tenant | `common` takes work, school and personal accounts. Use your tenant ID or domain when your app is limited to one tenant |
| To Do list | The list that gets your tasks. Your default list when you choose none |
| Calendar | The calendar whose events Texzel may read. Your main calendar when you choose none |
| Time zone | Used for due dates. Default `UTC` |

## What it does

Tasks go both ways. Before it writes, the extension checks that the task is still the version it last saw, so it does not overwrite a change made elsewhere.

From an event it asks Microsoft only for the title, the time, the people and the type. It never asks for the body or the place. Private, confidential and cancelled events are left out completely.

Texzel keeps and renews the tokens. The code of this extension never sees one.

## Permissions

Read and write tasks, read the calendar, sign in with a code, and connect to `login.microsoftonline.com` and `graph.microsoft.com`. At Microsoft it asks for `Tasks.ReadWrite`, `Calendars.Read`, `User.Read` and `offline_access`.

## Limits

* It cannot write to the calendar.
* The calendar menu offers one calendar at a time.
* Some organisations block the device code flow. Then you cannot sign in with that account.

## Tests

Run `../../.venv/bin/texzel ext test` in this folder, after `tools/ci.sh` at the top of the repository has made `.venv`. No test calls a real server.
