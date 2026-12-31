import hashlib
import importlib.util
from pathlib import Path

import fitz
import pytest


MODULE_PATH = Path(__file__).with_name("inventory_codal_pdf.py")
SPEC = importlib.util.spec_from_file_location("inventory_codal_pdf", MODULE_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000b49444154789c636000020000050001a5f645400000000049454e44ae426082"
)


def write_pdf(path: Path, *, native_text: bool, image: bool) -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    if native_text:
        page.insert_text((72, 72), "Capital increase registered 1401/12/25")
    if image:
        page.insert_image(fitz.Rect(72, 100, 172, 200), stream=PNG_1X1)
    raw = doc.tobytes()
    doc.close()
    path.write_bytes(raw)
    return raw


def test_native_text_pdf_is_page_level_text_extracted(tmp_path):
    source = tmp_path / "native.pdf"
    raw = write_pdf(source, native_text=True, image=False)

    result = MODULE.inspect_pdf(source)

    assert result["status"] == "TEXT_EXTRACTED"
    assert result["ocr_performed"] is False
    assert result["page_count"] == 1
    assert result["pages"][0]["status"] == "TEXT_EXTRACTED"
    assert "1401/12/25" in result["pages"][0]["raw_text"]
    assert result["source"]["sha256"] == hashlib.sha256(raw).hexdigest()


def test_image_only_pdf_is_routed_to_ocr_without_claiming_ocr(tmp_path):
    source = tmp_path / "scan.pdf"
    write_pdf(source, native_text=False, image=True)

    result = MODULE.inspect_pdf(source)

    assert result["status"] == "OCR_ROUTING_REVIEW_REQUIRED"
    assert result["ocr_performed"] is False
    assert result["pages"][0]["status"] == "OCR_REQUIRED"
    assert result["pages"][0]["embedded_image_count"] >= 1
    assert result["pages"][0]["raw_text"] == ""


def test_mixed_pdf_reports_native_text_and_image_content(tmp_path):
    source = tmp_path / "mixed.pdf"
    write_pdf(source, native_text=True, image=True)

    result = MODULE.inspect_pdf(source)

    assert result["status"] == "OCR_ROUTING_REVIEW_REQUIRED"
    assert result["pages"][0]["status"] == "TEXT_AND_IMAGE_CONTENT"
    assert result["pages"][0]["text_char_count"] > 0
    assert result["pages"][0]["embedded_image_count"] >= 1


def test_non_pdf_signature_is_rejected(tmp_path):
    source = tmp_path / "not-pdf.pdf"
    source.write_bytes(b"<html>not a PDF</html>")

    with pytest.raises(MODULE.PDFInventoryError, match="signature"):
        MODULE.inspect_pdf(source)


def test_page_limit_is_enforced(tmp_path):
    source = tmp_path / "two-pages.pdf"
    doc = fitz.open()
    doc.new_page()
    doc.new_page()
    doc.save(source)
    doc.close()

    with pytest.raises(MODULE.PDFInventoryError, match="page count"):
        MODULE.inspect_pdf(source, max_pages=1)
