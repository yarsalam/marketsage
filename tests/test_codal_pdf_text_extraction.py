from __future__ import annotations

import hashlib

import fitz
import pytest

from scripts.research.adjustment.acquisition.extract_codal_pdf_text import (
    ExtractionBundleError,
    build_extraction_bundle,
)
from scripts.research.adjustment.acquisition.inventory_codal_pdf import inspect_pdf


def _pdf(path, text):
    document = fitz.open()
    page = document.new_page()
    if text:
        page.insert_text((72, 72), text)
    document.save(path)
    document.close()
    return path


def test_native_text_bundle_preserves_raw_text_and_page_provenance(tmp_path):
    source = _pdf(tmp_path / "notice.pdf", "Capital increase registered 1401/12/25")
    inventory = inspect_pdf(source)

    bundle = build_extraction_bundle(inventory, source)

    page = bundle["pages"][0]
    assert bundle["schema"] == "marketsage.codal.document-extraction.v1"
    assert bundle["document_id"] == "codal-pdf:" + hashlib.sha256(source.read_bytes()).hexdigest()
    assert "1401/12/25" in page["raw_text"]
    assert page["normalized_text"] == page["raw_text"]
    assert page["source_location"]["page_number"] == 1
    assert page["source_location"]["document_sha256"] == bundle["source"]["sha256"]
    assert bundle["claims"] == []
    assert bundle["review"]["legal_event_classification_performed"] is False
    assert bundle["review"]["adjustment_factor_approved"] is False


def test_empty_page_is_not_misreported_as_ocr_complete(tmp_path):
    source = _pdf(tmp_path / "scan.pdf", "")
    inventory = inspect_pdf(source)

    bundle = build_extraction_bundle(inventory, source)

    assert bundle["extraction"]["status"] == "PARTIAL_MANUAL_REVIEW_REQUIRED"
    assert bundle["extraction"]["ocr_performed"] is False
    assert bundle["pages"][0]["method"] == "manual_review_required"


def test_source_hash_mismatch_is_rejected(tmp_path):
    source = _pdf(tmp_path / "notice.pdf", "Notice")
    inventory = inspect_pdf(source)
    source.write_bytes(source.read_bytes() + b"changed")

    with pytest.raises(ExtractionBundleError, match="SHA-256"):
        build_extraction_bundle(inventory, source)


def test_inconsistent_page_count_is_rejected(tmp_path):
    source = _pdf(tmp_path / "notice.pdf", "Notice")
    inventory = inspect_pdf(source)
    inventory["page_count"] = 2

    with pytest.raises(ExtractionBundleError, match="page_count"):
        build_extraction_bundle(inventory, source)


def test_persian_arabic_normalization_does_not_change_raw_text(tmp_path):
    source = _pdf(tmp_path / "notice.pdf", "ي ك")
    inventory = inspect_pdf(source)

    bundle = build_extraction_bundle(inventory, source)

    page = bundle["pages"][0]
    assert page["raw_text"] != page["normalized_text"]
    assert "\u06cc" in page["normalized_text"]
    assert "\u06a9" in page["normalized_text"]
