from __future__ import annotations

import copy
import hashlib

import pytest

from scripts.research.adjustment.acquisition.attach_codal_claims_to_review_packet import (
    ClaimAttachmentError,
    attach_claims,
)


DIGEST = hashlib.sha256(b"source pdf").hexdigest()


def _packet():
    return {
        "schema": "marketsage.v7.codal-evidence-review-packet.v1",
        "v7_bundle_compatible": False,
        "adjustment_factor_approved": False,
        "preserved_acquisition_gaps": [{"record": 9, "reason": "DOWNLOAD_FAILED"}],
        "review_packets": [{
            "candidate_id": "candidate:1",
            "sha256": DIGEST,
            "review_submission": {
                "event_specific_economics": {
                    "status": "NOT_ASSESSED",
                    "fields": {},
                    "evidence_ids": [],
                },
                "event": {"event_type": None},
            },
        }],
    }


def _claims():
    return {
        "schema": "marketsage.codal.extracted-economic-claims.v1",
        "source": {"sha256": DIGEST},
        "claims": [{
            "claim_id": "codal-claim:abc",
            "claim_type": "capital_before",
            "value_raw": "۱۰۰۰",
            "value_normalized": "1000",
            "verified": False,
            "review_status": "PENDING",
            "source_location": {
                "document_sha256": DIGEST,
                "page_number": 1,
                "text_offsets": [10, 14],
            },
        }],
    }


def test_attaches_claims_only_to_exact_pdf_hash_and_preserves_review_fields():
    packet = _packet()
    original_review = copy.deepcopy(packet["review_packets"][0]["review_submission"])
    result = attach_claims(packet, [_claims()])

    attached = result["review_packets"][0]
    assert attached["machine_claims_status"] == "PENDING_HUMAN_REVIEW"
    assert attached["machine_extracted_claims"] == _claims()["claims"]
    assert attached["review_submission"] == original_review
    assert attached["review_submission"]["event_specific_economics"]["fields"] == {}
    assert result["v7_bundle_compatible"] is False
    assert result["created_v7_decisions"] is False
    assert result["adjustment_factor_approved"] is False
    assert result["preserved_acquisition_gaps"] == packet["preserved_acquisition_gaps"]


def test_reports_claim_document_without_matching_candidate():
    packet = _packet()
    other = _claims()
    other["source"]["sha256"] = hashlib.sha256(b"another pdf").hexdigest()
    for claim in other["claims"]:
        claim["source_location"]["document_sha256"] = other["source"]["sha256"]

    result = attach_claims(packet, [other])
    assert result["review_packets"][0]["machine_claims_status"] == "NO_EXTRACTION_BUNDLE"
    assert result["review_packets"][0]["machine_extracted_claims"] == []
    assert result["unmatched_claim_document_sha256"] == [other["source"]["sha256"]]


def test_candidate_without_extraction_is_explicitly_marked():
    result = attach_claims(_packet(), [])
    assert result["review_packets"][0]["machine_claims_status"] == "NO_EXTRACTION_BUNDLE"


def test_rejects_claim_with_mismatched_provenance_hash():
    document = _claims()
    document["claims"][0]["source_location"]["document_sha256"] = "b" * 64
    with pytest.raises(ClaimAttachmentError, match="provenance"):
        attach_claims(_packet(), [document])


def test_rejects_claim_marked_verified_by_machine_extractor():
    document = _claims()
    document["claims"][0]["verified"] = True
    with pytest.raises(ClaimAttachmentError, match="unverified"):
        attach_claims(_packet(), [document])


def test_rejects_duplicate_documents_for_same_source_hash():
    with pytest.raises(ClaimAttachmentError, match="duplicate claims document"):
        attach_claims(_packet(), [_claims(), _claims()])


def test_rejects_packet_that_claims_factor_approval():
    packet = _packet()
    packet["adjustment_factor_approved"] = True
    with pytest.raises(ClaimAttachmentError, match="factor approval"):
        attach_claims(packet, [_claims()])
