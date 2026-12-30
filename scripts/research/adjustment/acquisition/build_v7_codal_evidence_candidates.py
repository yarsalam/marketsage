#!/usr/bin/env python3
"""Build a deterministic, review-only bridge from verified CODAL inventory to V7 candidates.

This bridge deliberately does not create EvidenceReference, SourceObservation,
CorporateActionEvent, DecisionRecord, or approved factors. The verified inventory
does not carry a trustworthy retrieval timestamp or reviewed legal/event semantics.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path


SCHEMA_IN = "marketsage.codal.verified-evidence-inventory.v1"
SCHEMA_OUT = "marketsage.v7.codal-evidence-candidates.v1"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class CandidateBuildError(ValueError):
    pass


def _validate_inventory(payload: object) -> dict:
    if not isinstance(payload, dict) or payload.get("schema") != SCHEMA_IN:
        raise CandidateBuildError("unsupported verified CODAL inventory schema")
    if payload.get("adjustment_factor_approved") is not False:
        raise CandidateBuildError("inventory must explicitly deny factor approval")
    if payload.get("legal_event_classification_performed") is not False:
        raise CandidateBuildError("inventory must explicitly deny legal event classification")
    records, gaps = payload.get("verified_evidence"), payload.get("gaps")
    if not isinstance(records, list) or not isinstance(gaps, list):
        raise CandidateBuildError("inventory verified_evidence and gaps must be lists")
    return payload


def load_inventory(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CandidateBuildError(f"cannot read verified CODAL inventory: {exc}") from exc
    return _validate_inventory(payload)


def build_candidates(inventory: dict) -> dict:
    inventory = _validate_inventory(inventory)
    candidates = []
    seen_ids: set[str] = set()
    for number, item in enumerate(inventory["verified_evidence"], 1):
        if not isinstance(item, dict):
            raise CandidateBuildError(f"verified evidence record {number} is not an object")
        evidence_id = item.get("evidence_id")
        digest = item.get("sha256")
        locator = item.get("locator")
        local_path = item.get("local_path")
        if not isinstance(evidence_id, str) or not evidence_id.strip():
            raise CandidateBuildError(f"verified evidence record {number} has no evidence_id")
        if evidence_id in seen_ids:
            raise CandidateBuildError(f"duplicate evidence_id: {evidence_id}")
        seen_ids.add(evidence_id)
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            raise CandidateBuildError(f"invalid SHA-256 for evidence_id={evidence_id}")
        if not isinstance(locator, str) or not locator.strip():
            raise CandidateBuildError(f"missing locator for evidence_id={evidence_id}")
        if not isinstance(local_path, str) or not local_path.strip():
            raise CandidateBuildError(f"missing local_path for evidence_id={evidence_id}")
        if item.get("source_kind") != "CODAL":
            raise CandidateBuildError(f"unexpected source_kind for evidence_id={evidence_id}")
        if item.get("legal_event_classification") != "NOT_REVIEWED":
            raise CandidateBuildError(f"unexpected review state for evidence_id={evidence_id}")

        missing_identity = [
            field for field in ("symbol", "ins_code") if not str(item.get(field) or "").strip()
        ]
        candidates.append({
            "candidate_id": "v7-codal-candidate:" + hashlib.sha256(
                evidence_id.encode("utf-8")
            ).hexdigest()[:20],
            "evidence_id": evidence_id,
            "source_kind": "CODAL",
            "locator": locator,
            "local_path": local_path,
            "sha256": digest,
            "letter_id": item.get("letter_id"),
            "symbol": item.get("symbol"),
            "ins_code": str(item["ins_code"]) if item.get("ins_code") is not None else None,
            "tracing_no": item.get("tracing_no"),
            "title": item.get("title"),
            "kind": item.get("kind"),
            "detected_type": item.get("detected_type"),
            "validation_status": item.get("validation_status"),
            "review_state": "NOT_REVIEWED",
            "v7_admissible": False,
            "missing_identity_fields": missing_identity,
            "required_manual_fields": [
                "retrieved_at (timezone-aware acquisition timestamp)",
                "source authenticity/content review and publisher attribution",
                "instrument identity reconciliation against the selected TSETMC instrument",
                "legal event classification and source-link decision",
                "event-specific typed dates and economics, where applicable",
            ],
        })

    candidates.sort(key=lambda row: (
        str(row.get("ins_code") or ""),
        str(row.get("letter_id") or ""),
        row["evidence_id"],
    ))
    gaps = sorted(
        inventory["gaps"],
        key=lambda row: (str(row.get("record", "")), str(row.get("reason", ""))),
    )
    return {
        "schema": SCHEMA_OUT,
        "source_inventory_schema": SCHEMA_IN,
        "source_inventory_sha256": hashlib.sha256(
            json.dumps(inventory, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
        "candidate_count": len(candidates),
        "gap_count": len(gaps),
        "candidates": candidates,
        "preserved_acquisition_gaps": gaps,
        "v7_bundle_compatible": False,
        "created_v7_evidence_references": False,
        "created_v7_source_observations": False,
        "created_v7_events": False,
        "created_v7_decisions": False,
        "adjustment_factor_approved": False,
        "legal_event_classification_performed": False,
        "limitations": [
            "Candidates are an intake bridge only and are not accepted V7 EvidenceReference objects.",
            "The verified inventory does not provide a trusted timezone-aware retrieved_at value.",
            "CODAL file metadata does not establish instrument linkage, event classification, event dates or economics.",
            "No observation, event, human decision, factor or adjusted series is generated.",
            "Acquisition gaps remain explicit and do not invalidate other verified candidate files.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = build_candidates(load_inventory(args.inventory))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "candidate_count": result["candidate_count"],
        "gap_count": result["gap_count"],
        "status": "REVIEW_REQUIRED",
        "v7_bundle_compatible": False,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
