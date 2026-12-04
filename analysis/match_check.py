"""Check match.py against labels_dev.csv.

Run:  python analysis/match_check.py

HARNESS, NOT PIPELINE CODE. Matching needs supplier name, tax number, branch
text and any quoted order number. In the real pipeline those come from
extract.py, which needs an API key. So that match.py can be exercised now, this
file pulls the same four things off the ingested lines with fixed label cues
("Մատակարար:", "Поставщик:", "Supplier:", ...). That only works on documents
that already have text: the 9 scans and photos need the vision model and are
reported as not-yet-checkable rather than skipped silently.

Replace _harvest() with extract.py once a key is available; everything below it
is the real matcher.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from arev_ap.ingest import Document, ingest_folder  # noqa: E402
from arev_ap.match import Reference, match_branch, match_po, match_vendor  # noqa: E402
from arev_ap.normalize import to_date  # noqa: E402

INVOICES = Path("data/part2/invoices")
REFERENCE = Path("data/part2")
LABELS = Path("data/part2/labels_dev.csv")

SUPPLIER_CUES = ("մատակարար", "поставщик", "supplier", "seller")
BRANCH_CUES = ("մասնաճյուղ", "филиал", "branch")
TIN_CUES = ("հվհհ", "инн", "tin", "tax")
PO_PATTERN = re.compile(r"\b((?:PO|CT)-\d{4}-\d+)\b", re.IGNORECASE)
DATE_CUES = ("ամսաթիվ", "дата", "date")


def _after_cue(line: str) -> str:
    return re.split(r"[:：]", line, maxsplit=1)[-1].strip()


def _harvest(doc: Document) -> dict[str, str | None]:
    """Stand-in for extract.py: pull the four match inputs off the text lines."""
    found: dict[str, str | None] = {
        "supplier_name": None, "supplier_tin": None,
        "branch_text": None, "quoted_po": None, "invoice_date": None,
    }
    texts = [line.text for line in doc.text_lines]

    for text in texts:
        low = text.casefold()
        if found["supplier_name"] is None and any(c in low for c in SUPPLIER_CUES):
            found["supplier_name"] = _after_cue(text)
        if found["branch_text"] is None and any(c in low for c in BRANCH_CUES):
            found["branch_text"] = _after_cue(text)
        if found["supplier_tin"] is None and any(c in low for c in TIN_CUES):
            digits = re.search(r"\d{6,}", text)
            if digits:
                found["supplier_tin"] = digits.group(0)
        if found["quoted_po"] is None:
            po = PO_PATTERN.search(text)
            if po:
                found["quoted_po"] = po.group(1).upper()
        if found["invoice_date"] is None and any(c in low for c in DATE_CUES):
            found["invoice_date"] = text

    # Letterhead fallback: the first line of an invoice is the supplier's name.
    if found["supplier_name"] is None and texts:
        found["supplier_name"] = texts[0]
    return found


def main() -> None:
    if not LABELS.exists():
        sys.exit(f"missing {LABELS}")
    labels = pd.read_csv(LABELS, dtype=str).fillna("").set_index("file")
    ref = Reference.load(REFERENCE)

    rows, unreadable = [], []
    for doc in ingest_folder(INVOICES):
        name = Path(doc.path).name
        if name not in labels.index:
            continue
        if not doc.text_lines:
            unreadable.append(name)
            continue

        want = labels.loc[name]
        got = _harvest(doc)
        when = to_date(got["invoice_date"])

        vendor = match_vendor(got["supplier_name"], got["supplier_tin"], ref)
        # Second pass with the tax number withheld, to see what the name
        # matching alone can do across Armenian, Russian and English spellings.
        name_only = match_vendor(got["supplier_name"], None, ref)
        branch = match_branch(got["branch_text"])
        po = match_po(got["quoted_po"], vendor.value, branch.value, when, ref)

        rows.append({
            "file": name,
            "vendor_want": want["vendor_id"] or "(none)",
            "vendor_got": vendor.value or "(none)",
            "vendor_ok": (vendor.value or "") == (want["vendor_id"] or ""),
            "name_only_got": name_only.value or "(none)",
            "name_only_ok": (name_only.value or "") == (want["vendor_id"] or ""),
            "branch_want": want["branch_id"] or "(none)",
            "branch_got": branch.value or "(none)",
            "branch_ok": (branch.value or "") == (want["branch_id"] or ""),
            "po_want": want["po_or_contract"] or "(none)",
            "po_got": po.value or "(none)",
            "po_ok": (po.value or "") == (want["po_or_contract"] or ""),
            "why_vendor": vendor.how,
            "why_branch": branch.how,
            "why_po": po.how,
        })

    table = pd.DataFrame(rows)
    checked = len(table)

    print(f"Checked {checked} of {checked + len(unreadable)} dev invoices against labels_dev.csv")
    if unreadable:
        print(f"Not checkable without the vision model ({len(unreadable)}): "
              f"{', '.join(unreadable)}")

    print("\n" + "=" * 100)
    print("ACCURACY")
    print("=" * 100)
    for field in ("vendor", "name_only", "branch", "po"):
        hits = int(table[f"{field}_ok"].sum())
        label = {"vendor": "vendor (tax number then name)",
                 "name_only": "  ... name matching alone, no tax number",
                 "branch": "branch (alias table)",
                 "po": "order / contract"}[field]
        print(f"  {label:<44} {hits:>2}/{checked}  {hits / checked * 100:5.1f}%")

    bad = table[~(table.vendor_ok & table.branch_ok & table.po_ok)]
    print("\n" + "=" * 100)
    print(f"MISMATCHES ({len(bad)})")
    print("=" * 100)
    if bad.empty:
        print("  none")
    for _, row in bad.iterrows():
        print(f"\n  {row['file']}")
        for field, why in (("vendor", "why_vendor"), ("branch", "why_branch"), ("po", "why_po")):
            mark = "ok  " if row[f"{field}_ok"] else "WRONG"
            if mark == "WRONG":
                print(f"    {mark} {field:<7} wanted {row[f'{field}_want']:<14} "
                      f"got {row[f'{field}_got']:<14} ({row[why]})")

    name_misses = table[~table.name_only_ok & table.vendor_ok]
    if len(name_misses):
        print("\n" + "=" * 100)
        print(f"CAUGHT ONLY BY THE TAX NUMBER ({len(name_misses)}) - name matching alone failed")
        print("=" * 100)
        for _, row in name_misses.iterrows():
            print(f"  {row['file']:<40} wanted {row['vendor_want']}, "
                  f"name alone gave {row['name_only_got']}")

    out = Path("analysis/tables/step3_match_vs_labels.csv")
    out.parent.mkdir(parents=True, exist_ok=True)
    table.to_csv(out, index=False)
    print(f"\nwritten to {out}")


if __name__ == "__main__":
    main()
