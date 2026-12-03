"""Prepares Arev Pharmacy maintenance and supply invoices for founder approval.

Pipeline: ingest -> transcribe -> extract -> normalize -> match -> policy rules
-> founder rules -> decide -> draft -> queue.

Outcomes come from rules.py only. The LLM never decides an outcome.
"""

__version__ = "0.1.0"
