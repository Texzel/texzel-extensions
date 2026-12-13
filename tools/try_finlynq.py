#!/usr/bin/env python3
"""Tries the Finlynq extension against a real Finlynq server. It saves nothing: the one entry goes out with Finlynq's own `dryRun`.

    FINLYNQ_URL=https://money.example.com FINLYNQ_API_KEY=... .venv/bin/python tools/try_finlynq.py

It prints counts and states only, never a balance, a payee or the key.
"""

import datetime as dt
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src" / "finlynq" / "src"))
import texzel_finlynq as fin  # noqa: E402

rpc = fin.rpc


def patient(*args):
    """Finlynq limits the requests of one minute, and this check sends many. It waits and goes on, as Texzel does."""
    for _ in range(5):
        try:
            return rpc(*args)
        except fin.RateLimited as e:
            print(f"(Finlynq asks for a pause of {e.after} seconds)", flush=True)
            time.sleep(e.after + 1)
    return rpc(*args)


fin.rpc = patient


def main() -> int:
    url, key = os.environ.get("FINLYNQ_URL", ""), os.environ.get("FINLYNQ_API_KEY", "")
    if not url.startswith("https://") or not key:
        print("Set FINLYNQ_URL (https) and FINLYNQ_API_KEY.", file=sys.stderr)
        return 2
    with httpx.Client(headers={"Authorization": f"Bearer {key}"}, timeout=30) as http:
        ctx = SimpleNamespace(http=http, settings={"url": url}, idempotency_key="try")
        print("test:", fin.test(ctx).state)
        options = fin.accounts(ctx)
        print("accounts in the menu:", len(options), "| with a name:", sum(not o.label.startswith("No name") for o in options))
        print("balances:", len(fin.balances(ctx, {})["accounts"]))
        found = fin.find_transactions(ctx, {"limit": 5})["transactions"]
        print("transactions:", len(found), "| with a payee:", sum(bool(t["payee"]) for t in found))
        print("budget lines this month:", len(fin.month_budget(ctx, {"month": f"{dt.date.today():%Y-%m}"})["lines"]))
        today = dt.date.today()
        for name, inputs, count in (("income_and_spending", {"from": f"{today:%Y-%m}-01", "to": f"{today:%Y-%m-%d}"}, "categories"), ("net_worth", {}, None),
                                    ("goals", {}, "goals"), ("needs_attention", {}, "items"), ("weekly_recap", {}, None)):
            try:
                out = getattr(fin, name)(ctx, inputs)
                print(f"{name}:", len(out[count]) if count else "ok")
            except fin.Refused as e:
                print(f"{name}: refused, {e}")
        needs = {"spending_trends": {"period": "monthly"}, "exchange_rate": {"from": "USD", "to": "EUR"}, "convert": {"amount": 1, "from": "USD", "to": "EUR"}, "suggest_category": {"payee": "Cafe"}}
        skipped = {"splits", "budget_rules", "loan_schedule", "holding"}  # each needs an id or a name from your books
        for name in sorted(set(fin.REPORTS) - skipped):
            try:
                fin.report(ctx, {"name": name, "options": needs.get(name, {})})
                print(f"report {name}: ok")
            except fin.Refused as e:
                print(f"report {name}: refused, {e}")
        if options:
            row = {"amount": -1, "payee": "Texzel test", "account_id": int(options[0].value), "external_id": "texzel-try"}
            out = fin.call(ctx, "manage_transactions", {"op": "record", "dryRun": True, "transactions": [row]})
            got = (out.get("results") or [{}])[0]
            print("dry run entry accepted:", got.get("success"), "| saved:", out.get("imported"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
