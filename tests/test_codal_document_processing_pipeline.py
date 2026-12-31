from __future__ import annotations

import hashlib
import json

import pytest

from scripts.research.adjustment.acquisition import process_verified_codal_documents as pipeline


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _inventory(tmp_path):
    root = tmp_path / "evidence"
    root.mkdir()
    pdf = root / "one.pdf"
    pdf.write_bytes(b"%PDF-test-one")
    broken = root / "two.pdf"
    broken.write_bytes(b"%PDF-test-two")
    non_pdf = root / "three.html"
    non_pdf.write_text("<html>CODAL</html>", encoding="utf-8")
    return root, {
        "schema": "marketsage.codal.verified-evidence-inventory.v1",
        "adjustment_factor_approved": False,
        "legal_event_classification_performed": False,
        "verified_evidence": [
            {"evidence_id": "e1", "local_path": str(pdf), "sha256": _digest(pdf),
             "detected_type": "pdf", "source_kind": "CODAL", "locator": "https://codal.ir/1",
             "legal_event_classification": "NOT_REVIEWED", "symbol": "TEST", "ins_code": "123"},
            {"evidence_id": "e2", "local_path": str(broken), "sha256": _digest(broken),
             "detected_type": "pdf", "source_kind": "CODAL", "locator": "https://codal.ir/2",
             "legal_event_classification": "NOT_REVIEWED", "symbol": "TEST", "ins_code": "123"},
            {"evidence_id": "e3", "local_path": str(non_pdf), "sha256": _digest(non_pdf),
             "detected_type": "html", "source_kind": "CODAL", "locator": "https://codal.ir/3",
             "legal_event_classification": "NOT_REVIEWED", "symbol": "TEST", "ins_code": "123"},
        ],
        "gaps": [{"record": 4, "reason": "DOWNLOAD_FAILED"}],
    }


def _bundle(source_path):
    digest = _digest(source_path)
    return {
        "schema": "marketsage.codal.document-extraction.v1",
        "document_id": f"codal-pdf:{digest}",
        "source": {"sha256": digest, "byte_count": source_path.stat().st_size,
                   "detected_type": "pdf"},
        "pages": [{
            "page_number": 1,
            "status": "TEXT_EXTRACTED",
            "raw_text": "تاریخ مجمع ۱۴۰۲/۰۵/۱۷ اعلام شد.",
        }],
        "extraction": {"status": "TEXT_EXTRACTED"},
    }


def test_processes_documents_independently_and_preserves_claims_and_gaps(tmp_path, monkeypatch):
    root, inventory = _inventory(tmp_path)
    first_pdf = root / "one.pdf"

    def fake_inventory(path):
        if path.name == "two.pdf":
            raise ValueError("synthetic corrupt PDF")
        return {"source": {"sha256": _digest(path)}, "page_count": 1}

    monkeypatch.setattr(pipeline, "inspect_pdf", fake_inventory)
    monkeypatch.setattr(
        pipeline, "build_extraction_bundle",
        lambda _inventory, path: _bundle(path),
    )

    result = pipeline.process_verified_inventory(inventory, root, tmp_path / "out")

    assert result["processed_file_count"] == 3
    assert result["status_counts"]["CLAIMS_PENDING_HUMAN_REVIEW"] == 1
    assert result["status_counts"]["FAILED"] == 1
    assert result["status_counts"]["MANUAL_REVIEW_REQUIRED"] == 1
    assert result["total_claim_count"] == 1
    assert result["preserved_acquisition_gaps"] == inventory["gaps"]
    assert result["v7_bundle_compatible"] is False
    assert result["adjustment_factor_approved"] is False

    packet = json.loads((tmp_path / "out" / "codal-review-packet-with-claims.json").read_text())
    attached = {p["sha256"]: p for p in packet["review_packets"]}
    assert attached[_digest(first_pdf)]["machine_claims_status"] == "PENDING_HUMAN_REVIEW"
    assert attached[_digest(first_pdf)]["machine_extracted_claims"][0]["verified"] is False
    assert attached[_digest(first_pdf)]["review_submission"]["event_specific_economics"]["fields"] == {}


def test_hash_mismatch_isolated_and_other_documents_continue(tmp_path, monkeypatch):
    root, inventory = _inventory(tmp_path)
    (root / "two.pdf").write_bytes(b"%PDF-tampered")
    monkeypatch.setattr(pipeline, "inspect_pdf", lambda path: {
        "source": {"sha256": _digest(path)}, "page_count": 1
    })
    monkeypatch.setattr(
        pipeline, "build_extraction_bundle",
        lambda _inventory, path: _bundle(path),
    )

    result = pipeline.process_verified_inventory(inventory, root, tmp_path / "out")
    # Only the tampered second PDF should fail. The first PDF must still be
    # processed, and the third (HTML) is a manual-review item, not a failure.
    assert result["status_counts"]["FAILED"] == 1
    assert result["status_counts"]["CLAIMS_PENDING_HUMAN_REVIEW"] == 1
    assert result["status_counts"]["MANUAL_REVIEW_REQUIRED"] == 1
    assert result["total_claim_count"] == 1
    failed = [x for x in result["documents"] if x["status"] == "FAILED"]
    assert len(failed) == 1
    assert "SOURCE_SHA256_MISMATCH" in failed[0]["error"]


def test_rejects_inventory_that_claims_factor_approval(tmp_path):
    root, inventory = _inventory(tmp_path)
    inventory["adjustment_factor_approved"] = True
    with pytest.raises(pipeline.DocumentProcessingError, match="factor approval"):
        pipeline.process_verified_inventory(inventory, root, tmp_path / "out")


def test_cli_output_manifest_is_machine_readable(tmp_path, monkeypatch):
    root, inventory = _inventory(tmp_path)
    monkeypatch.setattr(pipeline, "inspect_pdf", lambda path: {
        "source": {"sha256": _digest(path)}, "page_count": 1
    })
    monkeypatch.setattr(
        pipeline, "build_extraction_bundle",
        lambda _inventory, path: _bundle(path),
    )
    result = pipeline.process_verified_inventory(inventory, root, tmp_path / "out")
    saved = json.loads((tmp_path / "out" / "document-processing-manifest.json").read_text())
    assert saved["schema"] == "marketsage.codal.document-processing-run.v1"
    assert saved["processed_file_count"] == result["processed_file_count"]
    assert (tmp_path / "out" / "codal-candidates.json").is_file()
    assert (tmp_path / "out" / "codal-review-packet-with-claims.json").is_file()
