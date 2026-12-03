"""Match an invoice to its purchase order or contract, its branch confirmation
and its vendor record. Deterministic first (ids, tax numbers, then rapidfuzz on
names and items); the LLM only picks among PO line ids already shortlisted here.
"""
