#!/usr/bin/env python3
"""Adapt and process one CODAL collector run into a human-review evidence package."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from scripts.research.adjustment.acquisition.build_verified_inventory_from_codal_collector import (
    build_inventory,
)
from scripts.research.adjustment.acquisition.process_verified_codal_documents import (
    process_verified_inventory,
)


def process_collector_run(collector_root: Path, run_id: str, output_dir: Path, collector_sha256: str | None = None) -> dict:
    inventory = build_inventory(collector_root, run_id)
    output_dir.mkdir(parents=True, exist_ok=True)
    inventory_path = output_dir / "verified-inventory.json"
    inventory_path.write_text(
        json.dumps(inventory, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    result = process_verified_inventory(inventory, collector_root, output_dir)
    result["verified_inventory_file"] = str(inventory_path)
    result["collector_run_id"] = run_id
    result["collector_snapshot_sha256"] = collector_sha256
    manifest_path = output_dir / "document-processing-manifest.json"
    manifest_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collector-root", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--collector-sha256", default=None)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    result = process_collector_run(args.collector_root, args.run_id, args.output_dir, args.collector_sha256)
    print(json.dumps({
        "collector_run_id": result["collector_run_id"],
        "collector_snapshot_sha256": result["collector_snapshot_sha256"],
        "verified_file_count": result["input_verified_file_count"],
        "processed_file_count": result["processed_file_count"],
        "claim_document_count": result["claim_document_count"],
        "total_claim_count": result["total_claim_count"],
        "status_counts": result["status_counts"],
        "acquisition_gap_count": len(result["preserved_acquisition_gaps"]),
        "adjustment_factor_approved": False,
    }, ensure_ascii=False, indent=2))
    # Gaps are data-quality outcomes, not process crashes. They are preserved
    # in the manifest and must not stop unrelated symbols from progressing.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
