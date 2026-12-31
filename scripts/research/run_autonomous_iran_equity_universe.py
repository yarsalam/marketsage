#!/usr/bin/env python3
"""Run best-effort TSETMC/CODAL adjustment independently for a selected universe.

The runner is deliberately sequential and symbol-isolated. It consumes the
research-only Pilot 60 selection artifact, reuses the single-symbol workflow,
and continues after provider or process failures. It never approves legal
events, factors, accepted series, or production outputs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]
SINGLE_SYMBOL_RUNNER = ROOT / "scripts/research/run_autonomous_iran_equity_adjustment.py"
_SLUG = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


class UniverseRunError(ValueError):
    """The selected symbol artifact is invalid or incomplete."""


def utc_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_selection(path: Path, expected_count: int = 60) -> tuple[list[dict[str, str]], str]:
    """Load and verify the canonical research-only Pilot 60 JSON artifact."""
    try:
        selection_hash = sha256_file(path)
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise UniverseRunError(f"cannot read Pilot 60 selection {path}: {exc}") from exc

    if not isinstance(payload, dict) or payload.get("status") != "PILOT_60_SELECTED_RESEARCH_ONLY":
        raise UniverseRunError("selection must be PILOT_60_SELECTED_RESEARCH_ONLY")
    symbols = payload.get("selected_symbols")
    if not isinstance(symbols, list) or len(symbols) != expected_count:
        found = len(symbols) if isinstance(symbols, list) else "invalid"
        raise UniverseRunError(f"expected exactly {expected_count} selected symbols, found {found}")

    normalized: list[dict[str, str]] = []
    for item in symbols:
        if not isinstance(item, dict):
            raise UniverseRunError("each selected symbol must be a JSON object")
        row = {
            "symbol": str(item.get("symbol") or "").strip(),
            "slug": str(item.get("slug") or "").strip(),
            "ins_code": str(item.get("ins_code") or "").strip(),
            "isin": str(item.get("isin") or "").strip(),
            "company_name": str(item.get("company_name") or "").strip(),
            "cohort": str(item.get("cohort") or "").strip(),
        }
        if any(not row[key] for key in ("symbol", "slug", "ins_code", "isin", "company_name")):
            raise UniverseRunError("each selected symbol requires symbol, slug, ins_code, isin and company_name")
        if (len(row["symbol"]) > 120 or row["symbol"].startswith("-")
                or row["symbol"] in {".", ".."}
                or any(char in row["symbol"] for char in ("/", "\\", "\x00"))
                or any(ord(char) < 32 for char in row["symbol"])):
            raise UniverseRunError(f"unsafe symbol path/argument value: {row['symbol']!r}")
        if not _SLUG.fullmatch(row["slug"]):
            raise UniverseRunError(f"unsafe slug for {row['symbol']}: {row['slug']!r}")
        if not row["ins_code"].isdigit() or not row["isin"].startswith("IRO1"):
            raise UniverseRunError(f"invalid ordinary-share identity for {row['symbol']}")
        normalized.append(row)

    for key in ("symbol", "slug", "ins_code", "isin"):
        values = [row[key] for row in normalized]
        if len(set(values)) != len(normalized):
            raise UniverseRunError(f"duplicate {key} in Pilot 60 selection")
    return normalized, selection_hash


def _parse_child_result(stdout: str) -> dict[str, Any]:
    try:
        value = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise UniverseRunError(f"single-symbol runner returned invalid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise UniverseRunError("single-symbol runner result must be a JSON object")
    return value


def run_universe(
    selection_path: Path,
    output_root: Path,
    *,
    expected_count: int = 60,
    codal_max_search_requests: int = 5,
    codal_delay: float = 1.5,
    download_delay: float = 1.5,
    timeout: int = 45,
    skip_codal: bool = False,
    skip_tsetmc: bool = False,
    run_id: str | None = None,
    command_runner: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    if expected_count < 1:
        raise UniverseRunError("expected symbol count must be positive")
    if codal_max_search_requests < 1:
        raise UniverseRunError("CODAL request budget must be positive")
    if (timeout < 1 or not math.isfinite(codal_delay) or not math.isfinite(download_delay)
            or codal_delay < 0 or download_delay < 0):
        raise UniverseRunError("timeout must be positive and delays must be finite and non-negative")

    started_at_utc = datetime.now(timezone.utc).isoformat()
    symbols, selection_hash = load_selection(selection_path, expected_count)
    run_id = run_id or utc_run_id()
    if not _SLUG.fullmatch(run_id):
        raise UniverseRunError(f"unsafe run id: {run_id!r}")

    output_root = output_root.resolve()
    summary_dir = output_root / "universe-runs" / run_id
    summary_dir.mkdir(parents=True, exist_ok=False)

    results: list[dict[str, Any]] = []
    for index, item in enumerate(symbols, 1):
        command = [
            sys.executable,
            str(SINGLE_SYMBOL_RUNNER),
            "--output-root", str(output_root),
            "--symbol", item["symbol"],
            "--ins-code", item["ins_code"],
            "--codal-max-search-requests", str(codal_max_search_requests),
            "--codal-delay", str(codal_delay),
            "--download-delay", str(download_delay),
            "--timeout", str(timeout),
        ]
        if skip_codal:
            command.append("--skip-codal")
        if skip_tsetmc:
            command.append("--skip-tsetmc")

        try:
            process = command_runner(
                command,
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )
            if process.returncode != 0:
                results.append({
                    "index": index,
                    **item,
                    "status": "FAILED",
                    "returncode": process.returncode,
                    "stderr_tail": (process.stderr or "")[-2000:],
                    "stdout_tail": (process.stdout or "")[-1000:],
                })
                continue

            child = _parse_child_result(process.stdout or "")
            report_path = Path(str(child.get("report", ""))) if child.get("report") else None
            report: dict[str, Any] = {}
            if report_path and report_path.is_file():
                try:
                    report = json.loads(report_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    report = {}
            child_status = str(report.get("result_status") or child.get("result_status") or "UNKNOWN")
            gaps = report.get("gaps", child.get("gaps", []))
            results.append({
                "index": index,
                **item,
                "status": child_status if child_status in {"COMPLETED", "COMPLETED_WITH_GAPS"} else "COMPLETED_WITH_GAPS",
                "returncode": process.returncode,
                "run_dir": child.get("run_dir"),
                "report": str(report_path) if report_path else child.get("report"),
                "gap_count": len(gaps) if isinstance(gaps, list) else None,
            })
        except Exception as exc:
            # One symbol's process or report failure must not suppress the rest.
            results.append({
                "index": index,
                **item,
                "status": "FAILED",
                "returncode": None,
                "error": f"{type(exc).__name__}: {exc}",
            })

    completed = sum(row["status"] == "COMPLETED" for row in results)
    with_gaps = sum(row["status"] == "COMPLETED_WITH_GAPS" for row in results)
    failed = sum(row["status"] == "FAILED" for row in results)
    summary = {
        "schema": "marketsage.autonomous.adjustment_universe_run.v1",
        "run_id": run_id,
        "started_at_utc": started_at_utc,
        "selection_path": str(selection_path.resolve()),
        "selection_sha256": selection_hash,
        "selected_symbol_count": len(symbols),
        "completed_count": completed,
        "completed_with_gaps_count": with_gaps,
        "failed_count": failed,
        "result_status": "COMPLETED" if with_gaps == 0 and failed == 0 else "COMPLETED_WITH_GAPS",
        "release_status": "PROVISIONAL_NOT_ACCEPTED_FOR_SCORING",
        "event_classification": "NOT_PERFORMED_BY_UNIVERSE_RUNNER",
        "adjustment_factor_approval": False,
        "accepted_series_promoted": False,
        "production_approved": False,
        "execution_policy": {
            "mode": "SEQUENTIAL_SYMBOL_ISOLATION",
            "codal_max_search_requests_per_symbol": codal_max_search_requests,
            "skip_codal": skip_codal,
            "skip_tsetmc": skip_tsetmc,
        },
        "symbols": results,
        "limitations": [
            "The canonical selection artifact is research-only and must originate from the validated Pilot 60 selector.",
            "A completed symbol run may still contain unresolved source or legal-event gaps.",
            "The feed-based series is provisional and is not an accepted adjusted series.",
            "CODAL discovery and file hashes do not imply legal event classification.",
            "The strict document-backed full-history builder remains Foolad-specific.",
            "No event factor, accepted series, scoring eligibility, or production approval is inferred.",
        ],
    }
    summary["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
    summary_path = summary_dir / "universe_adjustment_report.json"
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    lines = [
        "# Autonomous Iranian equity universe run",
        "",
        f"- Run: {run_id}",
        f"- Result: {summary['result_status']}",
        f"- Selected symbols: {len(symbols)}",
        f"- Completed: {completed}",
        f"- Completed with gaps: {with_gaps}",
        f"- Failed: {failed}",
        "",
        "## Per-symbol results",
    ]
    lines.extend(
        f"- {row['symbol']} ({row['ins_code']}): {row['status']}"
        for row in results
    )
    lines += [
        "",
        "This report is acquisition/diagnostic evidence only. It does not approve legal events, adjustment factors, accepted series, or production use.",
    ]
    (summary_dir / "universe_adjustment_report.md").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selection-json", type=Path, required=True,
                        help="PILOT_60_SELECTED_RESEARCH_ONLY JSON artifact")
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--expected-count", type=int, default=60)
    parser.add_argument("--codal-max-search-requests", type=int, default=5)
    parser.add_argument("--codal-delay", type=float, default=1.5)
    parser.add_argument("--download-delay", type=float, default=1.5)
    parser.add_argument("--timeout", type=int, default=45)
    parser.add_argument("--skip-codal", action="store_true")
    parser.add_argument("--skip-tsetmc", action="store_true")
    parser.add_argument("--run-id")
    args = parser.parse_args()

    try:
        summary = run_universe(
            args.selection_json,
            args.output_root,
            expected_count=args.expected_count,
            codal_max_search_requests=args.codal_max_search_requests,
            codal_delay=args.codal_delay,
            download_delay=args.download_delay,
            timeout=args.timeout,
            skip_codal=args.skip_codal,
            skip_tsetmc=args.skip_tsetmc,
            run_id=args.run_id,
        )
    except UniverseRunError as exc:
        parser.error(str(exc))
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
