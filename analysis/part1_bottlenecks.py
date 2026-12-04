"""Part 1, step 2: rank the bottlenecks, then cost each one with a counterfactual.

Run:  python analysis/part1_bottlenecks.py

For each bottleneck we rebuild every invoice's payment date with that one thing
fixed, then price the difference through four channels: early-payment discounts
earned, late-payment penalties avoided, equipment downtime avoided, and staff
hours released. The founder's OCR idea is costed the same way, for comparison.

Reads  data/part1/ap_events.csv (via analysis/part1.py)
Writes analysis/tables/step2_*.csv and analysis/flow.mmd
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from part1 import (
    DEFAULT_TERMS_DAYS, DOWNTIME, DOWNTIME_MONTHS, EARLY_DISCOUNT, HOURLY_COST,
    LATE_PENALTY, NORMAL_OUTAGE_DAYS, OUT, SLOW_BRANCHES, add_durations,
    build_invoices, equipment_day_cost, load_events, show, slugify, tables,
)

# A contractor refuses a call-out when an invoice of theirs has been outstanding
# longer than this. Fitted on the 9 call-outs in costs.md: no normal call-out had
# anything older than 3 days outstanding, every delayed one had something older
# than 10, so any threshold from 4 to 9 separates them. 7 sits in the middle.
OVERDUE_THRESHOLD_DAYS = 7

PAYMENT_WEEKDAYS = (1, 3)  # Tuesday, Thursday: Anahit's bank upload days
PAYMENT_HOUR = 15          # every one of the 879 payments executed at 15:00

ASSUMPTIONS = [
    "Window is 1 Sep - 30 Nov 2026 (2.96 months, 897 invoices); 'per month' divides by 2.96.",
    "The 18 invoices unpaid at the 18 Dec cutoff stay unpaid in every scenario, because they have "
    "no approval date to shift. This understates every benefit below.",
    "A counterfactual moves one stage only; all other stages keep their real, observed duration.",
    "Payment still happens on the next Tuesday or Thursday at least 0.5 days after approval, "
    "unless the scenario is specifically about payment batching.",
    "Automated intake: extraction, matching and policy checks finish 0.1 days after arrival.",
    "Automated intake labour: typing (6 min/invoice) disappears; checking is only done on the "
    "26% of invoices the system cannot clear; problem-finding disappears; writing a query drops "
    "from 23 to 5 minutes because the system drafts it.",
    "Next-day approval: the founder approves 1 day after the branch confirms, every day.",
    "Slow branches: Erebuni, Avan and Nubarashen confirm at the median of the other nine.",
    "Daily payment runs: payment 0.5 days after approval instead of the next Tue/Thu.",
    "Paper to email: paper invoices reach the office as fast as email ones do.",
    f"A contractor refuses a call-out if one of their invoices has been outstanding more than "
    f"{OVERDUE_THRESHOLD_DAYS} days on the incident date; remove every such invoice and the "
    f"call-out happens on time.",
    f"An on-time call-out still costs {NORMAL_OUTAGE_DAYS} days of downtime (costs.md section 4); "
    f"only the days beyond that are avoidable.",
    "Downtime rates: fridge 150,000 AMD/day; AC 60,000 Jun-Sep and 12,000 Oct-May (costs.md 4).",
    "Reminder calls to slow branches are not recorded as events, so no staff saving is claimed "
    "for fixing them. This understates that bottleneck.",
    "Staff cost is the fully loaded hourly rate from costs.md section 1.",
    "OCR is given the vendor's own promise: the whole arrival-to-typed stage shrinks by 80%.",
    "OCR cost is 60,000 AMD/month plus 180,000 setup spread over 12 months = 75,000 AMD/month.",
    "Downtime is a 9-incident log over one quarter. It is the least robust input here.",
]

OCR_MONTHLY_COST = 60_000 + 180_000 / 12
OCR_ENTRY_REDUCTION = 0.80


# ------------------------------------------------------------ payment timing
def next_payment_day(ts: pd.Series, batched: bool = True) -> pd.Series:
    """When the bank transfer leaves, given an approval timestamp.

    Reverse-engineered from the log: every payment executes at 15:00 on the
    first Tuesday or Thursday strictly after the day the invoice was approved.
    """
    day = ts.dt.normalize()
    if not batched:
        out = day + pd.Timedelta(days=1)  # daily runs: the very next day
    else:
        out = day.copy()
        for _ in range(8):
            bad = out.notna() & (~out.dt.day_of_week.isin(PAYMENT_WEEKDAYS) | (out <= day))
            if not bad.any():
                break
            out = out.where(~bad, out + pd.Timedelta(days=1))
    return out + pd.Timedelta(hours=PAYMENT_HOUR)


def rebuild_payment(inv: pd.DataFrame, saving_days: pd.Series, batched: bool = True) -> pd.DataFrame:
    """Shift approval earlier by `saving_days`, then re-derive the payment date."""
    out = pd.DataFrame(index=inv.index)
    out["approved"] = inv.approved - pd.to_timedelta(saving_days.fillna(0), unit="D")
    out["paid"] = next_payment_day(out.approved, batched=batched)
    out.loc[inv.paid.isna(), "paid"] = pd.NaT  # never-paid invoices stay unpaid
    out["total"] = (out.paid - inv.invoice_date).dt.total_seconds() / 86400
    return out


# ----------------------------------------------------------------- channels
def discounts_earned(inv: pd.DataFrame, total: pd.Series, months: float) -> float:
    """AMD/month of early-payment discount actually earned under these payment times."""
    elig = inv.vendor_id.isin(EARLY_DISCOUNT)
    window = inv.vendor_id.map(lambda v: EARLY_DISCOUNT.get(v, (0, 0))[1])
    rate = inv.vendor_id.map(lambda v: EARLY_DISCOUNT.get(v, (0, 0))[0])
    made = elig & (total <= window)
    return float((inv.amount_amd * rate).where(made, 0).sum() / months)


def penalties_accrued(inv: pd.DataFrame, total: pd.Series, months: float) -> float:
    """AMD/month of contractual late-payment penalty accrued under these payment times."""
    terms = inv.vendor_id.map(lambda v: LATE_PENALTY.get(v, (DEFAULT_TERMS_DAYS, 0))[0])
    rate = inv.vendor_id.map(lambda v: LATE_PENALTY.get(v, (DEFAULT_TERMS_DAYS, 0))[1])
    days_late = (total - terms).clip(lower=0).fillna(0)
    return float((inv.amount_amd * rate * days_late).sum() / months)


def downtime_cost(inv: pd.DataFrame, paid: pd.Series) -> tuple[float, list[str]]:
    """AMD/month of excess equipment downtime, given when each invoice was paid.

    An incident is delayed only if the contractor had an invoice outstanding for
    more than OVERDUE_THRESHOLD_DAYS on that date.
    """
    total, still_delayed = 0.0, []
    for date, branch, equip, vendor, days, _flagged in DOWNTIME:
        when = pd.Timestamp(date)
        mine = inv.vendor_id == vendor
        outstanding = mine & (inv.invoice_date < when) & (paid.isna() | (paid > when))
        aged = outstanding & ((when - inv.invoice_date).dt.days > OVERDUE_THRESHOLD_DAYS)
        if aged.any():
            total += (days - NORMAL_OUTAGE_DAYS) * equipment_day_cost(equip, when.month)
            still_delayed.append(f"{date} {branch} {equip}")
    return total / DOWNTIME_MONTHS, still_delayed


def staff_cost(ev: pd.DataFrame, months: float, mode: str = "today") -> float:
    """AMD/month of accountant time on typing, checking, finding problems and querying.

    mode: "today" | "intake" (the Part 2 system) | "ocr" (typing only, 80% faster).
    """
    rate = HOURLY_COST["accountant"]
    mins = {s: ev[ev.step == s].effort_min.sum() for s in
            ["entered", "checked", "problem_found", "query_sent"]}
    if mode == "intake":
        review_share = ev[ev.step == "problem_found"].invoice_id.nunique() / ev.invoice_id.nunique()
        mins["entered"] = 0
        mins["checked"] *= review_share          # only exceptions get a human look
        mins["problem_found"] = 0
        mins["query_sent"] *= 5 / 23             # read and send a drafted query
    elif mode == "ocr":
        mins["entered"] *= 1 - OCR_ENTRY_REDUCTION   # OCR touches typing and nothing else
    return sum(mins.values()) / 60 / months * rate


# ---------------------------------------------------------------- scenarios
def build_scenarios(inv: pd.DataFrame) -> dict[str, dict]:
    """Per-invoice days saved for each bottleneck, plus how payment is batched."""
    normal_confirm = inv[~inv.branch_id.isin(SLOW_BRANCHES)].clean_to_confirmed.median()
    email_arrival = inv[inv.channel == "email"].invoice_to_received.median()
    zero = pd.Series(0.0, index=inv.index)

    intake = (inv.received_to_entered + inv.entered_to_checked - 0.1).clip(lower=0)
    approval = (inv.confirmed_to_approved - 1).clip(lower=0)
    branches = ((inv.clean_to_confirmed - normal_confirm).clip(lower=0)
                ).where(inv.branch_id.isin(SLOW_BRANCHES), 0)
    paper = ((inv.invoice_to_received - email_arrival).clip(lower=0)
             ).where(inv.channel == "paper", 0)
    ocr = inv.received_to_entered * OCR_ENTRY_REDUCTION

    return {
        "Today (no change) - must come out at zero": dict(saving=zero, batched=True, mode="today"),
        "B1 Automated intake (arrival to checked)": dict(saving=intake, batched=True, mode="intake"),
        "B2 Next-day approval": dict(saving=approval, batched=True, mode="today"),
        "B3 Erebuni/Avan/Nubarashen confirm normally": dict(saving=branches, batched=True, mode="today"),
        "-- Daily payment runs": dict(saving=zero, batched=False, mode="today"),
        "-- Paper suppliers send email": dict(saving=paper, batched=True, mode="today"),
        "== Top 3 together (intake + approval + daily payment)":
            dict(saving=intake + approval, batched=False, mode="intake"),
        "== All five together": dict(saving=intake + approval + branches + paper,
                                     batched=False, mode="intake"),
        "OCR only (founder's quote, 80% faster entry)": dict(saving=ocr, batched=True, mode="ocr"),
    }


def rank_stages(inv: pd.DataFrame, months: float) -> pd.DataFrame:
    """invoices affected per month x median extra wait, as asked."""
    normal_confirm = inv[~inv.branch_id.isin(SLOW_BRANCHES)].clean_to_confirmed.median()
    email_arrival = inv[inv.channel == "email"].invoice_to_received.median()
    slow, paper = inv.branch_id.isin(SLOW_BRANCHES), inv.channel == "paper"

    rows = [
        ("Arrival to checked (typing + checking)", "0.1 d, done on arrival",
         (inv.received_to_entered + inv.entered_to_checked).median() - 0.1, len(inv)),
        ("Confirmed to approved (founder)", "1 d, approve daily",
         inv.confirmed_to_approved.median() - 1, int(inv.confirmed_to_approved.notna().sum())),
        ("Clean to confirmed at the 3 slow branches", f"{normal_confirm:.2f} d, the other nine",
         inv[slow].clean_to_confirmed.median() - normal_confirm, int(slow.sum())),
        ("Approved to paid (Tue/Thu batching)", "0.5 d, pay daily",
         inv.approved_to_paid.median() - 0.5, int(inv.approved_to_paid.notna().sum())),
        ("Invoice date to arrival, paper only", f"{email_arrival:.2f} d, as fast as email",
         inv[paper].invoice_to_received.median() - email_arrival, int(paper.sum())),
        ("Second query round", "0, caught in one pass",
         inv[inv.query_rounds > 1].query_loop.median() - inv[inv.query_rounds == 1].query_loop.median(),
         int((inv.query_rounds > 1).sum())),
    ]
    out = pd.DataFrame(rows, columns=["stage", "target", "median_extra_wait_d", "invoices_affected"])
    out["invoices_per_month"] = (out.invoices_affected / months).round(0)
    out["invoice_days_per_month"] = (out.median_extra_wait_d * out.invoices_per_month).round(0)
    out["median_extra_wait_d"] = out.median_extra_wait_d.round(2)
    out = out.sort_values("invoice_days_per_month", ascending=False).reset_index(drop=True)
    out.insert(0, "rank", out.index + 1)
    return out


# ------------------------------------------------------------------ mermaid
def mermaid(inv: pd.DataFrame) -> str:
    """The real flow, with observed median waits on every arrow."""
    m = lambda c: inv[c].median()  # noqa: E731
    slow = inv[inv.branch_id.isin(SLOW_BRANCHES)].clean_to_confirmed.median()
    fast = inv[~inv.branch_id.isin(SLOW_BRANCHES)].clean_to_confirmed.median()
    email = inv[inv.channel == "email"].invoice_to_received.median()
    paper = inv[inv.channel == "paper"].invoice_to_received.median()
    share_q = inv.has_query.mean() * 100
    paid = inv[inv.is_paid]

    return f"""flowchart TD
    I([Invoice date]) -->|"email {email:.1f} d<br/>paper {paper:.1f} d"| R[Arrives at the office]
    R -->|"{m('received_to_entered'):.1f} d"| E[Anahit types it in<br/><i>6 min of work</i>]
    E -->|"{m('entered_to_checked'):.1f} d"| C{{Checked against<br/>the order}}
    C -->|"problem: {share_q:.0f}% of invoices"| Q[Query written by hand<br/><i>23 min of work</i>]
    Q -->|"{m('query_loop'):.1f} d waiting for the supplier<br/>{int((inv.query_rounds > 1).sum())} need a 2nd round"| K
    C -->|"clean: {100 - share_q:.0f}%"| K[Invoice is correct]
    K -->|"nine branches {fast:.1f} d<br/><b>Erebuni/Avan/Nubarashen {slow:.1f} d</b>"| B[Branch confirms]
    B -->|"<b>{m('confirmed_to_approved'):.1f} d</b><br/>67% Sat, 30% Wed"| A[Founder approves]
    A -->|"{m('approved_to_paid'):.1f} d<br/>Tue and Thu only"| P([Paid])

    classDef slow fill:#ffe0e0,stroke:#c00,stroke-width:2px
    class C,B,A slow
"""


# --------------------------------------------------------------------- main
def main() -> None:
    ev = load_events()
    inv, cutoff = build_invoices(ev)
    inv = add_durations(inv, cutoff)
    months = (inv.invoice_date.max() - inv.invoice_date.min()).days / 30.44

    print("ASSUMPTIONS")
    for i, line in enumerate(ASSUMPTIONS, 1):
        print(f"  {i:2d}. {line}")

    # Calibration: does the modelled payment rule reproduce today's reality?
    zero = pd.Series(0.0, index=inv.index)
    base = rebuild_payment(inv, zero, batched=True)
    calib = pd.DataFrame({
        "measure": ["median approved -> paid", "median total invoice -> paid",
                    "delayed call-outs reproduced"],
        "observed": [round(inv.approved_to_paid.median(), 2), round(inv.total.median(), 2),
                     sum(1 for d in DOWNTIME if d[5])],
        "modelled": [round(((base.paid - inv.approved).dt.total_seconds() / 86400).median(), 2),
                     round(base.total.median(), 2),
                     len(downtime_cost(inv, inv.paid)[1])],
    })
    show("step2 0. Model calibration against the real data", calib,
         "the payment rule has to reproduce today before it can predict a change")

    show("step2 1. Stages ranked by invoice-days of waiting per month", rank_stages(inv, months),
         "invoices affected per month x median extra wait over a realistic target")

    # Baseline costs come from the MODEL running with zero saving, not from the
    # raw data, so every row below is a like-for-like comparison and the
    # "Today" row is exactly zero rather than carrying the model's small error.
    base_disc = discounts_earned(inv, base.total, months)
    base_pen = penalties_accrued(inv, base.total, months)
    base_down, base_delayed = downtime_cost(inv, base.paid)
    base_staff = staff_cost(ev, months, mode="today")

    rows = []
    for name, cfg in build_scenarios(inv).items():
        new = rebuild_payment(inv, cfg["saving"], batched=cfg["batched"])
        disc = discounts_earned(inv, new.total, months)
        pen = penalties_accrued(inv, new.total, months)
        down, delayed = downtime_cost(inv, new.paid)
        staff = staff_cost(ev, months, mode=cfg["mode"])
        benefit = (disc - base_disc) + (base_pen - pen) + (base_down - down) + (base_staff - staff)
        rows.append({
            "scenario": name,
            "median_days": round(new.total.median(), 1),
            "days_saved": round(inv.total.median() - new.total.median(), 1),
            "paid_in_10d_%": round((new.total <= 10).mean() * 100, 1),
            "discounts_won": round(disc - base_disc),
            "penalties_avoided": round(base_pen - pen),
            "downtime_avoided": round(base_down - down),
            "staff_released": round(base_staff - staff),
            "TOTAL_amd_per_month": round(benefit),
            "callouts_still_delayed": len(delayed),
        })
    results = pd.DataFrame(rows)

    ocr = results[results.scenario.str.startswith("OCR")].iloc[0]
    results.loc[results.scenario.str.startswith("OCR"), "TOTAL_amd_per_month"] = round(
        ocr.TOTAL_amd_per_month - OCR_MONTHLY_COST)
    results.loc[results.scenario.str.startswith("OCR"), "scenario"] = (
        f"OCR only, NET of its {OCR_MONTHLY_COST:,.0f} AMD/month cost")

    # Guards: if either of these ever fires, the model has drifted from reality
    # and no number in the table can be trusted.
    today = results.iloc[0]
    assert today.TOTAL_amd_per_month == 0, f"'Today' must cost nothing, got {today.TOTAL_amd_per_month}"
    drift = abs(base.total.median() - inv.total.median())
    assert drift < 0.1, f"payment model is {drift:.2f} days off the real median"

    show("step2 2. Results: what removing each bottleneck is worth", results,
         f"baseline today: discounts earned {base_disc:,.0f}, penalties {base_pen:,.0f}, "
         f"downtime {base_down:,.0f}, staff {base_staff:,.0f} AMD/month")

    show("step2 3. Call-outs still delayed in each scenario",
         pd.DataFrame({"incident": base_delayed}),
         "baseline; the results table counts how many survive each fix")

    path = Path("analysis/flow.mmd")
    path.write_text(mermaid(inv))
    print(f"\n{'=' * 78}\nstep2 4. The real flow (also written to {path})\n{'=' * 78}")
    print(mermaid(inv))

    OUT.mkdir(parents=True, exist_ok=True)
    for name, frame in tables.items():
        if name.startswith("step2"):
            frame.to_csv(OUT / f"{slugify(name)}.csv", index=False)
    print(f"tables written to {OUT}/")


if __name__ == "__main__":
    main()
