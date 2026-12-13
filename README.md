# texzel-extensions: the official Texzel extensions

The source of the extensions that the Texzel project makes and maintains, for people who run a Texzel server or want real code to learn from.

Texzel is a self-hosted server that turns recordings into transcripts, tasks and notes. An extension connects it to another service. Each one can reach only the hosts that its manifest (`texzel-extension.yaml`) names and the owner approves.

## Extensions

| Extension | What it does |
|---|---|
| [CalDAV](src/caldav) | Syncs tasks and reads events from Nextcloud, Radicale, Fastmail and others |
| [Finlynq](src/finlynq) | Saves expenses and income to your own Finlynq server, and looks up balances and the budget |
| [Microsoft](src/microsoft) | Syncs tasks with Microsoft To Do and reads the Outlook calendar |
| [Notifications](src/notifications) | Sends notices to ntfy or Apprise |
| [Obsidian](src/obsidian) | Writes Texzel notes without touching your own text |
| [Todoist](src/todoist) | Syncs confirmed tasks with a Todoist project |
| [Webhooks](src/webhooks) | Posts signed events to an address of yours |

Each folder has its own README with the setup, the settings, the permissions and the limits.

All of them except Finlynq already ship inside the Texzel server, so you do not install those from here.

## Status

There are no signed releases yet. They start once the project's signing key is in place. Texzel servers cannot add extension repos by address yet either, so for now you build a package and install it yourself.

## Build and install one

You need Python 3.12 or 3.13, git, and a Texzel server that runs in Docker.

```sh
git clone https://github.com/Texzel/texzel-extensions
cd texzel-extensions
tools/ci.sh
cd src/finlynq
../../.venv/bin/texzel ext package --out ../../dist
../../.venv/bin/texzel ext install ../../dist/finlynq-0.1.0.tzx --server https://texzel.example.com
```

`tools/ci.sh` makes `.venv` with the [Texzel extension SDK](https://github.com/Texzel/texzel-ext) and runs every test. `texzel ext install` reads a full access token from `TEXZEL_TOKEN`. Nothing runs until you confirm the permissions in Settings, Extensions.

## Add or change an extension

An extension is a folder in `src/` whose name is its id, with a README of its own. Run `tools/ci.sh` before you open a pull request. It tests every extension, validates the manifests, and builds and verifies a signed test package of each.

Extensions here have a one-word id, which is kept for the project. To publish your own, start from [texzel-ext-repo-template](https://github.com/Texzel/texzel-ext-repo-template), which also documents the repo format and the tools in `tools/`.

## Licence

[Apache-2.0](LICENSE). Finlynq, Todoist, Microsoft To Do, Outlook, Obsidian and the other names belong to their owners. This project is not affiliated with them.
