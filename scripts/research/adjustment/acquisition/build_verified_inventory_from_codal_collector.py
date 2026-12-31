#!/usr/bin/env python3
"""Build a hash-verified inventory from the CODAL collector's native run layout.

The downloader writes per-symbol runs/<run-id>/letters.jsonl and per-letter
 download_manifest.json files. This adapter normalizes those records without
claiming legal classification, identity approval, or adjustment-factor approval.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
from pathlib import Path
from typing import Any

SCHEMA_OUT = "marketsage.codal.verified-evidence-inventory.v1"
DOWNLOAD_STATUSES = {"DOWNLOADED", "DOWNLOADED_CANDIDATE"}


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"INVALID_JSON_OBJECT:{path}")
    return value


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _under_root(root: Path, raw: str) -> Path:
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve(strict=False)
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError("PATH_OUTSIDE_COLLECTOR_ROOT") from exc
    return resolved


def _jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    if not path.is_file():
        return rows
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"INVALID_JSONL:{path}:{number}") from exc
        if isinstance(item, dict):
            rows.append(item)
    return rows


def build_inventory(collector_root: Path, run_id: str) -> dict[str, Any]:
    root = collector_root.resolve()
    if not root.is_dir():
        raise ValueError(f"COLLECTOR_ROOT_MISSING:{root}")
    verified: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    # Ignore collector sidecar directories (for example universe_snapshots)
    # that do not use the per-symbol runs/<run-id> layout.
    symbol_dirs = sorted(path for path in root.iterdir() if path.is_dir() and (path / "runs").is_dir())
    if not symbol_dirs:
        gaps.append({"record": 0, "reason": "NO_SYMBOL_OUTPUT_DIRECTORIES"})

    for symbol_dir in symbol_dirs:
        run_dir = symbol_dir / "runs" / run_id
        if not run_dir.is_dir():
            gaps.append({"symbol": symbol_dir.name, "reason": "COLLECTOR_RUN_DIRECTORY_MISSING"})
            continue
        summary_path = run_dir / "manifest.json"
        if not summary_path.is_file():
            gaps.append({"symbol": symbol_dir.name, "reason": "COLLECTOR_RUN_MANIFEST_MISSING"})
            summary = {}
        else:
            try:
                summary = _read_json(summary_path)
            except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
                summary = {}
                gaps.append({"symbol": symbol_dir.name, "reason": "COLLECTOR_RUN_MANIFEST_INVALID", "detail": str(exc)})
        if summary.get("status") != "COMPLETED":
            gaps.append({
                "symbol": symbol_dir.name,
                "reason": "COLLECTOR_RUN_INCOMPLETE",
                "status": summary.get("status"),
                "stopped_reason": summary.get("stopped_reason"),
            })

        letters = {}
        try:
            for letter in _jsonl(run_dir / "letters.jsonl"):
                tracing = str(letter.get("TracingNo") or letter.get("tracing_no") or "")
                if tracing:
                    letters[tracing] = letter
        except (OSError, UnicodeError, ValueError) as exc:
            gaps.append({"symbol": symbol_dir.name, "reason": "LETTER_INDEX_INVALID", "detail": str(exc)})

        manifests = sorted((run_dir / "letters").rglob("download_manifest.json")) if (run_dir / "letters").is_dir() else []
        if not manifests:
            gaps.append({"symbol": symbol_dir.name, "reason": "NO_LETTER_DOWNLOAD_MANIFESTS"})
        for manifest_path in manifests:
            try:
                manifest = _read_json(manifest_path)
            except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
                gaps.append({"symbol": symbol_dir.name, "path": str(manifest_path), "reason": "LETTER_DOWNLOAD_MANIFEST_INVALID", "detail": str(exc)})
                continue
            tracing = str(manifest.get("tracing_no") or "")
            letter = letters.get(tracing, {})
            if not letter:
                metadata_path = manifest_path.parent / "metadata.json"
                if metadata_path.is_file():
                    try:
                        letter = _read_json(metadata_path)
                    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
                        letter = {}
            symbol = str(manifest.get("symbol") or letter.get("Symbol") or summary.get("symbol") or symbol_dir.name)
            ins_code = str(summary.get("ins_code_reference_only") or "") or None
            for index, record in enumerate(manifest.get("files", []), 1):
                if not isinstance(record, dict):
                    gaps.append({"symbol": symbol, "tracing_no": tracing, "reason": "INVALID_FILE_RECORD", "record": index})
                    continue
                status = record.get("status")
                raw_path = record.get("path")
                if status not in DOWNLOAD_STATUSES:
                    gaps.append({
                        "symbol": symbol, "tracing_no": tracing,
                        "url": record.get("url"), "path": raw_path,
                        "reason": f"DOWNLOAD_NOT_VERIFIED:{status or 'MISSING_STATUS'}",
                    })
                    continue
                if not isinstance(raw_path, str) or not raw_path.strip():
                    gaps.append({"symbol": symbol, "tracing_no": tracing, "reason": "DOWNLOADED_RECORD_MISSING_PATH"})
                    continue
                try:
                    path = _under_root(root, raw_path)
                    if not path.is_file():
                        raise ValueError("FILE_MISSING")
                    actual = _sha256(path)
                    expected = record.get("sha256")
                    if not isinstance(expected, str) or actual != expected:
                        raise ValueError("SHA256_MISMATCH")
                except (OSError, ValueError) as exc:
                    gaps.append({"symbol": symbol, "tracing_no": tracing, "path": raw_path, "reason": str(exc)})
                    continue

                key = (str(path), actual)
                if key in seen:
                    gaps.append({"symbol": symbol, "tracing_no": tracing, "path": str(path), "reason": "DUPLICATE_DOWNLOADED_FILE"})
                    continue
                seen.add(key)
                suffix = path.suffix.lower()
                validation = record.get("validation") or {}
                detected_hint = str(validation.get("detected_type") or "").lower()
                content_type = str(validation.get("content_type") or "")
                detected_type = "pdf" if suffix == ".pdf" or detected_hint == "pdf" or "pdf" in content_type.lower() else (
                    "html" if suffix in {".html", ".htm"} or detected_hint == "html" or "html" in content_type.lower() else "other"
                )
                letter_id = tracing or str(letter.get("LetterID") or manifest_path.parent.name)
                title = str(manifest.get("title") or letter.get("Title") or "")
                verified.append({
                    "evidence_id": f"codal-file:{letter_id}:{hashlib.sha256(path.relative_to(root).as_posix().encode()).hexdigest()[:8]}:{actual[:16]}",
                    "source_kind": "CODAL",
                    "locator": str(record.get("url") or path),
                    "local_path": str(path),
                    "sha256": actual,
                    "bytes": path.stat().st_size,
                    "letter_id": letter_id,
                    "symbol": symbol,
                    "ins_code": ins_code,
                    "tracing_no": tracing or None,
                    "title": title,
                    "kind": record.get("kind"),
                    "detected_type": detected_type,
                    "validation_status": validation.get("validation_status"),
                    "legal_event_classification": "NOT_REVIEWED",
                })

        errors_path = run_dir / "errors.jsonl"
        try:
            for error in _jsonl(errors_path):
                gaps.append({
                    "symbol": symbol_dir.name,
                    "reason": "COLLECTOR_REPORTED_ERROR",
                    "stage": error.get("stage"),
                    "detail": error.get("error"),
                    "tracing_no": error.get("tracing_no"),
                })
        except (OSError, UnicodeError, ValueError) as exc:
            gaps.append({"symbol": symbol_dir.name, "reason": "COLLECTOR_ERROR_LOG_INVALID", "detail": str(exc)})

    verified.sort(key=lambda item: (str(item.get("ins_code") or ""), str(item.get("letter_id") or ""), item["evidence_id"]))
    return {
        "schema": SCHEMA_OUT,
        "source_collector_root": str(root),
        "collector_run_id": run_id,
        "verified_file_count": len(verified),
        "gap_count": len(gaps),
        "verified_evidence": verified,
        "gaps": gaps,
        "adjustment_factor_approved": False,
        "legal_event_classification_performed": False,
        "limitations": [
            "The adapter verifies downloaded file existence and SHA-256 against the collector manifest.",
            "CODAL collector instrument codes are reference metadata only and require independent TSETMC identity reconciliation.",
            "Download status and file integrity do not establish publisher authenticity, legal event classification, event economics, or factor approval.",
            "Incomplete collector runs and individual failed downloads remain explicit gaps.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collector-root", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = build_inventory(args.collector_root, args.run_id)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"verified_file_count": result["verified_file_count"], "gap_count": result["gap_count"], "status": "VERIFIED_WITH_GAPS" if result["gaps"] else "VERIFIED"}, ensure_ascii=False))
    return 0 if not result["gaps"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
