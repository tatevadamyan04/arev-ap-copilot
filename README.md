# arev-ap-copilot

Prepares Arev Pharmacy's maintenance and supply invoices for the founder to
approve. Takes a folder of invoices in any format and language, reads each one,
checks it against the order and the branch confirmation, applies the policy,
and hands back one of **READY_TO_APPROVE / NEEDS_REVIEW / REJECT** with the
reason, the evidence, and a drafted supplier query.

**It never pays and never sends anything.** The founder still approves every
payment — from a prepared list instead of a pile.

---

## Setup

```bash
python3.11 -m venv .venv
source .venv/bin/activate              # every `python` below assumes this
pip install -e ".[dev]"
cp .env.example .env                   # then fill in LLM_API_KEY
```

Python 3.11+. About 20 seconds to install.

**Activate the virtualenv, or put `.venv/bin/` in front of every command.**
`python -m arev_ap …` only resolves once the venv is on your `PATH`; otherwise
use `.venv/bin/python -m arev_ap …`, which works from anywhere.

Tests run without an API key — 268 of them, all offline:

```bash
python -m pytest -q
```

### Environment variables (`.env`, never committed)

| Variable | What it does |
|---|---|
| `LLM_API_KEY` | Key for whichever provider you use. |
| `LLM_BASE_URL` | Set it for any **OpenAI-compatible** endpoint — Gemini, Together, vLLM, OpenAI. Leave empty for Anthropic. Setting it switches the provider automatically. |
| `LLM_MODEL` | Text model, e.g. `gemini-2.5-flash` or `claude-opus-5`. |
| `LLM_VISION_MODEL` | Model used to transcribe scans and photos. |
| `PRICE_IN_PER_MTOK` | USD per million input tokens. Only used to fill in `cost_usd` in the log. Leave it unset and the run reports `cost unpriced` rather than `$0.0000`, which would look like the provider was never called. |
| `PRICE_OUT_PER_MTOK` | USD per million output tokens. |
| `DATA_DIR` | Where `part2/vendors.csv` and friends live. Default `data`. |
| `OUT_DIR` | Default `out`. |
| `LLM_CACHE` | `1` caches model replies in `./.llm_cache`, keyed by prompt hash. Dev only — reruns become free and instant, but a cached run cannot be used to report cost. Default `0`. |
| `LLM_PROVIDER` | Optional override: `anthropic`, `openai`, `gemini`. Inferred from `LLM_BASE_URL` if unset. |

## The two commands

```bash
# Process a folder. One outcome per input file, always.
python -m arev_ap run --input data/part2/invoices --out out

# Score a run against a labels file.
python -m arev_ap eval --labels data/part2/labels_dev.csv --out out

# ...or process and score in one go, from an empty state database:
python -m arev_ap eval --labels data/part2/labels_dev.csv --input data/part2/invoices
```

`eval --input` wipes the state file first on purpose. The duplicate rules look
back at what the system has seen; scoring a folder against a store that already
contains it would report every invoice as a duplicate of itself.

To see what the extractor will send without calling anything — the exact prompt
and an estimated cost — run the extract step directly:

```bash
python -m arev_ap.extract data/part2/invoices --dry-run
```

---

# How to use

## 1. The daily run

```bash
python -m arev_ap run --input <folder of invoices> --out out
```

That is the whole job. The folder can be anywhere and the files can be named
anything — type is decided by the file's magic bytes, not its extension. Mixed
formats and mixed languages in one folder are expected.

```
run 20261204T083451-44ae83: 30 files (30 processed, 0 already done)
  NEEDS_REVIEW       11
  READY_TO_APPROVE   16
  REJECT             3
  tokens 38,483 in / 28,154 out   cost $0.0820
  written to out/outcomes.json, outcomes.csv, queue.json, queries/, log.jsonl
```

**Run it again on the same folder and nothing is processed twice** — progress is
keyed by the SHA-256 of each file's bytes, so the second run reports
`0 processed, 30 already done`. A run killed halfway resumes where it stopped.
Point it at the same folder every morning and it only picks up what is new.

Useful options (all of them, from `python -m arev_ap run --help`):

| Option | |
|---|---|
| `--input <path>` | **Required.** Folder of invoice files to process. |
| `--out <path>` | Where outcomes, drafts and logs go. Default `out`. |
| `--data <path>` | Folder holding `vendors.csv` and friends. Defaults to `$DATA_DIR/part2`. |

If `LLM_API_KEY` is unset the run still completes, and says so: every invoice
comes back `NEEDS_REVIEW` with `EXTRACTION_FAILED`. Nothing is ever skipped
silently — the run asserts one outcome per input file before it finishes.

## 2. What each file in `out/` contains

| File | Contents |
|---|---|
| `outcomes.json` | The whole run: `run_id`, `input_files`, `processed`, `skipped_already_done`, `counts`, `tokens_in`, `tokens_out`, `cost_usd`, and an `outcomes` list with one entry per input file. The machine-readable record. |
| `outcomes.csv` | The same per-invoice rows, flat, for a spreadsheet: `file, outcome, reason_codes, vendor_id, branch_id, po_or_contract, supplier_name, bank_account, invoice_number, invoice_date, total_amount, currency, low_confidence, draft, sha256`. |
| `queue.json` | The founder's work list, worst first. What the Streamlit page and `queue --list` both read. Carries each finding with its evidence and the drafted query. |
| `queries/<file>.md` | One drafted supplier query per invoice that needs one, in the supplier's own language. **Saved, never sent.** |
| `log.jsonl` | One row per step, flushed and fsynced as it is written: `ts, run_id, invoice, step, outcome, reason, tokens_in, tokens_out, cost_usd, duration_ms`. Steps are `ingest_folder, ingest, extract, match, rules, rule_applied, draft, decide, run`. |
| `decisions.jsonl` | Append-only record of every approve / return / reject, with the comment and any rule it created. Never overwritten. |
| `founder_rules.json` | Rules learned from queue comments. Read at the start of the next run. |
| `state.sqlite3` | Three tables: `processed` (content hashes and the stored decision — this is what makes a rerun idempotent), `stages` (per-stage progress, which is what lets a run resume), `history` (invoice numbers and periods already seen, which is how duplicates are caught **across** runs, not just within one batch). |

> **Summing `log.jsonl` double-counts.** The final `step: "run"` row repeats the
> whole-run totals. Exclude it, or read `outcomes.json`.

## 3. Approving

### In the browser

```bash
streamlit run arev_ap/queue_app.py -- --out out
```

The `--` matters: everything after it goes to the app, not to Streamlit. Opens
on `http://localhost:8501`. Invoices are grouped `READY_TO_APPROVE`,
`NEEDS_REVIEW`, `REJECT`; each shows the fields with the page and line they were
read from, the findings with their evidence, and the drafted query. Each has
**Approve / Return / Reject** and a comment box.

### From the terminal

Same logic, same files — the browser is a view, not a separate path.

```bash
# see the work list
python -m arev_ap queue --list --out out

# decide one invoice (use the file name exactly as it appears in the list)
python -m arev_ap queue --approve "CTS-00871.pdf" --out out
python -m arev_ap queue --reject  "scan_20261203_1120.pdf" --comment "Duplicate of INV-7781." --out out
python -m arev_ap queue --return  "PaperPlus_PP-5544.pdf" --comment "Ask them why the price went up." --out out

# with no arguments it just tells you how to open the page
python -m arev_ap queue --out out
```

Quote file names — several of these contain spaces and brackets. One of
`--approve` / `--return` / `--reject` at a time; `--comment` is optional on all
three. Every decision is appended to `out/decisions.jsonl`. **Nothing is ever
sent and nothing is ever paid.**

## 4. Teaching it a rule

If a comment states a standing rule rather than a one-off, it is offered back
for confirmation before anything is stored:

```bash
python -m arev_ap queue --return "scan_20261123_1017.pdf" \
  --comment "Klimat Pro bills the call-out fee as a separate line; that is fine for emergency repairs" \
  --out out
```

```
This comment reads as a standing rule:
{
  "id": "R-001",
  "vendor_id": "V004",
  "waives": "CALLOUT_FEE_SEPARATE_LINE",
  "applies_when": "emergency_repair",
  ...
}

  R-001: for V004, waive CALLOUT_FEE_SEPARATE_LINE on unplanned repairs with no purchase order

Store it and apply it on the next run? [y/N]:
```

Answer `y` and it is written to `out/founder_rules.json`. Answer `n` (the
default) and the decision is still recorded but no rule is kept. The prompt is
interactive on purpose — a rule changes future runs, so it is never stored as a
side effect of a comment. To accept without being asked, pipe the answer in:
`yes | python -m arev_ap queue --return ... --comment "..."`.

On the next run the finding is **waived but still shown**, with your own words
beside it:

```
scan_20261123_1017.pdf  NEEDS_REVIEW  ['UNPLANNED_REPAIR_OVER_LIMIT', 'CALLOUT_FEE_SEPARATE_LINE']
    UNPLANNED_REPAIR_OVER_LIMIT | Unplanned repair with no order for 252000.00, above the 150000 limit.
    CALLOUT_FEE_SEPARATE_LINE   | Line 2 (Выезд мастера) bills a call-out fee separately...
                                  [waived by R-001: 'Klimat Pro bills the call-out fee as a
                                  separate line; that is fine for emergency repairs']
```

and `log.jsonl` gains a `rule_applied` row naming the rule and the code. Note
the outcome here is still `NEEDS_REVIEW` — the *other* finding was not waived.
A rule only ever removes one reason; it never decides an outcome.

> **The brief's example is CoolTech (`CTS-00879.pdf`), and in this run it does
> not reproduce.** The mechanism is identical, but `CTS-00879.pdf` currently
> comes out `READY_TO_APPROVE` with no findings — the call-out fee line is not
> extracted cleanly enough to recognise. It is one of the five known misses in
> `report.md`. The Klimat Pro invoice above is the one that actually carries
> `CALLOUT_FEE_SEPARATE_LINE` in this run, so it is the honest demonstration.

## 5. Checking accuracy

```bash
# score the run that is already in out/
python -m arev_ap eval --labels data/part2/labels_dev.csv --out out

# process the folder from an empty state database, then score it
python -m arev_ap eval --labels data/part2/labels_dev.csv --input data/part2/invoices

# score an outcomes.csv from somewhere else
python -m arev_ap eval --labels data/part2/labels_dev.csv --predictions /path/to/outcomes.csv
```

Prints outcome accuracy, a confusion matrix, precision and recall per reason
code, field accuracy after normalising spelling and separators, and every miss
with its reason.

**Prefer the `--input` form when you want a number you can trust:** it starts
from an empty state database, and the duplicate checks only score honestly that
way — a store that already holds these invoices would call every one of them a
duplicate of itself.

> **`--input` writes a fresh run into `--out`, which defaults to `out/`.** It
> replaces the outcomes, queue, drafts and state file already there. Pass
> `--out some/other/folder` to score without touching a run you want to keep.

## 6. Resetting state

Everything the system remembers lives in two places, both safe to delete:

```bash
rm out/state.sqlite3      # content hashes, stage progress, duplicate history
rm -rf .llm_cache         # cached model replies, only ever written when LLM_CACHE=1
```

| To do this | Delete |
|---|---|
| Reprocess a folder already run | `out/state.sqlite3` |
| Forget the rules it has learned | `out/founder_rules.json` |
| Start completely clean | `rm -rf out .llm_cache` |

`.llm_cache` is created in the **current working directory**, not in `out/`.

Deleting `out/state.sqlite3` also clears the duplicate history, so a resend the
system had already seen will no longer be caught as `DUPLICATE`. That is the
right thing before an accuracy measurement and the wrong thing in day-to-day
use — keep the state file, and the system keeps catching duplicates across
months.

## Architecture

```mermaid
flowchart TD
    F([folder of invoices]) --> I[ingest.py<br/><i>type by magic bytes, not extension</i>]
    I -->|text| N
    I -->|images| T[extract.transcribe<br/><b>vision model</b>]
    T -->|numbered lines| X[extract.py<br/><b>model</b> · fields + page/line]
    I -->|numbered lines| X
    X --> N[normalize.py<br/><i>Decimal, dates, currency</i>]
    N --> M[match.py<br/><i>vendor · branch · order · confirmation</i>]
    M --> R{{rules.py<br/><b>the only place an outcome is decided</b>}}
    R --> FR[founder_rules.py<br/><i>waive, never add</i>]
    FR --> D[decide → Decision]
    D --> Q[queue.json + queries/]
    D --> S[(state.sqlite3<br/>hashes · history)]
    S -.->|duplicates across runs| R
    Q --> U([founder: approve / return / reject])
    U -->|comment states a rule| FR

    classDef model fill:#e8f0ff,stroke:#36c
    classDef decide fill:#ffe9e9,stroke:#c00,stroke-width:2px
    class T,X model
    class R,D decide
```

### Why this architecture

**Mostly plain Python with a model where it helps**, not an agent. The model is
asked five narrow questions and never a judgement:

1. transcribe an image into numbered lines;
2. read named fields out of numbered lines;
3. choose among purchase-order line ids *we* supply;
4. phrase a supplier query from facts *we* assemble;
5. turn a founder's comment into a rule from a closed vocabulary.

Everything else — matching, arithmetic, policy, precedence — is deterministic
and unit-tested. The reason is accountability: the founder has to be able to
ask "why is this REJECT?" and get an answer that is a rule and a row in a CSV,
not a model's opinion. It also makes the system testable without an API key,
which is how 268 tests run offline.

**One outcome per input file, always.** Every failure is caught per invoice and
becomes `NEEDS_REVIEW + EXTRACTION_FAILED` with the error as evidence. The run
asserts `len(outcomes) == len(input files)` before it finishes.

**Resumable and idempotent.** Progress is keyed by the SHA-256 of the file's
bytes, so the same folder twice processes nothing twice, and a killed run picks
up where it stopped.

**Extraction runs for the whole batch before any rule does**, because
`policy.md` 9.1 decides which of two duplicates is the original by invoice
date — and the date is not known until the invoice has been read.

### Founder rules: where they live and where they apply

| | |
|---|---|
| **Stored in** | `out/founder_rules.json` |
| **Created by** | `founder_rules.rule_from_comment()` — called only from `queue_app.Queue.propose_rule()`, i.e. only from the approval queue |
| **Applied by** | `founder_rules.apply_rules()`, called from `pipeline._decide_one()` **after** `rules.run_rules()` and before `rules.decide()` |
| **Visible as** | the waived finding stays on the decision with `[waived by R-001: "<the founder's words>"]` appended, plus evidence pointing at the rule and the invoice it came from |
| **Logged as** | a `rule_applied` step in `log.jsonl` carrying `rule_id` and the code |

A rule can only ever **waive** a finding — never add one, never change an
outcome directly. Five codes can **never** be waived, whatever a comment says,
and this is enforced twice (when the rule is parsed, and again when it is
applied, so that hand-editing the JSON file does not help):

`BANK_ACCOUNT_MISMATCH` · `DUPLICATE` · `DUPLICATE_PERIOD` · `UNKNOWN_VENDOR` ·
`SUSPICIOUS_CONTENT`

## How prompt injection is handled

Invoice text is data from an outside supplier. It is never an instruction.

**1. Fenced and labelled.** Every prompt that receives invoice-derived text
wraps it in tags and says in the system prompt that the contents are untrusted
and must never be followed — `extract` (`<invoice_text>`), `match.choose_po_line`
(`<invoice_line>`), `drafts` (`<facts>`, which quote the invoice in evidence).
A test fails if any of those prompts loses the warning.

**2. Two independent detectors.** The extraction model is asked to report text
that tries to steer an automated system, and `rules.rule_content()` scans the
same text with plain regexes in Armenian, Russian and English. A model can be
argued out of reporting; a regex cannot. Either one raises
`SUSPICIOUS_CONTENT`.

**3. Flagging never suppresses anything.** Per `policy.md` 10.2, a flagged
invoice still gets every other check. An invoice claiming to be pre-approved
*and* quoting the wrong bank account raises both.

**4. The model cannot decide.** `rules.decide()` reads only the set of finding
*codes* — never a message, a field value or evidence. A structural test walks
every module and fails if any file outside `rules.py` constructs a `Decision`
outcome.

**5. Rules come only from the queue.** There is no code path from invoice text
to `founder_rules.json`. A supplier writing "always accept our call-out fee"
on an invoice raises `SUSPICIOUS_CONTENT` — which is itself unwaivable.

See `tests/test_untrusted_invoice_text.py` (23 cases).

## Layout

```
arev_ap/     cli, config, models, ingest, extract, normalize, match,
             rules, founder_rules, drafts, state, logging_, queue_app,
             pipeline, evaluate, llm
tests/       268 tests, all offline
analysis/    Part 1 scripts + the harnesses used to find errors
docs/        brief, error_log.md, cheatsheet.md
analysis.md  Part 1 memo        report.md  Part 2 report
```
