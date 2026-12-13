# Notifications for Texzel

Sends a notice from a Texzel workflow to [ntfy](https://ntfy.sh) or [Apprise](https://github.com/caronc/apprise-api). ntfy sends push messages to your phone. Apprise passes a message on to many other services.

This extension ships inside the Texzel server, so you do not install it from here.

## Set up

Fill in the ntfy address and topic, the Apprise address, or both. With neither, a notice only shows in Activity.

## Settings

| Setting | Meaning |
|---|---|
| ntfy address | For example `https://ntfy.example.com` |
| ntfy topic | The topic that your phone listens to |
| Apprise address | The address of your Apprise API server |
| Default title | Used when a notice has no title. Default `Texzel` |

## Action

```yaml
- id: tell_me
  action: notifications/send
  with: {title: Call ended, message: "Priya called about Friday"}
```

`message` is required. With `hold: true` nothing is sent and the notice only shows in Activity. The answer says which way it went, for example `{"sent": true, "via": ["ntfy"]}`.

Each notice that goes out also shows in Activity.

## Permissions

Put notices in Activity, and connect to the two addresses that you type.

## Limits

* A title is cut to 120 characters and a message to 2,000.
* When both are set, ntfy goes first. If Apprise then fails and the step runs again, ntfy gets the notice a second time.
* It has no sign in, so it cannot use an ntfy topic that needs a password or a token.

## Tests

Run `../../.venv/bin/texzel ext test` in this folder, after `tools/ci.sh` at the top of the repository has made `.venv`. No test calls a real server.
