#!/usr/bin/env python3
"""Run the per-document CODAL PDF text/claim pipeline without stopping on gaps.

Input must be the hash-verified CODAL inventory. Each file is handled
independently; failures are recorded per document and never erase other results.
The output remains a human-review artifact, not a V7 bundle or factor input.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from scripts.research.adjustment.acquisition.attach_codal_claims_to_review_packet import (
    attach_claims,
)
from scripts.research.adjustment.acquisition.build_v7_codal_evidence_candidates import (
    build_candidates,
)
from scripts.research.adjustment.acquisition.build_v7_codal_review_packet import (
    build_review_packet,
)
from scripts.research.adjustment.acquisition.extract_codal_economic_claims import (
    extract_economic_claims,
)
from scripts.research.adjustment.acquisition.extract_codal_pdf_text import (
    build_extraction_bundle,
)
from scripts.research.adjustment.acquisition.inventory_codal_pdf import inspect_pdf
from scripts.research.adjustment.acquisition.verify_codal_evidence_index import (
    resolve_under_root,
    sha256_file,
)

INPUT_SCHEMA = "marketsage.codal.verified-evidence-inventory.v1"
OUTPUT_SCHEMA = "marketsage.codal.document-processing-run.v1"


class DocumentProcessingError(ValueError):
    """Raised for invalid run-level input; individual file errors are captured."""


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def process_verified_inventory(
    inventory: dict[str, Any],
    evidence_root: Path,
    output_dir: Path,
) -> dict[str, Any]:
    if not isinstance(inventory, dict) or inventory.get("schema") != INPUT_SCHEMA:
        raise DocumentProcessingError("unsupported verified CODAL inventory schema")
    if inventory.get("adjustment_factor_approved") is not False:
        raise DocumentProcessingError("input inventory must deny factor approval")
    if inventory.get("legal_event_classification_performed") is not False:
        raise DocumentProcessingError("input inventory must deny legal event classification")
    evidence = inventory.get("verified_evidence")
    gaps = inventory.get("gaps")
    if not isinstance(evidence, list) or not isinstance(gaps, list):
        raise DocumentProcessingError("verified_evidence and gaps must be lists")

    root = evidence_root.resolve()
    out = output_dir.resolve()
    documents_dir = out / "documents"
    records: list[dict[str, Any]] = []
    claims_documents: list[dict[str, Any]] = []
    seen_evidence: set[str] = set()

    for number, item in enumerate(evidence, 1):
        evidence_id = item.get("evidence_id") if isinstance(item, dict) else None
        digest = item.get("sha256") if isinstance(item, dict) else None
        record: dict[str, Any] = {
            "record_number": number,
            "evidence_id": evidence_id,
            "source_sha256": digest,
            "status": "FAILED",
            "inventory_file": None,
            "extraction_bundle_file": None,
            "claims_file": None,
            "claim_count": 0,
            "error": None,
        }
        try:
            if not isinstance(item, dict):
                raise ValueError("INVALID_EVIDENCE_RECORD")
            if not isinstance(evidence_id, str) or not evidence_id.strip():
                raise ValueError("MISSING_EVIDENCE_ID")
            if evidence_id in seen_evidence:
                raise ValueError("DUPLICATE_EVIDENCE_ID")
            seen_evidence.add(evidence_id)
            if not isinstance(digest, str) or len(digest) != 64:
                raise ValueError("INVALID_SHA256")
            raw_path = item.get("local_path")
            if not isinstance(raw_path, str) or not raw_path.strip():
                raise ValueError("MISSING_LOCAL_PATH")
            source_path = resolve_under_root(root, raw_path)
            if not source_path.is_file():
                raise ValueError("SOURCE_FILE_MISSING")
            actual_digest = sha256_file(source_path)
            if actual_digest != digest:
                raise ValueError("SOURCE_SHA256_MISMATCH")

            detected = str(item.get("detected_type") or "").lower()
            if detected != "pdf":
                record.update({
                    "status": "MANUAL_REVIEW_REQUIRED",
                    "error": "UNSUPPORTED_DOCUMENT_TYPE",
                    "detected_type": detected or None,
                })
                records.append(record)
                continue

            stem = hashlib.sha256(evidence_id.encode("utf-8")).hexdigest()[:24]
            doc_dir = documents_dir / stem
            inventory_payload = inspect_pdf(source_path)
            inventory_path = doc_dir / "pdf-inventory.json"
            _write_json(inventory_path, inventory_payload)
            record["inventory_file"] = str(inventory_path)

            bundle = build_extraction_bundle(inventory_payload, source_path)
            bundle_path = doc_dir / "text-extraction.json"
            _write_json(bundle_path, bundle)
            record["extraction_bundle_file"] = str(bundle_path)

            claims = extract_economic_claims(bundle)
            claims_path = doc_dir / "economic-claims.json"
            _write_json(claims_path, claims)
            claims_documents.append(claims)
            record["claims_file"] = str(claims_path)
            record["claim_count"] = claims["claim_count"]
            record["extraction_status"] = bundle["extraction"]["status"]
            record["status"] = (
                "CLAIMS_PENDING_HUMAN_REVIEW" if claims["claim_count"]
                else "TEXT_PROCESSED_NO_CLAIMS"
            )
        except Exception as exc:
            # One malformed, corrupt, inaccessible, or unsupported PDF must not
            # abort processing of other verified documents.
            record["status"] = "FAILED"
            record["error"] = f"{type(exc).__name__}:{exc}"
        records.append(record)

    candidates = build_candidates(inventory)
    packet = build_review_packet(candidates)
    enriched_packet = attach_claims(packet, claims_documents)

    candidates_path = out / "codal-candidates.json"
    packet_path = out / "codal-review-packet-with-claims.json"
    manifest_path = out / "document-processing-manifest.json"
    _write_json(candidates_path, candidates)
    _write_json(packet_path, enriched_packet)

    status_counts: dict[str, int] = {}
    for record in records:
        status_counts[record["status"]] = status_counts.get(record["status"], 0) + 1
    run_payload = {
        "schema": OUTPUT_SCHEMA,
        "input_inventory_schema": INPUT_SCHEMA,
        "input_verified_file_count": len(evidence),
        "processed_file_count": len(records),
        "claim_document_count": len(claims_documents),
        "total_claim_count": sum(item["claim_count"] for item in records),
        "status_counts": status_counts,
        "documents": records,
        "preserved_acquisition_gaps": gaps,
        "candidates_file": str(candidates_path),
        "review_packet_with_claims_file": str(packet_path),
        "v7_bundle_compatible": False,
        "created_v7_evidence_references": False,
        "created_v7_source_observations": False,
        "created_v7_events": False,
        "created_v7_decisions": False,
        "legal_event_classification_performed": False,
        "adjustment_factor_approved": False,
        "production_approved": False,
        "limitations": [
            "Files are re-hashed before processing; a mismatch is isolated as a per-document failure.",
            "Only PDFs with native text are eligible for rule-based text claim extraction.",
            "Scanned/image-only pages remain OCR/manual-review gaps; this pipeline does not perform OCR.",
            "Extracted claims are unverified observations and require human review.",
            "Non-PDF evidence remains in the candidate review packet and is marked for manual review.",
            "No event classification, V7 decision, adjustment factor, or adjusted price series is produced.",
        ],
    }
    _write_json(manifest_path, run_payload)
    return run_payload


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--evidence-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    inventory = json.loads(args.inventory.read_text(encoding="utf-8"))
    result = process_verified_inventory(inventory, args.evidence_root, args.output_dir)
    print(json.dumps({
        "processed_file_count": result["processed_file_count"],
        "claim_document_count": result["claim_document_count"],
        "total_claim_count": result["total_claim_count"],
        "status_counts": result["status_counts"],
        "acquisition_gap_count": len(result["preserved_acquisition_gaps"]),
        "v7_bundle_compatible": False,
        "adjustment_factor_approved": False,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
