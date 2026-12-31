from __future__ import annotations

import hashlib
import json

from scripts.research.adjustment.acquisition.build_verified_inventory_from_codal_collector import (
    build_inventory,
)


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _collector_run(tmp_path):
    root = tmp_path / "codal"
    run = root / "فولاد" / "runs" / "run-1"
    letter_dir = run / "letters" / "1001" / "افزایش سرمایه"
    letter_dir.mkdir(parents=True)
    (run / "manifest.json").write_text(json.dumps({
        "symbol": "فولاد", "ins_code_reference_only": "46348559193224090",
        "status": "COMPLETED", "stopped_reason": "",
    }), encoding="utf-8")
    (run / "letters.jsonl").write_text(json.dumps({
        "TracingNo": "1001", "Title": "افزایش سرمایه", "Symbol": "فولاد",
    }, ensure_ascii=False) + "\n", encoding="utf-8")
    pdf = letter_dir / "main.pdf"
    pdf.write_bytes(b"%PDF-collector-fixture")
    (letter_dir / "metadata.json").write_text(json.dumps({
        "TracingNo": "1001", "Title": "افزایش سرمایه", "Symbol": "فولاد",
    }, ensure_ascii=False), encoding="utf-8")
    (letter_dir / "download_manifest.json").write_text(json.dumps({
        "symbol": "فولاد", "tracing_no": "1001", "title": "افزایش سرمایه",
        "files": [{
            "kind": "pdf", "url": "https://codal.ir/file/1001.pdf",
            "status": "DOWNLOADED", "path": str(pdf), "sha256": _sha(pdf),
            "bytes": pdf.stat().st_size,
            "validation": {"validation_status": "PDF_SIGNATURE_AND_EOF"},
        }, {
            "kind": "attachment", "url": "https://codal.ir/file/missing.pdf",
            "status": "REJECTED_OR_FAILED", "error": "HTTP 503",
        }],
    }, ensure_ascii=False), encoding="utf-8")
    return root, pdf


def test_builds_verified_inventory_from_native_collector_layout(tmp_path):
    root, pdf = _collector_run(tmp_path)
    result = build_inventory(root, "run-1")

    assert result["schema"] == "marketsage.codal.verified-evidence-inventory.v1"
    assert result["verified_file_count"] == 1
    item = result["verified_evidence"][0]
    assert item["symbol"] == "فولاد"
    assert item["ins_code"] == "46348559193224090"
    assert item["tracing_no"] == "1001"
    assert item["detected_type"] == "pdf"
    assert item["sha256"] == _sha(pdf)
    assert item["legal_event_classification"] == "NOT_REVIEWED"
    assert result["adjustment_factor_approved"] is False
    assert result["legal_event_classification_performed"] is False
    assert any("DOWNLOAD_NOT_VERIFIED" in gap["reason"] for gap in result["gaps"])


def test_hash_mismatch_is_preserved_as_gap_not_verified(tmp_path):
    root, pdf = _collector_run(tmp_path)
    pdf.write_bytes(b"%PDF-tampered")
    result = build_inventory(root, "run-1")

    assert result["verified_file_count"] == 0
    assert any(gap["reason"] == "SHA256_MISMATCH" for gap in result["gaps"])


def test_incomplete_collector_run_remains_explicit_gap(tmp_path):
    root, _pdf = _collector_run(tmp_path)
    summary = root / "فولاد" / "runs" / "run-1" / "manifest.json"
    payload = json.loads(summary.read_text(encoding="utf-8"))
    payload["status"] = "PAUSED_REQUEST_BUDGET"
    summary.write_text(json.dumps(payload), encoding="utf-8")

    result = build_inventory(root, "run-1")
    assert result["verified_file_count"] == 1
    assert any(gap["reason"] == "COLLECTOR_RUN_INCOMPLETE" for gap in result["gaps"])


def test_path_escape_is_not_admitted(tmp_path):
    root, pdf = _collector_run(tmp_path)
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(b"%PDF-outside")
    manifest = root / "فولاد" / "runs" / "run-1" / "letters" / "1001" / "افزایش سرمایه" / "download_manifest.json"
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["files"][0]["path"] = str(outside)
    payload["files"][0]["sha256"] = _sha(outside)
    manifest.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    result = build_inventory(root, "run-1")
    assert result["verified_file_count"] == 0
    assert any(gap["reason"] == "PATH_OUTSIDE_COLLECTOR_ROOT" for gap in result["gaps"])


def test_collector_run_wrapper_persists_inventory_and_processor_manifest(tmp_path, monkeypatch):
    from scripts.research.adjustment.acquisition import process_codal_collector_run as wrapper

    root, _pdf = _collector_run(tmp_path)
    output = tmp_path / "processed"
    seen = {}

    def fake_process(inventory, evidence_root, output_dir):
        seen["inventory"] = inventory
        seen["evidence_root"] = evidence_root
        seen["output_dir"] = output_dir
        payload = {
            "input_verified_file_count": len(inventory["verified_evidence"]),
            "processed_file_count": len(inventory["verified_evidence"]),
            "claim_document_count": 0,
            "total_claim_count": 0,
            "status_counts": {},
            "preserved_acquisition_gaps": inventory["gaps"],
            "adjustment_factor_approved": False,
        }
        (output_dir / "document-processing-manifest.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )
        return payload

    monkeypatch.setattr(wrapper, "process_verified_inventory", fake_process)
    result = wrapper.process_collector_run(root, "run-1", output, "a" * 64)

    assert (output / "verified-inventory.json").is_file()
    assert result["collector_snapshot_sha256"] == "a" * 64
    saved = json.loads((output / "document-processing-manifest.json").read_text())
    assert saved["verified_inventory_file"] == str(output / "verified-inventory.json")
    assert saved["collector_snapshot_sha256"] == "a" * 64
    assert seen["evidence_root"] == root
    assert seen["output_dir"] == output
    assert seen["inventory"]["verified_evidence"][0]["legal_event_classification"] == "NOT_REVIEWED"
