#!/usr/bin/env python3
"""Build a per-symbol acquisition gap report for a selected Pilot 60.

This report validates source-file hashes and acquisition coverage. It does not
classify legal events, reconcile corporate actions, approve factors, or publish
accepted adjusted prices.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path

REQUIRED_TSETMC_SOURCES = {"A0", "A1", "DAILY", "PA", "SC", "IDENTITY", "INFO"}
DOWNLOADED_STATUSES = {"DOWNLOADED", "DOWNLOADED_CANDIDATE"}


class ReportError(ValueError):
    pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReportError(f"cannot read {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ReportError(f"expected JSON object: {path}")
    return value


def load_metrics(path: Path) -> dict[str, dict]:
    result = {}
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        required = {"symbol", "slug", "source_coverage"}
        if not reader.fieldnames or not required.issubset(reader.fieldnames):
            raise ReportError(f"metrics CSV missing columns: {sorted(required - set(reader.fieldnames or []))}")
        for row in reader:
            symbol = (row.get("symbol") or "").strip()
            if not symbol or symbol in result:
                raise ReportError(f"empty or duplicate metrics symbol: {symbol!r}")
            result[symbol] = row
    return result


def build_report(selection: dict, capture: dict, metrics: dict[str, dict],
                 codal_summary: dict, codal_index: dict,
                 input_hashes: dict[str, str]) -> dict:
    if selection.get("status") != "PILOT_60_SELECTED_RESEARCH_ONLY":
        raise ReportError("selection is not a research-only Pilot 60")
    symbols = selection.get("selected_symbols")
    if not isinstance(symbols, list) or len(symbols) != 60:
        raise ReportError("selection must contain exactly 60 symbols")
    names = [str(x.get("symbol", "")).strip() for x in symbols]
    slugs = [str(x.get("slug", "")).strip() for x in symbols]
    codes = [str(x.get("ins_code", "")).strip() for x in symbols]
    if any(not x for x in names + slugs + codes):
        raise ReportError("selected symbols require symbol, slug and ins_code")
    if len(set(names)) != 60 or len(set(slugs)) != 60 or len(set(codes)) != 60:
        raise ReportError("selection contains duplicate symbol, slug or ins_code")

    selected_names = set(names)
    metrics_extra = set(metrics) - selected_names
    if metrics_extra:
        raise ReportError(f"metrics contain symbols outside selection: {sorted(metrics_extra)[:5]}")
    completed_capture = set(capture.get("completed", []))
    capture_blocked = capture.get("blocked", {})
    raw_sources = capture.get("raw_sources", {})
    codal_complete = set(codal_summary.get("complete_symbols", []))
    codal_failed = {x.get("symbol"): x.get("reason") for x in codal_summary.get("failures", [])}
    letters_by_symbol: dict[str, list] = {name: [] for name in names}
    files_by_symbol: dict[str, list] = {name: [] for name in names}
    for letter in codal_index.get("letters", []):
        if letter.get("symbol") in selected_names:
            letters_by_symbol[letter["symbol"]].append(letter)
    for record in codal_index.get("files", []):
        if record.get("symbol") in selected_names:
            files_by_symbol[record["symbol"]].append(record)

    symbol_reports = []
    for item in symbols:
        symbol, slug = item["symbol"], item["slug"]
        metric = metrics.get(symbol, {})
        coverage = {x.strip().upper() for x in (metric.get("source_coverage") or "").replace(",", "|").split("|") if x.strip()}
        source_records = raw_sources.get(slug, {})
        gaps = []
        if slug not in completed_capture:
            gaps.append("TSETMC_CAPTURE_NOT_COMPLETED")
        if slug in capture_blocked:
            gaps.append("TSETMC_CAPTURE_BLOCKED")
        missing_sources = sorted(REQUIRED_TSETMC_SOURCES - coverage)
        if missing_sources:
            gaps.append("TSETMC_SOURCES_MISSING_OR_UNVERIFIED:" + ",".join(missing_sources))
        missing_raw_records = sorted(REQUIRED_TSETMC_SOURCES - set(source_records))
        if missing_raw_records:
            gaps.append("TSETMC_RAW_SOURCE_RECORDS_MISSING:" + ",".join(missing_raw_records))

        source_integrity_failures = []
        for source_name in sorted(REQUIRED_TSETMC_SOURCES & set(source_records)):
            record = source_records[source_name]
            path = Path(record.get("path", ""))
            if not path.is_file() or sha256_file(path) != record.get("sha256"):
                source_integrity_failures.append(source_name)
        if source_integrity_failures:
            gaps.append("TSETMC_RAW_HASH_MISMATCH:" + ",".join(source_integrity_failures))

        if symbol in codal_failed:
            gaps.append("CODAL_ACQUISITION_BLOCKED")
        elif symbol not in codal_complete:
            gaps.append("CODAL_DISCOVERY_INCOMPLETE")

        letters = letters_by_symbol[symbol]
        file_records = files_by_symbol[symbol]
        hash_verified_metadata = []
        invalid_metadata = []
        for letter in letters:
            metadata_path = Path(letter.get("metadata_path", ""))
            if (metadata_path.is_file()
                    and sha256_file(metadata_path) == letter.get("metadata_sha256")):
                hash_verified_metadata.append(letter)
            else:
                invalid_metadata.append(letter)
        if invalid_metadata:
            gaps.append("CODAL_METADATA_MISSING_OR_HASH_MISMATCH")
        hash_verified_downloads = []
        failed_downloads = []
        for record in file_records:
            path_value = record.get("path")
            path = Path(path_value) if path_value else None
            valid = (
                record.get("status") in DOWNLOADED_STATUSES
                and path is not None and path.is_file()
                and sha256_file(path) == record.get("sha256")
            )
            if valid:
                hash_verified_downloads.append(record)
            else:
                failed_downloads.append(record)
        if letters and not hash_verified_downloads:
            gaps.append("CODAL_LETTERS_WITHOUT_VERIFIED_DOWNLOADS")
        elif failed_downloads:
            gaps.append("CODAL_DOWNLOAD_OR_VALIDATION_GAPS")

        if symbol in codal_complete and not letters:
            gaps.append("NO_MATCHING_CODAL_LETTERS_FOUND_REVIEW_REQUIRED")

        status = "READY_FOR_MANUAL_RECONCILIATION" if not gaps else "PARTIAL_EVIDENCE_WITH_GAPS"
        symbol_reports.append({
            "symbol": symbol,
            "slug": slug,
            "ins_code": item["ins_code"],
            "isin": item.get("isin"),
            "company_name": item.get("company_name"),
            "primary_cohort": item.get("cohort"),
            "tsetmc_source_coverage": sorted(coverage),
            "tsetmc_raw_source_count": len(source_records),
            "codal_discovery_complete": symbol in codal_complete,
            "codal_letter_count": len(letters),
            "codal_metadata_hash_verified_count": len(hash_verified_metadata),
            "codal_metadata_missing_or_hash_mismatch_count": len(invalid_metadata),
            "codal_file_record_count": len(file_records),
            "codal_hash_verified_download_count": len(hash_verified_downloads),
            "codal_unverified_or_failed_download_count": len(failed_downloads),
            "gaps": gaps,
            "status": status,
            "manual_legal_review_required": True,
        })

    ready = sum(x["status"] == "READY_FOR_MANUAL_RECONCILIATION" for x in symbol_reports)
    gap_count = len(symbol_reports) - ready
    return {
        "schema": "marketsage.pilot60.acquisition-gap-report.v1",
        "status": "EVIDENCE_CAPTURED_REVIEW_REQUIRED" if gap_count == 0 else "PARTIAL_EVIDENCE_WITH_GAPS",
        "as_of_date": selection.get("as_of_date"),
        "selected_symbol_count": 60,
        "ready_for_manual_reconciliation_count": ready,
        "symbols_with_acquisition_gaps_count": gap_count,
        "codal_discovery_status": codal_summary.get("status"),
        "capture_status": capture.get("status"),
        "input_sha256": input_hashes,
        "symbols": symbol_reports,
        "limitations": [
            "Readiness means required acquisition files were found and hash-checked; it is not legal event reconciliation.",
            "A completed CODAL search with no matching letters is not proof that no corporate action occurred.",
            "CODAL query categories are not legal event classifications.",
            "No event classification, factor calculation, factor approval, accepted adjusted series or production approval is inferred.",
            "All 60 symbols require human review of source documents and TSETMC observations before V7 approval.",
        ],
        "event_classification": "NOT_PERFORMED",
        "adjustment_factor_approval": False,
        "accepted_series_promoted": False,
        "production_approved": False,
        "total_return_computed": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--capture-manifest", type=Path, required=True)
    parser.add_argument("--metrics-csv", type=Path, required=True)
    parser.add_argument("--codal-summary", type=Path, required=True)
    parser.add_argument("--codal-index", type=Path, required=True)
    parser.add_argument("--output-json", type=Path, required=True)
    args = parser.parse_args()
    required_inputs = {
        "selection": args.selection, "capture_manifest": args.capture_manifest,
        "metrics_csv": args.metrics_csv,
    }
    for name, path in required_inputs.items():
        if not path.is_file():
            raise SystemExit(f"required input missing: {name}={path}")
    codal_summary = (
        read_json(args.codal_summary) if args.codal_summary.is_file()
        else {"status": "CODAL_ACQUISITION_NOT_AVAILABLE", "complete_symbols": [],
              "incomplete_symbols": [], "failures": []}
    )
    codal_index = (
        read_json(args.codal_index) if args.codal_index.is_file()
        else {"letters": [], "files": []}
    )
    input_hashes = {name: sha256_file(path) for name, path in required_inputs.items()}
    input_hashes["codal_summary"] = sha256_file(args.codal_summary) if args.codal_summary.is_file() else None
    input_hashes["codal_index"] = sha256_file(args.codal_index) if args.codal_index.is_file() else None
    report = build_report(
        read_json(args.selection), read_json(args.capture_manifest),
        load_metrics(args.metrics_csv), codal_summary, codal_index, input_hashes,
    )
    args.output_json.parent.mkdir(parents=True, exist_ok=True)
    args.output_json.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({key: report[key] for key in (
        "status", "selected_symbol_count", "ready_for_manual_reconciliation_count",
        "symbols_with_acquisition_gaps_count", "codal_discovery_status",
    )}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
