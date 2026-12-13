# texzel-extensions: the official Texzel extensions

The source of the extensions that the Texzel project makes and maintains, for people who run a Texzel server or want real code to learn from.

Texzel is a self-hosted server that turns recordings into transcripts, tasks and notes. An extension connects it to another service. Each one can reach only the hosts that its manifest (`texzel-extension.yaml`) names and the owner approves.

## Extensions

| Extension | What it does |
|---|---|
| [CalDAV](src/caldav) | Syncs tasks and reads events from Nextcloud, Radicale, Fastmail and others |
| [Finlynq](src/finlynq) | Keeps the books on your own Finlynq server: entries, budgets, goals, subscriptions, loans and investments |
| [Microsoft](src/microsoft) | Syncs tasks with Microsoft To Do and reads the Outlook calendar |
| [Notifications](src/notifications) | Sends notices to ntfy or Apprise |
| [Obsidian](src/obsidian) | Writes Texzel notes without touching your own text |
| [Todoist](src/todoist) | Syncs confirmed tasks with a Todoist project |
| [Webhooks](src/webhooks) | Posts signed events to an address of yours |

Each folder has its own README with the setup, the settings, the permissions and the limits.

All of them except Finlynq already ship inside the Texzel server, so you do not install those from here.

## Build

You need Python 3.12 or 3.13 and git.

1. Get the source and run the checks. This also makes `.venv` with the [Texzel extension SDK](https://github.com/Texzel/texzel-ext).

   ```sh
   git clone https://github.com/Texzel/texzel-extensions
   cd texzel-extensions
   tools/ci.sh
   ```

2. Build the package of one extension, here Finlynq.

   ```sh
   .venv/bin/texzel ext package --path src/finlynq --out dist
   ```

The package is `dist/finlynq-0.1.0.tzx`. The command prints its SHA-256.

## Install

You need a Texzel server that runs in Docker, a package from the step above, and a full access token of that server.

1. Send the package to your server.

   ```sh
   read -rs TEXZEL_TOKEN && export TEXZEL_TOKEN
   .venv/bin/texzel ext install dist/finlynq-0.1.0.tzx --server https://texzel.example.com
   ```

2. In Texzel, open Settings, then Extensions, then Installed. The extension waits for you there, and nothing of it has run yet.
3. Read the permissions, type the id of the extension (`finlynq`) and press Install.
4. Fill in the settings, sign in and press Test.

To update, build the newer version and install it the same way.

## Signed releases

Packages that you build yourself have no signature, so Texzel shows them as "Unlisted, not reviewed". Signed packages, and a catalog that a Texzel server can add by its address, are the next step for this repository.

## Add or change an extension

An extension is a folder in `src/` whose name is its id, with a README of its own. Run `tools/ci.sh` before you open a pull request. It tests every extension, validates the manifests, and builds and verifies a signed test package of each.

Extensions here have a one-word id, which is kept for the project. To publish your own, start from [texzel-ext-repo-template](https://github.com/Texzel/texzel-ext-repo-template), which also documents the repo format and the tools in `tools/`.

## Licence

[Apache-2.0](LICENSE). Finlynq, Todoist, Microsoft To Do, Outlook, Obsidian and the other names belong to their owners. This project is not affiliated with them.
