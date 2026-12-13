# Finlynq for Texzel

Keeps the books on your own [Finlynq](https://github.com/finlynq/finlynq) server. It saves and corrects entries, handles budgets, goals, subscriptions, loans and investments, and reads Finlynq's reports. Finlynq is a self-hosted money tracker. It keeps your books and never moves real money.

This extension does not ship with the Texzel server. [Build it](../../README.md#build) and [install it](../../README.md#install) yourself for now.

## Set up

1. In Finlynq, open Settings and make an API key. It starts with `pf_`. Finlynq keeps one key for each account, so a new key stops the old one in every program that uses it.
2. In Texzel, enter the address of your Finlynq server and sign in with the key.
3. Choose the account for new entries.

## Settings

| Setting | Meaning |
|---|---|
| Server address | Your Finlynq server. It must use `https` on port 443. Required |
| Account for new entries | Where an entry goes when it names no account. Without a choice here, each entry must name one |

## Actions

You can use these in workflows, and in chat after you switch on Use in Chat for the extension.

An action that changes something asks you first in chat, each time.

### Save and correct

| Action | What it does |
|---|---|
| `record_transaction` | Adds one expense or income |
| `edit_transaction` | Changes the amount, date, payee, category, note or tags of one transaction |
| `split_transaction` | Shares one transaction out over several categories |
| `delete_transaction` | Deletes one transaction. You give its payee too, so a wrong id is refused |
| `record_transfer` | Adds a transfer between two of your own accounts, also between two currencies |
| `edit_transfer` | Changes both sides of a transfer |
| `delete_transfer` | Deletes both sides of a transfer |
| `record_investment` | Adds a buy, sell, dividend, interest, fee, deposit or withdrawal in an investment account |
| `record_loan_interest` | Books the interest of one loan payment |

### Plan and organise

| Action | What it does |
|---|---|
| `set_budget` | Sets the budget of a category or group for one month |
| `add_goal`, `edit_goal`, `delete_goal` | Savings goals |
| `add_subscription`, `edit_subscription`, `delete_subscription` | Subscriptions and bills in your books. It does not cancel anything at the company |
| `add_loan`, `edit_loan` | Loans and their payment plan |
| `add_account`, `edit_account` | Accounts |
| `add_holding` | A share, fund or coin in an investment account |
| `add_category`, `rename_category` | Categories |
| `add_rule`, `delete_rule` | Rules that give each new entry of a payee its category |

### Look up

| Action | What it gives |
|---|---|
| `find_transactions` | Transactions by payee, category, account, tag or date |
| `balances` | The balance of each account |
| `net_worth` | What you own, what you owe and the difference |
| `month_budget` | What was planned, spent and left for each budget line of a month |
| `income_and_spending` | The income and spending of a period, for each category |
| `goals` | Each goal and how far it is |
| `needs_attention` | Overspent budgets, large bills of the next seven days and entries with no category |
| `weekly_recap` | What you spent and what came in during a week, also as text for a notice |
| `report` | One of Finlynq's own reports, as data |

### Reports

`report` takes a `name` and, for some, `options`.

| Name | Options |
|---|---|
| `categories`, `recurring`, `unusual_spending`, `health_score`, `rules`, `loans`, `possible_subscriptions`, `saved_views`, `reconciliation` | None needed |
| `subscriptions` | `status`: active, paused, cancelled or all |
| `cash_flow_forecast` | `days` |
| `spending_trends` | `period`: weekly, monthly or yearly (required), `priorMonths` |
| `weekly_recap` | `date` |
| `budget_rules` | `category` or `group` (one is required), `month` |
| `splits` | `transaction_id` (required) |
| `suggest_category` | `payee` (required), `amount` |
| `loan_schedule` | `loan_id` (required), `as_of_date` |
| `debt_plan` | `strategy`: avalanche, snowball or both, `extra_payment` |
| `holdings` | `account`, `symbols` |
| `holding` | `symbol` (required) |
| `investment_performance` | `period`: 1m, 3m, 6m, 1y or all |
| `investment_returns` | See Finlynq's help for `get_portfolio_returns` |
| `investment_insights` | `mode`: patterns, rebalancing or benchmark |
| `realized_gains`, `dividends` | `from`, `to`, `taxYear` |
| `exchange_rate` | `from`, `to` (both required), `date` |
| `convert` | `amount`, `from`, `to` (all required), `date` |

## In a workflow

A step that saves an expense:

```yaml
- id: save
  action: finlynq/record_transaction
  with: {kind: expense, amount: 12.5, payee: Corner Cafe, category: Eating out}
```

The amount is always above zero, and `kind` says whether it is money out or in.

A workflow that sends you the recap every Monday at 08:00:

```yaml
id: my-week
name: My week in Finlynq
trigger: {schedule: "0 8 * * 1"}
steps:
  - id: recap
    action: finlynq/weekly_recap
  - id: tell
    action: notify
    with: {title: My week in Finlynq, message: "{{ steps.recap.text }}"}
```

## How it works

The extension calls Finlynq's MCP endpoint (`/api/mcp`), the interface that Finlynq supports for other programs. MCP (Model Context Protocol) is a standard way to offer functions over HTTP.

When Texzel tries the same step again, no second entry is added. Each entry carries an id that Finlynq checks before it saves. A transfer and an investment entry carry a tag that starts with `texzel-`, and the extension looks for that tag first. You can see the tag in Finlynq.

## Permissions

Connect to the server that you type. It reads nothing from Texzel beyond the inputs of the action.

## Limits

* A Finlynq API key can read and change everything in that account. Finlynq has no narrower key. The extension itself only offers the actions above.
* These stay in Finlynq itself, because they need a file or a table to look at: statement import, bank reconciliation, tax lots, changes to many entries at once, and deleting accounts, categories, loans and holdings.
* `edit_transaction` changes an amount or a date only for the newest 500 transactions, and not in investment accounts. `split_transaction` has the same limit of 500.
* `delete_transaction` refuses one side of a transfer. Use `delete_transfer`.
* Finlynq 3.8.0 adds up different currencies without converting them in three of its reports. When your accounts use more than one currency, `income_and_spending` and the report `spending_trends` refuse, and `needs_attention` leaves out the overspent budgets. `month_budget`, `balances` and `net_worth` are correct in that case.
* An investment account takes `record_investment`, not `record_transaction`. A swap of two holdings and a move of shares between accounts are not offered.
* A search by payee, or the check for a repeated transfer, reads only the newest 500 transactions in the date range. Add dates to search further back.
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
