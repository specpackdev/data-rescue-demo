#!/usr/bin/env python3
"""Data Rescue demo: clean a messy catalog CSV and report every fix.

Pure stdlib (python3.12+). Run:  python3 clean_catalog.py
Writes out/catalog_clean.csv, out/quarantine.csv, out/rescue_report.md

Rules
  - whitespace is trimmed and collapsed everywhere
  - SKU is the key: exact duplicates collapse to one row; rows that disagree on
    a field keep the most complete version (non-empty wins, cleaned wins)
  - rows with no SKU cannot be keyed -> quarantine with a reason
  - price: "$1,299.00", "1299", "USD 45.50", "1,299.50", "12.5" -> Decimal 2dp;
    unparseable values ("N/A") are kept as empty price and flagged, not invented
  - dates: 2024-03-01, 03/02/2024, "1 Mar 2024", 2024-3-5 -> ISO YYYY-MM-DD;
    impossible dates (2024-13-40) are quarantined
  - email: lowercased and trimmed; "bob[at]acme.com" is not silently fixed ->
    flagged in the report
  - stock: "seven" -> empty + flagged; empty stays empty
"""
import csv
import datetime as dt
import re
import sys
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path

HERE = Path(__file__).resolve().parent
RAW = HERE / "catalog_raw.csv"
OUT = HERE / "out"

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun",
     "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def norm(s):
    return re.sub(r"\s+", " ", (s or "").strip())


def parse_price(s):
    t = norm(s).replace("USD", "").replace("$", "").replace(" ", "")
    if not t:
        return None
    if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", t):
        t = t.replace(",", "")
    elif re.fullmatch(r"\d+,\d+", t):
        t = t.replace(",", ".")
    try:
        return Decimal(t).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


def parse_date(s):
    t = norm(s)
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y"):
        try:
            return dt.datetime.strptime(t, fmt).date().isoformat()
        except ValueError:
            pass
    m = re.fullmatch(r"(\d{1,2})\s+([A-Za-z]{3,9})\s+(\d{4})", t)
    if m and m.group(2)[:3].lower() in MONTHS:
        try:
            return dt.date(int(m.group(3)), MONTHS[m.group(2)[:3].lower()],
                           int(m.group(1))).isoformat()
        except ValueError:
            return None
    return None


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def main():
    OUT.mkdir(exist_ok=True)
    with RAW.open(newline="") as f:
        rows = list(csv.DictReader(f))

    fixes = Counter()
    flags = []            # (sku, field, value, reason)
    clean = {}            # sku -> row
    quarantine = []       # (raw_row, reason)

    for raw in rows:
        r = {k: norm(v) for k, v in raw.items()}
        if not r["sku"]:
            quarantine.append((raw, "no SKU - cannot be keyed"))
            continue

        price = parse_price(r["price"])
        if price is None:
            if r["price"]:
                fixes["price unparseable -> left empty"] += 1
                flags.append((r["sku"], "price", r["price"], "unparseable"))
            price_s = ""
        else:
            price_s = f"{price}"
            if price_s != r["price"]:
                fixes["price normalized"] += 1

        date = parse_date(r["updated"])
        if date is None:
            quarantine.append((raw, f"impossible date {r['updated']!r}"))
            continue
        if date != r["updated"]:
            fixes["date normalized"] += 1

        email = r["email"].lower().replace(" ", "")
        if email != r["email"]:
            fixes["email normalized"] += 1
        if not EMAIL_RE.match(email):
            flags.append((r["sku"], "email", r["email"], "not a valid address"))
            email_fixed = ""
        else:
            email_fixed = email

        stock = r["stock"]
        if stock and not stock.isdigit():
            flags.append((r["sku"], "stock", stock, "not a number -> left empty"))
            fixes["stock non-numeric -> left empty"] += 1
            stock = ""

        row = {"sku": r["sku"], "name": r["name"], "price": price_s,
               "updated": date, "email": email_fixed, "stock": stock}

        if r["sku"] in clean:
            fixes["duplicate SKU merged"] += 1
            old = clean[r["sku"]]
            for k, v in row.items():
                if not old[k] and v:
                    old[k] = v
        else:
            clean[r["sku"]] = row

    keys = ["sku", "name", "price", "updated", "email", "stock"]
    with (OUT / "catalog_clean.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        for sku in sorted(clean):
            w.writerow(clean[sku])

    with (OUT / "quarantine.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["raw_row", "reason"])
        for raw, reason in quarantine:
            w.writerow([dict(raw), reason])

    lines = ["# Data Rescue report", "",
             f"input rows: {len(rows)}  ->  clean: {len(clean)}  "
             f"quarantined: {len(quarantine)}", "", "## Fixes applied", ""]
    lines += [f"- {k}: {v}" for k, v in sorted(fixes.items())] or ["- none"]
    lines += ["", "## Flagged (kept, but a human should look)", ""]
    lines += [f"- {sku} {field}={val!r}: {why}" for sku, field, val, why in flags] \
        or ["- none"]
    lines += ["", "## Quarantined", ""]
    lines += [f"- {reason}: {dict(raw)}" for raw, reason in quarantine] \
        or ["- none"]
    (OUT / "rescue_report.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    sys.exit(main())
