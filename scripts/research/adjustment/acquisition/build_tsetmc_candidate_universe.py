#!/usr/bin/env python3
"""Build a reproducible TSETMC common-share candidate universe from instruments.csv.

This is discovery, not proof that an instrument is currently tradable. No liquidity,
market-cap, corporate-action-complexity or data-quality ranking is inferred here.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import Counter
from pathlib import Path

# TSETMC node-cache instruments.csv is a positional, headerless export.
COL = {"ins_code": 0, "isin": 1, "symbol": 5, "company_name": 10,
       "status": 11, "market_code": 12, "sector_code": 16, "subsector_code": 17}
MIN_COLUMNS = max(COL.values()) + 1


class UniverseError(ValueError):
    pass


def build_universe(source: Path) -> tuple[list[dict[str, str]], dict]:
    raw = source.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    rows: list[dict[str, str]] = []
    seen_ins: set[str] = set()
    seen_isin: set[str] = set()
    rejected = Counter()
    with source.open("r", encoding="utf-8-sig", newline="") as stream:
        for line_no, row in enumerate(csv.reader(stream), 1):
            if not row or not any(cell.strip() for cell in row):
                continue
            if len(row) < MIN_COLUMNS:
                raise UniverseError(f"line {line_no}: expected at least {MIN_COLUMNS} columns")
            values = {key: row[index].strip() for key, index in COL.items()}
            if values["ins_code"] in seen_ins:
                raise UniverseError(f"line {line_no}: duplicate insCode {values['ins_code']}")
            seen_ins.add(values["ins_code"])
            if not values["isin"].startswith("IRO1"):
                rejected["not_ordinary_share_isin"] += 1
                continue
            if row[9].strip() != "1":
                rejected["not_common_share_instrument_type"] += 1
                continue
            if values["status"] != "A":
                rejected["not_active_status_in_snapshot"] += 1
                continue
            if not values["symbol"] or not values["ins_code"].isdigit():
                rejected["missing_symbol_or_invalid_ins_code"] += 1
                continue
            if values["isin"] in seen_isin:
                raise UniverseError(f"line {line_no}: duplicate ISIN {values['isin']}")
            seen_isin.add(values["isin"])
            rows.append({
                "symbol": values["symbol"],
                "slug": f"ins-{values['ins_code']}",
                "ins_code": values["ins_code"],
                "isin": values["isin"],
                "company_name": values["company_name"],
                "market_code": values["market_code"],
                "sector_code": values["sector_code"],
                "subsector_code": values["subsector_code"],
                "candidate_status": "UNVERIFIED_TRADING_CANDIDATE",
            })
    rows.sort(key=lambda item: (item["symbol"], item["ins_code"]))
    summary = {
        "schema_version": 1,
        "status": "CANDIDATE_UNIVERSE_ONLY",
        "source_file": source.name,
        "source_sha256": digest,
        "source_snapshot_as_of": None,
        "selection_rule": {
            "isin_prefix": "IRO1",
            "instrument_type_column_9": "1",
            "status_column_11": "A",
            "limitations": [
                "Snapshot date is not established by the source file.",
                "Status A is not proof of current trading or listing eligibility.",
                "No market-cap or turnover ranking is available in this catalog.",
                "No corporate-action complexity or historical-gap ranking is inferred.",
                "Rights, funds, ETFs and non-IRO1 instruments are excluded by this rule.",
            ],
        },
        "candidate_count": len(rows),
        "rejected_counts": dict(sorted(rejected.items())),
        "market_counts": dict(sorted(Counter(x["market_code"] for x in rows).items())),
        "sector_counts": dict(sorted(Counter(x["sector_code"] for x in rows).items())),
        "pilot_60_selected": False,
    }
    return rows, summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output-csv", type=Path, required=True)
    parser.add_argument("--summary-json", type=Path, required=True)
    args = parser.parse_args()
    rows, summary = build_universe(args.input)
    args.output_csv.parent.mkdir(parents=True, exist_ok=True)
    args.summary_json.parent.mkdir(parents=True, exist_ok=True)
    fields = ["symbol", "slug", "ins_code", "isin", "company_name", "market_code",
              "sector_code", "subsector_code", "candidate_status"]
    with args.output_csv.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\\n")
        writer.writeheader()
        writer.writerows(rows)
    args.summary_json.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\\n",
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
