"""Runs the steps in order for one folder of invoices.

ingest -> transcribe -> extract -> normalize -> match -> policy rules ->
founder rules -> decide -> draft -> queue. Nothing is skipped silently: the
number of outcomes always equals the number of input files.
"""
