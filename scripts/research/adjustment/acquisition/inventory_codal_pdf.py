"""Read-only, page-level PDF inventory for CODAL evidence.

This module never modifies source bytes and does not perform OCR. It classifies
pages for native-text extraction versus OCR routing and preserves source hashes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

try:
    import fitz
except ImportError as exc:  # pragma: no cover - exercised by CLI environment
    raise RuntimeError(
        "PyMuPDF is required; install scripts/research/adjustment/acquisition/"
        "requirements-codal-documents.txt"
    ) from exc


DEFAULT_MAX_BYTES = 100 * 1024 * 1024
DEFAULT_MAX_PAGES = 500


class PDFInventoryError(ValueError):
    """Raised when a PDF cannot be safely inventoried within configured bounds."""


def inspect_pdf(
    source: str | Path,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_pages: int = DEFAULT_MAX_PAGES,
) -> dict[str, Any]:
    """Inventory a PDF without altering it or invoking OCR/rendering."""
    path = Path(source)
    if not path.is_file():
        raise PDFInventoryError("source file does not exist")
    size = path.stat().st_size
    if size <= 0 or size > max_bytes:
        raise PDFInventoryError(f"PDF byte size outside allowed range: {size}")
    raw = path.read_bytes()
    if not raw.startswith(b"%PDF-"):
        raise PDFInventoryError("source does not have a PDF signature")
    digest = hashlib.sha256(raw).hexdigest()

    try:
        document = fitz.open(stream=raw, filetype="pdf")
    except Exception as exc:
        raise PDFInventoryError(f"PDF parser rejected source ({type(exc).__name__})") from exc

    try:
        if document.needs_pass:
            raise PDFInventoryError("encrypted PDF is not processed")
        page_count = document.page_count
        if page_count < 1 or page_count > max_pages:
            raise PDFInventoryError(f"PDF page count outside allowed range: {page_count}")

        pages: list[dict[str, Any]] = []
        for index in range(page_count):
            page = document.load_page(index)
            text = page.get_text("text", sort=True) or ""
            normalized_text = text.strip()
            image_count = len(page.get_images(full=True))
            text_chars = len(normalized_text)
            if text_chars > 0 and image_count > 0:
                status = "TEXT_AND_IMAGE_CONTENT"
                method = "native_pdf_text"
            elif text_chars > 0:
                status = "TEXT_EXTRACTED"
                method = "native_pdf_text"
            elif image_count > 0:
                status = "OCR_REQUIRED"
                method = "ocr_required"
            else:
                status = "EMPTY_OR_UNREADABLE"
                method = "manual_review_required"

            pages.append({
                "page_number": index + 1,
                "method": method,
                "status": status,
                "text_char_count": text_chars,
                "embedded_image_count": image_count,
                "page_width_points": round(float(page.rect.width), 3),
                "page_height_points": round(float(page.rect.height), 3),
                "raw_text": text if text_chars else "",
            })

        statuses = {page["status"] for page in pages}
        if statuses == {"TEXT_EXTRACTED"}:
            overall = "TEXT_EXTRACTED"
        elif "OCR_REQUIRED" in statuses or "TEXT_AND_IMAGE_CONTENT" in statuses:
            overall = "OCR_ROUTING_REVIEW_REQUIRED"
        elif "EMPTY_OR_UNREADABLE" in statuses:
            overall = "MANUAL_REVIEW_REQUIRED"
        else:
            overall = "PARTIAL_TEXT_REVIEW_REQUIRED"

        return {
            "schema_version": "1.0.0",
            "source": {
                "path": str(path),
                "byte_count": size,
                "sha256": digest,
                "detected_type": "pdf",
            },
            "parser": {"name": "PyMuPDF", "version": fitz.VersionBind},
            "page_count": page_count,
            "status": overall,
            "ocr_performed": False,
            "pages": pages,
        }
    finally:
        document.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Inventory CODAL PDF pages (no OCR).")
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    parser.add_argument("--max-pages", type=int, default=DEFAULT_MAX_PAGES)
    args = parser.parse_args()

    result = inspect_pdf(args.pdf, max_bytes=args.max_bytes, max_pages=args.max_pages)
    rendered = json.dumps(result, ensure_ascii=False, indent=2) + "\\n"
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
