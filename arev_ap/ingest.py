"""Turn any file in an input folder into a Document the rest of the pipeline reads.

File type is decided by content, never by extension: the folder is full of
things called scan_20261121_0902.pdf and IMG_4471.png, and the held-out set has
names like "WhatsApp Image 2026-12-05 at 10.14.22.jpeg". A supplier renaming a
PDF to .txt must not change how we read it.

A Document carries either numbered text lines or page images, never both:
  text PDF      -> text lines straight from the PDF
  scanned PDF   -> page images rendered at 200 dpi, for the vision model
  PNG / JPEG    -> one page image, EXIF rotation applied
  .eml          -> text lines from the body, UNLESS a PDF or image is attached,
                   in which case the attachment is the invoice
  anything else -> kind UNKNOWN, which the pipeline turns into EXTRACTION_FAILED

Nothing here calls a model and nothing here interprets the content.
"""

from __future__ import annotations

import email
import email.policy
import hashlib
import io
from enum import StrEnum
from html.parser import HTMLParser
from pathlib import Path

import pymupdf
from PIL import Image, ImageOps
from pydantic import BaseModel, ConfigDict
from pydantic import Field as PydanticField

#: Reason code the pipeline raises for anything this module could not read.
EXTRACTION_FAILED = "EXTRACTION_FAILED"

#: Resolution for rendering a PDF page that has no text layer.
RENDER_DPI = 200

#: A page yielding fewer than this many characters is treated as having no text
#: layer. The dev set is unambiguous - real text pages carry 500+ characters,
#: scans carry exactly 0 - so the threshold only has to catch stray artefacts.
MIN_TEXT_CHARS_PER_PAGE = 20

#: How deep to follow an email attached to an email before giving up.
MAX_EMAIL_DEPTH = 3

_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"%PDF", "pdf"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"II*\x00", "image/tiff"),
    (b"MM\x00*", "image/tiff"),
)


class DocumentKind(StrEnum):
    TEXT_PDF = "text_pdf"
    SCANNED_PDF = "scanned_pdf"
    IMAGE = "image"
    EMAIL = "email"
    UNKNOWN = "unknown"


class TextLine(BaseModel):
    model_config = ConfigDict(frozen=True)

    page: int = PydanticField(ge=1)
    line: int = PydanticField(ge=1)
    text: str


class PageImage(BaseModel):
    model_config = ConfigDict(frozen=True)

    page: int = PydanticField(ge=1)
    data: bytes
    media_type: str
    dpi: int | None = None


class Document(BaseModel):
    """One input file, read but not interpreted."""

    path: str
    sha256: str
    kind: DocumentKind
    text_lines: list[TextLine] = PydanticField(default_factory=list)
    page_images: list[PageImage] = PydanticField(default_factory=list)
    note: str | None = None
    """How we got here, e.g. which attachment of which email."""
    error: str | None = None

    @property
    def failed(self) -> bool:
        return self.kind is DocumentKind.UNKNOWN or self.error is not None

    @property
    def pages(self) -> int:
        if self.page_images:
            return len(self.page_images)
        return max((line.page for line in self.text_lines), default=0)


# ------------------------------------------------------------------ detection
def sniff(data: bytes) -> str:
    """Name the content type from the bytes themselves.

    Returns 'pdf', an image media type, 'email', or 'unknown'.
    """
    for magic, kind in _MAGIC:
        if data.startswith(magic):
            return kind
    return "email" if _looks_like_email(data) else "unknown"


def _looks_like_email(data: bytes) -> bool:
    """True if the file opens with RFC 5322 headers.

    Email has no magic bytes, so we check the shape instead: the first few
    non-blank lines must be `Header: value`, and at least one must be a header
    an actual message always carries.
    """
    head = data[:4096].decode("utf-8", errors="replace")
    seen: list[str] = []
    for raw in head.splitlines():
        if not raw.strip():
            break  # blank line ends the header block
        if raw[:1] in (" ", "\t"):
            continue  # folded continuation of the previous header
        name, sep, _ = raw.partition(":")
        if not sep or not name or not all(c.isalnum() or c in "-_" for c in name):
            return False
        seen.append(name.lower())
    return bool({"from", "to", "subject", "date", "message-id"} & set(seen))


# ------------------------------------------------------------------- readers
def numbered_lines(text: str, page: int, start: int = 1) -> list[TextLine]:
    """Split a page into numbered, non-blank lines.

    Blank lines are dropped and the rest numbered 1..n, so a citation of
    'page 1, line 7' means the seventh thing actually written on the page.
    """
    out: list[TextLine] = []
    number = start
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped:
            continue
        out.append(TextLine(page=page, line=number, text=stripped))
        number += 1
    return out


def _read_pdf(data: bytes) -> tuple[DocumentKind, list[TextLine], list[PageImage]]:
    """Text lines if the PDF has a text layer, rendered pages if it does not."""
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        per_page = [page.get_text() for page in doc]
        has_text = all(
            len(text.strip()) >= MIN_TEXT_CHARS_PER_PAGE for text in per_page
        ) and bool(per_page)

        if has_text:
            lines: list[TextLine] = []
            for index, text in enumerate(per_page, start=1):
                lines.extend(numbered_lines(text, page=index))
            return DocumentKind.TEXT_PDF, lines, []

        images = [
            PageImage(
                page=index,
                data=page.get_pixmap(dpi=RENDER_DPI).tobytes("png"),
                media_type="image/png",
                dpi=RENDER_DPI,
            )
            for index, page in enumerate(doc, start=1)
        ]
        return DocumentKind.SCANNED_PDF, [], images


def _read_image(data: bytes, media_type: str) -> PageImage:
    """One page image, with EXIF rotation applied if the camera recorded one.

    Phone photos are routinely stored sideways with an orientation tag. A vision
    model reading the raw bytes sees the invoice rotated; applying the tag first
    is the difference between a readable page and an unreadable one.
    """
    orientation = _exif_orientation(data)
    if orientation in (None, 1):
        return PageImage(page=1, data=data, media_type=media_type)

    with Image.open(io.BytesIO(data)) as img:
        upright = ImageOps.exif_transpose(img)
        buffer = io.BytesIO()
        # Keep the original encoding: re-coding a photo to PNG can multiply its
        # size, and these get uploaded to a vision model.
        fmt = "JPEG" if media_type == "image/jpeg" else "PNG"
        if fmt == "JPEG" and upright.mode not in ("RGB", "L"):
            upright = upright.convert("RGB")
        upright.save(buffer, format=fmt, **({"quality": 90} if fmt == "JPEG" else {}))

    return PageImage(page=1, data=buffer.getvalue(), media_type=media_type)


def _exif_orientation(data: bytes) -> int | None:
    try:
        with Image.open(io.BytesIO(data)) as img:
            return img.getexif().get(0x0112)
    except Exception:
        return None


class _HTMLToText(HTMLParser):
    """Minimal HTML stripper, so an HTML-only email still yields readable lines."""

    _BREAKS = {"br", "p", "div", "tr", "li", "table", "h1", "h2", "h3", "h4"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: object) -> None:
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in self._BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag in self._BREAKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)

    def text(self) -> str:
        return "".join(self.parts)


def _html_to_text(html: str) -> str:
    parser = _HTMLToText()
    parser.feed(html)
    parser.close()
    return parser.text()


def _read_email(
    data: bytes, path: str, sha: str, depth: int
) -> Document:
    """Body text, unless the real invoice is attached - then read the attachment."""
    message = email.message_from_bytes(data, policy=email.policy.default)

    for part in message.walk():
        if part.get_content_maintype() == "multipart":
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        kind = sniff(payload)
        if kind == "pdf" or kind.startswith("image/"):
            name = part.get_filename() or "attachment"
            inner = _build(payload, path=path, sha=sha, depth=depth + 1)
            inner.note = f"read from attachment {name!r} of {Path(path).name}"
            return inner

    body = message.get_body(preferencelist=("plain", "html"))
    if body is None:
        return Document(path=path, sha256=sha, kind=DocumentKind.EMAIL,
                        error="email has no readable body")

    text = body.get_content()
    if body.get_content_subtype() == "html":
        text = _html_to_text(text)

    # The subject routinely carries the invoice number, so it is line 1.
    subject = message.get("subject", "")
    header = f"Subject: {subject}\n" if subject else ""
    return Document(path=path, sha256=sha, kind=DocumentKind.EMAIL,
                    text_lines=numbered_lines(header + text, page=1))


# ------------------------------------------------------------------- the door
def _build(data: bytes, path: str, sha: str, depth: int = 0) -> Document:
    kind = sniff(data)

    if kind == "pdf":
        doc_kind, lines, images = _read_pdf(data)
        return Document(path=path, sha256=sha, kind=doc_kind,
                        text_lines=lines, page_images=images)

    if kind.startswith("image/"):
        return Document(path=path, sha256=sha, kind=DocumentKind.IMAGE,
                        page_images=[_read_image(data, kind)])

    if kind == "email":
        if depth >= MAX_EMAIL_DEPTH:
            return Document(path=path, sha256=sha, kind=DocumentKind.UNKNOWN,
                            error=f"email nested more than {MAX_EMAIL_DEPTH} deep")
        return _read_email(data, path=path, sha=sha, depth=depth)

    return Document(path=path, sha256=sha, kind=DocumentKind.UNKNOWN,
                    error="unrecognised file type")


def ingest_bytes(data: bytes, path: str) -> Document:
    """Read raw bytes. Used for attachments and for tests."""
    return _build(data, path=path, sha=hashlib.sha256(data).hexdigest())


def ingest_file(path: Path | str) -> Document:
    """Read one file. Never raises: an unreadable file comes back marked failed."""
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError as exc:
        return Document(path=str(path), sha256="", kind=DocumentKind.UNKNOWN,
                        error=f"cannot read file: {exc}")

    sha = hashlib.sha256(data).hexdigest()
    try:
        return _build(data, path=str(path), sha=sha)
    except Exception as exc:  # a corrupt PDF must not stop the run
        return Document(path=str(path), sha256=sha, kind=DocumentKind.UNKNOWN,
                        error=f"{type(exc).__name__}: {exc}")


def ingest_folder(folder: Path | str) -> list[Document]:
    """Every file in the folder, in a stable order. One file in, one Document out."""
    return [ingest_file(p) for p in sorted(Path(folder).iterdir()) if p.is_file()]


# ------------------------------------------------------------------- report
def main() -> None:
    """python -m arev_ap.ingest <folder> - what each file turned into."""
    import sys

    folder = Path(sys.argv[1] if len(sys.argv) > 1 else "data/part2/invoices")
    docs = ingest_folder(folder)

    width = max(len(Path(d.path).name) for d in docs)
    print(f"{'file':<{width}}  {'detected type':<13} {'pages':>5}  content")
    print("-" * (width + 40))
    for doc in docs:
        if doc.page_images:
            content = f"{len(doc.page_images)} image(s) @ {doc.page_images[0].dpi or 'native'} dpi"
        elif doc.text_lines:
            content = f"{len(doc.text_lines)} lines"
        else:
            content = doc.error or "empty"
        print(f"{Path(doc.path).name:<{width}}  {doc.kind.value:<13} {doc.pages:>5}  {content}")

    kinds = sorted({d.kind.value for d in docs})
    print(f"\n{len(docs)} files -> {', '.join(f'{k}: {sum(1 for d in docs if d.kind == k)}' for k in kinds)}")
    failed = [d for d in docs if d.failed]
    print(f"failed: {len(failed)}" + (f" ({', '.join(Path(d.path).name for d in failed)})" if failed else ""))


if __name__ == "__main__":
    main()
