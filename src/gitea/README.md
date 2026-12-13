# Gitea for Texzel

Creates, finds, comments on and closes issues on your own [Gitea](https://about.gitea.com) server, and lists your repositories. Gitea is a self-hosted git service. This was built against Gitea 28.4.0.

## Set up

[Build](../../README.md#build) and [install](../../README.md#install) the extension first.

1. In Gitea, open Settings, then Applications, and make an access token. Give it the [permissions below](#permissions) and no more. Gitea shows the token once.
2. In Texzel, enter the address of your Gitea server and sign in with the token.
3. Choose the Default repository.

## Settings

| Setting | Meaning |
|---|---|
| Server address | Your Gitea server. It must use `https`. A path in front is fine, for example `https://example.com/gitea`. Required |
| Default repository | The repository that an action uses when it names none. The menu lists repositories that have issues switched on and are not archived. Without a choice here, each action must name its repository |

## Actions

You can use these in workflows, and in chat after you switch on Use in Chat for the extension. An action that writes is `outward`, because other people can see an issue, a comment or a closed issue. In chat it asks you first each time, and a workflow needs an "Ask me first" step before it.

| Action | Changes data | What it does |
|---|---|---|
| `create_issue` | Yes | Opens one issue, with a title, text (Markdown), labels (by name) and a due day |
| `find_issues` | No | Looks up issues by words, repository and state. Pull requests are left out |
| `comment_issue` | Yes | Adds a comment to an issue |
| `close_issue` | Yes | Closes an issue. A pull request is refused |
| `list_repos` | No | Lists the repositories that you own or work on |

A workflow step that opens an issue:

```yaml
- id: open
  action: gitea/create_issue
  with: {repo: alice/website, title: Fix the footer, body: "The logo is off by 4 pixels.", labels: [bug], due: "2026-12-01"}
```

`repo` is `owner/name`. `find_issues` gives each issue's `number`. Give that number to `comment_issue` or `close_issue`. `find_issues` with no `repo` looks in every repository that the token can see.

## How it works

* **Text.** Gitea reads the text as Markdown. An `@name` in it can notify that person, as it does when you type it in Gitea.
* **Labels.** You give the names of labels that the repository has. An unknown name is refused before anything is made.
* **Repeats.** Each issue and comment that it makes ends with a hidden marker. If Texzel tries a step again, it finds the marker and adds nothing twice.
* **Due day.** It is saved at 12:00 UTC, so the day holds in most time zones.

## Permissions

Texzel permissions: none from Texzel. The extension connects to the server that you type, and nothing else.

Token permissions in Gitea (the scopes of the token). Give the token these three:

| Scope | Why |
|---|---|
| `write:issue` | Opening, commenting on and closing issues, and reading issues, comments and labels. A write scope includes the read scope |
| `read:repository` | The Default repository menu, `list_repos`, and the Test button |
| `read:user` | Gitea asks for it together with `read:repository` when the extension lists your repositories. Without it, the menu, `list_repos` and the Test button fail with 403 |

Leave out every other scope. The token acts as your Gitea account, so it can reach every repository that your account can reach. The scopes do not limit a token to one repository. If that is too wide, make a second Gitea account for Texzel, and give it access to only the repositories that you choose.

If the token lacks a scope, Gitea answers 403 and the extension shows Gitea's own message. A wrong or revoked token gives 401, and Texzel then shows "Needs sign in". The Test button tells the two apart.

## Limits

* Labels come from the repository itself. Labels that an organization shares are not read.
* Gitea leaves out the labels and the due day, without an error, when the account cannot triage issues in that repository. `create_issue` says so in its answer.
* The check for a repeated issue uses Gitea's search and the 100 newest issues of the repository.
* A comment or an issue cannot be edited or deleted with this extension.
* The menu lists at most 1,000 repositories, and `list_repos` at most 200.

## Tests

Run `../../.venv/bin/texzel ext test` in this folder, after `tools/ci.sh` at the top of the repository has made `.venv`.
