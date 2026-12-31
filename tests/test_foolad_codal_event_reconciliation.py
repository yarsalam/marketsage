import json
import math
import re
from pathlib import Path


RECORD = (
    Path(__file__).parents[1]
    / "data/market-research/iran-equities/adjustment-evidence/foolad/codal"
    / "FOOLAD-CODAL-SC-2023-03.json"
)


def load_record():
    return json.loads(RECORD.read_text(encoding="utf-8"))


def test_codal_registration_and_tsetmc_share_counts_reconcile_exactly():
    record = load_record()
    action = record["issuer_action"]
    market = record["linked_market_event"]

    assert action["shares_before"] == market["old_shares"] == 530_000_000_000
    assert action["shares_after"] == market["new_shares"] == 800_000_000_000
    assert action["shares_delta"] == market["delta_shares"] == 270_000_000_000
    assert action["shares_after"] - action["shares_before"] == action["shares_delta"]
    assert math.isclose(
        market["new_to_old_ratio"],
        market["new_shares"] / market["old_shares"],
        rel_tol=1e-12,
        abs_tol=0.0,
    )
    assert round(market["increase_percent"]) == action["stated_increase_percent"] == 51


def test_meeting_registration_and_provider_dates_remain_distinct():
    record = load_record()
    dates = {
        item["milestone"]: item["gregorian_date"]
        for item in record["chronology"]
    }

    assert dates == {
        "extraordinary_general_meeting": "2023-03-15",
        "legal_registration": "2023-03-16",
        "tsetmc_share_change_d_even": "2023-03-19",
    }
    assert len(set(dates.values())) == 3


def test_source_hashes_are_sha256_and_scanned_attachment_ocr_is_disclosed():
    record = load_record()
    sources = record["codal_sources"]

    hashes = []
    for source in sources:
        hashes.extend(
            value for key, value in source.items()
            if key.endswith("_sha256")
        )
    assert len(hashes) >= 6
    assert all(re.fullmatch(r"[0-9a-f]{64}", value) for value in hashes)

    registration = next(item for item in sources if item["tracing_no"] == "1004878")
    assert registration["registry_certificate_visual_review"]["review_method"] == "manual_visual_inspection"
    assert registration["registry_certificate_visual_review"]["automated_ocr_performed"] is True
    assert registration["ocr"]["engine"] == "Tesseract"
    assert registration["ocr"]["language"] == "fas"
    assert registration["ocr"]["numeric_claims_independently_verified_against_image"] is False


def test_reconciliation_remains_pending_and_does_not_promote_ledger_or_production():
    record = load_record()
    reconciliation = record["reconciliation"]
    review = record["review_state"]

    assert reconciliation["candidate_link_status"] == "STRONG_CORROBORATION_REQUIRES_EXPLICIT_REVIEW"
    assert review["reviewer_decision"] == "PENDING"
    assert review["event_ledger_changed"] is False
    assert review["event_promoted"] is False
    assert review["production_approved"] is False
    assert review["total_return_validated"] is False
