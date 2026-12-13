# Webhooks for Texzel

Posts Texzel events to one address of yours as JSON, signed the [Standard Webhooks](https://www.standardwebhooks.com/) way, so your receiver can check that a message really came from your server.

This extension ships inside the Texzel server, so you do not install it from here.

## Set up

Enter the address that gets the events, and a signing secret that starts with `whsec_`. Your receiver needs the same secret.

## What it sends

These events go out by themselves: `recording.processed`, `task.confirmed` and `task.completed`. The action `webhooks/send` posts an event that a workflow gives it.

Each request has three headers:

| Header | Meaning |
|---|---|
| `webhook-id` | The id of the event. It is the same on each try, so use it to skip repeats |
| `webhook-timestamp` | When it was sent, in seconds since 1970 |
| `webhook-signature` | `v1,` and the base64 HMAC-SHA256 of `id.timestamp.body` |

The key for the HMAC is the part of the secret after `whsec_`, decoded from base64. Refuse a message whose timestamp is more than five minutes old.

## What your answer means

| Answer | Texzel does |
|---|---|
| 2xx | Done |
| 400, 404, 422, or a redirect | Stops at once |
| 401, 403 | Pauses, and shows "Needs sign in" |
| 429 | Waits for `retry-after`, or 60 seconds |
| Anything else | Tries again later |

## Permissions

Read tasks and recordings, and connect to the address that you type.

## Limits

One address only. More addresses, each with its own events, and webhooks that come in are features of the Texzel server itself.

## Tests

Run `../../.venv/bin/texzel ext test` in this folder, after `tools/ci.sh` at the top of the repository has made `.venv`. No test calls a real server.
