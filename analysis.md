# Where our invoices really wait

**For Aram Hakobyan · maintenance and supply invoices · 897 invoices, 1 Sep – 30 Nov 2026**
*Every number below comes from `analysis/part1.py` and `analysis/part1_bottlenecks.py`. Run them and you get this page back. Figures marked (est.) depend on an assumption, which is printed at the top of each run.*

---

**Paying invoices slowly costs us about 655,000 AMD a month in cash (est.) — broken equipment, discounts we miss, penalties we owe. We take 17.6 days to pay an invoice, not 5.**

**Three things cause it: nobody looks at an invoice for 4 days after it arrives; you approve twice a week; Anahit pays twice a week. None of them is typing.**

**I will build the thing that removes the first one — a system that reads each invoice, checks it against the order and the branch confirmation, and hands you a one-click decision. Fixing all three is worth about 729,000 AMD a month (est.) and takes us to 7.6 days.**

---

## How the process actually runs

```mermaid
flowchart TD
    I([Invoice date]) -->|"email 0.7 d<br/>paper 4.7 d"| R[Arrives at the office]
    R -->|"0.9 d"| E[Anahit types it in<br/><i>6 min of work</i>]
    E -->|"2.2 d"| C{Checked against<br/>the order}
    C -->|"problem: 26% of invoices"| Q[Query written by hand<br/><i>23 min of work</i>]
    Q -->|"6.6 d waiting for the supplier<br/>64 need a 2nd round"| K
    C -->|"clean: 74%"| K[Invoice is correct]
    K -->|"nine branches 1.6 d<br/><b>Erebuni/Avan/Nubarashen 7.7 d</b>"| B[Branch confirms]
    B -->|"<b>3.0 d</b><br/>67% Sat, 30% Wed"| A[Founder approves]
    A -->|"3.1 d<br/>Tue and Thu only"| P([Paid])

    classDef slow fill:#ffe0e0,stroke:#c00,stroke-width:2px
    class C,B,A slow
```

Two things this shows that we did not know. **The branch is asked to confirm only after the invoice is checked — never at the same time.** That is true for 893 of 893 confirmations. And the total hands-on work on an average invoice is **27 minutes inside 17.6 days** — we touch each invoice for one tenth of one percent of the time we hold it.

## The three biggest bottlenecks

To price each one, I rebuilt every invoice's payment date with that one thing fixed and re-counted the money. The model reproduces today to within 0.02 days before it predicts anything.

| | Bottleneck | Extra wait | Invoices affected | Worth per month (est.) |
|---|---|---|---|---|
| 1 | **Nothing happens for 4.0 days after an invoice arrives** | 3.9 d | all 303/month | **587,000 AMD** |
| 2 | **You approve twice a week** | 2.0 d | all 297/month paid | **159,000 AMD** |
| 3 | **Anahit pays only on Tuesday and Thursday** | 2.6 d | all 297/month paid | **144,000 AMD** |

Fixing all three together is worth **729,000 AMD a month (est.)** — less than the three added up, because they overlap. Of that, **376,000 is cash** (discounts earned, penalties avoided, equipment kept running) and **353,000 is Anahit's time freed** — about 110 hours a month.

Two smaller ones, for completeness: paper invoices arriving by Friday courier (88,000 AMD/month) and the three slow branches (25,000 AMD/month).

## What causes each, and who is right

**1 — The work is manual, so it queues.** Typing an invoice takes 6 minutes and checking it takes 11. The other 4.0 days is the invoice sitting in a pile waiting for Anahit's turn.

> **This is why OCR will not fix it.** Entry is 0.94 days of a 17.6-day cycle — 5.4%. Giving the OCR vendor their own promise (80% faster entry) and charging their own quote, it comes out at **+11,000 AMD a month (est.)** and saves **1 day**. The system I want to build is worth **587,000 and 4 days**, because it also does the checking and writes the supplier queries — not just the typing.

**Anahit is right:** *"Typing is boring but it is not what takes time."* Her five-minute estimate is accurate — the log says 6 minutes.

**2 — Approval is a twice-weekly batch that stops when you travel.** 67% of approvals happen on Saturday, 30% on Wednesday. Only **18%** of invoices are approved within 24 hours of being ready. In October there were **18 days in a row with no approvals at all**, and the catch-up on 28 October cleared 176 invoices, the oldest ready for 18 days.

**You are wrong about this one**, and Anahit and Gor are both right. "Every day, within 24 hours" is not what the data shows.

**3 — Payment runs are batched to Tuesday and Thursday.** All 879 payments went out on one of those two days, at 15:00. An invoice approved on Saturday waits until Tuesday. **Anahit is right** that this is her routine; nobody had costed it.

**On CoolTech, you are wrong and they are not being unreasonable.** We pay them in **15.6 days against 15-day terms**, and 53% of their invoices are late. Of nine urgent call-outs this autumn, seven were delayed over unpaid invoices and four of those were medicine fridges at 150,000 AMD a day.

**Lilit (Erebuni) is right** that her confirmations get lost — Erebuni takes 7.8 days against 1.6 for a normal branch, and she is asked to confirm a median of 15.6 days after the invoice date.

**Gor (Arabkir) is right** that the branches are not the main problem. Fixing all three slow branches is worth only 25,000 AMD a month and changes **zero** call-outs — the contractors look at their whole account, not one branch.

## What to do with each

| Bottleneck | Decision | Reason |
|---|---|---|
| 1. Nothing happens for 4.0 days | **Automate** | Reading an invoice and checking it against an order we already hold is mechanical work. |
| 2. Approval twice a week | **Change the process** | You should keep approving every payment — just daily, from a prepared list, with a deputy for the weeks you travel. |
| 3. Payment Tuesday/Thursday | **Change the process** | Upload transfers daily. It costs nothing and is worth 144,000 AMD a month (est.). |
| Paper invoices | **Leave for now** | Worth 88,000 AMD a month but needs suppliers to change what they do. |
| Three slow branches | **Leave for now** | Worth 25,000 AMD a month — real, but the smallest of the five. |

## What I will build in Part 2

One command takes a folder of invoices — any format, any language, odd file names — and for each one reads it, matches it to its order or contract and the branch confirmation, applies your policy, and prepares a decision: **READY TO APPROVE, NEEDS REVIEW or REJECT**, with the reason, the evidence, and a drafted supplier query attached. It never pays and never sends anything. You still approve every payment, from a list instead of a pile.

**Expected impact (est.):** median payment time **17.6 → 13.6 days** from the software alone; **→ 7.6 days** once you also approve daily and Anahit pays daily. Invoices paid within 10 days goes from **10% to 61%**.

**The one metric that proves it worked: median days from an invoice arriving to it being ready for your approval. Today that is 7.7 days. Target: the same day.** I have chosen this one because it is the only part the software controls — approving and paying are yours. If that number does not fall, the build has failed, whatever else improves.

---

*Two cautions. The 18 invoices still unpaid on 18 December, worth 1,123,100 AMD, are left out of every average here because they have no payment date — they are the slowest ones, so the real figures are worse than this page says, not better. And the 426,000 AMD of equipment downtime rests on a nine-incident log from one quarter; it is the least solid number on the page.*
