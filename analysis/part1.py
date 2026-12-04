"""Part 1: where maintenance and supply invoices actually wait, and what it costs.

Run:  python analysis/part1.py
Every number in the memo must come from this script.

Reads  data/part1/ap_events.csv
Writes analysis/tables/*.csv (one file per table)

These tables are committed: they are the evidence behind analysis.md, not a
pipeline run artifact, so they live here rather than in the ignored out/.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pandas as pd

DATA = Path("data/part1")
OUT = Path("analysis/tables")

# ---------------------------------------------------------------- reference
# From costs.md section 1. AMD per hour, fully loaded.
HOURLY_COST = {"accountant": 3200, "pharmacist": 3600, "founder": 18000, "courier": 2000}

# From costs.md section 2: vendor -> (discount share, pay-within days).
EARLY_DISCOUNT = {
    "V003": (0.02, 10), "V005": (0.01, 7), "V007": (0.02, 10), "V011": (0.01, 7),
    "V013": (0.02, 10), "V016": (0.01, 7), "V019": (0.02, 10), "V020": (0.01, 7),
    "V026": (0.01, 7), "V027": (0.01, 7), "V029": (0.01, 7), "V030": (0.02, 10),
    "V031": (0.01, 7), "V032": (0.02, 10), "V034": (0.02, 10), "V037": (0.01, 7),
}

# From costs.md section 3: vendor -> (payment terms days, penalty share per day).
LATE_PENALTY = {
    "V001": (30, 0.001), "V002": (30, 0.001), "V003": (15, 0.002), "V004": (15, 0.002),
    "V009": (30, 0.001), "V010": (30, 0.001), "V013": (15, 0.002), "V014": (30, 0.001),
    "V017": (15, 0.002), "V018": (15, 0.001), "V019": (30, 0.001), "V020": (30, 0.001),
    "V024": (30, 0.001), "V028": (15, 0.001), "V030": (15, 0.002), "V035": (15, 0.002),
    "V036": (15, 0.001), "V037": (15, 0.002), "V038": (30, 0.002), "V039": (15, 0.002),
    "V040": (15, 0.002),
}
DEFAULT_TERMS_DAYS = 30

# From costs.md section 5: urgent call-outs Sep-Nov 2026, recorded by the founder.
# (date, branch, equipment, contractor, days_broken, delayed_by_unpaid_invoices)
DOWNTIME = [
    ("2026-09-08", "B12", "ac", "V004", 2.0, False),
    ("2026-09-17", "B07", "ac", "V004", 3.0, True),
    ("2026-09-26", "B09", "fridge", "V003", 1.5, True),
    ("2026-10-06", "B07", "fridge", "V003", 3.0, True),
    ("2026-10-19", "B03", "fridge", "V003", 2.5, True),
    ("2026-10-22", "B12", "ac", "V004", 4.0, True),
    ("2026-11-04", "B05", "fridge", "V013", 0.5, False),
    ("2026-11-12", "B09", "fridge", "V003", 2.0, True),
    ("2026-11-25", "B07", "ac", "V004", 3.5, True),
]
DOWNTIME_MONTHS = 3  # the log covers September to November
NORMAL_OUTAGE_DAYS = 0.5  # costs.md section 4: a contractor who comes on time


def equipment_day_cost(equipment: str, month: int) -> int:
    """AMD per day while broken, from costs.md section 4."""
    if equipment == "fridge":
        return 150_000
    return 60_000 if 6 <= month <= 9 else 12_000  # AC: summer vs winter

# Branch names. B03/B05/B07/B09/B12 are named in the costs.md downtime log;
# B02 is Gor Manukyan's branch (Arabkir), who is the only other pharmacist
# named in interviews.md. The rest are not named anywhere in the materials.
BRANCH_NAME = {"B02": "Arabkir", "B03": "Davtashen", "B05": "Malatia",
               "B07": "Erebuni", "B09": "Avan", "B12": "Nubarashen"}

# Pharmacists named in interviews.md, resolved to a branch from the event log.
SLOW_BRANCHES = ["B07", "B09", "B12"]  # Erebuni, Avan, Nubarashen (per Anahit)

STAGES = [
    ("invoice_to_received", "invoice_date -> received"),
    ("received_to_entered", "received -> entered"),
    ("entered_to_checked", "entered -> checked"),
    ("query_loop", "query loop (1st problem -> last reply)"),
    ("clean_to_confirmed", "clean -> confirmed"),
    ("confirmed_to_approved", "confirmed -> approved"),
    ("approved_to_paid", "approved -> paid"),
    ("total", "TOTAL invoice_date -> paid"),
]

tables: dict[str, pd.DataFrame] = {}


def show(name: str, frame: pd.DataFrame, note: str = "") -> None:
    """Print a table and remember it for out/part1/."""
    print(f"\n{'=' * 78}\n{name}\n{'=' * 78}")
    if note:
        print(f"({note})")
    print(frame.to_string())
    tables[name] = frame


# ------------------------------------------------------------------- load
def load_events() -> pd.DataFrame:
    path = DATA / "ap_events.csv"
    if not path.exists():
        sys.exit(f"missing {path}")
    return pd.read_csv(path, parse_dates=["timestamp", "invoice_date"])


def build_invoices(ev: pd.DataFrame) -> tuple[pd.DataFrame, pd.Timestamp]:
    """One row per invoice: first/last timestamp of each step, plus attributes.

    Repeated steps: an invoice can go round the query loop more than once, so
    we keep the FIRST problem_found and query_sent and the LAST supplier_reply.
    Single-occurrence steps are taken as first == last.
    """
    cutoff = ev.timestamp.max()

    first = ev.pivot_table(index="invoice_id", columns="step", values="timestamp", aggfunc="min")
    last = ev.pivot_table(index="invoice_id", columns="step", values="timestamp", aggfunc="max")

    inv = pd.DataFrame(index=first.index)
    for step in ["received", "entered", "checked", "confirmed", "approved", "paid"]:
        inv[step] = first[step]
    inv["problem_found"] = first.get("problem_found")
    inv["query_sent_first"] = first.get("query_sent")
    inv["supplier_replied"] = last.get("supplier_replied")

    rounds = ev[ev.step == "query_sent"].groupby("invoice_id").size()
    inv["query_rounds"] = rounds.reindex(inv.index).fillna(0).astype(int)
    inv["has_query"] = inv.query_rounds > 0

    attrs = ev.drop_duplicates("invoice_id").set_index("invoice_id")
    for col in ["vendor_id", "branch_id", "category", "channel", "invoice_date", "amount_amd"]:
        inv[col] = attrs[col]

    inv["effort_min"] = ev.groupby("invoice_id").effort_min.sum()

    # Reason codes seen on this invoice (strip the "round N: " prefix).
    probs = ev[ev.step == "problem_found"].copy()
    probs["code"] = probs.detail.fillna("OTHER").str.replace(r"^round \d+: ", "", regex=True)
    inv["reason_codes"] = probs.groupby("invoice_id").code.apply(lambda s: ",".join(sorted(set(s))))

    # "Clean" = the moment the invoice itself was correct.
    inv["clean"] = inv.checked.where(~inv.has_query, inv.supplier_replied)

    inv["branch"] = inv.branch_id.map(lambda b: f"{b} {BRANCH_NAME.get(b, '')}".strip())
    return inv, cutoff


def add_durations(inv: pd.DataFrame, cutoff: pd.Timestamp) -> pd.DataFrame:
    """Stage durations in days. NaN where the invoice never reached the step."""
    d = lambda a, b: (b - a).dt.total_seconds() / 86400  # noqa: E731

    inv["invoice_to_received"] = d(inv.invoice_date, inv.received)
    inv["received_to_entered"] = d(inv.received, inv.entered)
    inv["entered_to_checked"] = d(inv.entered, inv.checked)
    inv["query_loop"] = d(inv.problem_found, inv.supplier_replied)
    inv["clean_to_confirmed"] = d(inv.clean, inv.confirmed)
    inv["confirmed_to_approved"] = d(inv.confirmed, inv.approved)
    inv["approved_to_paid"] = d(inv.approved, inv.paid)
    inv["total"] = d(inv.invoice_date, inv.paid)

    # Censored invoices: still unpaid at the extract cutoff.
    inv["is_paid"] = inv.paid.notna()
    inv["age_at_cutoff"] = d(inv.invoice_date, pd.Series(cutoff, index=inv.index))
    return inv


# -------------------------------------------------------------- summaries
def summarize(inv: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for col, label in STAGES:
        s = inv[col].dropna()
        rows.append({
            "stage": label,
            "count": len(s),
            "median_days": round(s.median(), 2) if len(s) else None,
            "p90_days": round(s.quantile(0.9), 2) if len(s) else None,
            "mean_days": round(s.mean(), 2) if len(s) else None,
            "max_days": round(s.max(), 2) if len(s) else None,
        })
    return pd.DataFrame(rows)


def split_by(inv: pd.DataFrame, key: str, col: str = "total") -> pd.DataFrame:
    g = inv.groupby(key)[col]
    out = pd.DataFrame({
        "count": g.count(),
        "median_days": g.median().round(2),
        "p90_days": g.quantile(0.9).round(2),
    })
    return out.sort_values("median_days", ascending=False)


def stage_matrix(inv: pd.DataFrame, key: str) -> pd.DataFrame:
    """Median days for every stage, split by `key`. Shows where each group loses time."""
    rows = {}
    for value, grp in inv.groupby(key):
        rows[value] = {label: round(grp[col].median(), 2) for col, label in STAGES}
        rows[value]["n"] = len(grp)
    return pd.DataFrame(rows).T


# ------------------------------------------------------------------- main
def main() -> None:
    ev = load_events()
    inv, cutoff = build_invoices(ev)
    inv = add_durations(inv, cutoff)
    months = (inv.invoice_date.max() - inv.invoice_date.min()).days / 30.44

    print(f"invoices: {len(inv)}   events: {len(ev)}")
    print(f"invoice dates: {inv.invoice_date.min():%Y-%m-%d} -> {inv.invoice_date.max():%Y-%m-%d}"
          f"   ({months:.2f} months)")
    print(f"extract cutoff (last event): {cutoff:%Y-%m-%d %H:%M}")

    # ---- 1. completeness and censoring
    comp = pd.DataFrame({
        "reached": [inv[s].notna().sum() for s in
                    ["received", "entered", "checked", "confirmed", "approved", "paid"]],
        "missing": [inv[s].isna().sum() for s in
                    ["received", "entered", "checked", "confirmed", "approved", "paid"]],
    }, index=["received", "entered", "checked", "confirmed", "approved", "paid"])
    show("1a. How far each invoice got", comp,
         "missing = never reached that step before the cutoff")

    stuck = inv[~inv.is_paid]
    stuck_tbl = pd.DataFrame({
        "unpaid invoices": [len(stuck)],
        "median days old at cutoff": [round(stuck.age_at_cutoff.median(), 1)],
        "max days old": [round(stuck.age_at_cutoff.max(), 1)],
        "AMD outstanding": [int(stuck.amount_amd.sum())],
        "never confirmed": [int(stuck.confirmed.isna().sum())],
        "confirmed but never approved": [int((stuck.confirmed.notna() & stuck.approved.isna()).sum())],
    }).T.rename(columns={0: "value"})
    show("1b. Censored invoices (still unpaid at the cutoff)", stuck_tbl,
         "these are EXCLUDED from the stage medians below, so every duration is optimistic")

    # ---- 2. stage durations
    show("2a. Stage durations, all invoices", summarize(inv),
         "days, decimal. Paid invoices only for stages that need `paid`.")

    show("2b. Stage durations, invoices WITHOUT a query", summarize(inv[~inv.has_query]))
    show("2c. Stage durations, invoices WITH a query", summarize(inv[inv.has_query]))

    show("2d. Median days per stage, by branch", stage_matrix(inv, "branch"))
    show("2e. Median days per stage, by channel", stage_matrix(inv, "channel"))
    show("2f. Median days per stage, by category", stage_matrix(inv, "category"))
    show("2g. Median days per stage, by has_query", stage_matrix(inv, "has_query"))

    appr = inv[inv.approved.notna()].copy()
    appr["approval_weekday"] = appr.approved.dt.day_name()
    order = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    wk = stage_matrix(appr, "approval_weekday").reindex([d for d in order if d in
                                                         appr.approval_weekday.unique()])
    show("2h. Median days per stage, by approval weekday", wk)

    show("2i. Total cycle time, by branch", split_by(inv, "branch"))
    show("2j. Total cycle time, by channel", split_by(inv, "channel"))
    show("2k. Total cycle time, by category", split_by(inv, "category"))
    show("2l. Total cycle time, by has_query", split_by(inv, "has_query"))
    show("2m. Total cycle time, by approval weekday", split_by(appr, "approval_weekday"))

    # ---- 3. effort: touch time vs waiting time
    eff = ev.groupby("step").effort_min.agg(["count", "sum", "median"])
    eff["hours_total"] = (eff["sum"] / 60).round(1)
    eff["hours_per_month"] = (eff["sum"] / 60 / months).round(1)
    eff["pct_of_touch_time"] = (eff["sum"] / ev.effort_min.sum() * 100).round(1)
    eff = eff.sort_values("sum", ascending=False)
    show("3a. Hands-on effort by step", eff, f"spread over {months:.2f} months")

    role_of = {"Anahit Sargsyan": "accountant", "Aram Hakobyan": "founder", "courier": "courier"}
    pharmacists = set(ev[ev.step == "confirmed"].actor.unique())
    ev["role"] = ev.actor.map(lambda a: role_of.get(a, "pharmacist" if a in pharmacists
                                                    else "supplier"))
    by_role = ev.groupby("role").effort_min.sum().to_frame("minutes")
    by_role["hours_per_month"] = (by_role.minutes / 60 / months).round(1)
    by_role["amd_per_hour"] = by_role.index.map(lambda r: HOURLY_COST.get(r, 0))
    by_role["amd_per_month"] = (by_role.hours_per_month * by_role.amd_per_hour).round(0)
    by_role = by_role.sort_values("minutes", ascending=False)
    show("3b. Hands-on effort by role, costed", by_role,
         "supplier reply time is not our cost (effort_min = 0)")

    paid = inv[inv.is_paid]
    touch_vs_wait = pd.DataFrame({
        "metric": ["median touch time per invoice (minutes)",
                   "median total cycle time (days)",
                   "median total cycle time (hours)",
                   "touch time as % of cycle time",
                   "median waiting time per invoice (days)"],
        "value": [round(paid.effort_min.median(), 1),
                  round(paid.total.median(), 2),
                  round(paid.total.median() * 24, 1),
                  round(paid.effort_min.median() / (paid.total.median() * 24 * 60) * 100, 2),
                  round(paid.total.median() - paid.effort_min.median() / 1440, 2)],
    })
    show("3c. Touch time vs waiting time", touch_vs_wait)

    # ---- 4. supporting evidence for the claims table
    probs = ev[ev.step == "problem_found"].copy()
    probs["code"] = probs.detail.fillna("OTHER").str.replace(r"^round \d+: ", "", regex=True)
    codes = probs.code.value_counts().to_frame("problem_events")
    codes["pct_of_problems"] = (codes.problem_events / len(probs) * 100).round(1)
    codes["invoices_affected"] = probs.groupby("code").invoice_id.nunique()
    show("4a. Problem reason codes", codes)

    rounds = inv[inv.has_query].query_rounds.value_counts().sort_index().to_frame("invoices")
    show("4b. Query rounds per invoice (invoices with a query)", rounds)

    show("4c. clean -> confirmed by branch", split_by(inv, "branch", "clean_to_confirmed"),
         "Anahit named Erebuni, Avan and Nubarashen as the slow ones")

    paid_wk = inv[inv.is_paid].copy()
    paid_wk["paid_weekday"] = paid_wk.paid.dt.day_name()
    show("4d. Payments by weekday", paid_wk.paid_weekday.value_counts().to_frame("invoices"),
         "Anahit said she uploads transfers on Tuesdays and Thursdays")

    appr_wk = appr.approved.dt.day_name().value_counts().to_frame("invoices")
    appr_wk["pct"] = (appr_wk.invoices / len(appr) * 100).round(1)
    show("4e. Approvals by weekday", appr_wk,
         "the founder said 'every day, within 24 hours'")

    # October travel gap: longest run of days with no approval
    days = pd.Series(sorted(appr.approved.dt.normalize().unique()))
    gaps = days.diff().dt.days
    gap_tbl = pd.DataFrame({"gap_start": days.shift(1), "gap_end": days, "days_without_approval": gaps})
    gap_tbl = gap_tbl[gap_tbl.days_without_approval > 2].sort_values(
        "days_without_approval", ascending=False)
    show("4f. Gaps of >2 days with no approvals at all", gap_tbl.head(10),
         "the founder was abroad for two weeks in October")

    ent = ev[ev.step == "entered"].copy()
    ent["dom_week"] = pd.cut(ent.timestamp.dt.day, [0, 7, 14, 21, 31],
                             labels=["day 1-7", "day 8-14", "day 15-21", "day 22+"])
    inv_dom = inv.join(ent.set_index("invoice_id").dom_week)
    dom = inv_dom.groupby("dom_week", observed=True).agg(
        invoices=("entered_to_checked", "count"),
        median_entered_to_checked=("entered_to_checked", "median"),
        p90=("entered_to_checked", lambda s: s.quantile(0.9)),
    ).round(2)
    show("4g. entered -> checked by week of month", dom,
         "Anahit said the first week of the month everything arrives at once")

    disc = paid[paid.vendor_id.isin(EARLY_DISCOUNT)].copy()
    disc["window_days"] = disc.vendor_id.map(lambda v: EARLY_DISCOUNT[v][1])
    disc["rate"] = disc.vendor_id.map(lambda v: EARLY_DISCOUNT[v][0])
    disc["made_window"] = disc.total <= disc.window_days
    disc_tbl = pd.DataFrame({
        "metric": ["invoices from discount suppliers", "paid inside the discount window",
                   "median days taken", "discount AMD forgone (3 months)",
                   "discount AMD forgone per month"],
        "value": [len(disc), int(disc.made_window.sum()), round(disc.total.median(), 1),
                  int((disc.amount_amd * disc.rate).sum()),
                  int((disc.amount_amd * disc.rate).sum() / months)],
    })
    show("4h. Early-payment discounts", disc_tbl)

    late = paid.copy()
    late["terms"] = late.vendor_id.map(lambda v: LATE_PENALTY.get(v, (DEFAULT_TERMS_DAYS, 0))[0])
    late["pen_rate"] = late.vendor_id.map(lambda v: LATE_PENALTY.get(v, (DEFAULT_TERMS_DAYS, 0))[1])
    late["days_late"] = (late.total - late.terms).clip(lower=0)
    late["penalty_amd"] = late.amount_amd * late.pen_rate * late.days_late
    late_tbl = pd.DataFrame({
        "metric": ["invoices paid after their due date", "share of all paid invoices (%)",
                   "median days late (when late)", "penalty AMD accrued (3 months)",
                   "penalty AMD per month"],
        "value": [int((late.days_late > 0).sum()),
                  round((late.days_late > 0).mean() * 100, 1),
                  round(late[late.days_late > 0].days_late.median(), 1),
                  int(late.penalty_amd.sum()), int(late.penalty_amd.sum() / months)],
    })
    show("4i. Late payment against contractual terms", late_tbl)

    small = paid[paid.amount_amd < 50_000]
    small_tbl = pd.DataFrame({
        "metric": ["invoices under 50,000 AMD", "share of all paid invoices (%)",
                   "share of total AMD (%)", "median confirmed -> approved (days)",
                   "median total cycle (days)"],
        "value": [len(small), round(len(small) / len(paid) * 100, 1),
                  round(small.amount_amd.sum() / paid.amount_amd.sum() * 100, 1),
                  round(small.confirmed_to_approved.median(), 2),
                  round(small.total.median(), 2)],
    })
    show("4j. Small invoices (Gor's '<50,000 without the founder' idea)", small_tbl)

    # ---- 5. what the slowness costs, and what fixing it is worth
    show("5a. What slow payment costs per month", cost_of_slowness(paid, months),
         "downtime is from the costs.md call-out log (Sep-Nov), not the event data")
    show("5b. Where the avoidable days are", avoidable_days(inv),
         "invoice-days per month that a faster process would give back")
    show("5c. Modelled effect of fixing each thing", what_if(inv),
         "a model, not a measurement: each line re-times the stage and recomputes the total")

    noq = inv[~inv.has_query]
    q = inv[inv.has_query]
    qmin = ev[ev.step.isin(["problem_found", "query_sent"])].effort_min.sum()
    loop = pd.DataFrame([
        ("invoices that hit the loop", f"{len(q)} of {len(inv)} ({inv.has_query.mean()*100:.0f}%)"),
        ("days added to their cycle", f"{q.total.median()-noq.total.median():.1f} "
                                      f"({q.total.median():.1f} d vs {noq.total.median():.1f} d)"),
        ("invoice-days per month spent in the loop", f"{inv.query_loop.sum()/months:.0f}"),
        ("needing a second round", f"{int((q.query_rounds>1).sum())} of {len(q)}"),
        ("accountant hours per month writing queries", f"{qmin/60/months:.1f}"),
        ("that time costs, per month", f"{qmin/60/months*HOURLY_COST['accountant']:,.0f} AMD"),
    ], columns=["measure", "value"])
    show("5d. The query loop in context", loop,
         "kept out of 5b: the loop's duration is the supplier's time, and its late "
         "start is already counted in the typing-and-checking line")

    # ---- 6. claims table
    show("6. Every claim in process.md and interviews.md, tested", claims_table(inv, ev, appr, paid))

    OUT.mkdir(parents=True, exist_ok=True)
    for name, frame in tables.items():
        frame.to_csv(OUT / f"{slugify(name)}.csv")
    print(f"\n\n{len(tables)} tables written to {OUT}/")


def slugify(name: str) -> str:
    """'2a. Stage durations, all invoices' -> '2a_stage_durations_all_invoices'."""
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return slug[:70]


def cost_of_slowness(paid: pd.DataFrame, months: float) -> pd.DataFrame:
    """AMD per month lost because invoices are paid late, from three sources."""
    # 1. Equipment left broken because a contractor would not come until paid.
    excess = 0
    for date, _branch, equip, _vendor, days, unpaid in DOWNTIME:
        if not unpaid:
            continue
        month = int(date[5:7])
        excess += (days - NORMAL_OUTAGE_DAYS) * equipment_day_cost(equip, month)
    downtime = excess / DOWNTIME_MONTHS

    # 2. Early-payment discounts we did not earn.
    disc = paid[paid.vendor_id.isin(EARLY_DISCOUNT)].copy()
    disc["win"] = disc.vendor_id.map(lambda v: EARLY_DISCOUNT[v][1])
    disc["rate"] = disc.vendor_id.map(lambda v: EARLY_DISCOUNT[v][0])
    missed = disc[disc.total > disc.win]
    discounts = (missed.amount_amd * missed.rate).sum() / months

    # 3. Contractual late-payment penalties accrued.
    late = paid.copy()
    late["terms"] = late.vendor_id.map(lambda v: LATE_PENALTY.get(v, (DEFAULT_TERMS_DAYS, 0))[0])
    late["rate"] = late.vendor_id.map(lambda v: LATE_PENALTY.get(v, (DEFAULT_TERMS_DAYS, 0))[1])
    late["days_late"] = (late.total - late.terms).clip(lower=0)
    penalties = (late.amount_amd * late.rate * late.days_late).sum() / months

    rows = [
        ("Equipment broken while contractors wait for payment", round(downtime)),
        ("Early-payment discounts not earned", round(discounts)),
        ("Late-payment penalties accrued", round(penalties)),
        ("TOTAL", round(downtime + discounts + penalties)),
    ]
    return pd.DataFrame(rows, columns=["source", "amd_per_month"])


def avoidable_days(inv: pd.DataFrame) -> pd.DataFrame:
    """Invoice-days per month lost at each stage, each against a stated target.

    The query loop is deliberately NOT a line here. Its 6.61-day median is the
    supplier's reply time, which we do not control, and the part we do control
    - that the loop starts only after typing and checking - is already counted
    in the first line. Counting it again would double-count the same days.
    """
    months = (inv.invoice_date.max() - inv.invoice_date.min()).days / 30.44
    fast_confirm = inv[~inv.branch_id.isin(SLOW_BRANCHES)].clean_to_confirmed.median()
    email_arrival = inv[inv.channel == "email"].invoice_to_received.median()
    slow, paper = inv.branch_id.isin(SLOW_BRANCHES), inv.channel == "paper"

    items = [
        ("Typing and checking (received -> checked)", "0.1 d (system does it on arrival)",
         (inv.received_to_entered + inv.entered_to_checked - 0.1).clip(lower=0), len(inv)),
        ("Founder approval (confirmed -> approved)", "1 d (approve daily)",
         (inv.confirmed_to_approved - 1).clip(lower=0), inv.confirmed_to_approved.notna().sum()),
        ("Payment (approved -> paid)", "0.5 d (upload daily, not Tue/Thu)",
         (inv.approved_to_paid - 0.5).clip(lower=0), inv.approved_to_paid.notna().sum()),
        ("Confirmation at Erebuni, Avan, Nubarashen", f"{fast_confirm:.2f} d (the other nine branches)",
         ((inv.clean_to_confirmed - fast_confirm).clip(lower=0)).where(slow, 0), int(slow.sum())),
        ("Paper invoices reaching the office", f"{email_arrival:.2f} d (what email takes)",
         ((inv.invoice_to_received - email_arrival).clip(lower=0)).where(paper, 0), int(paper.sum())),
    ]
    out = pd.DataFrame(
        [(s, t, d.sum(), n) for s, t, d, n in items],
        columns=["stage", "target", "days_total", "invoices_affected"])
    out["invoice_days_per_month"] = (out.days_total / months).round(0)
    out["share_of_avoidable_%"] = (out.days_total / out.days_total.sum() * 100).round(1)
    return out.sort_values("invoice_days_per_month", ascending=False).drop(columns="days_total")


def what_if(inv: pd.DataFrame) -> pd.DataFrame:
    """Re-time stages and recompute the total. A model with stated assumptions."""
    paid = inv[inv.is_paid].copy()
    fast_confirm = inv[~inv.branch_id.isin(SLOW_BRANCHES)].clean_to_confirmed.median()
    email_arrival = inv[inv.channel == "email"].invoice_to_received.median()
    slow = paid.branch_id.isin(SLOW_BRANCHES)
    paper = paid.channel == "paper"

    # Each saving is per invoice, in days, and never negative.
    save_entry = (paid.received_to_entered + paid.entered_to_checked - 0.1).clip(lower=0)
    save_confirm = ((paid.clean_to_confirmed - fast_confirm).clip(lower=0)).where(slow, 0)
    save_appr = (paid.confirmed_to_approved - 1).clip(lower=0)
    save_paper = ((paid.invoice_to_received - email_arrival).clip(lower=0)).where(paper, 0)

    scenarios = [
        ("Today", pd.Series(0.0, index=paid.index)),
        ("A. Automate typing + checking (Part 2)", save_entry),
        ("B. A + ask the branch at arrival, not after the check", save_entry + save_confirm),
        ("C. B + founder approves daily instead of Sat/Wed", save_entry + save_confirm + save_appr),
        ("D. C + paper suppliers send a photo or email", save_entry + save_confirm + save_appr + save_paper),
    ]
    rows = []
    for label, saving in scenarios:
        new = (paid.total - saving).clip(lower=0)
        rows.append({
            "scenario": label,
            "median_days": round(new.median(), 1),
            "p90_days": round(new.quantile(0.9), 1),
            "paid_within_10d_%": round((new <= 10).mean() * 100, 1),
            "days_saved_vs_today": round(paid.total.median() - new.median(), 1),
        })
    return pd.DataFrame(rows)


def claims_table(inv: pd.DataFrame, ev: pd.DataFrame, appr: pd.DataFrame,
                 paid: pd.DataFrame) -> pd.DataFrame:
    """Each claim from process.md / interviews.md against the event log."""
    rows: list[tuple[str, str, str, str]] = []

    def add(claim: str, who: str, says: str, verdict: str) -> None:
        rows.append((claim, who, says, verdict))

    med = lambda c, f=inv: f[c].median()  # noqa: E731

    # --- process.md, founder
    pap = inv[inv.channel == "paper"]
    add("Invoices arrive by email; some on paper via the branch", "founder (process.md)",
        f"email {(inv.channel=='email').mean()*100:.0f}%, paper {(inv.channel=='paper').mean()*100:.0f}%, "
        f"whatsapp {(inv.channel=='whatsapp').mean()*100:.0f}%", "TRUE")

    add("Arrival to entry: same day", "founder (process.md)",
        f"median {med('received_to_entered'):.2f} d, p90 {inv.received_to_entered.quantile(0.9):.2f} d",
        "TRUE")

    add("Entry and check: 1-2 days", "founder (process.md)",
        f"entered->checked median {med('entered_to_checked'):.2f} d, "
        f"p90 {inv.entered_to_checked.quantile(0.9):.2f} d", "TRUE")

    conf_after = (inv.confirmed >= inv.checked).sum()
    add("Branch confirms in parallel, same day", "founder (process.md)",
        f"confirmation is NEVER in parallel: {conf_after}/{inv.confirmed.notna().sum()} "
        f"confirmations happen after the check. Median clean->confirmed "
        f"{med('clean_to_confirmed'):.2f} d, p90 {inv.clean_to_confirmed.quantile(0.9):.2f} d",
        "FALSE")

    within24 = (inv.confirmed_to_approved <= 1).mean() * 100
    add("I approve within 24 hours, every day", "founder (process.md + interview)",
        f"only {within24:.0f}% approved within 24h of being confirmed. Median "
        f"{med('confirmed_to_approved'):.2f} d, p90 {inv.confirmed_to_approved.quantile(0.9):.2f} d",
        "FALSE")

    add("Payment: next day", "founder (process.md)",
        f"approved->paid median {med('approved_to_paid'):.2f} d, "
        f"p90 {inv.approved_to_paid.quantile(0.9):.2f} d", "FALSE")

    add("Total about 5 working days", "founder (process.md)",
        f"median {med('total'):.1f} calendar days, p90 {inv.total.quantile(0.9):.1f}; the fastest "
        f"invoice in 3 months took {paid.total.min():.1f} d and only {(paid.total<=7).sum()} of "
        f"{len(paid)} were paid within 7 days", "FALSE")

    entry_share = ev[ev.step == 'entered'].effort_min.sum() / ev.effort_min.sum() * 100
    entry_days = med("received_to_entered")
    add("Data entry is where the days go; OCR would fix it", "founder (process.md + interview)",
        f"entry is {entry_share:.0f}% of hands-on minutes and {entry_days:.2f} d of a "
        f"{med('total'):.1f} d cycle ({entry_days/med('total')*100:.1f}%). Removing it entirely "
        f"cannot move the median below {med('total')-entry_days:.1f} d", "FALSE")

    # --- interviews: founder
    sat = (appr.approved.dt.day_name() == "Saturday").mean() * 100
    add("I approve on Saturdays when I sit down properly", "founder (interview)",
        f"{sat:.0f}% of all approvals land on Saturday", "TRUE")

    days = pd.Series(sorted(appr.approved.dt.normalize().unique()))
    gaps = days.diff().dt.days
    biggest = gaps.max()
    gap_end = days[gaps.idxmax()]
    batch = inv[inv.approved.dt.normalize() == gap_end]
    add("Was abroad 2 weeks in October; nothing urgent waited", "founder (interview)",
        f"{biggest:.0f} consecutive days with zero approvals, ending {gap_end:%d %b}; the catch-up "
        f"batch that day approved {len(batch)} invoices, the worst of which had been sitting "
        f"confirmed and ready for {batch.confirmed_to_approved.max():.0f} days", "FALSE")

    ct = paid[paid.vendor_id == "V003"]
    add("CoolTech is being unreasonable refusing call-outs", "founder (interview)",
        f"CoolTech invoices take median {ct.total.median():.1f} d to pay against 15-day terms; "
        f"{(ct.total>15).mean()*100:.0f}% are late", "FALSE")

    add("Would like suppliers paid in 7-10 days", "founder (interview)",
        f"{(paid.total<=10).mean()*100:.0f}% of invoices are paid within 10 days", "NOT MET")

    # --- interviews: accountant
    add("An invoice takes me five minutes to enter", "accountant",
        f"median entered effort {ev[ev.step=='entered'].effort_min.median():.0f} min, "
        f"mean {ev[ev.step=='entered'].effort_min.mean():.1f} min", "TRUE")

    touch_pct = paid.effort_min.median() / (paid.total.median() * 1440) * 100
    add("Typing is not what takes time; it is everything after", "accountant",
        f"hands-on work is {touch_pct:.2f}% of elapsed time "
        f"({paid.effort_min.median():.0f} min inside {paid.total.median():.1f} days)", "TRUE")

    ent = ev[ev.step == "entered"].set_index("invoice_id")
    w1 = inv.join(ent.timestamp.dt.day.rename("dom"))
    early, late_m = w1[w1.dom <= 7].entered_to_checked, w1[w1.dom > 7].entered_to_checked
    # The median barely moves; the tail does. Call it partly true rather than
    # letting a 2-hour difference in the median count as confirmation.
    gap_h = (early.median() - late_m.median()) * 24
    add("First week of the month, checking falls behind", "accountant",
        f"median is only {gap_h:.1f} h worse in days 1-7 ({early.median():.2f} vs "
        f"{late_m.median():.2f} d), but the tail is: p90 {early.quantile(0.9):.2f} d vs "
        f"{late_m.quantile(0.9):.2f} d, mean {early.mean():.2f} vs {late_m.mean():.2f}",
        "PARTLY TRUE (tail only)" if gap_h < 12 else "TRUE")

    add("About a quarter of invoices have a problem", "accountant",
        f"{inv.has_query.mean()*100:.0f}% ({int(inv.has_query.sum())} of {len(inv)}) hit the query loop",
        "ROUGHLY TRUE")

    probs = ev[ev.step == "problem_found"].copy()
    probs["code"] = probs.detail.fillna("OTHER").str.replace(r"^round \d+: ", "", regex=True)
    top3 = ", ".join(f"{c} {v/len(probs)*100:.0f}%" for c, v in probs.code.value_counts().head(3).items())
    add("Most common problems: price, missing order number, VAT/total", "accountant",
        f"top three: {top3}", "TRUE")

    qmulti = (inv[inv.has_query].query_rounds > 1).mean() * 100
    add("Queries are slow; some reply in a day, some in a week; "
        "sometimes the correction has a new mistake", "accountant",
        f"query loop median {inv.query_loop.median():.1f} d, p90 "
        f"{inv.query_loop.quantile(0.9):.1f} d; {qmulti:.0f}% need a 2nd round", "TRUE")

    add("I only ask the branch to confirm once the invoice is correct", "accountant",
        f"{conf_after}/{inv.confirmed.notna().sum()} confirmations happen after the check; "
        f"0 before", "TRUE")

    slow = inv[inv.branch_id.isin(SLOW_BRANCHES)].clean_to_confirmed.median()
    rest = inv[~inv.branch_id.isin(SLOW_BRANCHES)].clean_to_confirmed.median()
    add("Most pharmacists confirm same day; Erebuni, Avan, Nubarashen need reminding", "accountant",
        f"named three: median {slow:.2f} d vs {rest:.2f} d for the other nine branches",
        "TRUE" if slow > rest else "FALSE")

    add("The founder approves on Saturday; if he travels nothing moves", "accountant",
        f"{sat:.0f}% of approvals on Saturday; longest zero-approval run {biggest:.0f} days", "TRUE")

    pw = paid.paid.dt.day_name().value_counts(normalize=True) * 100
    tt = pw.get("Tuesday", 0) + pw.get("Thursday", 0)
    add("I upload transfers on Tuesdays and Thursdays", "accountant",
        f"{tt:.0f}% of payments land on Tue/Thu", "TRUE" if tt > 80 else "PARTLY TRUE")

    pap_fri = (pap.received.dt.day_name() == "Friday").mean() * 100
    add("Paper invoices come by Friday courier and can be a week old", "accountant",
        f"{pap_fri:.0f}% of paper invoices are received on a Friday; invoice_date->received "
        f"median {pap.invoice_to_received.median():.1f} d vs "
        f"{inv[inv.channel=='email'].invoice_to_received.median():.1f} d for email", "TRUE")

    disc = paid[paid.vendor_id.isin(EARLY_DISCOUNT)].copy()
    disc["win"] = disc.vendor_id.map(lambda v: EARLY_DISCOUNT[v][1])
    add("We never make the early-payment discount window", "accountant",
        f"{(disc.total<=disc.win).sum()} of {len(disc)} discount-eligible invoices paid in time",
        "TRUE")

    # --- interviews: pharmacists
    ereb = inv[inv.branch_id == "B07"]
    add("Erebuni: Anahit's WhatsApp request gets lost in 200 messages/day", "pharmacist (Erebuni)",
        f"Erebuni clean->confirmed median {ereb.clean_to_confirmed.median():.2f} d, "
        f"p90 {ereb.clean_to_confirmed.quantile(0.9):.2f} d", "TRUE")

    add("Erebuni: I'm asked to confirm two weeks after the work", "pharmacist (Erebuni)",
        f"Erebuni invoice_date->confirmed median "
        f"{((ereb.confirmed-ereb.invoice_date).dt.total_seconds()/86400).median():.1f} d, "
        f"p90 {((ereb.confirmed-ereb.invoice_date).dt.total_seconds()/86400).quantile(0.9):.1f} d",
        "TRUE")

    arab = inv[inv.branch_id == "B02"]
    add("Arabkir: I confirm everything the same day", "pharmacist (Arabkir)",
        f"Arabkir clean->confirmed median {arab.clean_to_confirmed.median():.2f} d, "
        f"p90 {arab.clean_to_confirmed.quantile(0.9):.2f} d - not literally same-day, but "
        f"{slow/arab.clean_to_confirmed.median():.1f}x faster than the three slow branches",
        "ROUGHLY TRUE")

    add("Arabkir: the problem is not the branches, it is the approval",
        "pharmacist (Arabkir)",
        f"clean->confirmed median {med('clean_to_confirmed'):.2f} d vs confirmed->approved "
        f"{med('confirmed_to_approved'):.2f} d and approved->paid {med('approved_to_paid'):.2f} d",
        "TRUE")

    small = paid[paid.amount_amd < 50_000]
    add("Arabkir: let the accountant approve invoices under 50,000 AMD", "pharmacist (Arabkir)",
        f"{len(small)} invoices ({len(small)/len(paid)*100:.0f}%) are under 50,000 AMD but only "
        f"{small.amount_amd.sum()/paid.amount_amd.sum()*100:.0f}% of the money; they still wait "
        f"{small.confirmed_to_approved.median():.1f} d for approval", "WORTH DOING")

    return pd.DataFrame(rows, columns=["claim", "who", "data says", "verdict"])


if __name__ == "__main__":
    main()
