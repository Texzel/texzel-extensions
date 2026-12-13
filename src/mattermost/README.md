# Mattermost for Texzel

Posts messages to your own [Mattermost](https://mattermost.com) server, finds messages, lists channels, and tells a channel when a recording is ready. It is written for Mattermost 10.11 (the ESR release), and was also tried on 12.2.

## Set up

[Build](../../README.md#build) and [install](../../README.md#install) the extension first.

1. In Mattermost, make an access token. See [Which token to use](#which-token-to-use).
2. In Texzel, enter the address of your Mattermost server and sign in with the token.
3. Choose the Team. Then choose a Default channel, and the channel for finished recordings if you want one.

## Settings

| Setting | Meaning |
|---|---|
| Server address | Your Mattermost server. It must use `https` on port 443. A path works too, for example `https://example.com/chat`. Required |
| Team | The team that holds your channels. Channel names and searches work inside this team. Required |
| Default channel | Where a message goes when the action names no channel. Without a choice here, each message must name a channel |
| Tell this channel about finished recordings | When a recording is processed, Texzel posts its title and summary here. Leave it empty and nothing is posted |
| Your user name | Only for a bot token. `send_to_me` then writes to this person. With a personal token, leave it empty |

## Actions

You can use these in workflows, and in chat after you switch on Use in Chat for the extension. In chat, an action that changes data asks you first each time.

| Action | Changes data | What it does |
|---|---|---|
| `send_message` | Yes | Posts a message in a channel, or as a reply in a thread |
| `send_to_me` | Yes | Sends a direct message to your own account |
| `find_messages` | No | Looks for words in the messages that your account can read |
| `list_channels` | No | Lists the public and private channels that your account is in, in your team |

A workflow step that posts in a channel:

```yaml
- id: tell
  action: mattermost/send_message
  with: {channel: town-square, text: "The budget report is ready."}
```

`channel` is the name in the address of the channel (the `town-square` of `/team/channels/town-square`) or its id. `thread` is the id of a post, and the message then answers in that thread. Markdown works in `text`.

## How it works

* **Alerts.** `@all`, `@channel` and `@here` are switched off in a message, so a workflow or an AI step cannot alert the whole channel. A name such as `@priya` still works.
* **Search.** A message must have all the words. Search operators such as `from:` are read as plain words.
* **Finished recordings.** Texzel posts the title and the summary in the channel that you chose. With no channel chosen, it posts nothing.
* **Repeats.** Each message holds a hidden key. If Texzel tries a step again, it finds the key in the last 100 messages of the channel and adds nothing twice.

## Which token to use

| | Personal access token | Bot token |
|---|---|---|
| Whose it is | Your own account | A bot account |
| Messages show | Your name | The name of the bot, with a BOT label |
| It can read | What you can read | Only the teams and channels that the bot was added to |
| Made in | Profile, Security, Personal Access Tokens. Your server must allow it for your role | Integrations, Bot Accounts. You need the right to manage bots |
| `send_to_me` | Writes to your own chat with yourself | Needs "Your user name", or it only writes to the chat of the bot |

Use a bot when other people read the messages and should see that a program wrote them. Use a personal token for a private setup that works as you. A token can do what its account can do, and Mattermost has no narrower token. Remove the token in Mattermost to cut off the extension.

## Permissions

It reads the list of your recordings (`recordings:read`), for the title and the summary of a finished recording. It connects to the server that you type, and nothing else.

## Limits

* The summary of a recording is searched in the recordings of the two days before the event. A recording that is older is posted with its title only.
* A message can have up to 16,383 characters.
* `list_channels` and the channel menus show public and private channels that your account is in. They leave out chats between people and archived channels.
* The extension does not make files, reactions or edits to a message.

## Tests

Run `../../.venv/bin/texzel ext test` in this folder, after `tools/ci.sh` at the top of the repository has made `.venv`.
