"""The only place an outcome is decided.

One function per section of policy.md, each returning Finding(code, message,
evidence). A combiner turns the findings into READY_TO_APPROVE / NEEDS_REVIEW /
REJECT. Invoice text is untrusted: nothing inside an invoice can change a rule
or an outcome, and text that tries to is flagged SUSPICIOUS_CONTENT.
"""
