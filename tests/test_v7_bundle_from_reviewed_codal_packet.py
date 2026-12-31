from __future__ import annotations

import copy
import hashlib
import json

import pytest

from scripts.research.adjustment_engine.v7_pipeline import build_bundle

from scripts.research.adjustment.acquisition.build_v7_bundle_from_reviewed_codal_packet import (
    ReviewedPacketError,
    build_v7_bundle_from_review_packet,
)

CODAL_SHA = hashlib.sha256(b"reviewed codal pdf").hexdigest()
PA_SHA = hashlib.sha256(b"tsetmc pa payload").hexdigest()


def _packet():
    evidence_id = "codal-evidence-1"
    pa_evidence_id = "tsetmc-pa-evidence-1"
    return {
        "schema": "marketsage.v7.codal-evidence-review-packet-with-claims.v1",
        "source_review_packet_sha256": "a" * 64,
        "v7_bundle_compatible": False,
        "adjustment_factor_approved": False,
        "review_packets": [{
            "candidate_id": "candidate-1",
            "evidence_id": evidence_id,
            "source_locator": "https://codal.ir/Report?id=123",
            "sha256": CODAL_SHA,
            "review_state": "MANUALLY_REVIEWED",
            "machine_extracted_claims": [{
                "claim_id": "machine-claim-1",
                "claim_type": "capital_before",
                "value_normalized": "999999",
                "verified": False,
                "review_status": "PENDING",
            }],
            "review_submission": {
                "reviewer": "human-reviewer",
                "reviewed_at": "2026-12-30T10:00:00+03:30",
                "retrieved_at": "2026-12-29T09:00:00+03:30",
                "publisher": "CODAL",
                "content_authenticity": True,
                "instrument": {
                    "symbol": "فولاد",
                    "ins_code": "46348559193224090",
                    "identity_match_evidence_ids": [evidence_id],
                },
                "observation": {
                    "observation_id": "codal-observation-1",
                    "provider_date": "2026-12-28",
                    "native_key": "123",
                },
                "event": {
                    "event_id": "event-1",
                    "event_type": "CASH_DIVIDEND",
                    "event_classification_evidence_ids": [evidence_id],
                    "typed_dates": [
                        {"value": "2026-01-10", "kind": "EX_DATE", "evidence_ids": [evidence_id]},
                        {"value": "2026-02-10", "kind": "PAYMENT_DATE", "evidence_ids": [evidence_id]},
                    ],
                },
                "source_link": {
                    "linked_observation_ids": ["codal-observation-1", "pa-observation-1"],
                    "evidence_ids": [evidence_id, pa_evidence_id],
                },
                "evidence_quality": {
                    "status": "ACCEPTED",
                    "quarantined": False,
                    "rationale": "Primary source checked",
                    "evidence_ids": [evidence_id],
                },
                "v7_linked_observations": [{
                    "observation_id": "pa-observation-1",
                    "source_kind": "PA",
                    "provider_date": "2026-01-09",
                    "payload_sha256": PA_SHA,
                    "source_locator": "tsetmc://pa/1",
                    "native_key": "PA-1",
                    "native_id_usable": True,
                    "evidence_reference": {
                        "evidence_id": pa_evidence_id,
                        "source_kind": "PA",
                        "locator": "tsetmc://pa/1",
                        "sha256": PA_SHA,
                        "retrieved_at": "2026-12-29T09:05:00+03:30",
                        "publisher": "TSETMC",
                    },
                }],
                "v7_decisions": [
                    {
                        "decision_id": "d-event",
                        "subject_id": "event-1",
                        "dimension": "EVENT_CLASSIFICATION",
                        "outcome": "MANUALLY_VERIFIED",
                        "actor": "human-reviewer",
                        "rationale": "Document reviewed",
                        "evidence_ids": [evidence_id],
                        "payload": {"event_type": "CASH_DIVIDEND"},
                    },
                    {
                        "decision_id": "d-link",
                        "subject_id": "event-1",
                        "dimension": "SOURCE_LINK",
                        "outcome": "MANUALLY_VERIFIED",
                        "actor": "human-reviewer",
                        "rationale": "PA observation linked",
                        "evidence_ids": [evidence_id, pa_evidence_id],
                        "payload": {"event_id": "event-1", "observation_id": "pa-observation-1"},
                    },
                    {
                        "decision_id": "d-quality",
                        "subject_id": "event-1",
                        "dimension": "EVIDENCE_QUALITY",
                        "outcome": "MANUALLY_VERIFIED",
                        "actor": "human-reviewer",
                        "rationale": "Source accepted",
                        "evidence_ids": [evidence_id],
                        "payload": {"quality_status": "ACCEPTED", "quarantined": False},
                    },
                ],
            },
        }],
    }


def test_builds_v7_bundle_only_from_human_reviewed_fields_and_preserves_provenance():
    result = build_v7_bundle_from_review_packet(_packet(), "فولاد", "46348559193224090")

    assert result["instrument"]["symbol"] == "فولاد"
    assert result["instrument"]["ins_code"] == "46348559193224090"
    assert {row["source_kind"] for row in result["evidence"]} == {"CODAL", "PA"}
    assert {row["observation_id"] for row in result["observations"]} == {
        "codal-observation-1", "pa-observation-1"
    }
    assert result["events"][0]["event_type"] == "CASH_DIVIDEND"
    assert len(result["events"][0]["typed_dates"]) == 2
    assert {row["decision_id"] for row in result["decisions"]} == {
        "d-event", "d-link", "d-quality"
    }
    assert result["provenance"]["machine_extracted_claims_used"] is False
    assert result["provenance"]["adjustment_factor_approved"] is False
    assert "999999" not in str(result)


@pytest.mark.parametrize("mutator, message", [
    (lambda p: p["review_packets"][0].update(review_state="NOT_REVIEWED"), "MANUALLY_REVIEWED"),
    (lambda p: p["review_packets"][0]["review_submission"].update(content_authenticity=False), "content_authenticity"),
    (lambda p: p["review_packets"][0]["review_submission"]["reviewed_at"].__class__, "unused"),
])
def test_review_state_and_authenticity_are_mandatory(mutator, message):
    packet = _packet()
    mutator(packet)
    if message == "unused":
        packet["review_packets"][0]["review_submission"]["reviewed_at"] = "2026-12-30T10:00:00"
        message = "timezone"
    with pytest.raises(ReviewedPacketError, match=message):
        build_v7_bundle_from_review_packet(packet, "فولاد", "46348559193224090")


def test_rejects_identity_mismatch_and_unlinked_observation():
    packet = _packet()
    packet["review_packets"][0]["review_submission"]["instrument"]["ins_code"] = "999"
    with pytest.raises(ReviewedPacketError, match="does not match"):
        build_v7_bundle_from_review_packet(packet, "فولاد", "46348559193224090")

    packet = _packet()
    packet["review_packets"][0]["review_submission"]["source_link"]["linked_observation_ids"].pop()
    with pytest.raises(ReviewedPacketError, match="exactly match"):
        build_v7_bundle_from_review_packet(packet, "فولاد", "46348559193224090")


def test_rejects_unknown_decision_evidence_and_unreviewed_required_dimension():
    packet = _packet()
    packet["review_packets"][0]["review_submission"]["v7_decisions"][0]["evidence_ids"] = ["missing"]
    with pytest.raises(ReviewedPacketError, match="unknown evidence"):
        build_v7_bundle_from_review_packet(packet, "فولاد", "46348559193224090")

    packet = _packet()
    packet["review_packets"][0]["review_submission"]["v7_decisions"] = [
        row for row in packet["review_packets"][0]["review_submission"]["v7_decisions"]
        if row["dimension"] != "EVIDENCE_QUALITY"
    ]
    with pytest.raises(ReviewedPacketError, match="EVIDENCE_QUALITY"):
        build_v7_bundle_from_review_packet(packet, "فولاد", "46348559193224090")


def test_rejects_unknown_event_taxonomy_and_naive_timestamps():
    packet = _packet()
    packet["review_packets"][0]["review_submission"]["event"]["event_type"] = "UNKNOWN_EVENT"
    with pytest.raises(ReviewedPacketError, match="taxonomy"):
        build_v7_bundle_from_review_packet(packet, "فولاد", "46348559193224090")

    packet = _packet()
    packet["review_packets"][0]["review_submission"]["retrieved_at"] = "2026-12-29T09:00:00"
    with pytest.raises(ReviewedPacketError, match="timezone"):
        build_v7_bundle_from_review_packet(packet, "فولاد", "46348559193224090")


def test_does_not_mutate_review_packet():
    packet = _packet()
    original = copy.deepcopy(packet)
    build_v7_bundle_from_review_packet(packet, "فولاد", "46348559193224090")
    assert packet == original



def test_linked_observation_native_id_flag_is_validated_and_preserved():
    packet = _packet()
    linked = packet["review_packets"][0]["review_submission"]["v7_linked_observations"][0]
    linked["native_id_usable"] = False
    result = build_v7_bundle_from_review_packet(packet, "فولاد", "46348559193224090")
    pa = next(row for row in result["observations"] if row["observation_id"] == "pa-observation-1")
    assert pa["native_id_usable"] is False

    packet["review_packets"][0]["review_submission"]["v7_linked_observations"][0]["native_id_usable"] = "false"
    with pytest.raises(ReviewedPacketError, match="must be boolean"):
        build_v7_bundle_from_review_packet(packet, "فولاد", "46348559193224090")


def test_rejects_manually_verified_decision_by_different_actor():
    packet = _packet()
    packet["review_packets"][0]["review_submission"]["v7_decisions"][0]["actor"] = "machine-extractor"
    with pytest.raises(ReviewedPacketError, match="must match the named reviewer"):
        build_v7_bundle_from_review_packet(packet, "فولاد", "46348559193224090")


def test_rejects_retrieval_after_human_review():
    packet = _packet()
    packet["review_packets"][0]["review_submission"]["retrieved_at"] = "2026-12-31T09:00:00+03:30"
    with pytest.raises(ReviewedPacketError, match="later than reviewed_at"):
        build_v7_bundle_from_review_packet(packet, "فولاد", "46348559193224090")

def test_generated_bundle_is_accepted_by_v7_pipeline_contract_parser(tmp_path):
    payload = build_v7_bundle_from_review_packet(_packet(), "فولاد", "46348559193224090")
    path = tmp_path / "reviewed-v7-bundle.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    bundle, instrument, evidence, observations, events, decisions = build_bundle(
        path, "فولاد", "46348559193224090"
    )

    assert bundle["schema_version"] == 1
    assert instrument.identity_hash
    assert len(evidence) == 2
    assert len(observations) == 2
    assert len(events) == 1
    assert len(decisions) == 3
    assert events[0].event_type == "CASH_DIVIDEND"
