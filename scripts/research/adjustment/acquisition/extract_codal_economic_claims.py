"""Rule-based extraction of review-only economic claims from CODAL PDF text bundles.

Claims are observations of text, not verified facts, legal classifications, or
adjustment inputs. Every claim retains its exact page text span and source hash.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any


INPUT_SCHEMA = "marketsage.codal.document-extraction.v1"
OUTPUT_SCHEMA = "marketsage.codal.extracted-economic-claims.v1"

_DIGIT_MAP = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_NUMBER = r"(?:\d{1,3}(?:[٬,]\d{3})+|\d+)(?:[٫.]\d+)?"
_DATE = re.compile(r"(?<![0-9۰-۹٠-٩])[1۱][3۳4۴][0-9۰-۹٠-٩]{2}[/-][0-9۰-۹٠-٩]{1,2}[/-][0-9۰-۹٠-٩]{1,2}(?![0-9۰-۹٠-٩])")
_NUMERIC = re.compile(_NUMBER)

# The label is deliberately required. Unlabelled numbers are not assigned an
# economic meaning by this extractor.
_FIELD_PATTERNS: tuple[tuple[str, str], ...] = (
    ("capital_before", r"(?:سرمایه\s+(?:قبلی|قبل\s+از\s+افزایش))"),
    ("capital_after", r"(?:سرمایه\s+(?:جدید|پس\s+از\s+افزایش|نهایی)|سرمایه\s+شرکت\s+پس)"),
    ("share_count", r"(?:تعداد\s+سهام|سهام\s+منتشره|تعداد\s+کل\s+سهام)"),
    ("nominal_value", r"(?:ارزش\s+اسمی\s+(?:هر\s+)?سهم|مبلغ\s+اسمی\s+(?:هر\s+)?سهم)"),
    ("subscription_price", r"(?:قیمت\s+پذیره\s*نویسی|بهای\s+پذیره\s*نویسی|مبلغ\s+قابل\s+پرداخت\s+هر\s+سهم)"),
    ("cash_contribution", r"(?:آورده\s+نقدی|مطالبات\s+و\s+آورده\s+نقدی|وجوه\s+نقدی)"),
    ("retained_earnings", r"(?:سود\s+انباشته)"),
    ("reserves", r"(?:اندوخته(?:\s+قانونی|\s+سایر)? )"),
    ("revaluation_surplus", r"(?:مازاد\s+تجدید\s+ارزیابی)"),
    ("debt_conversion", r"(?:تبدیل\s+مطالبات|مطالبات\s+حال\s+شده)"),
    ("free_shares", r"(?:سهام\s+جایزه|افزایش\s+سرمایه\s+از\s+محل\s+سود\s+انباشته)"),
)

class EconomicClaimExtractionError(ValueError):
    """Raised when an extraction bundle cannot be safely consumed."""


def _ascii_digits(value: str) -> str:
    return value.translate(_DIGIT_MAP).replace("٬", ",").replace("٫", ".")


def _decimal_string(value: str) -> str | None:
    normalized = _ascii_digits(value).replace(",", "")
    try:
        from decimal import Decimal, InvalidOperation
        number = Decimal(normalized)
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite():
        return None
    return format(number, "f")


def _claim_id(document_sha256: str, page: int, start: int, end: int, field: str) -> str:
    raw = f"{document_sha256}:{page}:{start}:{end}:{field}".encode("utf-8")
    return "codal-claim:" + hashlib.sha256(raw).hexdigest()[:24]


def extract_economic_claims(bundle: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(bundle, dict) or bundle.get("schema") != INPUT_SCHEMA:
        raise EconomicClaimExtractionError("unsupported document extraction schema")
    source = bundle.get("source")
    pages = bundle.get("pages")
    if not isinstance(source, dict) or not isinstance(pages, list):
        raise EconomicClaimExtractionError("source and pages are required")
    digest = source.get("sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise EconomicClaimExtractionError("source SHA-256 is invalid")

    claims: list[dict[str, Any]] = []
    for page in pages:
        if not isinstance(page, dict):
            raise EconomicClaimExtractionError("page record must be an object")
        page_number = page.get("page_number")
        text = page.get("raw_text")
        status = page.get("status")
        if not isinstance(page_number, int) or page_number < 1 or not isinstance(text, str):
            raise EconomicClaimExtractionError("page number or raw text is invalid")
        # No claim is emitted from pages whose native text is absent or ambiguous.
        if status not in {"TEXT_EXTRACTED", "TEXT_AND_IMAGE_CONTENT"}:
            continue

        for field, label_pattern in _FIELD_PATTERNS:
            pattern = re.compile(
                rf"(?P<label>{label_pattern})[^\n\r]{{0,100}}?(?P<number>{_NUMBER})",
                re.IGNORECASE,
            )
            for match in pattern.finditer(text):
                raw_number = match.group("number")
                normalized = _decimal_string(raw_number)
                if normalized is None:
                    continue
                start, end = match.span("number")
                quote_start, quote_end = max(0, start - 100), min(len(text), end + 100)
                quote = text[quote_start:quote_end]
                claims.append({
                    "claim_id": _claim_id(digest, page_number, start, end, field),
                    "claim_type": field,
                    "value_type": "decimal",
                    "value_raw": raw_number,
                    "value_normalized": normalized,
                    "unit": None,
                    "label_raw": match.group("label"),
                    "evidence_quote": quote,
                    "source_location": {
                        "document_sha256": digest,
                        "page_number": page_number,
                        "text_offsets": [start, end],
                        "quote_offsets": [quote_start, quote_end],
                    },
                    "extraction_method": "label_nearby_numeric_rule",
                    "confidence": "LOW",
                    "review_status": "PENDING",
                    "verified": False,
                })

        for match in _DATE.finditer(text):
            start, end = match.span()
            raw_date = match.group(0)
            claims.append({
                "claim_id": _claim_id(digest, page_number, start, end, "date_mention"),
                "claim_type": "date_mention",
                "value_type": "date_string",
                "value_raw": raw_date,
                "value_normalized": _ascii_digits(raw_date).replace("/", "-"),
                "unit": None,
                "label_raw": None,
                "evidence_quote": text[max(0, start - 80):min(len(text), end + 80)],
                "source_location": {
                    "document_sha256": digest,
                    "page_number": page_number,
                    "text_offsets": [start, end],
                },
                "extraction_method": "date_pattern",
                "confidence": "LOW",
                "review_status": "PENDING",
                "verified": False,
            })

    claims.sort(key=lambda item: (
        item["source_location"]["page_number"],
        item["source_location"]["text_offsets"][0],
        item["claim_type"],
    ))
    return {
        "schema": OUTPUT_SCHEMA,
        "document_id": bundle.get("document_id"),
        "source": {
            "sha256": digest,
            "byte_count": source.get("byte_count"),
            "detected_type": source.get("detected_type"),
        },
        "claim_count": len(claims),
        "claims": claims,
        "review": {
            "status": "PENDING",
            "all_claims_verified": False,
            "legal_event_classification_performed": False,
            "adjustment_factor_approved": False,
        },
        "limitations": [
            "Claims are text observations, not verified economic facts.",
            "Numbers are not assigned units or currency unless separately reviewed.",
            "Date mentions are not classified as event-effective, announcement, registration, or payment dates.",
            "No event classification, arithmetic reconciliation, factor calculation, or adjusted series is produced.",
            "Native text extraction can omit scanned regions, tables, columns, or image-only content.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    bundle = json.loads(args.bundle.read_text(encoding="utf-8"))
    result = extract_economic_claims(bundle)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "document_id": result["document_id"],
        "claim_count": result["claim_count"],
        "status": result["review"]["status"],
        "adjustment_factor_approved": False,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
