# Finlynq for Texzel

Saves expenses and income to your own [Finlynq](https://github.com/finlynq/finlynq) server, and looks up balances, transactions and the budget. Finlynq is a self-hosted money tracker. It keeps your books and never moves real money.

This extension does not ship with the Texzel server. [Build and install it](../../README.md#build-and-install-one) yourself for now.

## Set up

1. In Finlynq, open Settings and make an API key. It starts with `pf_`.
2. In Texzel, enter the address of your Finlynq server and sign in with the key.
3. Choose the account for new entries.

## Settings

| Setting | Meaning |
|---|---|
| Server address | Your Finlynq server. It must use `https` on port 443. Required |
| Account for new entries | Where an entry goes when it names no account. Without a choice here, each entry must name one |

## Actions

You can use these in workflows, and in chat after you switch on Use in Chat for the extension.

| Action | Changes data | What it does |
|---|---|---|
| `record_transaction` | Yes | Adds one expense or income. In chat it asks you first each time |
| `find_transactions` | No | Looks up by payee, category or date |
| `balances` | No | Gives the balance of each account |
| `month_budget` | No | Gives what was planned, spent and left for each budget line of a month |

A workflow step that saves an expense:

```yaml
- id: save
  action: finlynq/record_transaction
  with: {kind: expense, amount: 12.5, payee: Corner Cafe, category: Eating out}
```

The amount is always above zero, and `kind` says whether it is money out or in. `date`, `currency`, `account`, `category` and `note` are optional.

## How it works

The extension calls Finlynq's MCP endpoint (`/api/mcp`), the interface that Finlynq supports for other programs. MCP (Model Context Protocol) is a standard way to offer functions over HTTP.

When Texzel tries the same step again, no second entry is added. Each entry carries an id that Finlynq checks before it saves.

## Permissions

Connect to the server that you type. It reads nothing from Texzel beyond the inputs of the action.

## Limits

* A Finlynq API key can read and change everything in that account. Finlynq has no narrower key. The extension itself only offers the four actions above.
* Investment accounts are read only here, because Finlynq refuses ordinary entries in them.
* A search by payee reads only the newest 500 transactions in the date range. Add dates to search further back.
* Finlynq allows 60 calls a minute.

## Check your own server

This saves nothing. It prints counts and states, never a balance, a payee or the key. Run it at the top of the repository:

```sh
export FINLYNQ_URL=https://money.example.com
read -rs FINLYNQ_API_KEY && export FINLYNQ_API_KEY
.venv/bin/python tools/try_finlynq.py
```

## Tests

Run `../../.venv/bin/texzel ext test` in this folder, after `tools/ci.sh` at the top of the repository has made `.venv`. No test calls a real server.
