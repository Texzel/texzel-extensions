"""The Finlynq extension against a small stand-in for Finlynq's MCP endpoint. The answers have the shape that Finlynq's own source gives."""

import json
from pathlib import Path

import httpx
import pytest
from texzel_ext import NeedsSignIn, RateLimited, Refused, TryAgain
from texzel_ext.testing import Harness

from texzel_finlynq import NEEDED, ext

ROOT = Path(__file__).resolve().parent.parent
URL = "https://money.example.test"
ACCOUNTS = [{"id": 7, "name": "Cash", "currency": "USD", "balance": 250.004, "isInvestment": False},
            {"id": 9, "name": "Shares", "currency": "USD", "balance": 1000, "isInvestment": True}]


class FakeFinlynq:
    def __init__(self):
        self.calls, self.asked, self.rows, self.tools = [], [], {}, set(NEEDED)  # the harness writes each request to `calls`
        self.answer: httpx.Response | None = None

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
        return {"accounts": ACCOUNTS}

    def manage_transactions(self, args):
        row = args["transactions"][0]
        acct = next((a for a in ACCOUNTS if a["id"] == row.get("account_id") or a["name"] == row.get("account")), None)
        if acct is None:
            return {"imported": 0, "failed": 1, "results": [{"index": 0, "success": False, "message": f'Account not found: "{row.get("account")}".'}]}
        info = {"id": acct["id"], "name": acct["name"]}
        if row["external_id"] in self.rows:
            return {"imported": 0, "results": [{"index": 0, "success": True, "alreadyRecorded": True, "transactionId": 101, "resolvedAccount": info}]}
        self.rows[row["external_id"]] = row
        return {"imported": 1, "results": [{"index": 0, "success": True, "transactionId": 101, "resolvedAccount": info}]}

    def search_transactions(self, args):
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
