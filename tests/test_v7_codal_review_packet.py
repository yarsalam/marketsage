from __future__ import annotations

import hashlib

import pytest

from scripts.research.adjustment.acquisition.build_v7_codal_review_packet import (
    ReviewPacketError,
    build_review_packet,
)


def _payload():
    digest = hashlib.sha256(b"codal evidence").hexdigest()
    return {
        "schema": "marketsage.v7.codal-evidence-candidates.v1",
        "v7_bundle_compatible": False,
        "adjustment_factor_approved": False,
        "candidates": [{
            "candidate_id": "v7-codal-candidate:abc123",
            "evidence_id": "codal-file:123",
            "source_kind": "CODAL",
            "locator": "https://codal.ir/letter/123",
            "local_path": "/evidence/123.pdf",
            "sha256": digest,
            "letter_id": "123",
            "title": "افزایش سرمایه",
            "detected_type": "CAPITAL_INCREASE",
            "review_state": "NOT_REVIEWED",
            "v7_admissible": False,
        }],
        "preserved_acquisition_gaps": [{"record": 2, "reason": "FILE_MISSING"}],
    }


def test_packet_is_deterministic_and_contains_explicit_blank_review_fields():
    payload = _payload()
    first = build_review_packet(payload)
    assert first == build_review_packet(payload)
    assert first["candidate_count"] == 1
    assert first["preserved_acquisition_gaps"] == payload["preserved_acquisition_gaps"]
    packet = first["review_packets"][0]
    review = packet["review_submission"]
    assert packet["v7_admissible"] is False
    assert review["retrieved_at"] is None
    assert review["instrument"]["ins_code"] is None
    assert review["event"]["event_type"] is None
    assert review["event_specific_economics"]["status"] == "NOT_ASSESSED"
    assert review["event_specific_economics"]["fields"] == {}
    assert first["v7_bundle_compatible"] is False
    assert first["created_v7_evidence_references"] is False
    assert first["created_v7_source_observations"] is False
    assert first["created_v7_events"] is False
    assert first["created_v7_decisions"] is False
    assert first["adjustment_factor_approved"] is False
    assert first["legal_event_classification_performed"] is False


def test_packet_treats_detected_type_only_as_untrusted_hint():
    packet = build_review_packet(_payload())["review_packets"][0]
    assert packet["document_metadata"]["detected_type_untrusted_hint"] == "CAPITAL_INCREASE"
    assert packet["review_submission"]["event"]["event_type"] is None


@pytest.mark.parametrize("field,value", [
    ("v7_bundle_compatible", True),
    ("adjustment_factor_approved", True),
])
def test_packet_rejects_candidate_payload_that_claims_compatibility_or_approval(field, value):
    payload = _payload()
    payload[field] = value
    with pytest.raises(ReviewPacketError):
        build_review_packet(payload)


def test_packet_rejects_candidate_that_is_already_reviewed_or_admissible():
    payload = _payload()
    payload["candidates"][0]["review_state"] = "MANUALLY_VERIFIED"
    with pytest.raises(ReviewPacketError, match="unreviewed"):
        build_review_packet(payload)

    payload = _payload()
    payload["candidates"][0]["v7_admissible"] = True
    with pytest.raises(ReviewPacketError, match="unreviewed"):
        build_review_packet(payload)


def test_packet_rejects_duplicate_candidate_ids_and_invalid_hashes():
    payload = _payload()
    payload["candidates"].append(dict(payload["candidates"][0]))
    with pytest.raises(ReviewPacketError, match="duplicate candidate_id"):
        build_review_packet(payload)

    payload = _payload()
    payload["candidates"][0]["sha256"] = "not-a-hash"
    with pytest.raises(ReviewPacketError, match="invalid SHA-256"):
        build_review_packet(payload)


def test_packet_rejects_wrong_schema_and_malformed_collections():
    payload = _payload()
    payload["schema"] = "wrong"
    with pytest.raises(ReviewPacketError, match="unsupported"):
        build_review_packet(payload)

    payload = _payload()
    payload["preserved_acquisition_gaps"] = {}
    with pytest.raises(ReviewPacketError, match="must be lists"):
        build_review_packet(payload)
