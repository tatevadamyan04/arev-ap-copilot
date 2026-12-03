"""Turn raw pages and lines into a typed invoice: supplier, invoice number,
date, branch, service period, lines, totals, VAT, currency, bank account.

Images and scans are transcribed to numbered lines first. Every extracted
field carries the page and line it came from. Model errors retry (tenacity,
exponential backoff, 3 tries) and then fall through to EXTRACTION_FAILED.
"""
