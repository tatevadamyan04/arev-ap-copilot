"""Run state, keyed by SHA-256 of file content.

Running the same folder twice never processes an invoice twice, and a run that
stops halfway resumes where it left off.
"""
