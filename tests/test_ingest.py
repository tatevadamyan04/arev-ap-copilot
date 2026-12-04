"""One test per input format.

Real formats come from data/part2/invoices. Three cases the dev set does not
contain - a rotated JPEG, an email carrying the invoice as an attachment, and
an unreadable file - are built here rather than taken from invoices_new, which
is held out.
"""

from __future__ import annotations

import io
from email.message import EmailMessage
from pathlib import Path

import pytest
from PIL import Image

from arev_ap.ingest import (
    RENDER_DPI, Document, DocumentKind, ingest_bytes, ingest_file, ingest_folder, sniff,
)

INVOICES = Path(__file__).resolve().parents[1] / "data" / "part2" / "invoices"

pytestmark = pytest.mark.skipif(not INVOICES.is_dir(), reason="dev invoices not present")


def _lines_are_numbered_from_one(doc: Document) -> bool:
    by_page: dict[int, list[int]] = {}
    for line in doc.text_lines:
        by_page.setdefault(line.page, []).append(line.line)
    return all(numbers == list(range(1, len(numbers) + 1)) for numbers in by_page.values())


# ------------------------------------------------------------- real formats
def test_text_pdf_gives_numbered_lines() -> None:
    doc = ingest_file(INVOICES / "MT-2026-1101.pdf")
    assert doc.kind is DocumentKind.TEXT_PDF
    assert doc.text_lines and not doc.page_images
    assert _lines_are_numbered_from_one(doc)
    assert "MT-2026-1101" in " ".join(line.text for line in doc.text_lines)


def test_scanned_pdf_is_rendered_not_read() -> None:
    doc = ingest_file(INVOICES / "scan_20261121_0902.pdf")
    assert doc.kind is DocumentKind.SCANNED_PDF
    assert doc.page_images and not doc.text_lines
    image = doc.page_images[0]
    assert image.media_type == "image/png" and image.dpi == RENDER_DPI
    # 200 dpi on A4 is about 1654 x 2339; allow for any page size near that.
    assert Image.open(io.BytesIO(image.data)).size[0] > 1000


def test_png_becomes_one_page_image() -> None:
    doc = ingest_file(INVOICES / "IMG_4471.png")
    assert doc.kind is DocumentKind.IMAGE
    assert len(doc.page_images) == 1 and not doc.text_lines
    assert doc.page_images[0].media_type == "image/png"


def test_email_body_is_read_with_subject_first() -> None:
    doc = ingest_file(INVOICES / "email_2026-12-01_maqurtun.eml")
    assert doc.kind is DocumentKind.EMAIL
    assert doc.text_lines and not doc.page_images
    assert doc.text_lines[0].text.startswith("Subject:")
    # The MIME-encoded Armenian subject has to survive decoding.
    assert "MT-2026-1102" in doc.text_lines[0].text
    assert "Հաշիվ" in doc.text_lines[0].text


def test_every_dev_invoice_is_read() -> None:
    docs = ingest_folder(INVOICES)
    assert len(docs) == len(list(INVOICES.iterdir()))
    assert not [d for d in docs if d.failed]


# ------------------------------------------------- cases built for the test
def _jpeg(size: tuple[int, int], orientation: int | None) -> bytes:
    image = Image.new("RGB", size, "white")
    exif = image.getexif()
    if orientation is not None:
        exif[0x0112] = orientation
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", exif=exif)
    return buffer.getvalue()


def test_jpeg_exif_rotation_is_applied() -> None:
    """Orientation 6 means 'display rotated', so a 20x10 file must come back 10x20."""
    data = _jpeg((20, 10), orientation=6)
    doc = ingest_bytes(data, "photo.jpeg")

    assert doc.kind is DocumentKind.IMAGE
    out = doc.page_images[0]
    assert out.media_type == "image/jpeg"
    assert Image.open(io.BytesIO(out.data)).size == (10, 20)
    assert Image.open(io.BytesIO(data)).size == (20, 10)  # the file itself was sideways


def test_upright_jpeg_is_passed_through_untouched() -> None:
    data = _jpeg((20, 10), orientation=1)
    doc = ingest_bytes(data, "photo.jpeg")
    assert doc.page_images[0].data == data  # no pointless re-encoding


def test_email_attachment_is_the_invoice() -> None:
    message = EmailMessage()
    message["From"] = "billing@maqurtun.am"
    message["Subject"] = "Invoice attached"
    message.set_content("Please find the invoice attached.")
    message.add_attachment(
        (INVOICES / "MT-2026-1101.pdf").read_bytes(),
        maintype="application", subtype="pdf", filename="MT-2026-1101.pdf",
    )

    doc = ingest_bytes(message.as_bytes(), "mail.eml")

    # The attachment wins: we read the PDF, not the covering note.
    assert doc.kind is DocumentKind.TEXT_PDF
    assert "MT-2026-1101.pdf" in (doc.note or "")
    assert "MT-2026-1101" in " ".join(line.text for line in doc.text_lines)


def test_html_only_email_is_converted_to_text() -> None:
    message = EmailMessage()
    message["From"] = "billing@example.am"
    message["Subject"] = "Invoice INV-9"
    message.set_content("<html><body><p>Total</p><p>120000 AMD</p>"
                        "<style>p{color:red}</style></body></html>",
                        subtype="html")

    doc = ingest_bytes(message.as_bytes(), "mail.eml")
    text = " ".join(line.text for line in doc.text_lines)
    assert doc.kind is DocumentKind.EMAIL
    assert "120000 AMD" in text
    assert "color:red" not in text  # style content must not leak in


def test_unknown_type_is_marked_failed_not_raised() -> None:
    doc = ingest_bytes(b"\x00\x01\x02 not a document at all", "mystery.bin")
    assert doc.kind is DocumentKind.UNKNOWN
    assert doc.failed and doc.error


# --------------------------------------------------------------- behaviours
def test_type_comes_from_content_not_extension(tmp_path: Path) -> None:
    """A PDF called .txt is still a PDF; an email called .pdf is still an email."""
    lying = tmp_path / "invoice.txt"
    lying.write_bytes((INVOICES / "MT-2026-1101.pdf").read_bytes())
    assert ingest_file(lying).kind is DocumentKind.TEXT_PDF

    also_lying = tmp_path / "scan.pdf"
    also_lying.write_bytes((INVOICES / "email_2026-12-04_vahan.eml").read_bytes())
    assert ingest_file(also_lying).kind is DocumentKind.EMAIL


def test_sniff_does_not_mistake_prose_for_email() -> None:
    assert sniff(b"Dear Anahit,\n\nPlease pay the invoice.\n") == "unknown"
    assert sniff(b"From: a@b.am\nSubject: hi\n\nbody") == "email"


def test_sha256_is_the_content_hash() -> None:
    import hashlib
    path = INVOICES / "MT-2026-1101.pdf"
    assert ingest_file(path).sha256 == hashlib.sha256(path.read_bytes()).hexdigest()


def test_missing_file_fails_cleanly() -> None:
    doc = ingest_file(Path("does") / "not" / "exist.pdf")
    assert doc.failed and "cannot read file" in (doc.error or "")
