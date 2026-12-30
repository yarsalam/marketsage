#!/usr/bin/env python3
"""Generate a 60-symbol Orchestrator config wired to existing CODAL/TSETMC/V7 stages.

This prepares the repeatable multi-symbol workflow. It does not create human
identity approvals or V7 event decisions; missing review inputs remain blocked.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
import shutil
import sys


class ConfigBuildError(ValueError):
    pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_selection(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigBuildError(f"cannot read selection: {exc}") from exc
    if payload.get("status") != "PILOT_60_SELECTED_RESEARCH_ONLY":
        raise ConfigBuildError("selection must be PILOT_60_SELECTED_RESEARCH_ONLY")
    symbols = payload.get("selected_symbols")
    if not isinstance(symbols, list) or len(symbols) != 60:
        raise ConfigBuildError("selection must contain exactly 60 symbols")
    required = ("symbol", "slug", "ins_code", "isin", "company_name")
    for item in symbols:
        if not isinstance(item, dict) or any(not str(item.get(key, "")).strip() for key in required):
            raise ConfigBuildError("each selected symbol requires complete instrument identity")
        if not str(item["ins_code"]).isdigit() or not str(item["isin"]).startswith("IRO1"):
            raise ConfigBuildError(f"invalid ordinary-share identity: {item.get('symbol')}")
    for key in ("symbol", "slug", "ins_code", "isin"):
        values = [str(item[key]).strip() for item in symbols]
        if len(set(values)) != 60:
            raise ConfigBuildError(f"duplicate {key} in Pilot 60 selection")
    return payload


def build_config(selection_path: Path, output_dir: Path, repo_root: Path,
                 evidence_root: Path) -> dict:
    selection = load_selection(selection_path)
    output_dir.mkdir(parents=True, exist_ok=True)
    selection_copy = output_dir / "pilot_60_selection.json"
    shutil.copy2(selection_path, selection_copy)
    symbols_csv = output_dir / "pilot_60_symbols.csv"
    with symbols_csv.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=("symbol", "slug", "ins_code"))
        writer.writeheader()
        for item in selection["selected_symbols"]:
            writer.writerow({key: item[key] for key in ("symbol", "slug", "ins_code")})

    codal_script = "scripts/research/adjustment/acquisition/acquire_pilot_codal_evidence.py"
    tsetmc_script = "scripts/research/adjustment/acquisition/marketsage_tsetmc_historical_downloader.py"
    v7_script = "scripts/research/adjustment_engine/v7_pipeline.py"
    python = sys.executable
    run_root = evidence_root / "_shared" / "orchestrator" / "runs"
    approval_file = evidence_root / "_shared" / "orchestrator" / "review_approvals.jsonl"
    config = {
        "schema_version": 1,
        "repo_root": str(repo_root),
        "evidence_root": str(evidence_root),
        "run_root": str(run_root),
        "timeout_seconds": 7200,
        "symbols_file": str(symbols_csv),
        "identity_glob": "*identity*.json",
        "review_approvals_file": str(approval_file),
        "adjustment_input_files": [
            "{slug}/codal-review-packet-reviewed.json",
            "{slug}/v7-review-bundle.json",
            "{slug}/raw/{symbol}_raw.csv",
        ],
        "collectors": {
            "codal": {
                "argv": [
                    python, codal_script,
                    "--selection", str(selection_copy),
                    "--output-root", "{output_dir}",
                    "--run-id", "{run_id}",
                    "--max-rounds", "20",
                    "--max-search-requests", "20",
                    "--delay", "3",
                    "--download-delay", "1",
                    "--symbols-csv", "{run_dir}/pilot_60_codal_symbols.csv",
                    "--summary-json", "{run_dir}/pilot_60_codal_summary.json",
                    "--evidence-index-json", "{run_dir}/pilot_60_codal_evidence_index.json",
                ],
                "timeout_seconds": 7200,
                "resume_safe": True,
                "symbols_file": str(symbols_csv),
            },
            "tsetmc": {
                "argv": [
                    python, tsetmc_script,
                    "--symbol", "{symbol}",
                    "--ins-code", "{ins_code}",
                    "--out", "{output_dir}",
                    "--timeout", "40",
                    "--retries", "3",
                    "--pace", "1",
                ],
                "timeout_seconds": 900,
                "resume_safe": False,
            },
        },
        "codal_document_processing": {
            "argv": [
                python,
                "scripts/research/adjustment/acquisition/process_codal_collector_run.py",
                "--collector-root", "{codal_output_dir}",
                "--run-id", "{run_id}",
                "--collector-sha256", "{codal_snapshot_sha256}",
                "--output-dir", "{codal_processing_dir}",
            ],
            "timeout_seconds": 7200,
            "resume_safe": True,
        },
        "reviewed_codal_packet_to_v7": {
            "packet_path": "{evidence_root}/{slug}/codal-review-packet-reviewed.json",
            "argv": [
                python,
                "scripts/research/adjustment/acquisition/build_v7_bundle_from_reviewed_codal_packet.py",
                "--review-packet", "{review_packet_file}",
                "--symbol", "{symbol}",
                "--ins-code", "{ins_code}",
                "--output", "{reviewed_v7_bundle_file}",
                "--expected-packet-sha256", "{review_packet_sha256}",
            ],
            "timeout_seconds": 900,
            "resume_safe": True,
        },
        "reconcile": {
            "argv": [
                python, v7_script, "run",
                "--bundle", "{bundle_file}",
                "--raw-csv", "{raw_csv}",
                "--output-dir", "{workspace_dir}",
                "--symbol", "{symbol}",
                "--ins-code", "{ins_code}",
            ],
            "timeout_seconds": 900,
            "resume_safe": True,
        },
        "adjustment": {
            "argv": [
                python, v7_script, "publish",
                "--input-dir", "{workspace_dir}",
                "--output-dir", "{output_dir}",
            ],
            "timeout_seconds": 300,
            "resume_safe": True,
        },
    }
    config_path = output_dir / "adjustment_orchestrator.pilot60.json"
    config_path.write_text(
        json.dumps(config, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return {
        "schema": "marketsage.pilot60.orchestrator-config.v1",
        "status": "CONFIG_READY_REVIEW_GATED",
        "selected_symbol_count": 60,
        "selection_sha256": sha256_file(selection_copy),
        "symbols_csv": str(symbols_csv),
        "config_json": str(config_path),
        "run_root": str(run_root),
        "review_approvals_file": str(approval_file),
        "required_per_symbol_inputs": [
            "identity.json with exact captured identity match",
            "codal-review-packet-reviewed.json with manually verified CODAL observations and decisions",
            "raw/{symbol}_raw.csv with canonical raw OHLCV",
        ],
        "approval_requirements": [
            "owner approval for the exact shared CODAL snapshot hash",
            "owner approval for each selected instrument identity hash",
        ],
        "production_approved": False,
        "accepted_series_promoted": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[4])
    parser.add_argument("--evidence-root", type=Path)
    args = parser.parse_args()
    repo_root = args.repo_root.resolve()
    evidence_root = (args.evidence_root or (
        repo_root / "data/market-research/iran-equities/adjustment-evidence"
    )).resolve()
    summary = build_config(args.selection.resolve(), args.output_dir.resolve(),
                           repo_root, evidence_root)
    summary_path = args.output_dir.resolve() / "pilot_60_orchestrator_config_summary.json"
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
