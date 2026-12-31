from __future__ import annotations

from scripts.research.adjustment.acquisition.extract_codal_economic_claims import (
    EconomicClaimExtractionError,
    extract_economic_claims,
)


def _bundle(text: str, *, status: str = "TEXT_EXTRACTED") -> dict:
    return {
        "schema": "marketsage.codal.document-extraction.v1",
        "document_id": "codal-pdf:" + "a" * 64,
        "source": {
            "sha256": "a" * 64,
            "byte_count": 1234,
            "detected_type": "pdf",
        },
        "pages": [{
            "page_number": 2,
            "status": status,
            "raw_text": text,
        }],
    }


def test_extracts_labeled_capital_and_share_count_with_exact_offsets():
    text = "سرمایه قبلی شرکت ۱٬۰۰۰٬۰۰۰ ریال و تعداد سهام ۱۰۰٬۰۰۰ سهم است."
    result = extract_economic_claims(_bundle(text))

    capital = next(c for c in result["claims"] if c["claim_type"] == "capital_before")
    shares = next(c for c in result["claims"] if c["claim_type"] == "share_count")
    assert capital["value_raw"] == "۱٬۰۰۰٬۰۰۰"
    assert capital["value_normalized"] == "1000000"
    assert shares["value_normalized"] == "100000"
    for claim in (capital, shares):
        start, end = claim["source_location"]["text_offsets"]
        assert text[start:end] == claim["value_raw"]
        assert claim["source_location"]["page_number"] == 2
        assert claim["verified"] is False
        assert claim["review_status"] == "PENDING"


def test_extracts_date_mentions_without_assigning_date_semantics():
    result = extract_economic_claims(_bundle("تاریخ مجمع ۱۴۰۲/۰۵/۱۷ اعلام شد."))
    date = next(c for c in result["claims"] if c["claim_type"] == "date_mention")
    assert date["value_normalized"] == "1402-05-17"
    assert date["confidence"] == "LOW"
    assert date["label_raw"] is None


def test_unlabeled_numbers_are_not_economic_claims():
    result = extract_economic_claims(_bundle("در این گزارش عدد ۱۲۳۴ و مبلغ ۵۰۰ آمده است."))
    assert result["claims"] == []


def test_ocr_or_manual_review_page_does_not_emit_claims():
    result = extract_economic_claims(
        _bundle("تعداد سهام ۱۰۰۰", status="OCR_REQUIRED")
    )
    assert result["claims"] == []


def test_claims_never_approve_factor_or_legal_classification():
    result = extract_economic_claims(_bundle("آورده نقدی ۵۰۰٬۰۰۰ ریال"))
    assert result["review"]["all_claims_verified"] is False
    assert result["review"]["legal_event_classification_performed"] is False
    assert result["review"]["adjustment_factor_approved"] is False


def test_rejects_wrong_input_schema():
    payload = _bundle("متن")
    payload["schema"] = "unknown"
    try:
        extract_economic_claims(payload)
    except EconomicClaimExtractionError:
        pass
    else:
        raise AssertionError("wrong schema must be rejected")
