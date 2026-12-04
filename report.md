# What I built, and how well it works

**Part 2 · Arev Pharmacy · every figure below comes from `out/log.jsonl` or from
`python -m arev_ap eval`, on the run stored in `out/`.**

---

## What I built, and why

One command takes a folder of invoices — any format, any language, any file
name — and prepares a decision for each: **READY_TO_APPROVE, NEEDS_REVIEW or
REJECT**, with the reason, the evidence, and a drafted supplier query. It never
pays and never sends. The founder still approves every payment, from a
one-click list instead of a pile.

It is **mostly plain Python with a model where it helps**, not an agent. The
model answers five narrow questions: transcribe an image into numbered lines;
read named fields out of those lines; choose among order-line ids *we* supply;
phrase a query from facts *we* assemble; turn a founder's comment into a rule
from a closed vocabulary. Matching, arithmetic, policy and precedence are
deterministic. `rules.py` is the only place an outcome is decided, and a
structural test fails the build if any other module constructs one.

The reason is accountability. The founder must be able to ask "why REJECT?" and
get a rule number and a row in a CSV, not a model's opinion. It also means 268
tests run with no API key.

## Accuracy on the 30 dev invoices

**Outcome: 25/30 — 83.3%**

| label ↓ / we said → | READY_TO_APPROVE | NEEDS_REVIEW | REJECT |
|---|---|---|---|
| READY_TO_APPROVE | **13** | 1 | 0 |
| NEEDS_REVIEW | 3 | **9** | 0 |
| REJECT | 0 | 1 | **3** |

**Fields** (after normalising separators, dates and spelling):

| invoice number | date | total | currency | supplier | bank account |
|---|---|---|---|---|---|
| **100%** | **100%** | **100%** | **100%** | 93.3% | 93.3% |

Perfect precision and recall on `VAT_ERROR`, `CURRENCY_MISMATCH`,
`CONTRACT_RATE_MISMATCH`, `NO_CONFIRMATION`, `UNKNOWN_VENDOR`,
`UNPLANNED_REPAIR_OVER_LIMIT`, `SUSPICIOUS_CONTENT`.

**Held-out (`invoices_new`, 6 invoices, never seen during development): 5/6 —
83.3%.** The same figure as dev, which is the main reason I believe the number.

## The five invoices it got wrong

| Invoice | Should be | We said | Why — and which stage |
|---|---|---|---|
| `scan_20261110_1130.pdf` | READY | NEEDS_REVIEW | **Transcription.** The vision model dropped one digit from the bank account (`242006677788899` for `2420066677788899`), so a correct account looked like the fraud pattern. A false alarm, not a miss. |
| `PaperPlus_PP-5544.pdf` | NEEDS_REVIEW | READY | **Extraction, line level.** Per-line unit prices were not read well enough to compare against the agreed price, so a price above the 2% tolerance went unnoticed. |
| `PaketService_PS-127.pdf` | NEEDS_REVIEW | READY | **Extraction, line level.** Same cause: the invoiced quantity was not read as a number that could be compared with the quantity the branch confirmed. |
| `CTS-00879.pdf` | NEEDS_REVIEW | READY | **Extraction, line level.** The call-out fee is a separate line; the line was not extracted cleanly enough to recognise it as one. |
| `scan_20261203_1120.pdf` | REJECT | NEEDS_REVIEW | **Matching.** A re-sent copy of an earlier invoice. Enough fields differed from the original after transcription that neither the duplicate nor the duplicate-period check matched — and a spurious `NO_PO` was raised instead. The most serious of the five: a duplicate reaching the founder as "needs review" instead of "do not pay". |

Four of five are the same underlying weakness: **reading individual invoice
lines from a scan is harder than reading the header and the totals.** Header
fields are 100%; line-level checks are where the system fails.

`docs/error_log.md` records seven further defects found and fixed during
development — among them an unknown supplier that fuzzy-matched a real one at
86/100 (which would have prepared a payment to the wrong company), and an
overcharge that hid the very line it was charged on.

## Cost and time

From `out/log.jsonl`, 30 invoices, cache off:

| | |
|---|---|
| wall clock | **98 s** — 3.3 s per invoice |
| tokens | 38,900 in / 28,143 out |
| **cost** | **$0.0820 total — $0.0027 per invoice** |
| where the time goes | extract 86 s · draft 8 s · match 1 s · rules <1 s |

Held-out run: $0.0032 per invoice, 4.4 s per invoice.

At 303 invoices a month that is about **$0.83 a month** — under 500 AMD at any
plausible rate. The OCR quote in `costs.md` is **75,000 AMD a month** (60,000
plus 180,000 setup over a year) and, as the Part 1 memo showed, addresses 5.4%
of the delay.

*Model: `gemini-2.5-flash` via its OpenAI-compatible endpoint. The provider is
one class in `arev_ap/llm.py`; nothing else changes.*

## Expected effect on the Part 1 bottleneck

Bottleneck 1 was **"nothing happens for 4.0 days after an invoice arrives"** —
1,203 invoice-days a month, the largest of the six, worth about 587,000 AMD a
month. That wait was never typing: it was the invoice sitting in a pile waiting
for the accountant's turn.

The system does arrival → typed → checked in **3.3 seconds**. The 4.0-day queue
disappears for the ~83% of invoices it gets right; the rest arrive on Anahit's
desk already read, with the problem named and a query drafted.

The memo's model put the median at **17.6 → 13.6 days from the software alone**,
and **→ 7.6 days** once the founder also approves daily and payments go out
daily. I would now treat 13.6 as optimistic — see below.

## What still does not work

- **Line-level checks are the weak point.** `PRICE_OVER_TOLERANCE` 0/2 recall,
  `QTY_EXCEEDS_RECEIVED` 0/1, `CALLOUT_FEE_SEPARATE_LINE` 1/2. These need the
  per-line table read accurately from a scan, and that is where extraction
  falls over.
- **`BANK_ACCOUNT_MISMATCH` precision is 0.33** — 1 true, 2 false. Both false
  alarms are single dropped digits in transcription. The failure is in the safe
  direction, but false alarms on the fraud check are exactly what trains a
  founder to click through them.
- **Armenian on photographs degrades badly.** On the held-out set the vision
  model *transliterated* `«Վահան Սեքյուրիթի» ՍՊԸ` into `«Vwhwi Vtjounhph» UTC`.
  The invoice still came out right, because the supplier was matched on tax
  number rather than name — but that is a safeguard holding, not a system
  working.
- **The branch alias table is still a list of spellings we have seen.** The
  held-out set wrote `Кентрон` where dev wrote `Центр` and the branch did not
  resolve — the single held-out error. Fixed two ways since: the branch is now
  taken from the quoted order when the printed text does not resolve, and an
  unknown place name can no longer fuzzy-match a real branch (`error_log.md`
  8–9). An invoice with an unseen spelling *and* no order number still
  resolves to no branch.
- **Results are not reproducible run to run.** Two identical runs of the same
  30 invoices scored 80.0% and 83.3%. Temperature is 0; the model is still not
  deterministic. Any single accuracy figure, including the one above, carries
  roughly ±3 points.
- **The Streamlit queue has not been used in anger.** Its logic is shared with
  the tested command-line path, but no browser has driven it.

## Where I changed my mind since `analysis.md`

1. **The cost case is far stronger than I wrote.** The memo priced the model at
   about $0.031 an invoice. Running on Gemini Flash instead it is **$0.0027** —
   eleven times less. The comparison with the 75,000 AMD OCR quote is not close.
2. **"13.6 days from the software alone" is too optimistic.** That model assumed
   perfect extraction. At 83% outcome accuracy, roughly one invoice in six still
   needs a human round-trip, so the realistic figure is somewhere between 13.6
   and today's 17.6. I would not promise the lower number.
3. **I said checking was "mechanical work" and therefore automatable.** Checking
   the *header* is. Checking the *lines* — price against agreed price, quantity
   against confirmed quantity — is the part the system is worst at. The memo
   treated them as one job; they are not.
4. **The metric still stands.** Median days from arrival to ready-for-approval,
   today 7.7 days, target same day. It is the only part the software controls,
   and on the 30 invoices the software's own contribution to it is seconds.

## What I would do next, in order

1. Read line tables with a stronger vision model, or crop the table region and
   transcribe it separately. This is four of the five errors.
2. ~~Take the branch from the matched order when the printed branch does not
   resolve~~ — done after a live-session rehearsal on five fresh invoices from
   suppliers the system had never seen; that rehearsal also found and fixed the
   fuzzy branch match in entry 8. All five came out correct.
3. Run each invoice twice and flag disagreement, to turn the ±3 points of
   non-determinism into a visible signal rather than noise.
