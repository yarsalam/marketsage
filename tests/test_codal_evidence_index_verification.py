import hashlib
import json
from pathlib import Path

from scripts.research.adjustment.acquisition.verify_codal_evidence_index import verify_index


def _write_index(tmp_path: Path, records):
    index = tmp_path / "index.json"
    index.write_text(json.dumps({
        "schema": "marketsage.pilot60.direct-codal-evidence-index.v1",
        "files": records,
    }), encoding="utf-8")
    return index


def test_codal_evidence_index_verifies_downloaded_file_hash(tmp_path):
    root = tmp_path / "evidence"
    root.mkdir()
    document = root / "letter.pdf"
    document.write_bytes(b"codal evidence")
    digest = hashlib.sha256(document.read_bytes()).hexdigest()
    index = _write_index(tmp_path, [{
        "status": "DOWNLOADED", "path": str(document), "sha256": digest,
        "letter_id": "463:123", "symbol": "فولاد", "ins_code": "463",
        "url": "https://codal.ir/document/123",
    }])
    result = verify_index(index, root)
    assert result["verified_file_count"] == 1
    assert result["gap_count"] == 0
    assert result["verified_evidence"][0]["legal_event_classification"] == "NOT_REVIEWED"
    assert result["adjustment_factor_approved"] is False


def test_codal_evidence_index_reports_hash_mismatch(tmp_path):
    root = tmp_path / "evidence"
    root.mkdir()
    document = root / "letter.pdf"
    document.write_bytes(b"changed content")
    index = _write_index(tmp_path, [{
        "status": "DOWNLOADED", "path": str(document), "sha256": "0" * 64,
        "letter_id": "463:123",
    }])
    result = verify_index(index, root)
    assert result["verified_file_count"] == 0
    assert result["gaps"][0]["reason"] == "SHA256_MISMATCH"


def test_codal_evidence_index_rejects_path_escape(tmp_path):
    root = tmp_path / "evidence"
    root.mkdir()
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(b"not in evidence root")
    index = _write_index(tmp_path, [{
        "status": "DOWNLOADED", "path": str(outside),
        "sha256": hashlib.sha256(outside.read_bytes()).hexdigest(),
        "letter_id": "463:123",
    }])
    result = verify_index(index, root)
    assert result["verified_file_count"] == 0
    assert result["gaps"][0]["reason"] == "PATH_OUTSIDE_EVIDENCE_ROOT"


def test_codal_evidence_index_preserves_not_downloaded_gap(tmp_path):
    root = tmp_path / "evidence"
    root.mkdir()
    index = _write_index(tmp_path, [{
        "status": "FAILED_HTTP", "path": None, "sha256": None,
        "letter_id": "463:123",
    }])
    result = verify_index(index, root)
    assert result["gap_count"] == 1
    assert result["gaps"][0]["reason"] == "NOT_DOWNLOADED:FAILED_HTTP"
