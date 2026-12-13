# n8n for Texzel

Starts workflows on your own [n8n](https://github.com/n8n-io/n8n) server, lists your workflows and their recent runs, and turns a workflow on or off. n8n is a self-hosted tool that links services in workflows. This was built against n8n 3.6.2.

## Set up

[Build](../../README.md#build) and [install](../../README.md#install) the extension first.

1. In n8n, open Settings, then n8n API, and make an API key only for Texzel. If n8n lets you choose scopes, give it `workflow:list`, `workflow:read`, `workflow:activate`, `workflow:deactivate` and `execution:list`.
2. In Texzel, enter the address of your n8n server and sign in with the key.
3. For each workflow that Texzel should run, add a Webhook node. Set HTTP Method to POST and Authentication to None. Then publish the workflow. Read [The API key and your webhooks](#the-api-key-and-your-webhooks) first.
4. Optional: set a default webhook path, so that a step does not need to name one.

## Settings

| Setting | Meaning |
|---|---|
| Server address | Your n8n server. It must use `https` on port 443. A path after the host is fine. Required |
| Default webhook path | The path of the Webhook node that `run_workflow` calls when a step names none, for example `orders/new` |

## Actions

You can use these in workflows, and in chat after you switch on Use in Chat for the extension. In chat, an action that changes data asks you first each time.

| Action | Changes data | What it does |
|---|---|---|
| `run_workflow` | Yes | Starts a workflow through its webhook with a JSON object, and gives back the answer |
| `list_workflows` | No | Gives the name, id and state of each workflow, and the paths of its webhooks |
| `recent_runs` | No | Gives the status, workflow and time of recent runs. It can show only the failed ones |
| `set_workflow_active` | Yes | Turns a workflow on or off |

A workflow step that runs an n8n workflow. It needs an "Ask me first" step before it:

```yaml
- id: orders
  action: n8n/run_workflow
  with: {path: orders/new, data: {text: "{{ trigger.payload.text }}"}}
```

The workflow finds the data in the `body` of its Webhook node. `method` may be `POST` (the default), `PUT`, `PATCH` or `DELETE`, the same as in the Webhook node. The answer has `status`, `answer` (the text) and, when the answer is JSON, `data`.

A step that looks for failed runs:

```yaml
- id: failed
  action: n8n/recent_runs
  with: {status: error, limit: 10}
```

`status` is one of `error`, `crashed`, `success`, `running`, `waiting`, `canceled` and `new`. Runs that are still going show only when you ask for `running`.

## The API key and your webhooks

Texzel sends your n8n API key with each request to your n8n address, and the webhooks are at the same address. So **a workflow that you start from Texzel can see the key**, and n8n keeps it in the data of that run. Anyone who can open the runs in n8n can read it.

* Make a key that is only for Texzel, with as few scopes as n8n allows.
* Run only workflows that you trust.
* Do not pass the headers of the Webhook node on to another service.

The extension cannot call a webhook that has its own sign in. Protect the webhook with a long path that nobody can guess, and with the IP allowlist of the Webhook node.

## Repeats

Texzel never starts a workflow a second time by itself when it may have run. If n8n does not answer within 25 seconds, or answers with an error, the step stops and asks you to look at the runs in n8n. For a long workflow, set Respond to Immediately in the Webhook node.

Each call also has the header `Idempotency-Key`. It stays the same for the same step, so your workflow can use it to skip a repeat.

## Permissions

It reads nothing from Texzel, and connects to the server that you type.

## Limits

* It cannot run a webhook that listens to `GET`, a path with a `:` part, or a test URL.
* It needs the default webhook address, `/webhook/`. It does not work if you changed `N8N_ENDPOINT_WEBHOOK`.
* `set_workflow_active` needs an n8n version whose API can publish and unpublish workflows.
* An answer is cut to 4,000 characters.
* It lists at most 250 workflows and 100 runs.

## Tests

Run `../../.venv/bin/texzel ext test` in this folder, after `tools/ci.sh` at the top of the repository has made `.venv`.
