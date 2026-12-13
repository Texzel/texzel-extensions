"""Finlynq: saves expenses, income and transfers to the owner's own Finlynq server, and keeps its budget, goals, subscriptions, loans and investments, and reads its reports.

It talks to Finlynq's MCP endpoint (`<server>/api/mcp`), because Finlynq says that MCP is its supported way in and that its REST answers may change.
One call is one POST with a JSON-RPC body, and the answer is JSON. There is no session to open.
"""

import json
import uuid

from texzel_ext import Extension, Health, NeedsSignIn, Option, RateLimited, Refused, TryAgain

ext = Extension()

PROTOCOL = "2025-06-18"
NEEDED = {"manage_transactions", "manage_transfers", "search_transactions", "get_account_balances", "get_budget_summary", "get_income_statement",
          "get_net_worth", "get_spotlight_items", "manage_goals"}


def endpoint(ctx) -> str:
    base = ctx.settings["url"].strip().rstrip("/")
    return base if base.endswith("/api/mcp") else base + "/api/mcp"


def rpc(ctx, method: str, params: dict) -> dict:
    r = ctx.http.post(endpoint(ctx), json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                      headers={"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": PROTOCOL})
    if r.status_code in (401, 403):
        raise NeedsSignIn("Finlynq did not accept your API key. Make a new key in Finlynq and sign in again.")
    if r.status_code == 423:
        raise Refused("Finlynq cannot unlock your data with this API key. Sign in to Finlynq, make a new key there, and sign in again here.")
    if r.status_code == 429:
        after = r.headers.get("retry-after", "")
        raise RateLimited(after=int(after) if after.isdigit() else 60)
    if r.status_code >= 500:
        raise TryAgain(f"Finlynq answered {r.status_code}.")
    if r.status_code == 404:
        raise Refused("There is no Finlynq at this address. Check the server address in the settings.")
    if r.status_code >= 300:
        raise Refused(f"Finlynq answered {r.status_code}.")
    try:
        body = r.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or not ("result" in body or "error" in body):
        raise Refused("The answer did not come from Finlynq. Check the server address in the settings.")
    if body.get("error"):
        raise Refused(f"Finlynq refused the call: {str(body['error'].get('message', ''))[:300]}")
    return body["result"]


def call(ctx, tool: str, arguments: dict, whole: bool = False) -> dict | list:
    """One tool call. Finlynq sends its answer as JSON in a text part, and a refusal as text that starts with "Error:"."""
    result = rpc(ctx, "tools/call", {"name": tool, "arguments": arguments})
    text = next((c.get("text", "") for c in result.get("content") or [] if c.get("type") == "text"), "")
    if result.get("isError") or text.startswith("Error:"):
        raise Refused(f"Finlynq refused this: {text.removeprefix('Error:').strip()[:300]}")
    try:
        body = json.loads(text)
    except ValueError:
        raise Refused("Finlynq gave an answer that this extension cannot read.") from None
    if not isinstance(body, dict):
        return {}
    return {k: v for k, v in body.items() if k != "success"} if whole else body.get("data", body)


def mixed_currencies(ctx) -> bool:
    """Finlynq 3.8.0 adds up the amounts of a period as they are, in every currency, and names the sum after one of them."""
    return len({a.get("currency") for a in call(ctx, "get_account_balances", {}).get("accounts") or []}) > 1


def account_named(ctx, name: str) -> dict:
    rows = call(ctx, "get_account_balances", {}).get("accounts") or []
    found = [a for a in rows if str(a.get("name") or "").casefold() == name.strip().casefold()]
    if len(found) != 1:
        raise Refused(f"Finlynq has no account with the exact name {name!r}." if not found else f"More than one account in Finlynq has the name {name!r}.")
    return found[0]


def row_with(ctx, tx_id: str) -> dict:
    """One transaction. Finlynq cannot look one up by its id, so this reads the newest 500."""
    for r in call(ctx, "search_transactions", {"limit": 500}).get("results") or []:
        if str(r.get("id")) == tx_id:
            return r
    raise Refused("This transaction is not among the newest 500 in Finlynq. Change it in Finlynq itself.")


def own_tag(ctx) -> str:
    return f"texzel-{uuid.uuid5(uuid.NAMESPACE_URL, f'texzel:{ctx.idempotency_key}').hex[:16]}"


def tagged(ctx, tag: str, date: str = "") -> dict | None:
    """The entry that an earlier try of this same step saved. The side that money left comes first."""
    look = {"tags": tag, "limit": 5} | ({"start_date": date, "end_date": date} if date else {})
    rows = call(ctx, "search_transactions", look).get("results") or []
    return min(rows, key=lambda r: number(r.get("amount")), default=None)


def number(v) -> float:
    return round(float(v or 0), 2)


@ext.test
def test(ctx) -> Health:
    names = {t["name"] for t in rpc(ctx, "tools/list", {}).get("tools") or []}
    if NEEDED - names:
        return Health.misconfigured("This Finlynq server is too old for this extension, or the key may not use all of it. Update Finlynq.")
    return Health.ok("Finlynq answered.")


@ext.options("account")
def accounts(ctx) -> list[Option]:
    rows = call(ctx, "get_account_balances", {}).get("accounts") or []
    return [Option(value=str(a["id"]), label=f"{a.get('name') or 'No name'} ({a.get('currency', '')})") for a in rows if not a.get("isInvestment")]


@ext.action("record_transaction")
def record_transaction(ctx, inputs: dict) -> dict:
    sign = -1 if inputs["kind"] == "expense" else 1
    amount = sign * inputs["amount"]
    # A new try of the same step must not add a second entry. Finlynq checks both: the id of the entry, and the key of the call.
    key = str(uuid.uuid5(uuid.NAMESPACE_URL, f"texzel:{ctx.idempotency_key}"))
    row = {"amount": amount, "payee": inputs["payee"].strip(), "external_id": f"texzel-{key}"}
    if inputs.get("currency"):
        row |= {"enteredAmount": amount, "enteredCurrency": inputs["currency"]}
    row |= {k: inputs[k] for k in ("date", "category", "note", "tags") if inputs.get(k)}
    if inputs.get("account"):
        row["account"] = inputs["account"]
    elif ctx.settings.get("account"):
        row["account_id"] = int(ctx.settings["account"])
    else:
        raise Refused("Name an account, or choose one in the settings of the Finlynq extension.")
    out = call(ctx, "manage_transactions", {"op": "record", "transactions": [row], "idempotencyKey": key})
    got = next(iter(out.get("results") or []), {})
    if not got.get("success"):
        raise Refused(f"Finlynq did not save this: {str(got.get('message') or 'it gave no reason')[:300]}")
    saved = not (got.get("alreadyRecorded") or out.get("replayed"))
    account = str((got.get("resolvedAccount") or {}).get("name") or "")
    what = f"an {inputs['kind']} of {inputs['amount']:g}{' ' + inputs['currency'] if inputs.get('currency') else ''} at {row['payee']}"
    where = f" to {account}" if account else ""
    return {"id": str(got.get("transactionId") or ""), "saved": saved, "account": account,
            "message": f"Saved {what}{where}." if saved else "This entry was already in Finlynq. Nothing was added."}


@ext.action("record_transfer")
def record_transfer(ctx, inputs: dict) -> dict:
    # Finlynq has no key against repeats for a transfer. So each one carries its own tag, and a new try looks for that tag first.
    tag = own_tag(ctx)
    if old := tagged(ctx, tag, inputs.get("date", "")):
        return {"id": str(old["id"]), "saved": False, "message": "This transfer was already in Finlynq. Nothing was added."}
    args = {"op": "record", "fromAccount": inputs["from_account"], "toAccount": inputs["to_account"], "amount": inputs["amount"], "tags": tag}
    args |= {k: inputs[k] for k in ("date", "note") if inputs.get(k)}
    if inputs.get("received"):
        args["receivedAmount"] = inputs["received"]
    out = call(ctx, "manage_transfers", args)
    if not out.get("fromTransactionId"):
        raise Refused("Finlynq did not say that it saved this transfer. Look in Finlynq before you try again.")
    return {"id": str(out["fromTransactionId"]), "saved": True, "message": str(out.get("message") or "Saved the transfer.")}


def in_transfer(ctx, tx_id: str) -> bool:
    try:
        call(ctx, "manage_transfers", {"op": "delete", "transactionId": int(tx_id)})  # with no token this is a preview, and deletes nothing
    except Refused as e:
        if "No transfer pair" in str(e):
            return False
        raise
    return True


@ext.action("edit_transfer")
def edit_transfer(ctx, inputs: dict) -> dict:
    names = {"from_account": "fromAccount", "to_account": "toAccount", "amount": "amount", "received": "receivedAmount", "date": "date", "note": "note"}
    new = {theirs: inputs[ours] for ours, theirs in names.items() if ours in inputs}
    if not new:
        raise Refused("Say what to change: an account, the amount, the date or the note.")
    return done(call(ctx, "manage_transfers", {"op": "update", "transactionId": int(inputs["id"]), **new}), inputs["id"])


@ext.action("delete_transfer")
def delete_transfer(ctx, inputs: dict) -> dict:
    which = {"op": "delete", "transactionId": int(inputs["id"])}
    token = call(ctx, "manage_transfers", which).get("confirmationToken")  # the owner already said yes in Texzel
    if not token:
        raise Refused("Finlynq did not allow this transfer to be deleted.")
    return done(call(ctx, "manage_transfers", {**which, "confirmation_token": token}), inputs["id"])


@ext.action("delete_transaction")
def delete_transaction(ctx, inputs: dict) -> dict:
    # Finlynq refuses when the payee is not the one of this id, and when the entry is one side of a transfer or a trade.
    return done(call(ctx, "manage_transactions", {"op": "delete", "id": int(inputs["id"]), "expected": {"payee": inputs["payee"]}}), inputs["id"])


@ext.action("split_transaction")
def split_transaction(ctx, inputs: dict) -> dict:
    ids = {str(c.get("name") or "").casefold(): c["id"] for c in call(ctx, "get_categories", {}) or []}
    unknown = [p["category"] for p in inputs["parts"] if p["category"].strip().casefold() not in ids]
    if unknown:
        raise Refused(f"Finlynq has no category with the exact name {unknown[0]!r}.")
    sign = 1 if number(row_with(ctx, inputs["id"]).get("amount")) >= 0 else -1
    parts = [{"category_id": ids[p["category"].strip().casefold()], "amount": sign * p["amount"]} | ({"note": p["note"]} if p.get("note") else {}) for p in inputs["parts"]]
    out = call(ctx, "manage_splits", {"op": "replace", "transaction_id": int(inputs["id"]), "splits": parts})
    return {"id": inputs["id"], "message": str((out or {}).get("message") or f"Split into {len(parts)} parts.")}


def done(out: dict, item_id: str = "") -> dict:
    found = item_id or next((out[k] for k in ("id", "accountId", "categoryId", "goalId", "holdingId", "transactionId") if out.get(k) is not None), "")
    return {"id": str(found), "message": str(out.get("message") or "Done.")}


# These pass their inputs on as they are. Finlynq refuses a name that exists, so a second try adds nothing: (tool, what is fixed, our name for theirs).
DIRECT = {
    "set_budget": ("manage_budgets", {"op": "set"}, {}),
    "add_goal": ("manage_goals", {"op": "add"}, {"target": "target_amount"}),
    "edit_goal": ("manage_goals", {"op": "update"}, {"target": "target_amount", "new_name": "name"}),
    "delete_goal": ("manage_goals", {"op": "delete"}, {}),
    "add_subscription": ("manage_subscriptions", {"op": "add"}, {"next_date": "next_billing_date", "note": "notes"}),
    "edit_subscription": ("manage_subscriptions", {"op": "update"}, {"next_date": "next_billing_date", "note": "notes"}),
    "delete_subscription": ("manage_subscriptions", {"op": "delete"}, {}),
    "add_account": ("manage_accounts", {"op": "add"}, {}),
    "edit_account": ("manage_accounts", {"op": "update"}, {"new_name": "name"}),
    "add_category": ("manage_categories", {"op": "create"}, {}),
    "rename_category": ("manage_categories", {"op": "rename"}, {}),
    "add_holding": ("manage_holdings", {"op": "add"}, {"crypto": "isCrypto"}),
    "add_loan": ("manage_loans", {"op": "add"}, {}),
    "edit_loan": ("manage_loans", {"op": "update"}, {}),
    "record_loan_interest": ("manage_loans", {"op": "post_interest"}, {}),
    "add_rule": ("manage_rules", {"op": "create"}, {"payee": "match_payee", "category": "assign_category", "tags": "assign_tags"}),
    "delete_rule": ("manage_rules", {"op": "delete"}, {}),
}
TYPES = {"asset": "A", "debt": "L", "expense": "E", "income": "I", "transfer": "R"}  # Finlynq's letters for an account and for a category


def rule_exists(ctx, inputs: dict) -> bool:
    same = inputs["payee"].strip().casefold()
    return any(len(c) == 1 and str(c[0].get("value", "")).strip().casefold() == same
               for c in ((r.get("conditions") or {}).get("all") or [] for r in call(ctx, "manage_rules", {"op": "list"}) or []))


def loan_exists(ctx, inputs: dict) -> bool:
    return any(str(r.get("name") or "").casefold() == inputs["name"].strip().casefold() for r in call(ctx, "manage_loans", {"op": "list"}) or [])


EXISTS = {"add_rule": rule_exists, "add_loan": loan_exists}  # Finlynq itself takes a second one


def direct(action: str):
    tool, fixed, names = DIRECT[action]

    def run(ctx, inputs: dict) -> dict:
        if action in EXISTS and EXISTS[action](ctx, inputs):
            raise Refused("Finlynq already has one like this. Nothing was added.")
        if action.startswith("edit_") and len(inputs) < 2:
            raise Refused("Say what to change.")
        args = {names.get(k, k): v for k, v in inputs.items()}
        if action in ("add_account", "add_category"):
            args["type"] = TYPES[inputs["type"]]
        return done(call(ctx, tool, {**args, **fixed}))

    run.__name__ = action
    return run


for _action in DIRECT:
    ext.action(_action)(direct(_action))


@ext.action("record_investment")
def record_investment(ctx, inputs: dict) -> dict:
    kind, amount = inputs["kind"], inputs["amount"]
    need = {"buy": ("holding", "quantity"), "sell": ("holding", "quantity"), "deposit": ("other_account",), "withdrawal": ("other_account",)}.get(kind, ("currency",))
    missing = [k for k in need if not inputs.get(k)]
    if missing:
        raise Refused(f"A {kind} needs {' and '.join(missing)}.")
    if kind in ("buy", "sell"):
        args = {"entry_type": kind, "account": inputs["account"], "holding": inputs["holding"], "qty": inputs["quantity"], "totalCost" if kind == "buy" else "totalProceeds": amount}
    elif kind in ("deposit", "withdrawal"):
        ends = (inputs["other_account"], inputs["account"]) if kind == "deposit" else (inputs["account"], inputs["other_account"])
        args = {"entry_type": kind, "sourceAccount": ends[0], "destAccount": ends[1], "amount": amount}
    else:
        args = {"entry_type": "income_expense", "account": inputs["account"], "incomeType": kind, "currency": inputs["currency"], "amount": -amount if kind == "fee" else amount}
        if inputs.get("holding"):
            args["relatedHolding"] = inputs["holding"]
    tag = own_tag(ctx)
    if tagged(ctx, tag, inputs.get("date", "")):
        return {"saved": False, "message": "This entry was already in Finlynq. Nothing was added."}
    args |= {k: inputs[k] for k in ("date", "note") if inputs.get(k)} | {"tags": tag}
    return {"saved": True, "message": done(call(ctx, "portfolio_record_entry", args))["message"]}


@ext.action("edit_transaction")
def edit_transaction(ctx, inputs: dict) -> dict:
    new = {k: inputs[k] for k in ("payee", "category", "note", "tags", "date") if k in inputs}
    if not new and "amount" not in inputs:
        raise Refused("Say what to change: the amount, the date, the payee, the category, the note or the tags.")
    if "amount" in inputs or "date" in inputs:
        row = row_with(ctx, inputs["id"])
        if any(a.get("isInvestment") and a.get("name") == row.get("account") for a in call(ctx, "get_account_balances", {}).get("accounts") or []):
            raise Refused("This entry is in an investment account. Change its amount or date in Finlynq itself.")
        if in_transfer(ctx, inputs["id"]):  # Finlynq would change this side and leave the other
            raise Refused("This entry is one side of a transfer. Use edit_transfer, which changes both sides.")
        if "amount" in inputs:
            new["amount"] = inputs["amount"] if number(row.get("amount")) >= 0 else -inputs["amount"]
    out = call(ctx, "manage_transactions", {"op": "update", "id": int(inputs["id"]), **new})
    return {"id": inputs["id"], "message": str(out.get("message") or "Changed.")}


@ext.action("find_transactions")
def find_transactions(ctx, inputs: dict) -> dict:
    args = {"limit": inputs.get("limit", 20)} | {k: inputs[k] for k in ("payee", "category") if inputs.get(k)}
    args |= {theirs: inputs[ours] for ours, theirs in (("from", "start_date"), ("to", "end_date"), ("tag", "tags")) if inputs.get(ours)}
    if inputs.get("account"):
        args["account_id"] = int(account_named(ctx, inputs["account"])["id"])
    rows = call(ctx, "search_transactions", args).get("results") or []
    return {"transactions": [{"id": str(r["id"]), "date": str(r.get("date") or "")[:10], "amount": number(r.get("amount")), "currency": str(r.get("currency") or ""),
                              **{k: str(r.get(k) or "") for k in ("payee", "account", "category", "note")}} for r in rows]}


@ext.action("balances")
def balances(ctx, inputs: dict) -> dict:
    rows = call(ctx, "get_account_balances", {}).get("accounts") or []
    return {"accounts": [{"name": str(a.get("name") or ""), "balance": number(a.get("balance")), "currency": str(a.get("currency") or "")} for a in rows]}


@ext.action("month_budget")
def month_budget(ctx, inputs: dict) -> dict:
    b = call(ctx, "get_budget_summary", {"month": inputs["month"]})
    lines = []
    for g in b.get("spending") or []:
        if g.get("by_group"):  # the owner budgets this group as one line
            lines.append({"name": g["group"], "budgeted": number(g.get("budgeted")), "spent": number(g.get("spent")), "left": number(g.get("left"))})
        else:
            lines += [{"name": x["category"], "budgeted": number(x.get("budgeted")), "spent": number(x.get("actual")), "left": number(x.get("left"))} for x in g.get("lines") or []]
    return {"month": inputs["month"], "currency": str(b.get("reportingCurrency") or ""), "lines": lines}


@ext.action("income_and_spending")
def income_and_spending(ctx, inputs: dict) -> dict:
    if mixed_currencies(ctx):
        raise Refused("Your Finlynq accounts use more than one currency, and Finlynq adds those up without converting them. The totals would be wrong. Use month_budget for one month.")
    b = call(ctx, "get_income_statement", {"start_date": inputs["from"], "end_date": inputs["to"]})
    rows = []
    for r in b.get("rows") or []:
        income = r.get("category_type") == "I"
        rows.append({"name": str(r.get("category") or ""), "kind": "income" if income else "spending",
                     "amount": number(r.get("total")) * (1 if income else -1) + 0.0, "count": int(r.get("count") or 0)})
    total = {k: number(sum(r["amount"] for r in rows if r["kind"] == k)) for k in ("income", "spending")}
    return {"currency": str(b.get("reportingCurrency") or ""), **total, "categories": rows}


@ext.action("net_worth")
def net_worth(ctx, inputs: dict) -> dict:
    b = call(ctx, "get_net_worth", {})
    total = {k: number((v or {}).get("amount")) for k, v in (b.get("total") or {}).items()}
    if not {"assets", "liabilities", "net"} <= set(total):
        raise Refused("Finlynq gave an answer that this extension cannot read.")
    return {"currency": str(b.get("reportingCurrency") or ""), "assets": total["assets"], "debts": total["liabilities"], "net": total["net"]}


@ext.action("goals")
def goals(ctx, inputs: dict) -> dict:
    return {"goals": [{"name": str(g.get("name") or ""), "target": number(g.get("target_amount")), "now": number(g.get("currentAmount")), "left": number(g.get("remaining")),
                       "monthly": number(g.get("monthlyNeeded")), "currency": str(g.get("currency") or ""), "deadline": str(g.get("deadline") or "")[:10]}
                      for g in call(ctx, "manage_goals", {"op": "list"}) or []]}


@ext.action("needs_attention")
def needs_attention(ctx, inputs: dict) -> dict:
    # The description that Finlynq adds is left out: it writes "$" for every currency.
    rows = call(ctx, "get_spotlight_items", {}).get("items") or []
    if any(i.get("type") == "overspent_budget" for i in rows) and mixed_currencies(ctx):
        rows = [i for i in rows if i.get("type") != "overspent_budget"]
    return {"text": "\n".join(str(i.get("title") or "") for i in rows), "items": [{"title": str(i.get("title") or ""), "severity": str(i.get("severity") or "")} for i in rows]}


# Finlynq's own reports that only read: (tool, what is fixed).
REPORTS = {
    "categories": ("get_categories", {}),
    "recurring": ("get_recurring_transactions", {}),
    "weekly_recap": ("get_weekly_recap", {}),
    "cash_flow_forecast": ("get_cash_flow_forecast", {}),
    "spending_trends": ("get_spending_trends", {}),
    "unusual_spending": ("get_spending_anomalies", {}),
    "health_score": ("get_financial_health_score", {}),
    "subscriptions": ("manage_subscriptions", {"op": "list", "include_summary": True}),
    "possible_subscriptions": ("detect_subscriptions", {}),
    "budget_rules": ("manage_budgets", {"op": "rules"}),
    "splits": ("manage_splits", {"op": "list"}),
    "rules": ("manage_rules", {"op": "list"}),
    "suggest_category": ("suggest_transaction_details", {}),
    "loans": ("manage_loans", {"op": "list"}),
    "loan_schedule": ("get_loan_amortization", {}),
    "debt_plan": ("get_debt_payoff_plan", {}),
    "holdings": ("get_portfolio_analysis", {}),
    "holding": ("analyze_holding", {}),
    "investment_performance": ("get_portfolio_performance", {}),
    "investment_returns": ("get_portfolio_returns", {}),
    "investment_insights": ("get_investment_insights", {}),
    "realized_gains": ("get_realized_gains", {}),
    "dividends": ("get_dividend_income", {}),
    "exchange_rate": ("get_fx_rate", {}),
    "convert": ("convert_amount", {}),
    "saved_views": ("get_saved_views", {}),
    "reconciliation": ("get_reconciliation_summary", {}),
}
MOST = 200_000


@ext.action("report")
def report(ctx, inputs: dict) -> dict:
    name = inputs["name"]
    tool, fixed = REPORTS[name]
    if name == "spending_trends" and mixed_currencies(ctx):
        raise Refused("Your Finlynq accounts use more than one currency, and Finlynq adds those up without converting them in this report. The totals would be wrong.")
    out = call(ctx, tool, {**(inputs.get("options") or {}), **fixed}, whole=name == "subscriptions")
    if len(json.dumps(out)) > MOST:
        raise Refused("This report is too long. Ask for a shorter period or for less detail in the options.")
    return {"name": name, "data": out if isinstance(out, dict) else {"items": out}}


@ext.action("weekly_recap")
def weekly_recap(ctx, inputs: dict) -> dict:
    b = call(ctx, "get_weekly_recap", {"date": inputs["date"]} if inputs.get("date") else {})
    spent, cur = b.get("spending") or {}, str(b.get("reportingCurrency") or "")
    money = {"spent": spent.get("total"), "week_before": spent.get("previousWeekTotal"), "income": b.get("income"), "left": b.get("netCashFlow")}
    if any((v or {}).get("amount") is None for v in money.values()):
        raise Refused("Finlynq gave a weekly recap that this extension cannot read.")
    got = {k: number(v["amount"]) for k, v in money.items()}
    words = {"spent": "Spent", "week_before": "Spent the week before", "income": "Income", "left": "Left over"}
    return {"from": str(b.get("weekStart") or ""), "to": str(b.get("weekEnd") or ""), "currency": cur, **got,
            "text": "\n".join(f"{words[k]}: {v:,.2f} {cur}" for k, v in got.items())}
