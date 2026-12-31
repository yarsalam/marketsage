"""Build a provenance-preserving text extraction bundle from a CODAL PDF inventory.

This stage consumes the read-only inventory and the unchanged source PDF. It does
not perform OCR, infer event semantics, create claims, or approve evidence.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any


SCHEMA = "marketsage.codal.document-extraction.v1"


class ExtractionBundleError(ValueError):
    """Raised when inventory and immutable source bytes cannot be reconciled."""


def _normalize_persian_comparison(text: str) -> str:
    """Return a comparison-only form; raw parser output is never overwritten."""
    return text.replace("\u064a", "\u06cc").replace("\u0643", "\u06a9")


def build_extraction_bundle(inventory: dict[str, Any], source: str | Path) -> dict[str, Any]:
    path = Path(source)
    if not path.is_file():
        raise ExtractionBundleError("source PDF does not exist")
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()

    source_record = inventory.get("source") if isinstance(inventory, dict) else None
    if not isinstance(source_record, dict):
        raise ExtractionBundleError("inventory has no source record")
    if source_record.get("detected_type") != "pdf":
        raise ExtractionBundleError("inventory source is not identified as PDF")
    if source_record.get("sha256") != digest:
        raise ExtractionBundleError("source PDF SHA-256 does not match inventory")
    if source_record.get("byte_count") != len(raw):
        raise ExtractionBundleError("source PDF byte count does not match inventory")

    parser = inventory.get("parser")
    pages = inventory.get("pages")
    if not isinstance(parser, dict) or not isinstance(pages, list) or not pages:
        raise ExtractionBundleError("inventory parser metadata or pages are missing")

    extracted_pages: list[dict[str, Any]] = []
    seen_page_numbers: set[int] = set()
    for item in pages:
        if not isinstance(item, dict):
            raise ExtractionBundleError("inventory page is not an object")
        number = item.get("page_number")
        if not isinstance(number, int) or number < 1 or number in seen_page_numbers:
            raise ExtractionBundleError("inventory page numbers must be unique positive integers")
        seen_page_numbers.add(number)
        status = item.get("status")
        raw_text = item.get("raw_text")
        if not isinstance(raw_text, str):
            raise ExtractionBundleError(f"page {number} raw_text must be a string")
        if status in {"TEXT_EXTRACTED", "TEXT_AND_IMAGE_CONTENT"} and not raw_text.strip():
            raise ExtractionBundleError(f"page {number} claims text extraction but has no text")
        if status == "OCR_REQUIRED" and raw_text:
            raise ExtractionBundleError(f"page {number} claims OCR required but contains native text")
        if status not in {
            "TEXT_EXTRACTED", "TEXT_AND_IMAGE_CONTENT", "OCR_REQUIRED", "EMPTY_OR_UNREADABLE"
        }:
            raise ExtractionBundleError(f"page {number} has unsupported inventory status")

        extracted_pages.append({
            "page_number": number,
            "status": status,
            "method": "native_pdf_text" if raw_text.strip() else (
                "ocr_required" if status == "OCR_REQUIRED" else "manual_review_required"
            ),
            "raw_text": raw_text,
            "normalized_text": _normalize_persian_comparison(raw_text),
            "text_char_count": len(raw_text.strip()),
            "embedded_image_count": item.get("embedded_image_count", 0),
            "page_width_points": item.get("page_width_points"),
            "page_height_points": item.get("page_height_points"),
            "source_location": {
                "document_sha256": digest,
                "page_number": number,
                "text_offsets": [0, len(raw_text)] if raw_text else None,
            },
            "confidence": None,
            "warnings": (
                ["native text may coexist with image-only regions; OCR not performed"]
                if status == "TEXT_AND_IMAGE_CONTENT" else
                ["OCR required; no OCR was performed"]
                if status == "OCR_REQUIRED" else
                ["page has no usable native text"]
                if status == "EMPTY_OR_UNREADABLE" else []
            ),
        })

    extracted_pages.sort(key=lambda page: page["page_number"])
    expected_count = inventory.get("page_count")
    if expected_count != len(extracted_pages):
        raise ExtractionBundleError("inventory page_count does not match page records")
    if [p["page_number"] for p in extracted_pages] != list(range(1, expected_count + 1)):
        raise ExtractionBundleError("inventory page records are not a complete ordered sequence")

    statuses = {page["status"] for page in extracted_pages}
    if statuses == {"TEXT_EXTRACTED"}:
        extraction_status = "TEXT_EXTRACTED"
    elif "OCR_REQUIRED" in statuses or "TEXT_AND_IMAGE_CONTENT" in statuses:
        extraction_status = "PARTIAL_OCR_REQUIRED"
    elif "EMPTY_OR_UNREADABLE" in statuses:
        extraction_status = "PARTIAL_MANUAL_REVIEW_REQUIRED"
    else:
        extraction_status = "PARTIAL"

    return {
        "schema": SCHEMA,
        "document_id": f"codal-pdf:{digest}",
        "source": {
            "path": str(path),
            "sha256": digest,
            "byte_count": len(raw),
            "detected_type": "pdf",
        },
        "extraction": {
            "status": extraction_status,
            "toolchain": [{
                "name": parser.get("name"),
                "version": parser.get("version"),
                "operation": "native_pdf_text_extraction",
            }],
            "ocr_performed": False,
        },
        "pages": extracted_pages,
        "claims": [],
        "review": {
            "status": "PENDING",
            "reviewer": None,
            "legal_event_classification_performed": False,
            "adjustment_factor_approved": False,
        },
        "limitations": [
            "Text extraction is not legal event classification or economic fact verification.",
            "No OCR, table interpretation, event claim, V7 decision, or adjustment factor is produced.",
            "Page-level source hash and page number are retained; text offsets are offsets in parser output, not PDF byte offsets.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--pdf", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    inventory = json.loads(args.inventory.read_text(encoding="utf-8"))
    bundle = build_extraction_bundle(inventory, args.pdf)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(bundle, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "document_id": bundle["document_id"],
        "page_count": len(bundle["pages"]),
        "status": bundle["extraction"]["status"],
        "claims": 0,
        "adjustment_factor_approved": False,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
