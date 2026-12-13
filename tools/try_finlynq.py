#!/usr/bin/env python3
"""Tries the Finlynq extension against a real Finlynq server. It saves nothing: the one entry goes out with Finlynq's own `dryRun`.

    FINLYNQ_URL=https://money.example.com FINLYNQ_API_KEY=... .venv/bin/python tools/try_finlynq.py

It prints counts and states only, never a balance, a payee or the key.
"""

import datetime as dt
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src" / "finlynq" / "src"))
import texzel_finlynq as fin  # noqa: E402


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
        if options:
            row = {"amount": -1, "payee": "Texzel test", "account_id": int(options[0].value), "external_id": "texzel-try"}
            out = fin.call(ctx, "manage_transactions", {"op": "record", "dryRun": True, "transactions": [row]})
            got = (out.get("results") or [{}])[0]
            print("dry run entry accepted:", got.get("success"), "| saved:", out.get("imported"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
