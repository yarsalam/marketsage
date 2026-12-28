#!/usr/bin/env python3
"""Bounded live TSETMC acquisition followed by a research-only Foolad V4 replay.

All downloaded files and generated outputs live in a temporary directory.
No repository evidence, ledger, or accepted output is overwritten.
"""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO_ROOT))
EVIDENCE = REPO_ROOT / "data/market-research/iran-equities/adjustment-evidence"
SYMBOL_DIR = EVIDENCE / "foolad"
SYMBOL = "فولاد"
INS_CODE = "46348559193224090"


def nested_ins_codes(value: Any):
    if isinstance(value, dict):
        for key, item in value.items():
            if key.lower() == "inscode" and item is not None:
                yield str(item).strip()
            yield from nested_ins_codes(item)
    elif isinstance(value, list):
        for item in value:
            yield from nested_ins_codes(item)


def normalize_identity_text(value: Any) -> str:
    """Normalize Persian/Arabic spelling and whitespace for identity comparisons."""
    text = str(value or "").strip().replace("ي", "ی").replace("ك", "ک")
    return "".join(text.split())


def validate_identity_record(
    record: dict[str, Any],
    *,
    ins_code: str,
    expected_ticker: str,
    expected_issuer: str,
) -> dict[str, Any]:
    """Validate the identity endpoint, whose insCode may be the sentinel '0'.

    The endpoint is requested with the primary insCode, but its response can
    expose a generic/sentinel insCode. In that case, require both the exact
    ticker and issuer names; never accept a different non-zero insCode.
    """
    reported_ids = set(nested_ins_codes(record))
    ticker = normalize_identity_text(record.get("lVal18AFC"))
    issuer = normalize_identity_text(record.get("lVal30"))
    ticker_ok = ticker == normalize_identity_text(expected_ticker)
    issuer_ok = issuer == normalize_identity_text(expected_issuer)

    if ins_code in reported_ids:
        if not (ticker_ok and issuer_ok):
            raise ValueError(
                "Identity insCode matched but ticker/issuer did not: "
                f"ticker={record.get('lVal18AFC')!r}, issuer={record.get('lVal30')!r}"
            )
        method = "exact_insCode_and_names"
    elif reported_ids and reported_ids <= {"0"}:
        if not (ticker_ok and issuer_ok):
            raise ValueError(
                "Identity endpoint returned sentinel insCode=0 and ticker/issuer "
                "did not match the expected instrument: "
                f"ticker={record.get('lVal18AFC')!r}, issuer={record.get('lVal30')!r}"
            )
        method = "sentinel_insCode_zero_verified_by_ticker_and_issuer"
    else:
        raise ValueError(
            f"Identity reported conflicting insCode values {sorted(reported_ids)}; "
            f"expected {ins_code}"
        )

    return {
        "match_method": method,
        "reported_ins_codes": sorted(reported_ids),
        "ticker": record.get("lVal18AFC"),
        "issuer": record.get("lVal30"),
        "cIsin": record.get("cIsin"),
        "instrumentID": record.get("instrumentID"),
    }


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def persist_artifacts(temp_root: Path, destination: Path) -> Path:
    """Copy the complete replay workspace without replacing existing evidence."""
    source = temp_root.resolve()
    target = destination.expanduser().resolve()
    if target == source or source in target.parents:
        raise ValueError("Artifact destination must not be inside the temporary replay workspace")
    if target.exists():
        raise FileExistsError(f"Refusing to overwrite existing artifact destination: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target)
    return target


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Acquire live TSETMC data and run a research-only Foolad V4 replay"
    )
    parser.add_argument(
        "--keep-output",
        type=Path,
        default=None,
        metavar="PATH",
        help="Copy the complete raw capture and V4 replay workspace to PATH (must not exist)",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    downloader = REPO_ROOT / "scripts/research/adjustment/acquisition/marketsage_tsetmc_historical_downloader.py"
    if not downloader.is_file():
        raise SystemExit(f"Missing downloader: {downloader}")

    with tempfile.TemporaryDirectory(prefix="marketsage-foolad-live-") as temp:
        temp_root = Path(temp)
        capture = temp_root / "tsetmc-capture"
        probe = [
            sys.executable, str(downloader),
            "--symbol", SYMBOL,
            "--ins-code", INS_CODE,
            "--probe-only",
            "--timeout", "8",
            "--retries", "0",
            "--pace", "0.25",
        ]
        print("LIVE_TSETMC_PROBE=" + json.dumps(probe, ensure_ascii=False), flush=True)
        try:
            probed = subprocess.run(probe, cwd=REPO_ROOT, text=True, capture_output=True,
                                    check=False, timeout=90)
        except subprocess.TimeoutExpired as exc:
            for label, value in (("STDOUT", exc.stdout), ("STDERR", exc.stderr)):
                if value:
                    decoded = value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value
                    print(f"LIVE_TSETMC_PROBE_{label}_PARTIAL_BEGIN")
                    print(decoded[-8000:])
                    print(f"LIVE_TSETMC_PROBE_{label}_PARTIAL_END")
            raise SystemExit("TSETMC endpoint probe exceeded 90 seconds; inspect the last PROBE_START endpoint.")
        if probed.stdout:
            print("LIVE_TSETMC_PROBE_STDOUT_BEGIN")
            print(probed.stdout[-8000:])
            print("LIVE_TSETMC_PROBE_STDOUT_END")
        if probed.stderr:
            print("LIVE_TSETMC_PROBE_STDERR_BEGIN")
            print(probed.stderr[-4000:])
            print("LIVE_TSETMC_PROBE_STDERR_END")
        if probed.returncode != 0:
            raise SystemExit(f"TSETMC endpoint probe failed with exit code {probed.returncode}")

        command = [
            sys.executable, str(downloader),
            "--symbol", SYMBOL,
            "--ins-code", INS_CODE,
            "--out", str(capture),
            "--timeout", "20",
            "--retries", "1",
            "--pace", "0.5",
        ]
        print("LIVE_TSETMC_COMMAND=" + json.dumps(command, ensure_ascii=False), flush=True)
        acquired = subprocess.run(command, cwd=REPO_ROOT, text=True, capture_output=True,
                                  check=False, timeout=360)
        if acquired.stdout:
            print("LIVE_TSETMC_STDOUT_BEGIN")
            print(acquired.stdout[-12000:])
            print("LIVE_TSETMC_STDOUT_END")
        if acquired.stderr:
            print("LIVE_TSETMC_STDERR_BEGIN")
            print(acquired.stderr[-6000:])
            print("LIVE_TSETMC_STDERR_END")
        if acquired.returncode != 0:
            raise SystemExit(f"TSETMC acquisition failed with exit code {acquired.returncode}")

        acquisition_manifest = json.loads((capture / "acquisition_manifest.json").read_text(encoding="utf-8"))
        if acquisition_manifest.get("status") != "COMPLETE":
            raise SystemExit(f"TSETMC acquisition was not COMPLETE: {acquisition_manifest.get('status')}")
        cross_checks = acquisition_manifest.get("cross_checks", {})
        if cross_checks.get("a0_a1_date_set_exact_match") is not True:
            raise SystemExit(f"A0/A1 date-set cross-check did not pass: {cross_checks}")

        raw = capture / "raw" / "tsetmc"
        required_files = {
            "a0": raw / "a0_history.csv",
            "a1": raw / "a1_history.csv",
            "daily": raw / "daily_raw.json",
            "price_adjust": raw / "price_adjust_raw.json",
            "share_change": raw / "share_change_raw.json",
            "identity": raw / "identity_raw.json",
        }
        missing = [name for name, path in required_files.items() if not path.is_file() or path.stat().st_size == 0]
        if missing:
            raise SystemExit(f"Missing/empty downloaded source files: {missing}")

        identity_envelope = json.loads(required_files["identity"].read_text(encoding="utf-8-sig"))
        identity_record = identity_envelope.get("instrumentIdentity", {})
        expected_identity = json.loads((SYMBOL_DIR / "identity.json").read_text(encoding="utf-8-sig"))
        try:
            identity_check = validate_identity_record(
                identity_record,
                ins_code=INS_CODE,
                expected_ticker=expected_identity["ticker"],
                expected_issuer=expected_identity["issuer_or_instrument_name"],
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise SystemExit(f"Downloaded identity validation failed: {exc}") from exc

        staged_symbol = temp_root / "foolad"
        staged_raw = staged_symbol / "raw" / "tsetmc"
        staged_raw.mkdir(parents=True)
        shutil.copy2(SYMBOL_DIR / "identity.json", staged_symbol / "identity.json")
        shutil.copy2(SYMBOL_DIR / "event-ledger.csv", staged_symbol / "event-ledger.csv")
        for name in ("a0", "daily", "price_adjust", "share_change"):
            shutil.copy2(required_files[name], staged_raw / required_files[name].name)

        from marketsage_adjustment_engine_v4.core import build_symbol

        output = staged_symbol / "engine-v4"
        result = build_symbol(
            symbol_dir=staged_symbol,
            a0_file="raw/tsetmc/a0_history.csv",
            daily_json_file="raw/tsetmc/daily_raw.json",
            price_adjust_json_file="raw/tsetmc/price_adjust_raw.json",
            share_change_json_file="raw/tsetmc/share_change_raw.json",
            ledger_file="event-ledger.csv",
            output_dir=output,
        )
        adjusted_rows = read_csv_rows(output / "adjusted_ohlcv.csv")
        event_rows = read_csv_rows(output / "event_decisions.csv")
        manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))

        if not adjusted_rows or not event_rows:
            raise SystemExit("V4 replay did not emit adjusted OHLCV and event decision outputs")
        if result.get("production_approved") is True or manifest.get("production_approved") is not False:
            raise SystemExit("Research replay must never mark production_approved=true")

        summary = {
            "acquisition_status": acquisition_manifest.get("status"),
            "acquisition_sources": {
                key: {
                    "status": value.get("status"),
                    "rows": value.get("rows", value.get("payload_count")),
                    "first_date": value.get("first_date"),
                    "last_date": value.get("last_date"),
                    "bytes": value.get("decoded_bytes"),
                }
                for key, value in acquisition_manifest.get("sources", {}).items()
            },
            "a0_a1_cross_checks": cross_checks,
            "identity_validation": identity_check,
            "engine_version": result["engine_version"],
            "engine_status": result["status"],
            "production_approved": False,
            "quality_counts": result["quality_report"]["counts"],
            "date_coverage": result["quality_report"]["date_coverage"],
            "blockers": result["quality_report"]["blockers"],
            "warnings": result["quality_report"]["warnings"],
            "adjusted_ohlcv_rows": len(adjusted_rows),
            "event_decision_rows": len(event_rows),
            "price_adjustment_events": sum(row["event_source"] == "TSETMC_PRICE_ADJUST" for row in event_rows),
            "share_change_events": sum(row["event_source"] == "TSETMC_SHARE_CHANGE" for row in event_rows),
            "manifest_sha256": result["manifest_sha256"],
            "note": "Candidate replay only; existing event ledger is used unchanged; no CODAL legal classification is inferred.",
        }
        if args.keep_output is not None:
            try:
                retained = persist_artifacts(temp_root, args.keep_output)
            except (OSError, ValueError) as exc:
                raise SystemExit(f"Could not retain replay artifacts: {exc}") from exc
            summary["retained_artifacts_path"] = str(retained)
        print("FOOLAD_LIVE_REPLAY_SUMMARY=" + json.dumps(summary, ensure_ascii=False, sort_keys=True))
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
