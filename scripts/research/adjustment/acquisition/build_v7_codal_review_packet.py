#!/usr/bin/env python3
"""Create a structured, human-completion packet from V7 CODAL evidence candidates.

The packet is deliberately not a V7 bundle. Blank review fields must be completed
from the source document and independently verified before a separate adapter can
construct V7 contracts and decisions.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


SCHEMA_IN = "marketsage.v7.codal-evidence-candidates.v1"
SCHEMA_OUT = "marketsage.v7.codal-evidence-review-packet.v1"


class ReviewPacketError(ValueError):
    pass


def _load(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReviewPacketError(f"cannot read candidate file: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("schema") != SCHEMA_IN:
        raise ReviewPacketError("unsupported V7 CODAL candidate schema")
    if payload.get("v7_bundle_compatible") is not False:
        raise ReviewPacketError("candidate input must explicitly deny V7 bundle compatibility")
    if payload.get("adjustment_factor_approved") is not False:
        raise ReviewPacketError("candidate input must explicitly deny factor approval")
    candidates = payload.get("candidates")
    gaps = payload.get("preserved_acquisition_gaps")
    if not isinstance(candidates, list) or not isinstance(gaps, list):
        raise ReviewPacketError("candidates and preserved_acquisition_gaps must be lists")
    return payload


def build_review_packet(candidates_payload: dict) -> dict:
    # Revalidate direct API callers; the CLI loader is not the only entry point.
    if not isinstance(candidates_payload, dict) or candidates_payload.get("schema") != SCHEMA_IN:
        raise ReviewPacketError("unsupported V7 CODAL candidate schema")
    if candidates_payload.get("v7_bundle_compatible") is not False:
        raise ReviewPacketError("candidate input must explicitly deny V7 bundle compatibility")
    if candidates_payload.get("adjustment_factor_approved") is not False:
        raise ReviewPacketError("candidate input must explicitly deny factor approval")
    candidates = candidates_payload.get("candidates")
    gaps = candidates_payload.get("preserved_acquisition_gaps")
    if not isinstance(candidates, list) or not isinstance(gaps, list):
        raise ReviewPacketError("candidates and preserved_acquisition_gaps must be lists")

    packets = []
    seen = set()
    for index, candidate in enumerate(candidates, 1):
        if not isinstance(candidate, dict):
            raise ReviewPacketError(f"candidate {index} must be an object")
        candidate_id = candidate.get("candidate_id")
        evidence_id = candidate.get("evidence_id")
        digest = candidate.get("sha256")
        if not isinstance(candidate_id, str) or not candidate_id.strip():
            raise ReviewPacketError(f"candidate {index} has no candidate_id")
        if not isinstance(evidence_id, str) or not evidence_id.strip():
            raise ReviewPacketError(f"candidate {index} has no evidence_id")
        if candidate_id in seen:
            raise ReviewPacketError(f"duplicate candidate_id: {candidate_id}")
        seen.add(candidate_id)
        if candidate.get("source_kind") != "CODAL":
            raise ReviewPacketError(f"candidate {candidate_id} is not CODAL")
        if candidate.get("review_state") != "NOT_REVIEWED" or candidate.get("v7_admissible") is not False:
            raise ReviewPacketError(f"candidate {candidate_id} is not an unreviewed, inadmissible candidate")
        if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ReviewPacketError(f"candidate {candidate_id} has invalid SHA-256")

        packets.append({
            "candidate_id": candidate_id,
            "evidence_id": evidence_id,
            "source_kind": "CODAL",
            "source_locator": candidate.get("locator"),
            "local_path": candidate.get("local_path"),
            "sha256": digest,
            "document_metadata": {
                "letter_id": candidate.get("letter_id"),
                "tracing_no": candidate.get("tracing_no"),
                "title": candidate.get("title"),
                "kind": candidate.get("kind"),
                "detected_type_untrusted_hint": candidate.get("detected_type"),
            },
            "review_state": "NOT_REVIEWED",
            "review_submission": {
                "retrieved_at": None,
                "publisher": None,
                "content_authenticity": None,
                "reviewer": None,
                "reviewed_at": None,
                "instrument": {
                    "symbol": None,
                    "ins_code": None,
                    "identity_match_evidence_ids": [],
                },
                "observation": {
                    "provider_date": None,
                    "native_key": None,
                },
                "event": {
                    "event_id": None,
                    "event_type": None,
                    "typed_dates": [],
                    "event_classification_evidence_ids": [],
                },
                "source_link": {
                    "linked_observation_ids": [],
                    "evidence_ids": [],
                },
                "evidence_quality": {
                    "status": None,
                    "quarantined": None,
                    "rationale": None,
                    "evidence_ids": [],
                },
                "event_specific_economics": {
                    "status": "NOT_ASSESSED",
                    "fields": {},
                    "evidence_ids": [],
                },
            },
            "required_review_dimensions": [
                "source authenticity and publisher attribution",
                "timezone-aware retrieval timestamp",
                "instrument identity reconciliation against current TSETMC identity",
                "event classification from document content",
                "source-to-event and source-to-observation linkage",
                "evidence quality and quarantine decision",
                "event-specific typed dates and economics, where applicable",
            ],
            "v7_admissible": False,
        })

    packets.sort(key=lambda item: item["candidate_id"])
    canonical = json.dumps(candidates_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {
        "schema": SCHEMA_OUT,
        "source_candidate_payload_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "candidate_count": len(packets),
        "preserved_acquisition_gaps": gaps,
        "review_packets": packets,
        "v7_bundle_compatible": False,
        "created_v7_evidence_references": False,
        "created_v7_source_observations": False,
        "created_v7_events": False,
        "created_v7_decisions": False,
        "adjustment_factor_approved": False,
        "legal_event_classification_performed": False,
        "limitations": [
            "This is a human-completion worksheet, not an accepted V7 input bundle.",
            "detected_type is retained only as an untrusted acquisition hint and must not be used as legal classification.",
            "No missing identity, date, event type, economic term, decision or approval is inferred.",
            "Acquisition gaps are preserved independently and do not discard other candidate packets.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidates", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = build_review_packet(_load(args.candidates))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                           encoding="utf-8")
    print(json.dumps({"candidate_count": result["candidate_count"],
                      "gap_count": len(result["preserved_acquisition_gaps"]),
                      "status": "HUMAN_REVIEW_REQUIRED",
                      "v7_bundle_compatible": False}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
