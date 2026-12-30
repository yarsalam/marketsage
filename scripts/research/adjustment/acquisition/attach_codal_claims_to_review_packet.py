"""Attach extracted CODAL text claims to matching human review packets.

This bridge only links claims to the PDF identified by the same SHA-256. It
never converts extracted claims into verified economics, V7 evidence, decisions,
or adjustment inputs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

PACKET_SCHEMA = "marketsage.v7.codal-evidence-review-packet.v1"
CLAIMS_SCHEMA = "marketsage.codal.extracted-economic-claims.v1"
OUTPUT_SCHEMA = "marketsage.v7.codal-evidence-review-packet-with-claims.v1"


class ClaimAttachmentError(ValueError):
    """Raised when claims cannot be safely attached to a review packet."""


def _sha256(value: Any, label: str) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(
        char not in "0123456789abcdef" for char in value
    ):
        raise ClaimAttachmentError(f"{label} must be a lowercase SHA-256")
    return value


def attach_claims(review_packet: dict[str, Any],
                  claim_documents: list[dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(review_packet, dict) or review_packet.get("schema") != PACKET_SCHEMA:
        raise ClaimAttachmentError("unsupported review packet schema")
    if review_packet.get("v7_bundle_compatible") is not False:
        raise ClaimAttachmentError("review packet must deny V7 bundle compatibility")
    if review_packet.get("adjustment_factor_approved") is not False:
        raise ClaimAttachmentError("review packet must deny factor approval")
    packets = review_packet.get("review_packets")
    if not isinstance(packets, list):
        raise ClaimAttachmentError("review_packets must be a list")
    gaps = review_packet.get("preserved_acquisition_gaps", [])
    if not isinstance(gaps, list):
        raise ClaimAttachmentError("preserved_acquisition_gaps must be a list")

    by_digest: dict[str, dict[str, Any]] = {}
    for document in claim_documents:
        if not isinstance(document, dict) or document.get("schema") != CLAIMS_SCHEMA:
            raise ClaimAttachmentError("unsupported extracted claims schema")
        source = document.get("source")
        claims = document.get("claims")
        if not isinstance(source, dict) or not isinstance(claims, list):
            raise ClaimAttachmentError("claims document requires source and claims")
        digest = _sha256(source.get("sha256"), "claims source.sha256")
        if digest in by_digest:
            raise ClaimAttachmentError(f"duplicate claims document for {digest}")
        for claim in claims:
            if not isinstance(claim, dict):
                raise ClaimAttachmentError("claim must be an object")
            location = claim.get("source_location")
            if not isinstance(location, dict) or location.get("document_sha256") != digest:
                raise ClaimAttachmentError("claim provenance does not match document SHA-256")
            if claim.get("verified") is not False or claim.get("review_status") != "PENDING":
                raise ClaimAttachmentError("machine-extracted claims must remain unverified and pending")
            if not isinstance(claim.get("claim_id"), str) or not claim["claim_id"]:
                raise ClaimAttachmentError("claim_id is required")
        by_digest[digest] = document

    output_packets = []
    matched: set[str] = set()
    for packet in packets:
        if not isinstance(packet, dict):
            raise ClaimAttachmentError("review packet entry must be an object")
        digest = _sha256(packet.get("sha256"), "review packet sha256")
        if "machine_extracted_claims" in packet:
            raise ClaimAttachmentError("packet already contains machine_extracted_claims")
        document = by_digest.get(digest)
        claims = [] if document is None else document["claims"]
        if document is not None:
            matched.add(digest)
        enriched = dict(packet)
        enriched["machine_extracted_claims"] = claims
        enriched["machine_claims_status"] = (
            "PENDING_HUMAN_REVIEW" if claims else
            "NO_CLAIMS_EXTRACTED" if document is not None else
            "NO_EXTRACTION_BUNDLE"
        )
        enriched["machine_claims_source_sha256"] = digest if document is not None else None
        # The existing review_submission is deliberately passed through unchanged.
        output_packets.append(enriched)

    unmatched = sorted(set(by_digest) - matched)
    canonical = json.dumps(review_packet, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"))
    return {
        "schema": OUTPUT_SCHEMA,
        "source_review_packet_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "review_packet_candidate_count": len(output_packets),
        "preserved_acquisition_gaps": gaps,
        "review_packets": output_packets,
        "unmatched_claim_document_sha256": unmatched,
        "v7_bundle_compatible": False,
        "created_v7_evidence_references": False,
        "created_v7_source_observations": False,
        "created_v7_events": False,
        "created_v7_decisions": False,
        "legal_event_classification_performed": False,
        "adjustment_factor_approved": False,
        "limitations": [
            "Claims are unverified observations extracted from PDF text.",
            "Attachment is based only on exact source SHA-256 equality.",
            "Claims do not populate or approve event_specific_economics.",
            "Human review is required before any claim can be used in a V7 decision.",
            "Unmatched claims documents are reported and are not silently discarded.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packet", type=Path, required=True)
    parser.add_argument("--claims-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    packet = json.loads(args.packet.read_text(encoding="utf-8"))
    documents = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(args.claims_dir.glob("*.json"))
    ]
    result = attach_claims(packet, documents)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2,
                                      sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({
        "review_packet_count": len(result["review_packets"]),
        "unmatched_claim_documents": len(result["unmatched_claim_document_sha256"]),
        "v7_bundle_compatible": False,
        "adjustment_factor_approved": False,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
