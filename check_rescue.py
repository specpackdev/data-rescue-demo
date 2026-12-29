#!/usr/bin/env python3
"""Independent check for the Data Rescue demo - it does not import the cleaner.

Verifies invariants of out/catalog_clean.csv against catalog_raw.csv:
  1. no duplicate SKUs, every raw SKU appears exactly once across clean+quarantine
  2. every price is plain 2-decimal, every date ISO and real, emails lowercase+valid
  3. money conservation: the sum of cleaned prices equals the sum of the raw
     prices the cleaner could parse (nothing invented, nothing lost)
  4. NEGATIVE CONTROL: a corrupted copy of the output must fail the same checks,
     proving the checks can fail.
Exit code 0 only if every check passes.
"""
import ast
import csv
import datetime as dt
import re
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

HERE = Path(__file__).resolve().parent
RAW = HERE / "catalog_raw.csv"
CLEAN = HERE / "out" / "catalog_clean.csv"
QUAR = HERE / "out" / "quarantine.csv"
ok = True


def check(cond, label):
    global ok
    print(("PASS " if cond else "FAIL ") + label)
    ok = ok and cond


def load_clean(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


clean = load_clean(CLEAN)
with open(RAW, newline="") as f:
    raw = list(csv.DictReader(f))
with open(QUAR, newline="") as f:
    quar = list(csv.DictReader(f))

# 1. keys
skus = [r["sku"] for r in clean]
check(len(skus) == len(set(skus)), "no duplicate SKU in clean output")
raw_skus = {r["sku"].strip() for r in raw if r["sku"].strip()}
got = set(skus)
check(got <= raw_skus, "every clean SKU exists in the raw input (nothing invented)")
quar_skus = {re.search(r"'sku': '([^']*)'", q["raw_row"]).group(1)
             for q in quar} - {""}
check(got | quar_skus == raw_skus,
      "every keyable raw SKU is accounted for (clean or quarantine)")

# 2. field shapes
check(all(re.fullmatch(r"\d+\.\d{2}", r["price"]) or r["price"] == ""
          for r in clean), "prices are plain 2-decimal or empty")
bad_dates = []
for r in clean:
    try:
        dt.date.fromisoformat(r["updated"])
    except ValueError:
        bad_dates.append(r["updated"])
check(not bad_dates, f"dates are ISO and real {bad_dates or ''}")
check(all(r["email"] == r["email"].lower() for r in clean), "emails lowercase")
check(all(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", r["email"]) or r["email"] == ""
          for r in clean), "emails valid or empty")


# 3. money conservation
def price(s):
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


raw_sum = Decimal(0)
conflicts = []
unkeyable_sum = Decimal(0)
for r in raw:
    p = price(re.sub(r"[^\d.]", "", r["price"]))
    if p is None:
        continue
    if not r["sku"].strip():
        unkeyable_sum += p
        continue
    ps = {q for q in (price(re.sub(r"[^\d.]", "", x["price"]))
                      for x in raw if x["sku"].strip() == r["sku"].strip())
          if q is not None}
    if len(ps) > 1:
        conflicts.append(r["sku"])

# sum each keyable SKU once
raw_sum = Decimal(0)
for sku in raw_skus:
    ps = {p for p in (price(re.sub(r"[^\d.]", "", r["price"]))
                      for r in raw if r["sku"].strip() == sku) if p is not None}
    raw_sum += sum(ps)
quar_sum = sum(p for p in (price(re.sub(r"[^\d.]", "",
                                      str(ast.literal_eval(q["raw_row"]).get("price", ""))))
                           for q in quar) if p is not None)
clean_sum = sum(price(r["price"]) for r in clean if r["price"])
check(not conflicts, f"duplicate rows agree on price {conflicts or ''}")
check(abs(raw_sum + unkeyable_sum - quar_sum - clean_sum) < Decimal("0.011"),
      f"money conserved: keyable {raw_sum} + unkeyable {unkeyable_sum} "
      f"- quarantined {quar_sum} == clean {clean_sum}")

# 4. negative control: break the output, the same shape checks must fail
broken = [dict(r) for r in clean]
broken[0]["price"] = "12,50"
broken.append(dict(broken[1]))
broken[2]["updated"] = "2024-13-40"
dup = len({r["sku"] for r in broken}) != len(broken)
bad_price = not all(re.fullmatch(r"\d+\.\d{2}", r["price"]) or r["price"] == ""
                    for r in broken)
try:
    dt.date.fromisoformat(broken[2]["updated"])
    bad_date = False
except ValueError:
    bad_date = True
check(dup and bad_price and bad_date, "negative control: corrupted copy is rejected")

print("\nRESULT:", "ALL CHECKS PASS" if ok else "CHECKS FAILED")
sys.exit(0 if ok else 1)
