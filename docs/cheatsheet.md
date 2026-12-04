# Live session cheat sheet

## Commands

```bash
# setup (22 s from a clean clone)
python3.11 -m venv .venv && .venv/bin/pip install -e ".[dev]"
cp .env.example .env            # fill LLM_API_KEY; set the two PRICE_ vars or cost reads "unpriced"

.venv/bin/python -m pytest -q                                    # 268 tests, no API key needed

python -m arev_ap run  --input data/part2/invoices --out out      # process a folder
python -m arev_ap eval --labels data/part2/labels_dev.csv --out out
python -m arev_ap eval --labels data/part2/labels_dev.csv --input data/part2/invoices   # fresh state, run + score
streamlit run arev_ap/queue_app.py -- --out out                   # the founder's queue (serves in 3 s)
python -m arev_ap queue --list --out out                          # same thing in the terminal
```

If they hand me a new folder: `python -m arev_ap run --input <their folder> --out out`, then
`python -m arev_ap queue --list --out out`. Nothing else needs changing.

## Demo order

1. **`analysis.md`, the three-line summary.** The problem is waiting, not typing. Lead with 655,000 AMD/month and 17.6 days.
2. **The diagram in `analysis.md`.** Point at the 4.0-day arrow — that is the one I built for.
3. **`run --input`, live, on their folder.** ~3 s per invoice. Say the number out loud before it finishes.
4. **The queue.** Open one `NEEDS_REVIEW`: the finding, the evidence with page and line, the drafted query. Stress: it drafts, it never sends.
5. **Return one with a comment** → `founder_rules.json` → rerun → the finding is waived *but still shown*. This is the "it learns" moment.
6. **`eval --labels`.** 83.3%, the confusion matrix, and the five it gets wrong. Do not hide this slide.
7. **`error_log.md`.** Nine defects found and fixed, two of them this week.

## Key numbers from `analysis.md`

| | |
|---|---|
| Slow payment costs | **~655,000 AMD/month** (est.) |
| Today's median | **17.6 days** to pay (target was 5) |
| Fixing all three | **729,000 AMD/month** (est.) → **7.6 days** |
| …of which | 376,000 cash, 353,000 Anahit's time (~110 h/month) |
| **#1 Nothing happens for 4.0 days** | 3.9 d extra · all 303/month · **587,000 AMD** |
| #2 You approve twice a week | 2.0 d · 297/month · **159,000 AMD** |
| #3 Anahit pays Tue/Thu only | 2.6 d · 297/month · **144,000 AMD** |
| Paper invoices / three slow branches | 88,000 / 25,000 AMD — **leave for now** |
| **The one metric** | median days from arrival to ready-for-approval: **7.7 today → same day** |
| Left out | 18 invoices unpaid at cutoff, 1,123,100 AMD — so the real figures are *worse* |

**Part 2 measured:** dev **25/30 = 83.3%** · held-out **5/6 = 83.3%** · header fields
(number, date, total, currency) **100%**, supplier and bank account **93.3%** ·
**$0.0027 and 3.3 s per invoice** · OCR quote it replaces: **75,000 AMD/month**,
which addresses 5.4% of the delay.

## Likely questions

**"Why not just buy the OCR?"** It fixes typing. Typing was never the wait — entry is
5.4% of the delay. OCR is 75,000 AMD/month; this is about 500 AMD/month in model calls.

**"Is 83% good enough?"** For approving payments on its own, no — and it never approves.
It sorts. The 83% is where it gets the *sorting* right; the rest reach Anahit already read,
with the problem named. Header fields are 100%; the misses are line-level reading.

**"What does it get wrong?"** Four of five misses are the same thing: reading the per-line
table off a scan. One is worse — a re-sent duplicate came out `NEEDS_REVIEW` instead of
`REJECT`. All five are in `report.md` with the stage that caused each.

**"Could a supplier trick it?"** Invoice text is data, never instruction. Fenced and labelled
untrusted in every prompt; two independent detectors (the model flags it, and regexes in
three languages back it up — a model can be argued out of reporting, a regex cannot);
`rules.py` is the only place an outcome is decided, and a structural test fails the build if
any other module constructs one. `rules.decide()` reads only finding *codes* — never a
message or a field value. Five codes can never be waived, including `BANK_ACCOUNT_MISMATCH`
and `SUSPICIOUS_CONTENT`.

**"Can it learn my decisions?"** Yes, and only from the queue — there is no path from invoice
text to a rule. A comment becomes a JSON rule with a closed vocabulary, so applying it is
deterministic. A rule can only ever **waive** a finding, never add one; the waived finding
stays visible with your own words next to it.

**"Will it pay something twice?"** Duplicate history is in SQLite and checked across runs,
not just within a batch. That is also the check I most want to improve — see the miss above.

**"Why not an agent?"** The model answers five narrow questions: transcribe an image, read
named fields, choose among order-line ids *we* supply, phrase a query from facts *we*
assemble, turn your comment into a rule. Matching, arithmetic and policy are plain Python.
You need to ask "why REJECT?" and get a rule number, not an opinion. It also means 268 tests
run without an API key.

**"Same answer every time?"** No — two identical runs of the same 30 scored 80.0% and 83.3%
at temperature 0. Any accuracy figure I give carries about ±3 points. Running each invoice
twice and flagging disagreement is the next thing on the list.

**"How long to run it on everything?"** 303 invoices a month at 3.3 s is under 20 minutes,
and it resumes if interrupted — progress is keyed by the hash of the file's bytes.

**"What would you do next?"** (1) Read line tables with a stronger vision model or crop the
table and transcribe it separately — that is four of the five misses. (2) Harden the duplicate
check. (3) Run twice and flag disagreement.

## Things to say before they ask

- It **never pays and never sends**. Every payment is still yours to approve.
- I **changed my mind** on two things since the memo: the cost case is 11× stronger than I
  wrote, and "13.6 days from the software alone" assumed perfect extraction — at 83% I would
  not promise it.
- The 426,000 AMD of downtime rests on a nine-incident log from one quarter. It is the least
  solid number I have given you.
