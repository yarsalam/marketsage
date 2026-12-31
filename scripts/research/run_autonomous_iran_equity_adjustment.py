#!/usr/bin/env python3
"""Autonomous TSETMC + CODAL acquisition and best-effort Foolad adjustment.

The acquisition stages are independent: a failed provider never prevents the
other provider from running. Any usable TSETMC subset is adjusted immediately;
missing source evidence is written to a machine-readable and human-readable gap
report. The strict, document-backed builder is attempted only when its reviewed
event ledgers are present and consistent.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import subprocess
import sys
from bisect import bisect_right
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SYMBOL = "فولاد"
INS_CODE = "46348559193224090"
ROOT = Path(__file__).resolve().parents[2]
ACQ = ROOT / "scripts/research/adjustment/acquisition"
SYMBOL_DIR = ROOT / "data/market-research/iran-equities/adjustment-evidence/foolad"


def utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_chart(path: Path) -> list[dict[str, float | str]]:
    text = path.read_text(encoding="utf-8-sig").strip()
    if not text or "<html" in text[:500].lower():
        raise ValueError(f"Not a TSETMC chart payload: {path}")
    rows: list[dict[str, float | str]] = []
    for line_no, record in enumerate(text.replace("\r", "").replace("\n", "").split(";"), 1):
        if not record.strip():
            continue
        fields = [x.strip() for x in record.split(",")]
        if len(fields) != 7 or len(fields[0]) != 8 or not fields[0].isdigit():
            raise ValueError(f"Malformed chart record {line_no} in {path}")
        values = [float(x) for x in fields[1:]]
        if not all(math.isfinite(x) for x in values):
            raise ValueError(f"Non-finite chart value at record {line_no}")
        rows.append(dict(zip(("date", "high", "low", "open", "last", "volume", "close"),
                             [fields[0], *values])))
    dates = [str(x["date"]) for x in rows]
    if not rows or dates != sorted(dates) or len(dates) != len(set(dates)):
        raise ValueError(f"Empty, unsorted, or duplicate chart history: {path}")
    return rows


def read_json_list(path: Path, key: str) -> list[dict[str, Any]]:
    obj = json.loads(path.read_text(encoding="utf-8-sig"))
    value = obj.get(key) if isinstance(obj, dict) else None
    if not isinstance(value, list):
        raise ValueError(f"{path} does not contain list key {key!r}")
    return [x for x in value if isinstance(x, dict)]


def event_date(row: dict[str, Any]) -> str:
    value = str(row.get("dEven", "")).strip()
    if not value.isdigit():
        raise ValueError(f"Invalid TSETMC dEven: {value!r}")
    return value


def build_feed_adjustment(a0: list[dict[str, Any]], pa: list[dict[str, Any]],
                          sc: list[dict[str, Any]], out: Path) -> dict[str, Any]:
    """Apply every available PA factor once; use SC old/new only on SC-only dates."""
    pa_by: dict[str, dict[str, Any]] = {}
    sc_by: dict[str, dict[str, Any]] = {}
    for row in pa:
        d = event_date(row)
        if d in pa_by:
            raise ValueError(f"Duplicate TSETMC PA event date: {d}")
        pa_by[d] = row
    for row in sc:
        d = event_date(row)
        if d in sc_by:
            raise ValueError(f"Duplicate TSETMC SC event date: {d}")
        sc_by[d] = row

    event_rows: list[dict[str, Any]] = []
    factors: list[tuple[str, float]] = []
    for d in sorted(set(pa_by) | set(sc_by)):
        p = pa_by.get(d)
        s = sc_by.get(d)
        if p:
            before, after = float(p["pClosingNotAdjusted"]), float(p["pClosing"])
            if before <= 0 or after <= 0:
                raise ValueError(f"Non-positive PA reference price at {d}")
            factor, method = after / before, "TSETMC_PA_USED_ONCE"
        elif s:
            old, new = float(s["numberOfShareOld"]), float(s["numberOfShareNew"])
            if old <= 0 or new <= 0:
                raise ValueError(f"Non-positive SC share count at {d}")
            factor, method = old / new, "SC_ONLY_OLD_OVER_NEW_PROVISIONAL"
        else:
            continue
        if not math.isfinite(factor) or factor <= 0:
            raise ValueError(f"Invalid price factor at {d}: {factor}")
        factors.append((d, factor))
        event_rows.append({
            "event_date": d, "has_price_adjust": bool(p), "has_share_change": bool(s),
            "price_factor": factor, "price_factor_method": method,
            "classification": "UNRESOLVED_PENDING_CODAL_DOCUMENT_RECONCILIATION",
            "source_event_ids": "|".join(str(x) for x in (
                (p or {}).get("id"), (s or {}).get("id")) if x not in (None, "")),
        })

    factor_dates = [x[0] for x in factors]
    suffix = [1.0] * (len(factors) + 1)
    for i in range(len(factors) - 1, -1, -1):
        suffix[i] = suffix[i + 1] * factors[i][1]

    sc_seq = sorted(sc, key=lambda x: event_date(x))
    previous_new: float | None = None
    for item in sc_seq:
        old_count = float(item["numberOfShareOld"])
        new_count = float(item["numberOfShareNew"])
        if old_count <= 0 or new_count <= 0:
            raise ValueError(f"Non-positive share count in SC chain at {event_date(item)}")
        if previous_new is not None and abs(old_count - previous_new) > 0.5:
            raise ValueError(
                f"SC share-count chain discontinuity at {event_date(item)}: "
                f"old={old_count} previous_new={previous_new}"
            )
        previous_new = new_count
    anchor = float(sc_seq[0]["numberOfShareOld"]) if sc_seq else None
    latest_shares = float(sc_seq[-1]["numberOfShareNew"]) if sc_seq else None
    sc_dates = [event_date(x) for x in sc_seq]
    sc_new = [float(x["numberOfShareNew"]) for x in sc_seq]

    daily: list[dict[str, Any]] = []
    for row in a0:
        d = str(row["date"])
        factor = suffix[bisect_right(factor_dates, d)]
        shares = anchor
        if anchor is not None:
            shares = anchor
            for sd, new_count in zip(sc_dates, sc_new):
                if sd <= d:
                    shares = new_count
                else:
                    break
        volume_factor = (latest_shares / shares) if latest_shares and shares else 1.0
        daily.append({
            "date": f"{d[:4]}-{d[4:6]}-{d[6:8]}",
            "open_raw": row["open"], "high_raw": row["high"], "low_raw": row["low"],
            "last_raw": row["last"], "close_raw": row["close"], "volume_raw": row["volume"],
            "all_action_factor": factor,
            "open_adjusted": float(row["open"]) * factor,
            "high_adjusted": float(row["high"]) * factor,
            "low_adjusted": float(row["low"]) * factor,
            "last_adjusted": float(row["last"]) * factor,
            "close_adjusted": float(row["close"]) * factor,
            "shares_outstanding_at_date": shares if shares is not None else "",
            "volume_factor_to_latest_share_basis": volume_factor,
            "volume_adjusted": float(row["volume"]) * volume_factor,
            "volume_basis_status": "SC_CHAIN_AVAILABLE" if sc_seq else "RAW_VOLUME_UNADJUSTED_NO_SC",
        })

    out.mkdir(parents=True, exist_ok=True)
    with (out / "provisional_adjusted_ohlcv.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(daily[0]))
        w.writeheader()
        w.writerows(daily)
    with (out / "tsetmc_event_factor_ledger.csv").open("w", newline="", encoding="utf-8-sig") as f:
        fields = list(event_rows[0]) if event_rows else [
            "event_date", "has_price_adjust", "has_share_change", "price_factor",
            "price_factor_method", "classification", "source_event_ids"]
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(event_rows)
    return {
        "rows": len(daily), "first_date": daily[0]["date"], "last_date": daily[-1]["date"],
        "pa_events": len(pa), "sc_events": len(sc), "unique_event_dates": len(event_rows),
        "adjusted_ohlcv": str(out / "provisional_adjusted_ohlcv.csv"),
        "event_ledger": str(out / "tsetmc_event_factor_ledger.csv"),
        "volume_basis_status": "SC_CHAIN_AVAILABLE" if sc_seq else "RAW_VOLUME_UNADJUSTED_NO_SC",
    }


def validate_against_a1(adjusted_csv: Path, a1_rows: list[dict[str, Any]],
                        out: Path) -> dict[str, Any]:
    with adjusted_csv.open(encoding="utf-8-sig", newline="") as f:
        adjusted = {r["date"].replace("-", ""): r for r in csv.DictReader(f)}
    reference = {str(r["date"]): r for r in a1_rows}
    common = sorted(set(adjusted) & set(reference))
    if not common:
        raise ValueError("No common A0/A1 dates for independent price validation")
    fields = ("open", "high", "low", "last", "close")
    counts = {field: 0 for field in fields}
    max_abs = {field: 0.0 for field in fields}
    rows: list[dict[str, Any]] = []
    for d in common:
        result: dict[str, Any] = {"date": f"{d[:4]}-{d[4:6]}-{d[6:8]}"}
        for field in fields:
            predicted = float(adjusted[d][f"{field}_adjusted"])
            actual = float(reference[d][field])
            result[f"{field}_calculated"] = predicted
            result[f"{field}_a1"] = actual
            result[f"{field}_abs_diff"] = abs(predicted - actual)
            result[f"{field}_nearest_integer_match"] = math.floor(predicted + 0.5) == int(actual)
            counts[field] += int(result[f"{field}_nearest_integer_match"])
            max_abs[field] = max(max_abs[field], abs(predicted - actual))
        result["raw_volume_matches_a1"] = int(float(adjusted[d]["volume_raw"])) == int(float(reference[d]["volume"]))
        rows.append(result)
    path = out / "a1_validation_daily.csv"
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return {
        "compared_rows": len(common), "a0_rows": len(adjusted), "a1_rows": len(reference),
        "nearest_integer_matches": counts, "max_absolute_error": max_abs,
        "raw_volume_exact_match_count": sum(bool(r["raw_volume_matches_a1"]) for r in rows),
        "daily_file": str(path),
    }


def run_command(command: list[str], cwd: Path) -> dict[str, Any]:
    try:
        proc = subprocess.run(command, cwd=cwd, text=True, capture_output=True, check=False)
        return {"returncode": proc.returncode, "stdout_tail": proc.stdout[-6000:],
                "stderr_tail": proc.stderr[-6000:]}
    except Exception as exc:
        return {"returncode": 127, "error": f"{type(exc).__name__}: {exc}"}


def codal_letter_summary(codal_root: Path, symbol: str = SYMBOL) -> dict[str, Any]:
    run_root = codal_root / symbol / "runs"
    manifests = sorted(run_root.glob("*/manifest.json")) if run_root.exists() else []
    latest = manifests[-1] if manifests else None
    if latest is None:
        return {"status": "NOT_FOUND", "letters": 0, "manifest": None}
    try:
        data = json.loads(latest.read_text(encoding="utf-8"))
        run_dir = latest.parent
        failed_files = 0
        candidate_files = 0
        no_attachment_links = 0
        file_status_counts: dict[str, int] = {}
        for file_manifest in (run_dir / "letters").rglob("download_manifest.json"):
            try:
                payload = json.loads(file_manifest.read_text(encoding="utf-8"))
                for item in payload.get("files", []):
                    status = str(item.get("status", "UNKNOWN"))
                    file_status_counts[status] = file_status_counts.get(status, 0) + 1
                    if status in {"REJECTED_OR_FAILED", "FAILED", "TRANSFER_ERROR"}:
                        failed_files += 1
                    elif status == "DOWNLOADED_CANDIDATE":
                        candidate_files += 1
                    elif status == "NO_FILE_LINKS_FOUND":
                        no_attachment_links += 1
            except Exception:
                failed_files += 1
        errors_path = run_dir / "errors.jsonl"
        error_records = 0
        if errors_path.is_file():
            error_records = sum(1 for line in errors_path.read_text(encoding="utf-8").splitlines() if line.strip())
        return {"status": data.get("status", "UNKNOWN"),
                "letters": data.get("discovered_unique_letters", 0),
                "downloaded_letters": data.get("letters_downloaded_this_invocation", 0),
                "failed_files": failed_files, "candidate_files": candidate_files,
                "no_attachment_links": no_attachment_links, "error_records": error_records,
                "file_status_counts": file_status_counts,
                "manifest": str(latest), "stopped_reason": data.get("stopped_reason", "")}
    except Exception as exc:
        return {"status": "MANIFEST_UNREADABLE", "error": str(exc), "manifest": str(latest)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--output-root", type=Path, default=ROOT / "artifacts/iran-equity-autonomous")
    ap.add_argument("--symbol", default=SYMBOL)
    ap.add_argument("--ins-code", default=INS_CODE)
    ap.add_argument("--codal-max-search-requests", type=int, default=500)
    ap.add_argument("--codal-delay", type=float, default=1.5)
    ap.add_argument("--download-delay", type=float, default=1.5)
    ap.add_argument("--timeout", type=int, default=45)
    ap.add_argument("--skip-codal", action="store_true")
    ap.add_argument("--skip-tsetmc", action="store_true")
    args = ap.parse_args()
    if not args.ins_code.isdigit() or args.codal_max_search_requests < 1:
        ap.error("ins-code must be numeric and CODAL request budget must be positive")

    run_id = utc_stamp()
    run_dir = args.output_root.resolve() / f"{args.symbol}-{run_id}"
    run_dir.mkdir(parents=True, exist_ok=False)
    report: dict[str, Any] = {
        "schema": "marketsage.autonomous.adjustment_run.v1",
        "symbol": args.symbol, "insCode": args.ins_code, "run_id": run_id,
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "provider_runs": {}, "adjustment": {}, "gaps": [],
        "release_status": "PROVISIONAL_NOT_ACCEPTED_FOR_SCORING",
    }

    # TSETMC and CODAL are deliberately isolated: one provider's failure does
    # not short-circuit the other acquisition or the best-effort adjustment.
    tsetmc_dir = run_dir / "tsetmc"
    if not args.skip_tsetmc:
        command = [sys.executable, str(ACQ / "marketsage_tsetmc_historical_downloader.py"),
                   "--symbol", args.symbol, "--ins-code", args.ins_code,
                   "--out", str(tsetmc_dir), "--timeout", str(args.timeout),
                   "--retries", "3", "--pace", "1.0"]
        result = run_command(command, ROOT)
        report["provider_runs"]["tsetmc"] = result
        manifest_path = tsetmc_dir / "acquisition_manifest.json"
        if manifest_path.exists():
            report["provider_runs"]["tsetmc"]["manifest"] = str(manifest_path)
            tsetmc_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            report["provider_runs"]["tsetmc"]["manifest_status"] = tsetmc_manifest.get("status")
            for source_name in ("daily", "identity"):
                source_status = (tsetmc_manifest.get("sources", {}).get(source_name, {}) or {}).get("status")
                if source_status != "VALIDATED":
                    report["gaps"].append({
                        "source": f"TSETMC_{source_name.upper()}",
                        "gap": "SOURCE_UNAVAILABLE_OR_INVALID",
                        "status": source_status or "MISSING",
                        "detail": (tsetmc_manifest.get("sources", {}).get(source_name, {}) or {}).get("error", ""),
                    })
        else:
            report["gaps"].append({"source": "TSETMC", "gap": "ACQUISITION_MANIFEST_MISSING",
                                   "detail": result.get("stderr_tail", result.get("error", ""))})
    else:
        report["provider_runs"]["tsetmc"] = {"status": "SKIPPED"}

    # Adjust all valid TSETMC history/event data even when A1 or CODAL is absent.
    raw_dir = tsetmc_dir / "raw" / "tsetmc"
    a0_path = raw_dir / "a0_decoded_payload.txt"
    a1_path = raw_dir / "a1_decoded_payload.txt"
    pa_path = raw_dir / "price_adjust_raw.json"
    sc_path = raw_dir / "share_change_raw.json"
    a0_rows: list[dict[str, Any]] = []
    pa_rows: list[dict[str, Any]] = []
    sc_rows: list[dict[str, Any]] = []
    if a0_path.is_file():
        try:
            a0_rows = read_chart(a0_path)
        except Exception as exc:
            report["gaps"].append({"source": "TSETMC_A0", "gap": "A0_PARSE_FAILED", "detail": str(exc)})
    else:
        report["gaps"].append({"source": "TSETMC_A0", "gap": "A0_UNAVAILABLE"})
    if pa_path.is_file():
        try:
            pa_rows = read_json_list(pa_path, "priceAdjust")
        except Exception as exc:
            report["gaps"].append({"source": "TSETMC_PA", "gap": "PA_PARSE_FAILED", "detail": str(exc)})
    else:
        report["gaps"].append({"source": "TSETMC_PA", "gap": "PA_UNAVAILABLE"})
    if sc_path.is_file():
        try:
            sc_rows = read_json_list(sc_path, "instrumentShareChange")
        except Exception as exc:
            report["gaps"].append({"source": "TSETMC_SC", "gap": "SC_PARSE_FAILED", "detail": str(exc)})
    else:
        report["gaps"].append({"source": "TSETMC_SC", "gap": "SC_UNAVAILABLE"})

    if a0_rows:
        try:
            report["adjustment"]["feed_based"] = build_feed_adjustment(
                a0_rows, pa_rows, sc_rows, run_dir / "adjustment"
            )
        except Exception as exc:
            report["gaps"].append({"source": "ADJUSTMENT", "gap": "FEED_ADJUSTMENT_FAILED",
                                   "detail": f"{type(exc).__name__}: {exc}"})

    if a1_path.is_file() and a0_rows:
        try:
            a1_rows = read_chart(a1_path)
            a0_dates, a1_dates = [x["date"] for x in a0_rows], [x["date"] for x in a1_rows]
            report["adjustment"]["a0_a1_date_match"] = a0_dates == a1_dates
            report["adjustment"]["a1_rows"] = len(a1_rows)
            if a0_dates != a1_dates:
                report["gaps"].append({"source": "TSETMC_A1", "gap": "A0_A1_DATE_SET_MISMATCH",
                                       "a0_only": len(set(a0_dates) - set(a1_dates)),
                                       "a1_only": len(set(a1_dates) - set(a0_dates))})
            if "feed_based" in report["adjustment"]:
                report["adjustment"]["a1_validation"] = validate_against_a1(
                    run_dir / "adjustment" / "provisional_adjusted_ohlcv.csv",
                    a1_rows, run_dir / "adjustment"
                )
                a1_validation = report["adjustment"]["a1_validation"]
                price_mismatches = {
                    field: a1_validation["compared_rows"] - matched
                    for field, matched in a1_validation["nearest_integer_matches"].items()
                    if matched < a1_validation["compared_rows"]
                }
                if price_mismatches or a1_validation["raw_volume_exact_match_count"] < a1_validation["compared_rows"]:
                    report["gaps"].append({
                        "source": "TSETMC_A1_VALIDATION",
                        "gap": "PROVISIONAL_SERIES_DIFFERS_FROM_OFFICIAL_A1",
                        "price_mismatch_rows_by_field": price_mismatches,
                        "raw_volume_mismatch_rows": a1_validation["compared_rows"] - a1_validation["raw_volume_exact_match_count"],
                        "detail": "Review event coverage, price factors, and source snapshots; differences are reported, not auto-corrected.",
                    })
        except Exception as exc:
            report["gaps"].append({"source": "TSETMC_A1", "gap": "A1_PARSE_FAILED", "detail": str(exc)})
    elif not a1_path.is_file():
        report["gaps"].append({"source": "TSETMC_A1", "gap": "A1_UNAVAILABLE"})

    try:
        feed_event_dates = sorted({event_date(x) for x in pa_rows} | {event_date(x) for x in sc_rows})
    except Exception as exc:
        feed_event_dates = []
        report["gaps"].append({"source": "TSETMC_EVENTS", "gap": "EVENT_DATE_PARSE_FAILED",
                               "detail": f"{type(exc).__name__}: {exc}"})
    event_count = int(report["adjustment"].get("feed_based", {}).get(
        "unique_event_dates", len(feed_event_dates)
    ))
    codal_root = args.output_root.resolve() / "codal_archive"
    if not args.skip_codal:
        command = [sys.executable, str(ACQ / "download_codal_corporate_actions.py"),
                   "--symbols", args.symbol, "--output-root", str(codal_root),
                   "--run-id", "autonomous-resumable", "--scope", "corporate-actions",
                   "--max-search-requests", str(args.codal_max_search_requests),
                   "--delay", str(args.codal_delay), "--download-delay", str(args.download_delay),
                   "--timeout", str(args.timeout)]
        result = run_command(command, ROOT)
        report["provider_runs"]["codal"] = result
        report["provider_runs"]["codal"].update(codal_letter_summary(codal_root, args.symbol))
    else:
        report["provider_runs"]["codal"] = {"status": "SKIPPED"}

    codal_status = report["provider_runs"].get("codal", {}).get("status", "UNKNOWN")
    codal_result = report["provider_runs"].get("codal", {})
    if codal_status not in {"COMPLETED", "SKIPPED"}:
        report["gaps"].append({
            "source": "CODAL_SEARCH",
            "gap": "SEARCH_INCOMPLETE_OR_PROVIDER_ERROR",
            "status": codal_status,
            "detail": codal_result.get("stopped_reason", codal_result.get("stderr_tail", codal_result.get("error", ""))),
        })
    if codal_result.get("failed_files", 0) or codal_result.get("error_records", 0):
        report["gaps"].append({
            "source": "CODAL_DOCUMENT_DOWNLOAD",
            "gap": "ONE_OR_MORE_DOCUMENT_DOWNLOADS_FAILED",
            "failed_files": codal_result.get("failed_files", 0),
            "error_records": codal_result.get("error_records", 0),
            "file_status_counts": codal_result.get("file_status_counts", {}),
        })
    if codal_result.get("candidate_files", 0):
        report["gaps"].append({
            "source": "CODAL_DOCUMENT_VALIDATION",
            "gap": "DOWNLOADED_CANDIDATE_FILES_NEED_REVIEW",
            "candidate_files": codal_result.get("candidate_files", 0),
        })
    if codal_result.get("no_attachment_links", 0):
        report["gaps"].append({
            "source": "CODAL_ATTACHMENTS",
            "gap": "ATTACHMENT_INDEX_HAS_NO_DETECTED_FILE_LINKS",
            "letters": codal_result.get("no_attachment_links", 0),
            "detail": "No explicit file links were detected; this does not prove that the disclosure has no attachments.",
        })

    report["adjustment"]["feed_event_dates"] = event_count
    report["adjustment"]["codal_discovered_letters"] = codal_result.get("letters", 0)
    if event_count:
        report["gaps"].append({
            "source": "CODAL_EVENT_CLASSIFICATION",
            "gap": "EVENT_TO_DOCUMENT_RECONCILIATION_REQUIRED",
            "event_dates": feed_event_dates,
            "detail": "Raw CODAL letters are downloaded and indexed, but no document is auto-accepted as the legal explanation of an event without identity/date/content reconciliation.",
        })
    if not report["provider_runs"].get("codal", {}).get("letters"):
        report["gaps"].append({"source": "CODAL", "gap": "NO_CODAL_LETTERS_INDEXED",
                               "detail": "Check CODAL connectivity, query coverage, rate limits, and symbol identity."})

    # The reviewed event ledgers enable the richer DPS/rights/TR model. Try it,
    # but never let missing or stale legal inputs suppress the feed-based series.
    strict_inputs = [
        SYMBOL_DIR / "event-ledger.csv",
        SYMBOL_DIR / "theoretical_total_return_event_ledger.csv",
        SYMBOL_DIR / "rights_theoretical_valuation_ledger.csv",
    ]
    if args.symbol != SYMBOL or args.ins_code != INS_CODE:
        report["adjustment"]["strict_builder"] = {"status": "NOT_IMPLEMENTED_FOR_NON_FOOLAD_SYMBOL"}
        report["gaps"].append({
            "source": "DOCUMENT_BACKED_ENGINE",
            "gap": "STRICT_BUILDER_CURRENTLY_FOOLAD_ONLY",
            "detail": "The generic feed-based adjustment can run for another symbol, but the reviewed event/DPS/rights ledger is currently Foolad-specific.",
        })
    elif all(p.is_file() for p in strict_inputs) and a0_path.is_file() and a1_path.is_file() and pa_path.is_file() and sc_path.is_file():
        strict_dir = run_dir / "strict_document_backed"
        command = [sys.executable, str(ROOT / "scripts/research/build_foolad_final_adjustment.py"),
                   "--symbol-dir", str(SYMBOL_DIR), "--output-dir", str(strict_dir),
                   "--raw-a0", str(a0_path), "--adjusted-a1", str(a1_path),
                   "--price-adjust", str(pa_path), "--share-change", str(sc_path),
                   "--event-ledger", str(strict_inputs[0]), "--tr-event-ledger", str(strict_inputs[1]),
                   "--rights-valuation-ledger", str(strict_inputs[2])]
        result = run_command(command, ROOT)
        report["adjustment"]["strict_builder"] = result
        if result["returncode"] != 0:
            report["gaps"].append({"source": "DOCUMENT_BACKED_ENGINE",
                                   "gap": "STRICT_EVENT_LEDGER_OR_SOURCE_RECONCILIATION_FAILED",
                                   "detail": result.get("stderr_tail", result.get("stdout_tail", ""))})
    else:
        report["adjustment"]["strict_builder"] = {"status": "NOT_RUN_MISSING_INPUTS"}
        report["gaps"].append({"source": "DOCUMENT_BACKED_ENGINE", "gap": "REVIEWED_EVENT_LEDGER_INPUTS_MISSING",
                               "missing": [str(p) for p in strict_inputs if not p.is_file()]})

    report["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
    report["result_status"] = "COMPLETED_WITH_GAPS" if report["gaps"] else "COMPLETED"
    report_path = run_dir / "autonomous_adjustment_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = [
        f"# Autonomous adjustment run — {args.symbol}", "",
        f"- Run: {run_id}", f"- Result: {report['result_status']}",
        f"- Release: {report['release_status']}", "",
        "## Acquisitions",
        f"- TSETMC: {report['provider_runs'].get('tsetmc', {}).get('manifest_status', report['provider_runs'].get('tsetmc', {}).get('status', 'UNKNOWN'))}",
        f"- CODAL: {report['provider_runs'].get('codal', {}).get('status', 'UNKNOWN')}; indexed letters: {report['adjustment']['codal_discovered_letters']}",
        "", "## Adjustment",
        f"- Feed events: {event_count}",
        f"- Feed-based output: {report['adjustment'].get('feed_based', {}).get('adjusted_ohlcv', 'NOT_CREATED')}",
        f"- Strict document-backed builder: {report['adjustment'].get('strict_builder', {}).get('returncode', report['adjustment'].get('strict_builder', {}).get('status', 'UNKNOWN'))}",
        "", "## Unresolved gaps",
    ]
    if report["gaps"]:
        for gap in report["gaps"]:
            lines.append(f"- **{gap['source']} / {gap['gap']}** — {gap.get('detail', '')}")
    else:
        lines.append("- None detected by this run.")
    lines += ["", "Raw provider captures, manifests, adjustment outputs, and this report are retained under this run directory."]
    (run_dir / "autonomous_adjustment_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"result_status": report["result_status"], "run_dir": str(run_dir),
                      "report": str(report_path), "adjustment": report["adjustment"],
                      "gaps": report["gaps"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
