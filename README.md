# texzel-extensions: the official Texzel extensions

The source of the extensions that the Texzel project makes and maintains, for people who run a Texzel server or want real code to learn from.

Texzel is a self-hosted server that turns recordings into transcripts, tasks and notes. An extension connects it to another service. Each one can reach only the hosts that its manifest (`texzel-extension.yaml`) names and the owner approves.

## Extensions

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/img/extensions-dark.png">
    <img src="docs/img/extensions-light.png" alt="The 13 extensions as tiles: CalDAV, Finlynq, Gitea, Mattermost, Microsoft, n8n, NocoDB, Notifications, Obsidian, Todoist, Vikunja, Webhooks and WordPress" width="90%">
  </picture>
</p>

| Extension | What it does | Included in Texzel |
|---|---|---|
| [CalDAV](src/caldav) | Keeps your Texzel tasks and a task list on Nextcloud, Radicale, Fastmail or another CalDAV server in step, in both directions. Reads your calendar so that Texzel knows which meeting a recording belongs to, and adds a calendar entry when a memo asks for one. | Yes |
| [Finlynq](src/finlynq) | Runs your personal finances on your own Finlynq server from chat and workflows. Records and corrects expenses, income, transfers and investments, manages budgets, goals, subscriptions and loans, and answers questions about balances, spending and net worth. | No |
| [Gitea](src/gitea) | Works with the issues on your own Gitea server. Opens, comments on and closes issues, finds them by words or repository, and lists your repositories. | No |
| [Mattermost](src/mattermost) | Posts messages to a channel, a thread or yourself on your own Mattermost server, and searches messages. It can also post the title and summary of each finished recording in a channel. | No |
| [Microsoft](src/microsoft) | Keeps your Texzel tasks and a Microsoft To Do list in step, in both directions. Reads the title, time and people of your Outlook events so that Texzel knows which meeting a recording belongs to. | Yes |
| [n8n](src/n8n) | Starts workflows on your own n8n server and brings back their answer. Lists workflows, shows recent and failed runs, and turns a workflow on or off. | No |
| [NocoDB](src/nocodb) | Adds, finds and updates rows in the tables of your own NocoDB server. It checks each column name first, so that no value gets lost. | No |
| [Notifications](src/notifications) | Sends a notice from a workflow to your phone through ntfy, or to many other services through your own Apprise server. Each notice also shows in Activity. | Yes |
| [Obsidian](src/obsidian) | Builds the Obsidian note of each recording and reads which of its tasks you ticked. Texzel changes only its own block and properties in the note. Everything that you write around them stays as it is. | Yes |
| [Todoist](src/todoist) | Sends the tasks that you confirm in Texzel to a Todoist project, with the title, notes and due date. Later changes follow, and a task that you finish in Todoist is marked done in Texzel. | Yes |
| [Vikunja](src/vikunja) | Keeps your Texzel tasks and a project on your own Vikunja server in step, and brings back what you finish there. Also adds, finds, completes and comments on tasks from chat and workflows. | No |
| [Webhooks](src/webhooks) | Posts an event to your own address as JSON when a recording is ready or a task is confirmed or done. Each request is signed with the Standard Webhooks format, so your receiver can check that it came from your server. | Yes |
| [WordPress](src/wordpress) | Writes posts on your own WordPress site as drafts, changes them, and publishes or schedules them when you approve. Also finds and reads your posts. | No |

Each folder has its own README with the setup, the settings, the permissions and the limits.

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

2. In Texzel, open Settings, then Extensions, then Installed. The extension waits for you there with the label "Unlisted, not reviewed", because a package that you build yourself has no signature.
3. Read the permissions, type the id of the extension (`finlynq`) and press Install. The permission screen of a signed official extension looks like this, here Todoist.

   <picture>
     <source media="(prefers-color-scheme: dark)" srcset="docs/img/permissions-dark.webp">
     <img src="docs/img/permissions-light.webp" alt="The Texzel screen before an install: Todoist 1.0.1, level Safe, waiting for you, with the permissions Read your tasks, Add and change your tasks and Connect to api.todoist.com, and an Install button" width="80%">
   </picture>

4. Fill in the settings, sign in and press Test.

To update, build the newer version and install it the same way.

## Add or change an extension

An extension is a folder in `src/` whose name is its id, with a README of its own. Run `tools/ci.sh` before you open a pull request. It tests every extension, validates the manifests, and builds and verifies a signed test package of each.

Extensions here have a one-word id, which is kept for the project. To publish your own, start from [texzel-ext-repo-template](https://github.com/Texzel/texzel-ext-repo-template), which also documents the repo format and the tools in `tools/`.

## Licence

[Apache-2.0](LICENSE). The names of the services belong to their owners. This project is not affiliated with them.
