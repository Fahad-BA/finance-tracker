#!/usr/bin/env python3
"""Import a Buddy Budgeting export (CSV or JSON) into data.json.

Usage:
    python3 import_buddy.py buddy-export.csv            # preview only
    python3 import_buddy.py buddy-export.csv --apply    # write to data.json

Column names are matched flexibly (date/amount/merchant|title|name/
category/note/type, Arabic equivalents included). Duplicates
(same date + amount + merchant) are skipped. Nothing is uploaded anywhere.
"""
import csv, json, os, secrets, sys
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data.json")
FIELDS = {
    "date": ["date", "التاريخ", "day"],
    "amount": ["amount", "المبلغ", "value", "sum"],
    "merchant": ["merchant", "title", "name", "الجهة", "العنوان", "description", "الوصف"],
    "category": ["category", "التصنيف", "التصنيف "],
    "note": ["note", "notes", "ملاحظة", "comment"],
    "kind": ["type", "kind", "النوع"],
}

def pick(row, names):
    low = {str(k).strip().lower(): v for k, v in row.items()}
    for n in names:
        if n.lower() in low and str(low[n.lower()]).strip() != "":
            return str(low[n.lower()]).strip()
    return ""

def norm_date(s):
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%Y/%m/%d", "%d-%m-%Y"):
        try: return datetime.strptime(s[:10], fmt).date().isoformat()
        except ValueError: continue
    return None

def rows_from(path):
    if path.lower().endswith(".json"):
        d = json.load(open(path, encoding="utf-8"))
        return d if isinstance(d, list) else d.get("transactions", [])
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))

def main():
    if len(sys.argv) < 2:
        print(__doc__); return 1
    apply = "--apply" in sys.argv
    data = json.load(open(DATA, encoding="utf-8")) if os.path.exists(DATA) else {"transactions": [], "basics": []}
    seen = {(t.get("date"), round(float(t.get("amount", 0)), 2), t.get("merchant")) for t in data["transactions"]}
    added = skipped = 0
    for row in rows_from(sys.argv[1]):
        date = norm_date(pick(row, FIELDS["date"]))
        try: amount = abs(float(pick(row, FIELDS["amount"]).replace(",", "")))
        except ValueError: amount = 0
        if not date or not amount:
            skipped += 1; continue
        merchant = pick(row, FIELDS["merchant"]) or "Buddy"
        if (date, round(amount, 2), merchant) in seen:
            skipped += 1; continue
        kind_raw = pick(row, FIELDS["kind"]).lower()
        kind = "income" if kind_raw in ("income", "دخل", "in") else "expense"
        tx = {"id": secrets.token_hex(6), "amount": amount, "merchant": merchant[:80],
              "date": date, "kind": kind,
              "category": pick(row, FIELDS["category"]) or ("دخل" if kind == "income" else "غير مصنف"),
              "note": pick(row, FIELDS["note"])[:200]}
        print(("ADD " if apply else "WOULD ADD "), tx["date"], tx["amount"], tx["merchant"], tx["category"])
        if apply: data["transactions"].append(tx)
        seen.add((date, round(amount, 2), merchant)); added += 1
    if apply:
        json.dump(data, open(DATA, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"{'Imported' if apply else 'Preview'}: {added} new, {skipped} skipped (duplicate/invalid)."
          + ("" if apply else " Re-run with --apply to write."))
    return 0

if __name__ == "__main__":
    sys.exit(main())
