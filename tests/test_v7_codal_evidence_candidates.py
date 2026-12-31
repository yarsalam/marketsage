from __future__ import annotations

import hashlib
import json

import pytest

from scripts.research.adjustment.acquisition.build_v7_codal_evidence_candidates import (
    CandidateBuildError,
    build_candidates,
    load_inventory,
)


def _inventory():
    digest = hashlib.sha256(b"codal").hexdigest()
    return {
        "schema": "marketsage.codal.verified-evidence-inventory.v1",
        "adjustment_factor_approved": False,
        "legal_event_classification_performed": False,
        "verified_evidence": [{
            "evidence_id": "codal-file:463:123:" + digest[:16],
            "source_kind": "CODAL",
            "locator": "https://codal.ir/document/123",
            "local_path": "/evidence/letter.pdf",
            "sha256": digest,
            "letter_id": "463:123",
            "symbol": "فولاد",
            "ins_code": "46348559193224090",
            "tracing_no": "123",
            "title": "Capital increase",
            "legal_event_classification": "NOT_REVIEWED",
        }],
        "gaps": [{"record": 2, "reason": "NOT_DOWNLOADED:FAILED_HTTP"}],
    }


def test_bridge_emits_deterministic_review_only_candidates_and_preserves_gaps():
    inventory = _inventory()
    first = build_candidates(inventory)
    second = build_candidates(inventory)
    assert first == second
    assert first["candidate_count"] == 1
    assert first["gap_count"] == 1
    assert first["preserved_acquisition_gaps"] == inventory["gaps"]
    candidate = first["candidates"][0]
    assert candidate["source_kind"] == "CODAL"
    assert candidate["v7_admissible"] is False
    assert candidate["review_state"] == "NOT_REVIEWED"
    assert first["v7_bundle_compatible"] is False
    assert first["created_v7_evidence_references"] is False
    assert first["created_v7_source_observations"] is False
    assert first["created_v7_events"] is False
    assert first["created_v7_decisions"] is False
    assert first["adjustment_factor_approved"] is False


def test_bridge_rejects_inventory_that_does_not_explicitly_deny_approval():
    inventory = _inventory()
    inventory["adjustment_factor_approved"] = True
    with pytest.raises(CandidateBuildError, match="deny factor approval"):
        build_candidates(inventory)


def test_bridge_rejects_duplicate_evidence_ids():
    inventory = _inventory()
    inventory["verified_evidence"].append(dict(inventory["verified_evidence"][0]))
    with pytest.raises(CandidateBuildError, match="duplicate evidence_id"):
        build_candidates(inventory)


def test_bridge_rejects_invalid_hash_or_unreviewed_state_drift():
    inventory = _inventory()
    inventory["verified_evidence"][0]["sha256"] = "bad"
    with pytest.raises(CandidateBuildError, match="invalid SHA-256"):
        build_candidates(inventory)

    inventory = _inventory()
    inventory["verified_evidence"][0]["legal_event_classification"] = "CAPITAL_INCREASE"
    with pytest.raises(CandidateBuildError, match="unexpected review state"):
        build_candidates(inventory)


def test_load_inventory_rejects_wrong_schema_and_cli_input_shape(tmp_path):
    path = tmp_path / "inventory.json"
    payload = _inventory()
    payload["schema"] = "wrong"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(CandidateBuildError, match="unsupported"):
        load_inventory(path)

    payload = _inventory()
    payload["gaps"] = {}
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(CandidateBuildError, match="must be lists"):
        load_inventory(path)
