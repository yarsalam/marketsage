#!/usr/bin/env python3
"""Verify downloaded CODAL evidence-index records without classifying legal events."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_under_root(root: Path, raw_path: str) -> Path:
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve(strict=False)
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError("PATH_OUTSIDE_EVIDENCE_ROOT") from exc
    return resolved


def verify_index(index_path: Path, evidence_root: Path) -> dict:
    payload = json.loads(index_path.read_text(encoding="utf-8"))
    if payload.get("schema") != "marketsage.pilot60.direct-codal-evidence-index.v1":
        raise ValueError("unsupported CODAL evidence-index schema")
    records = payload.get("files")
    if not isinstance(records, list):
        raise ValueError("evidence index files must be a list")
    root = evidence_root.resolve()
    verified, gaps = [], []
    seen = set()
    for number, item in enumerate(records, 1):
        if not isinstance(item, dict):
            gaps.append({"record": number, "reason": "INVALID_RECORD"})
            continue
        status = item.get("status")
        if status not in {"DOWNLOADED", "DOWNLOADED_CANDIDATE"}:
            gaps.append({
                "record": number, "letter_id": item.get("letter_id"),
                "path": item.get("path"), "reason": f"NOT_DOWNLOADED:{status or 'MISSING_STATUS'}",
            })
            continue
        missing_identity = [
            field for field in ("letter_id", "symbol", "ins_code")
            if not isinstance(item.get(field), str) or not item[field].strip()
        ]
        if missing_identity:
            gaps.append({
                "record": number,
                "letter_id": item.get("letter_id"),
                "reason": "MISSING_IDENTITY_METADATA",
                "missing_fields": missing_identity,
            })
            continue
        raw_path, expected_hash = item.get("path"), item.get("sha256")
        if not isinstance(raw_path, str) or not raw_path.strip():
            gaps.append({"record": number, "letter_id": item.get("letter_id"), "reason": "MISSING_PATH"})
            continue
        try:
            path = resolve_under_root(root, raw_path)
        except ValueError as exc:
            gaps.append({"record": number, "letter_id": item.get("letter_id"), "reason": str(exc)})
            continue
        if not path.is_file():
            gaps.append({"record": number, "letter_id": item.get("letter_id"),
                         "path": str(path), "reason": "FILE_MISSING"})
            continue
        actual_hash = sha256_file(path)
        if not isinstance(expected_hash, str) or actual_hash != expected_hash:
            gaps.append({"record": number, "letter_id": item.get("letter_id"),
                         "path": str(path), "expected_sha256": expected_hash,
                         "actual_sha256": actual_hash, "reason": "SHA256_MISMATCH"})
            continue
        key = (item.get("letter_id"), str(path), actual_hash)
        if key in seen:
            gaps.append({"record": number, "letter_id": item.get("letter_id"),
                         "path": str(path), "reason": "DUPLICATE_EVIDENCE_RECORD"})
            continue
        seen.add(key)
        verified.append({
            "evidence_id": f"codal-file:{item.get('letter_id')}:{actual_hash[:16]}",
            "source_kind": "CODAL",
            "locator": item.get("url") or str(path),
            "local_path": str(path),
            "sha256": actual_hash,
            "bytes": path.stat().st_size,
            "letter_id": item.get("letter_id"),
            "symbol": item.get("symbol"),
            "ins_code": item.get("ins_code"),
            "tracing_no": item.get("tracing_no"),
            "title": item.get("title"),
            "kind": item.get("kind"),
            "detected_type": item.get("detected_type"),
            "validation_status": item.get("validation_status"),
            "legal_event_classification": "NOT_REVIEWED",
        })
    return {
        "schema": "marketsage.codal.verified-evidence-inventory.v1",
        "source_index": str(index_path.resolve()),
        "evidence_root": str(root),
        "index_record_count": len(records),
        "verified_file_count": len(verified),
        "gap_count": len(gaps),
        "verified_evidence": verified,
        "gaps": gaps,
        "adjustment_factor_approved": False,
        "legal_event_classification_performed": False,
        "limitations": [
            "File existence and SHA-256 integrity only; content authenticity and legal meaning are not approved.",
            "A downloaded file is not a manually reviewed V7 evidence decision.",
            "No event classification, date extraction, factor calculation or adjustment is performed.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--evidence-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = verify_index(args.index, args.evidence_root)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                           encoding="utf-8")
    print(json.dumps({
        "verified_file_count": result["verified_file_count"],
        "gap_count": result["gap_count"],
        "status": "VERIFIED_WITHOUT_LEGAL_REVIEW" if not result["gaps"] else "VERIFIED_WITH_GAPS",
    }, ensure_ascii=False))
    return 0 if not result["gaps"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
