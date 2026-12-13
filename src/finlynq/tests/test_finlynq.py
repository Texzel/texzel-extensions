"""The Finlynq extension against a small stand-in for Finlynq's MCP endpoint. The answers have the shape that Finlynq's own source gives."""

import json
from pathlib import Path

import httpx
import pytest
from texzel_ext import NeedsSignIn, RateLimited, Refused, TryAgain
from texzel_ext.testing import Harness

from texzel_finlynq import DIRECT, NEEDED, REPORTS, ext

ROOT = Path(__file__).resolve().parent.parent
URL = "https://money.example.test"
ACCOUNTS = [{"id": 7, "name": "Cash", "currency": "USD", "balance": 250.004, "isInvestment": False},
            {"id": 9, "name": "Shares", "currency": "USD", "balance": 1000, "isInvestment": True}]


class FakeFinlynq:
    def __init__(self):
        self.calls, self.asked, self.rows, self.tools = [], [], {}, set(NEEDED)  # the harness writes each request to `calls`
        self.answer: httpx.Response | None = None
        self.accounts, self.transfers = ACCOUNTS, []

    def match(self, request: httpx.Request) -> httpx.Response:
        assert str(request.url) == URL + "/api/mcp"
        if self.answer is not None:
            return self.answer
        body = json.loads(request.content)
        if body["method"] == "tools/list":
            return self.reply({"tools": [{"name": n} for n in sorted(self.tools)]})
        name, args = body["params"]["name"], body["params"]["arguments"]
        self.asked.append((name, args))
        got = getattr(self, name)(args)
        return self.reply({"content": [{"type": "text", "text": got if isinstance(got, str) else json.dumps({"success": True, "data": got})}]})

    @staticmethod
    def reply(result):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": result})

    def get_account_balances(self, args):
        return {"accounts": self.accounts}

    def manage_transactions(self, args):
        if args["op"] == "delete":
            return {"message": "Transaction #101 deleted"} if args["expected"]["payee"] == "Corner Cafe" else "Error: Refusing to delete transaction #101: you said payee"
        if args["op"] == "update":
            return {"message": f"Transaction #{args['id']} updated", "fieldsUpdated": ["category_id"]} if args["id"] == 101 else f"Error: Transaction #{args['id']} not found"
        row = args["transactions"][0]
        acct = next((a for a in ACCOUNTS if a["id"] == row.get("account_id") or a["name"] == row.get("account")), None)
        if acct is None:
            return {"imported": 0, "failed": 1, "results": [{"index": 0, "success": False, "message": f'Account not found: "{row.get("account")}".'}]}
        info = {"id": acct["id"], "name": acct["name"]}
        if row["external_id"] in self.rows:
            return {"imported": 0, "results": [{"index": 0, "success": True, "alreadyRecorded": True, "transactionId": 101, "resolvedAccount": info}]}
        self.rows[row["external_id"]] = row
        return {"imported": 1, "results": [{"index": 0, "success": True, "transactionId": 101, "resolvedAccount": info}]}

    def manage_transfers(self, args):
        if args["op"] == "delete":
            if args["transactionId"] != 201:
                return "Error: No transfer pair found for the given linkId/transactionId"
            if "confirmation_token" not in args:
                return {"preview": True, "summary": {}, "confirmationToken": "tok"}
            assert args["confirmation_token"] == "tok"
            self.deleted = True
            return {"message": "Transfer deleted (2 rows)"}
        if args["op"] == "update":
            return {"message": "Transfer updated"}
        if args["toAccount"] == "Nope":
            return 'Error: Destination account "Nope" not found.'
        self.transfers.append(args)
        return {"linkId": "l1", "fromTransactionId": 201, "toTransactionId": 202, "message": f"Transferred {args['amount']} USD from {args['fromAccount']} to {args['toAccount']}"}

    deleted = False

    def get_categories(self, args):
        return [{"id": 31, "name": "Food", "type": "E"}, {"id": 32, "name": "Home", "type": "E"}]

    def manage_splits(self, args):
        return [] if args["op"] == "list" else {"message": f"Replaced with {len(args['splits'])} splits"}

    def portfolio_record_entry(self, args):
        self.transfers.append(args | {"toAccount": "", "amount": args.get("amount", 1)})
        return {"message": "Recorded"}

    def direct(self, args):
        return [{"id": 4, "name": "Car", "conditions": {"all": [{"field": "payee", "op": "contains", "value": "Corner Cafe"}]}}] if args.get("op") == "list" else {"id": 4, "message": "ok"}

    manage_budgets = manage_subscriptions = manage_accounts = manage_categories = manage_holdings = manage_loans = manage_rules = direct

    def get_weekly_recap(self, args):
        tag = lambda n: {"amount": n, "currency": "USD", "type": "reporting"}  # noqa: E731
        return {"weekStart": "2026-12-07", "weekEnd": "2026-12-13", "reportingCurrency": "USD", "spending": {"total": tag(1234.5), "previousWeekTotal": tag(95)}, "income": tag(0), "netCashFlow": tag(-1234.5)}

    def get_spending_trends(self, args):
        return {"totalsByPeriod": []}

    def get_portfolio_returns(self, args):
        return {"days": ["x" * 100] * 3000}

    def get_fx_rate(self, args):
        return {"rate": 0.92, "asked": args}

    def get_income_statement(self, args):
        return {"reportingCurrency": "USD", "rows": [{"category": "Salary", "category_type": "I", "total": 3000, "count": 1},
                                                     {"category": "Eating out", "category_type": "E", "total": -80.5, "count": 6}, {"category": "Returns", "category_type": "E", "total": 20, "count": 1}]}

    def get_net_worth(self, args):
        return {"reportingCurrency": "USD", "total": {k: {"amount": v, "currency": "USD", "type": "reporting"} for k, v in (("assets", 1250), ("liabilities", -200), ("net", 1050))}}

    def manage_goals(self, args):
        return self.goal_rows if args == {"op": "list"} else {"id": 1, "message": "ok"}

    goal_rows = [{"id": 1, "name": "Holiday", "target_amount": "1000", "currency": "USD", "deadline": None, "currentAmount": 400, "remaining": 600, "monthlyNeeded": 0}]

    def get_spotlight_items(self, args):
        return {"items": [{"type": "overspent_budget", "severity": "warning", "title": "Eating out over budget", "description": "$90.00 of $80.00", "amount": 10},
                          {"type": "uncategorized", "severity": "info", "title": "3 uncategorized transaction(s)"}]}

    def search_transactions(self, args):
        if "tags" in args:
            rows = [t for t in self.transfers if args["tags"] in t["tags"] and args.get("start_date") in (None, t.get("date"))]
            return {"results": [r for t in rows for r in ({"id": 202, "amount": t["amount"]}, {"id": 201, "amount": -t["amount"]})]}
        return {"count": 1, "results": [{"id": 101, "date": "2026-12-01", "payee": "Corner Cafe", "amount": -12.5, "currency": "USD", "account": "Cash", "category": None, "note": None}]}

    def get_budget_summary(self, args):
        return {"month": args["month"], "reportingCurrency": "USD", "spending": [
            {"group": "Home", "by_group": True, "budgeted": 900, "spent": 850, "left": 50, "lines": [{"category": "Rent", "budgeted": 0, "actual": 850, "left": 0}]},
            {"group": "Food", "by_group": False, "budgeted": 200, "spent": 80, "left": 120, "lines": [{"category": "Eating out", "budgeted": 200, "actual": 80, "left": 120}]}]}


@pytest.fixture
def fin():
    return FakeFinlynq()


def harness(fin, **settings) -> Harness:
    h = Harness(ext, root=ROOT, settings={"url": URL, "account": "7", **settings}, secrets={"auth": "pf_test"})
    h.http = fin
    return h


LUNCH = {"kind": "expense", "amount": 12.5, "payee": "Corner Cafe"}


def test_an_expense_goes_out_below_zero_to_the_chosen_account(fin):
    out = harness(fin).action("record_transaction", LUNCH | {"date": "2026-12-01", "note": "Team lunch"})
    assert out == {"id": "101", "saved": True, "account": "Cash", "message": "Saved an expense of 12.5 at Corner Cafe to Cash."}
    name, args = fin.asked[0]
    row = args["transactions"][0]
    assert name == "manage_transactions" and args["op"] == "record" and "dryRun" not in args
    assert (row["amount"], row["account_id"], row["date"], row["note"]) == (-12.5, 7, "2026-12-01", "Team lunch")


def test_income_goes_out_above_zero(fin):
    harness(fin).action("record_transaction", LUNCH | {"kind": "income"})
    assert fin.asked[0][1]["transactions"][0]["amount"] == 12.5


def test_another_currency_keeps_the_sign(fin):
    harness(fin).action("record_transaction", LUNCH | {"currency": "LKR"})
    row = fin.asked[0][1]["transactions"][0]
    assert (row["enteredAmount"], row["enteredCurrency"]) == (-12.5, "LKR")


def test_a_second_try_of_the_same_step_adds_nothing(fin):
    h = harness(fin)
    first, second = (ext.action_handlers["record_transaction"](h._ctx("run-1/step-1"), LUNCH) for _ in range(2))
    assert first["saved"] is True and second["saved"] is False and len(fin.rows) == 1
    assert fin.asked[0][1]["idempotencyKey"] == fin.asked[1][1]["idempotencyKey"]


def test_a_named_account_wins_and_an_unknown_one_is_refused(fin):
    h = harness(fin)
    h.action("record_transaction", LUNCH | {"account": "Cash"})
    assert "account_id" not in fin.asked[0][1]["transactions"][0]
    with pytest.raises(Refused, match="Account not found"):
        h.action("record_transaction", LUNCH | {"account": "Nope"})


def test_no_account_at_all_is_refused_before_any_call(fin):
    with pytest.raises(Refused, match="Name an account"):
        harness(fin, account="").action("record_transaction", LUNCH)
    assert fin.asked == []


@pytest.mark.parametrize("bad", [{"amount": 0}, {"amount": -5}, {"kind": "transfer"}, {"payee": ""}, {"currency": "usd"}])
def test_bad_inputs_never_reach_finlynq(fin, bad):
    with pytest.raises(Exception, match="do not match"):
        harness(fin).action("record_transaction", LUNCH | bad)
    assert fin.asked == []


def test_find_transactions(fin):
    out = harness(fin).action("find_transactions", {"payee": "cafe", "from": "2026-12-01", "to": "2026-12-31"})
    assert fin.asked[0][1] == {"limit": 20, "payee": "cafe", "start_date": "2026-12-01", "end_date": "2026-12-31"}
    assert out["transactions"] == [{"id": "101", "date": "2026-12-01", "payee": "Corner Cafe", "amount": -12.5, "currency": "USD", "account": "Cash", "category": "", "note": ""}]


def test_balances_and_budget(fin):
    h = harness(fin)
    assert h.action("balances", {})["accounts"][0] == {"name": "Cash", "balance": 250.0, "currency": "USD"}
    assert h.action("month_budget", {"month": "2026-12"}) == {"month": "2026-12", "currency": "USD", "lines": [
        {"name": "Home", "budgeted": 900, "spent": 850, "left": 50}, {"name": "Eating out", "budgeted": 200, "spent": 80, "left": 120}]}


def test_the_account_menu_leaves_out_investment_accounts(fin):
    assert [(o.value, o.label) for o in harness(fin).options("account")] == [("7", "Cash (USD)")]


def test_the_address_may_hold_the_mcp_path(fin):
    harness(fin, url=URL + "/api/mcp/").action("balances", {})
    assert len(fin.asked) == 1


def test_the_test_button(fin):
    h = harness(fin)
    assert h.test().state == "ok"
    fin.tools.discard("manage_transactions")
    assert h.test().state == "misconfigured"
    fin.answer = httpx.Response(401, json={"error": "unauthorized"})
    assert h.test().state == "needs_auth"


@pytest.mark.parametrize("answer, error", [
    (httpx.Response(401), NeedsSignIn), (httpx.Response(423), Refused), (httpx.Response(429, headers={"retry-after": "9"}), RateLimited),
    (httpx.Response(429, headers={"retry-after": "soon"}), RateLimited), (httpx.Response(502), TryAgain), (httpx.Response(404), Refused),
    (httpx.Response(302, headers={"location": "/login"}), Refused), (httpx.Response(200, text="<html>"), Refused), (httpx.Response(200, json=[]), Refused),
    (httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "error": {"message": "Tool not found"}}), Refused),
    (FakeFinlynq.reply({"isError": True, "content": [{"type": "text", "text": "bad arguments"}]}), Refused),
    (FakeFinlynq.reply({"content": [{"type": "text", "text": "Error: no"}]}), Refused), (FakeFinlynq.reply({"content": []}), Refused)])
def test_each_failure_says_what_to_do(fin, answer, error):
    fin.answer = answer
    with pytest.raises(error):
        harness(fin).action("balances", {})


MOVE = {"from_account": "Cash", "to_account": "Savings", "amount": 100}
TWO_CURRENCIES = [*ACCOUNTS, {"id": 11, "name": "Rupees", "currency": "LKR", "balance": 5000, "isInvestment": False}]


def test_a_transfer(fin):
    out = harness(fin).action("record_transfer", MOVE | {"date": "2026-12-01", "received": 30000, "note": "Rent"})
    assert out == {"id": "201", "saved": True, "message": "Transferred 100 USD from Cash to Savings"}
    sent = fin.transfers[0]
    assert (sent["op"], sent["receivedAmount"], sent["date"], sent["note"]) == ("record", 30000, "2026-12-01", "Rent")


@pytest.mark.parametrize("extra", [{}, {"date": "2026-12-01"}])
def test_a_second_try_of_a_transfer_adds_nothing_and_another_one_does(fin, extra):
    h, run = harness(fin), ext.action_handlers["record_transfer"]
    first, second = (run(h._ctx("run-1/step-1"), MOVE | extra) for _ in range(2))
    assert first["saved"] is True and second["saved"] is False and first["id"] == second["id"] == "201" and len(fin.transfers) == 1
    assert run(h._ctx("run-2/step-1"), MOVE | extra)["saved"] is True


def test_a_transfer_that_finlynq_refuses_or_does_not_confirm(fin, monkeypatch):
    with pytest.raises(Refused, match="Nope"):
        harness(fin).action("record_transfer", MOVE | {"to_account": "Nope"})
    monkeypatch.setattr(fin, "manage_transfers", lambda args: {})
    with pytest.raises(Refused, match="before you try again"):
        harness(fin).action("record_transfer", MOVE)


def test_an_edit_sends_only_what_changes(fin):
    h = harness(fin)
    assert h.action("edit_transaction", {"id": "101", "category": "Travel"}) == {"id": "101", "message": "Transaction #101 updated"}
    assert fin.asked[0] == ("manage_transactions", {"op": "update", "id": 101, "category": "Travel"})
    with pytest.raises(Refused, match="not found"):
        h.action("edit_transaction", {"id": "5", "note": ""})


def test_an_edit_with_nothing_to_change_or_a_bad_id_never_reaches_finlynq(fin):
    with pytest.raises(Refused, match="Say what to change"):
        harness(fin).action("edit_transaction", {"id": "101"})
    for bad in ({"amount": -5}, {"id": "1; drop"}):
        with pytest.raises(Exception, match="do not match"):
            harness(fin).action("edit_transaction", {"id": "101"} | bad)
    assert fin.asked == []


def test_income_and_spending(fin):
    out = harness(fin).action("income_and_spending", {"from": "2026-12-01", "to": "2026-12-31"})
    assert (out["currency"], out["income"], out["spending"]) == ("USD", 3000, 60.5)
    assert [(c["name"], c["kind"], c["amount"]) for c in out["categories"]] == [("Salary", "income", 3000), ("Eating out", "spending", 80.5), ("Returns", "spending", -20)]


def test_totals_over_several_currencies_are_refused_not_wrong(fin):
    fin.accounts = TWO_CURRENCIES
    h = harness(fin)
    with pytest.raises(Refused, match="more than one currency"):
        h.action("income_and_spending", {"from": "2026-12-01", "to": "2026-12-31"})
    assert h.action("needs_attention", {}) == {"text": "3 uncategorized transaction(s)", "items": [{"title": "3 uncategorized transaction(s)", "severity": "info"}]}


def test_net_worth_goals_and_attention(fin):
    h = harness(fin)
    assert h.action("net_worth", {}) == {"currency": "USD", "assets": 1250, "debts": -200, "net": 1050}
    assert h.action("goals", {}) == {"goals": [{"name": "Holiday", "target": 1000, "now": 400, "left": 600, "monthly": 0, "currency": "USD", "deadline": ""}]}
    fin.goal_rows = []
    assert h.action("goals", {}) == {"goals": []}
    assert [i["title"] for i in h.action("needs_attention", {})["items"]] == ["Eating out over budget", "3 uncategorized transaction(s)"]


def test_a_net_worth_with_parts_missing_is_not_shown_as_zero(fin, monkeypatch):
    monkeypatch.setattr(fin, "get_net_worth", lambda args: {"total": {}})
    with pytest.raises(Refused, match="cannot read"):
        harness(fin).action("net_worth", {})


def test_an_edit_of_the_amount_keeps_the_direction(fin):
    harness(fin).action("edit_transaction", {"id": "101", "amount": 15, "date": "2026-12-02"})
    assert fin.asked[-1] == ("manage_transactions", {"op": "update", "id": 101, "amount": -15, "date": "2026-12-02"})
    assert fin.deleted is False


def test_the_amount_of_a_transfer_side_or_an_investment_or_an_old_entry_is_not_changed(fin, monkeypatch):
    h = harness(fin)
    row = {"id": 201, "amount": -100, "account": "Cash"}
    monkeypatch.setattr(fin, "search_transactions", lambda args: {"results": [row]})
    with pytest.raises(Refused, match="edit_transfer"):
        h.action("edit_transaction", {"id": "201", "amount": 5})
    row["account"] = "Shares"
    with pytest.raises(Refused, match="investment account"):
        h.action("edit_transaction", {"id": "201", "amount": 5})
    with pytest.raises(Refused, match="newest 500"):
        h.action("edit_transaction", {"id": "7", "amount": 5})
    assert not [a for _, a in fin.asked if a.get("op") == "update"] and fin.deleted is False


def test_edit_and_delete_a_transfer(fin):
    h = harness(fin)
    assert h.action("edit_transfer", {"id": "201", "amount": 120, "received": 9})["message"] == "Transfer updated"
    assert fin.asked[-1][1] == {"op": "update", "transactionId": 201, "amount": 120, "receivedAmount": 9}
    with pytest.raises(Refused, match="Say what to change"):
        h.action("edit_transfer", {"id": "201"})
    assert h.action("delete_transfer", {"id": "201"})["message"] == "Transfer deleted (2 rows)" and fin.deleted
    with pytest.raises(Refused, match="No transfer pair"):
        h.action("delete_transfer", {"id": "5"})


def test_a_delete_names_the_payee_so_a_wrong_id_is_refused(fin):
    assert harness(fin).action("delete_transaction", {"id": "101", "payee": "Corner Cafe"})["id"] == "101"
    with pytest.raises(Refused, match="Refusing to delete"):
        harness(fin).action("delete_transaction", {"id": "101", "payee": "Other"})


def test_a_split_takes_the_direction_of_the_transaction_and_exact_categories(fin):
    h = harness(fin)
    h.action("split_transaction", {"id": "101", "parts": [{"category": "food", "amount": 10}, {"category": "Home", "amount": 2.5, "note": "Soap"}]})
    assert fin.asked[-1][1]["splits"] == [{"category_id": 31, "amount": -10}, {"category_id": 32, "amount": -2.5, "note": "Soap"}]
    with pytest.raises(Refused, match="Foods"):
        h.action("split_transaction", {"id": "101", "parts": [{"category": "Foods", "amount": 10}, {"category": "Home", "amount": 2.5}]})


@pytest.mark.parametrize("inputs, want", [
    ({"kind": "buy", "holding": "VEQT", "quantity": 2}, {"entry_type": "buy", "account": "Shares", "holding": "VEQT", "qty": 2, "totalCost": 100}),
    ({"kind": "sell", "holding": "VEQT", "quantity": 2}, {"entry_type": "sell", "account": "Shares", "holding": "VEQT", "qty": 2, "totalProceeds": 100}),
    ({"kind": "dividend", "currency": "USD", "holding": "VEQT"}, {"entry_type": "income_expense", "account": "Shares", "incomeType": "dividend", "currency": "USD", "amount": 100, "relatedHolding": "VEQT"}),
    ({"kind": "fee", "currency": "USD"}, {"entry_type": "income_expense", "account": "Shares", "incomeType": "fee", "currency": "USD", "amount": -100}),
    ({"kind": "deposit", "other_account": "Cash"}, {"entry_type": "deposit", "sourceAccount": "Cash", "destAccount": "Shares", "amount": 100}),
    ({"kind": "withdrawal", "other_account": "Cash"}, {"entry_type": "withdrawal", "sourceAccount": "Shares", "destAccount": "Cash", "amount": 100})])
def test_investment_entries_once_each(fin, inputs, want):
    h, run = harness(fin), ext.action_handlers["record_investment"]
    first, second = (run(h._ctx("run-1/step-1"), {"account": "Shares", "amount": 100} | inputs) for _ in range(2))
    assert first["saved"] is True and second["saved"] is False
    sent = [a for n, a in fin.asked if n == "portfolio_record_entry"]
    assert len(sent) == 1 and {k: v for k, v in sent[0].items() if k != "tags"} == want


@pytest.mark.parametrize("kind", ["buy", "dividend", "deposit"])
def test_an_investment_entry_with_parts_missing_never_reaches_finlynq(fin, kind):
    with pytest.raises(Refused, match="needs"):
        harness(fin).action("record_investment", {"kind": kind, "account": "Shares", "amount": 100})
    assert fin.asked == []


DAY = "2026-12-01"
DIRECT_CASES = {
    "set_budget": ({"category": "Food", "month": "2026-12", "amount": 0}, {"category": "Food", "month": "2026-12", "amount": 0}),
    "add_goal": ({"name": "Car", "type": "savings", "target": 5}, {"name": "Car", "type": "savings", "target_amount": 5}),
    "edit_goal": ({"goal": "Car", "target": 6, "new_name": "Bike"}, {"goal": "Car", "target_amount": 6, "name": "Bike"}),
    "delete_goal": ({"goal": "Car"}, {"goal": "Car"}),
    "add_subscription": ({"name": "Music", "amount": 5, "cadence": "monthly", "next_date": DAY, "note": "x"}, {"name": "Music", "amount": 5, "cadence": "monthly", "next_billing_date": DAY, "notes": "x"}),
    "edit_subscription": ({"id": 4, "status": "paused"}, {"id": 4, "status": "paused"}),
    "delete_subscription": ({"name": "Music"}, {"name": "Music"}),
    "add_account": ({"name": "Card", "type": "debt"}, {"name": "Card", "type": "L"}),
    "edit_account": ({"account": "Card", "new_name": "Visa"}, {"account": "Card", "name": "Visa"}),
    "add_category": ({"name": "Pets", "type": "expense"}, {"name": "Pets", "type": "E"}),
    "rename_category": ({"name": "Pets", "new_name": "Cat"}, {"name": "Pets", "new_name": "Cat"}),
    "add_holding": ({"name": "Coin", "account": "Shares", "crypto": True}, {"name": "Coin", "account": "Shares", "isCrypto": True}),
    "add_loan": ({"name": "Bike", "principal": 100, "annual_rate": 0, "start_date": DAY}, {"name": "Bike", "principal": 100, "annual_rate": 0, "start_date": DAY}),
    "edit_loan": ({"id": 4, "extra_payment": 0}, {"id": 4, "extra_payment": 0}),
    "record_loan_interest": ({"loan_id": 4, "period_date": DAY}, {"loan_id": 4, "period_date": DAY}),
    "add_rule": ({"payee": "Shop", "category": "Food"}, {"match_payee": "Shop", "assign_category": "Food"}),
    "delete_rule": ({"id": 4}, {"id": 4}),
}


@pytest.mark.parametrize("action", sorted(DIRECT))
def test_each_direct_action_sends_the_names_that_finlynq_knows(fin, action):
    inputs, want = DIRECT_CASES[action]
    out = harness(fin).action(action, inputs)
    tool, fixed, _ = DIRECT[action]
    assert fin.asked[-1] == (tool, want | fixed) and out["message"] == "ok"


def test_a_second_rule_or_loan_and_an_empty_edit_are_refused(fin):
    h = harness(fin)
    for action, inputs in (("add_rule", {"payee": "corner cafe", "category": "Food"}), ("add_loan", DIRECT_CASES["add_loan"][0] | {"name": "car"})):
        with pytest.raises(Refused, match="already has one"):
            h.action(action, inputs)
    with pytest.raises(Refused, match="Say what to change"):
        h.action("edit_loan", {"id": 4})


def test_find_by_account_and_tag(fin):
    h = harness(fin)
    h.action("find_transactions", {"account": "cash", "tag": "trip"})
    assert fin.asked[-1][1] == {"limit": 20, "tags": "trip", "account_id": 7}
    with pytest.raises(Refused, match="exact name"):
        h.action("find_transactions", {"account": "Nope"})


def test_reports(fin):
    h = harness(fin)
    assert h.action("report", {"name": "exchange_rate", "options": {"from": "USD", "to": "EUR"}}) == {"name": "exchange_rate", "data": {"rate": 0.92, "asked": {"from": "USD", "to": "EUR"}}}
    assert h.action("report", {"name": "categories"})["data"]["items"][0]["name"] == "Food"
    with pytest.raises(Refused, match="too long"):
        h.action("report", {"name": "investment_returns"})
    with pytest.raises(Exception, match="do not match"):
        h.action("report", {"name": "manage_accounts"})


@pytest.mark.parametrize("name", [n for n, (_, fixed) in REPORTS.items() if "op" in fixed])
def test_a_report_can_never_be_turned_into_a_change(fin, name):
    harness(fin).action("report", {"name": name, "options": {"op": "delete", "transaction_id": 1}})
    assert fin.asked[-1][1]["op"] == REPORTS[name][1]["op"] in ("list", "rules")


def test_trends_over_several_currencies_are_refused(fin):
    harness(fin).action("report", {"name": "spending_trends", "options": {"period": "monthly"}})
    fin.accounts = TWO_CURRENCIES
    with pytest.raises(Refused, match="more than one currency"):
        harness(fin).action("report", {"name": "spending_trends", "options": {"period": "monthly"}})


def test_the_weekly_recap(fin, monkeypatch):
    out = harness(fin).action("weekly_recap", {"date": "2026-12-13"})
    assert (out["from"], out["spent"], out["left"]) == ("2026-12-07", 1234.5, -1234.5)
    assert out["text"].splitlines() == ["Spent: 1,234.50 USD", "Spent the week before: 95.00 USD", "Income: 0.00 USD", "Left over: -1,234.50 USD"]
    monkeypatch.setattr(fin, "get_weekly_recap", lambda args: {"income": None})
    with pytest.raises(Refused, match="cannot read"):
        harness(fin).action("weekly_recap", {})
