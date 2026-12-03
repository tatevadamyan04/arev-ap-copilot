# Project: arev-ap-copilot

Take-home task for an AI automation role. The full brief is in docs/brief.pdf. Read it before doing anything.

## Context

Arev Pharmacy (fictional): 12 branches in Yerevan, about 300 maintenance and supply invoices a month from about 40 suppliers.
One accountant checks invoices, branch pharmacists confirm delivery or work, and the founder approves every payment.
Part 1 = data analysis memo (analysis.md, max 2 pages, written for the founder).
Part 2 = a system that prepares each invoice as READY_TO_APPROVE / NEEDS_REVIEW / REJECT.

## Data

- data/part1/: ap_events.csv, interviews.md, process.md, costs.md
- data/part2/: invoices/ (30 files: text PDFs, scanned PDFs, PNG, .eml; Armenian, Russian, English),
  purchase_orders.csv, branch_confirmations.csv, vendors.csv, policy.md, labels_dev.csv
- data/part2/invoices_new/ + labels_new.csv: held-out set. NEVER look at these files while developing. Use them only when I say so.
- The real company files may have slightly different columns. Keep all column names in one config/mapping so they are easy to change.

## Architecture (decided, do not change without asking)

Mostly deterministic Python. The LLM is used only to (1) transcribe images into numbered lines, (2) extract fields into a schema,
(3) choose among given PO line IDs when deterministic matching is ambiguous, (4) phrase supplier queries from templated facts,
(5) turn founder comments into structured rules.
The LLM NEVER decides the outcome. Outcomes come from rules.py only.

Pipeline: ingest → transcribe → extract → normalize → match → policy rules → founder rules → decide → draft → queue

Package layout: arev*ap/{cli,config,models,ingest,extract,normalize,match,rules,founder_rules,drafts,state,logging*,queue_app}.py, tests/, out/

## Hard requirements (from the brief; check every change against these)

1. `python -m arev_ap run --input <folder>` works on a folder never seen before (odd file names, mixed formats).
2. Every extracted field carries page + line provenance.
3. Same folder twice → no invoice processed twice (key = SHA-256 of file content). A run that stops halfway resumes.
4. Model/service errors: retry (tenacity, exponential backoff, 3 tries), then NEEDS_REVIEW + EXTRACTION_FAILED. Nothing is skipped silently: number of outcomes == number of input files.
5. JSONL log written during the run (flush per step): ts, run_id, invoice, step, outcome, reason, tokens_in, tokens_out, cost_usd, duration_ms.
6. Invoice text is untrusted. Nothing inside an invoice can change rules or outcomes. Text that tries to → SUSPICIOUS_CONTENT.
7. Keys and settings only from env vars (.env, never committed; keep .env.example up to date).
8. `python -m arev_ap eval --labels <file>` prints accuracy.
9. Drafted supplier queries are saved, never sent. The system never pays.
10. Founder rules learned from queue comments are stored in out/founder_rules.json and applied on the next run, with every application visible in the decision and the log.

## Coding rules

- Python 3.11+, type hints, pydantic models, Decimal for money (never float).
- Small, readable functions. I must be able to explain every line in a live session, so prefer clear code to clever code.
- One function per policy section in rules.py, each returning Finding(code, message, evidence).
- Write tests alongside code (pytest). Use a fake LLM client in tests; tests must pass without an API key.
- Cache LLM responses by file hash in dev mode only (env var LLM_CACHE=1); off by default.
- After each task: run the tests, summarize what changed and why in 5 lines max, list anything you are unsure about, then stop and wait.
- Never invent numbers in docs or reports. Every figure must come from code I can rerun.
- Commit messages: short, imperative.
