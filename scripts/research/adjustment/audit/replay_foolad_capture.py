#!/usr/bin/env python3
"""Replay a retained Foolad live TSETMC capture through V4 without network access.

Accepts either the directory created by run_foolad_live_replay.py --keep-output
or its tar.gz archive. Source evidence is treated as read-only. Outputs are
written to a new directory and existing output paths are never overwritten.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_foolad_live_replay import validate_identity_record  # noqa: E402

SYMBOL = "فولاد"
INS_CODE = "46348559193224090"
MAX_ARCHIVE_MEMBERS = 20_000
MAX_EXPANDED_BYTES = 2 * 1024 * 1024 * 1024
MAX_MEMBER_BYTES = 512 * 1024 * 1024


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def safe_extract_tar(archive: Path, destination: Path) -> None:
    """Extract regular files/directories only; reject traversal and link entries."""
    total_bytes = 0
    with tarfile.open(archive, mode="r:gz") as tar:
        members = tar.getmembers()
        if len(members) > MAX_ARCHIVE_MEMBERS:
            raise ValueError(f"archive contains too many entries: {len(members)}")
        for member in members:
            name = PurePosixPath(member.name)
            if name.is_absolute() or ".." in name.parts:
                raise ValueError(f"unsafe archive member path: {member.name!r}")
            if member.issym() or member.islnk() or not (member.isdir() or member.isfile()):
                raise ValueError(f"unsupported archive entry type: {member.name!r}")
            if member.size < 0 or member.size > MAX_MEMBER_BYTES:
                raise ValueError(f"archive member size outside limit: {member.name!r}")
            total_bytes += member.size
            if total_bytes > MAX_EXPANDED_BYTES:
                raise ValueError("archive expanded size exceeds configured limit")
            target = destination.joinpath(*name.parts)
            resolved_root = destination.resolve()
            resolved_target = target.resolve()
            if resolved_target != resolved_root and resolved_root not in resolved_target.parents:
                raise ValueError(f"archive member escapes extraction root: {member.name!r}")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            source = tar.extractfile(member)
            if source is None:
                raise ValueError(f"could not read archive member: {member.name!r}")
            with source, target.open("xb") as output:
                shutil.copyfileobj(source, output)


def locate_capture_root(root: Path) -> tuple[Path, Path]:
    """Return (capture root, symbol root) from retained replay layout."""
    candidates = [root]
    candidates.extend(path.parent.parent for path in root.rglob("acquisition_manifest.json"))
    for capture in candidates:
        manifest = capture / "tsetmc-capture" / "acquisition_manifest.json"
        raw = capture / "tsetmc-capture" / "raw" / "tsetmc"
        symbol = capture / "foolad"
        if manifest.is_file() and raw.is_dir() and (symbol / "identity.json").is_file():
            return capture / "tsetmc-capture", symbol
    raise FileNotFoundError(
        "capture layout not found; expected tsetmc-capture/acquisition_manifest.json, "
        "tsetmc-capture/raw/tsetmc and foolad/identity.json"
    )


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def replay(capture_root: Path, symbol_root: Path, output_dir: Path) -> dict[str, Any]:
    manifest_path = capture_root / "acquisition_manifest.json"
    acquisition = json.loads(manifest_path.read_text(encoding="utf-8"))
    if acquisition.get("status") != "COMPLETE":
        raise ValueError(f"acquisition status is not COMPLETE: {acquisition.get('status')!r}")
    checks = acquisition.get("cross_checks", {})
    if checks.get("a0_a1_date_set_exact_match") is not True:
        raise ValueError("A0/A1 date-set cross-check did not pass")

    raw = capture_root / "raw" / "tsetmc"
    required = {
        "a0_history.csv": raw / "a0_history.csv",
        "a1_history.csv": raw / "a1_history.csv",
        "daily_raw.json": raw / "daily_raw.json",
        "price_adjust_raw.json": raw / "price_adjust_raw.json",
        "share_change_raw.json": raw / "share_change_raw.json",
        "identity_raw.json": raw / "identity_raw.json",
    }
    missing = [name for name, path in required.items() if not path.is_file() or path.stat().st_size == 0]
    if missing:
        raise FileNotFoundError(f"missing/empty acquired source files: {missing}")

    identity_envelope = json.loads(required["identity_raw.json"].read_text(encoding="utf-8-sig"))
    identity_record = identity_envelope.get("instrumentIdentity", {})
    expected_identity = json.loads((symbol_root / "identity.json").read_text(encoding="utf-8-sig"))
    identity_check = validate_identity_record(
        identity_record,
        ins_code=INS_CODE,
        expected_ticker=expected_identity["ticker"],
        expected_issuer=expected_identity["issuer_or_instrument_name"],
    )
    ledger_path = symbol_root / "event-ledger.csv"
    if not ledger_path.is_file():
        raise FileNotFoundError(f"missing Event Ledger: {ledger_path}")

    if output_dir.exists():
        raise FileExistsError(f"refusing to overwrite output directory: {output_dir}")
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    staged_symbol = output_dir / "foolad"
    staged_raw = staged_symbol / "raw" / "tsetmc"
    staged_raw.mkdir(parents=True)
    shutil.copy2(symbol_root / "identity.json", staged_symbol / "identity.json")
    shutil.copy2(ledger_path, staged_symbol / "event-ledger.csv")
    for name in ("a0_history.csv", "daily_raw.json", "price_adjust_raw.json", "share_change_raw.json"):
        shutil.copy2(required[name], staged_raw / name)

    from marketsage_adjustment_engine_v4.core import build_symbol

    engine_output = staged_symbol / "engine-v4"
    result = build_symbol(
        symbol_dir=staged_symbol,
        a0_file="raw/tsetmc/a0_history.csv",
        daily_json_file="raw/tsetmc/daily_raw.json",
        price_adjust_json_file="raw/tsetmc/price_adjust_raw.json",
        share_change_json_file="raw/tsetmc/share_change_raw.json",
        ledger_file="event-ledger.csv",
        output_dir=engine_output,
    )
    adjusted = read_csv_rows(engine_output / "adjusted_ohlcv.csv")
    decisions = read_csv_rows(engine_output / "event_decisions.csv")
    engine_manifest = json.loads((engine_output / "manifest.json").read_text(encoding="utf-8"))
    if not adjusted or not decisions:
        raise ValueError("V4 replay did not emit adjusted OHLCV and event decisions")
    if result.get("production_approved") is True or engine_manifest.get("production_approved") is not False:
        raise ValueError("research replay must not approve production")

    summary = {
        "symbol": SYMBOL,
        "ins_code": INS_CODE,
        "acquisition_status": acquisition.get("status"),
        "acquisition_cross_checks": checks,
        "identity_validation": identity_check,
        "source_sha256": {name: sha256_file(path) for name, path in required.items()},
        "engine_version": result.get("engine_version"),
        "engine_status": result.get("status"),
        "production_approved": False,
        "quality_counts": result.get("quality_report", {}).get("counts", {}),
        "date_coverage": result.get("quality_report", {}).get("date_coverage", {}),
        "blockers": result.get("quality_report", {}).get("blockers", []),
        "warnings": result.get("quality_report", {}).get("warnings", []),
        "adjusted_ohlcv_rows": len(adjusted),
        "event_decision_rows": len(decisions),
        "price_adjustment_events": sum(row.get("event_source") == "TSETMC_PRICE_ADJUST" for row in decisions),
        "share_change_events": sum(row.get("event_source") == "TSETMC_SHARE_CHANGE" for row in decisions),
        "manifest_sha256": result.get("manifest_sha256"),
        "source_archive_mutated": False,
        "event_ledger_modified": False,
        "note": "Offline research replay; event economics and CODAL identity are not automatically approved.",
    }
    (output_dir / "replay_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True,
                        help="Retained replay directory or its .tar.gz archive")
    parser.add_argument("--output-dir", type=Path, required=True,
                        help="New output directory; must not already exist")
    args = parser.parse_args()
    source = args.input.expanduser().resolve()
    if not source.exists():
        raise SystemExit(f"input does not exist: {source}")
    try:
        if source.is_dir():
            capture, symbol = locate_capture_root(source)
            summary = replay(capture, symbol, args.output_dir.expanduser().resolve())
        else:
            with tempfile.TemporaryDirectory(prefix="marketsage-foolad-replay-") as temp:
                extracted = Path(temp)
                safe_extract_tar(source, extracted)
                capture, symbol = locate_capture_root(extracted)
                summary = replay(capture, symbol, args.output_dir.expanduser().resolve())
    except (OSError, ValueError, tarfile.TarError, KeyError, TypeError) as exc:
        raise SystemExit(f"offline Foolad replay failed: {exc}") from exc
    print("FOOLAD_OFFLINE_REPLAY_SUMMARY=" + json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
