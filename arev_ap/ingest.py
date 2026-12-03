"""Walk an input folder, hash each file (SHA-256 of content), classify its kind
(text PDF, scanned PDF, image, .eml) and pull out raw pages and lines.

Handles odd file names and mixed formats. One input file in, one record out.
"""
