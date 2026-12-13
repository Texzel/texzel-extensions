"""Finlynq: saves expenses and income to the owner's own Finlynq server, and looks up balances, transactions and the budget.

It talks to Finlynq's MCP endpoint (`<server>/api/mcp`), because Finlynq says that MCP is its supported way in and that its REST answers may change.
One call is one POST with a JSON-RPC body, and the answer is JSON. There is no session to open.
"""

import json
import uuid

from texzel_ext import Extension, Health, NeedsSignIn, Option, RateLimited, Refused, TryAgain

ext = Extension()

PROTOCOL = "2025-06-18"
NEEDED = {"manage_transactions", "search_transactions", "get_account_balances", "get_budget_summary"}


def endpoint(ctx) -> str:
    base = ctx.settings["url"].strip().rstrip("/")
    return base if base.endswith("/api/mcp") else base + "/api/mcp"


def rpc(ctx, method: str, params: dict) -> dict:
    r = ctx.http.post(endpoint(ctx), json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                      headers={"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": PROTOCOL})
    if r.status_code in (401, 403):
        raise NeedsSignIn("Finlynq did not accept your API key. Make a new key in Finlynq and sign in again.")
    if r.status_code == 423:
        raise Refused("Finlynq has locked your data. Sign out of Finlynq in the browser, sign in again, and try once more.")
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


def call(ctx, tool: str, arguments: dict) -> dict:
    """One tool call. Finlynq sends its answer as JSON in a text part, and a refusal as text that starts with "Error:"."""
    result = rpc(ctx, "tools/call", {"name": tool, "arguments": arguments})
    text = next((c.get("text", "") for c in result.get("content") or [] if c.get("type") == "text"), "")
    if result.get("isError") or text.startswith("Error:"):
        raise Refused(f"Finlynq refused this: {text.removeprefix('Error:').strip()[:300]}")
    try:
        body = json.loads(text)
    except ValueError:
        raise Refused("Finlynq gave an answer that this extension cannot read.") from None
    return body.get("data", body) if isinstance(body, dict) else {}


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
    row |= {k: inputs[k] for k in ("date", "category", "note") if inputs.get(k)}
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


@ext.action("find_transactions")
def find_transactions(ctx, inputs: dict) -> dict:
    args = {"limit": inputs.get("limit", 20)} | {k: inputs[k] for k in ("payee", "category") if inputs.get(k)}
    args |= {theirs: inputs[ours] for ours, theirs in (("from", "start_date"), ("to", "end_date")) if inputs.get(ours)}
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
