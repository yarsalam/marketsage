#!/usr/bin/env python3
"""Safely reconcile the Foolad 2022-08 corporate-action rows in event-ledger.csv.

Run from anywhere:
  python3 update_foolad_event_ledger.py --dry-run
  python3 update_foolad_event_ledger.py --apply

The script makes a timestamped backup, archives the duplicate DPS row, writes an
ID alias mapping, and updates the active ledger. It refuses to apply if the
expected source rows are not found exactly once or if the duplicate event ID
is referenced outside the ledger (manual reconciliation would then be needed).
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path.home() / "projects/marketsage"
BASE = ROOT / "data/market-research/iran-equities/adjustment-evidence"
LEDGER = BASE / "foolad/event-ledger.csv"
REVIEW = BASE / "foolad/validation/acceptance-review"
BACKUPS = REVIEW / "backups"
ARCHIVE = REVIEW / "event-ledger-merged-rows.csv"
ALIASES = REVIEW / "event-ledger-id-aliases.csv"
AUDIT_LOG = REVIEW / "event-ledger-update-202208.json"

DIVIDEND_CANONICAL_ID = "EV-FOOLAD-20220803"
DIVIDEND_DUPLICATE_ID = "EV-FOOLAD-2022-08-D"
CAPITAL_ID = "EV-FOOLAD-2022-08"


def fail(message: str) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(2)


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            fail(f"CSV header missing: {path}")
        fields = list(reader.fieldnames)
        rows = []
        for row in reader:
            rows.append({k: (v if v is not None else "") for k, v in row.items()})
    return fields, rows


def write_csv(path: Path, fields: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def find_one(rows: list[dict[str, str]], event_id: str) -> dict[str, str]:
    matches = [r for r in rows if r.get("event_id") == event_id]
    if len(matches) != 1:
        fail(f"Expected exactly one row for {event_id}; found {len(matches)}")
    return matches[0]


def external_references(event_id: str) -> list[str]:
    """Find references outside the active ledger, excluding generated/runtime trees."""
    if not ROOT.exists():
        return [f"repository root not found: {ROOT}"]
    try:
        result = subprocess.run(
            [
                "rg", "-n", "--hidden",
                "--glob", "!.git/**",
                "--glob", "!node_modules/**",
                "--glob", "!.venv/**",
                "--glob", "!**/__pycache__/**",
                "--glob", "!**/*.pyc",
                event_id,
                str(ROOT),
            ],
            text=True,
            capture_output=True,
            check=False,
        )
    except FileNotFoundError:
        return ["ripgrep (rg) is not installed; run reference check manually before --apply"]

    lines = [line for line in result.stdout.splitlines() if line.strip()]
    # Ignore only the active ledger row itself. Any other reference must be reviewed.
    ledger_resolved = str(LEDGER.resolve())
    return [line for line in lines if not line.startswith(ledger_resolved + ":")]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write the changes after validation")
    mode.add_argument("--dry-run", action="store_true", help="show the proposed changes (default)")
    args = parser.parse_args()

    if not LEDGER.is_file():
        fail(f"Event ledger not found: {LEDGER}")

    fields, rows = read_csv(LEDGER)
    required = {
        "event_id", "task_id", "event_date_jalali", "event_date_gregorian",
        "event_type", "source", "source_reference", "percentage", "status",
        "verification_level", "notes",
    }
    missing = required.difference(fields)
    if missing:
        fail(f"Ledger missing required columns: {sorted(missing)}")

    capital = find_one(rows, CAPITAL_ID)
    dividend_main = find_one(rows, DIVIDEND_CANONICAL_ID)
    dividend_duplicate = find_one(rows, DIVIDEND_DUPLICATE_ID)

    # Guard against accidentally changing a row whose identity/content has drifted.
    if capital.get("event_date_gregorian") != "2022-08-09" or capital.get("event_type") != "capital_increase":
        fail("Capital row no longer matches expected 2022-08-09 capital_increase record")
    if dividend_main.get("event_date_gregorian") != "2022-08-03" or dividend_main.get("event_type") != "dividend":
        fail("Canonical dividend row no longer matches expected 2022-08-03 dividend record")
    if dividend_duplicate.get("event_date_gregorian") != "2022-08-03" or dividend_duplicate.get("event_type") != "dividend":
        fail("Duplicate dividend row no longer matches expected 2022-08-03 dividend record")

    # Source-backed updates. Dates distinguish the actual record/effective dates
    # from the AGM approval date and the later company-registration date.
    new_capital = dict(capital)
    new_capital["event_date_jalali"] = "1401/05/18"  # TSETMC dEven=20220809
    new_capital["percentage"] = "80.89"
    new_capital["source_reference"] = (
        "GetInstrumentShareChange;CODAL capital increase permit DPM-IOP-01A-036; "
        "CODAL registration notice"
    )
    new_capital["status"] = "READY"
    new_capital["verification_level"] = "EXISTENCE_CONFIRMED"
    new_capital["notes"] = (
        "TSETMC dEven=20220809; 293B->530B shares (+237B; 80.89%); "
        "CODAL permit DPM-IOP-01A-036 dated 1401/04/08; EGM approved 1401/05/11; "
        "increase entirely from retained earnings; company registration 1401/07/30; "
        "share factor=293/530=0.55283019. Effective/chart date is kept distinct "
        "from EGM approval and legal registration dates."
    )

    new_dividend = dict(dividend_main)
    new_dividend["event_date_jalali"] = "1401/05/12"  # TSETMC PriceAdjust dEven=20220803
    new_dividend["percentage"] = "15.22"
    new_dividend["source_reference"] = "GetPriceAdjustList;CODAL AGM decisions notification 921904"
    new_dividend["status"] = "READY"
    new_dividend["verification_level"] = "EXISTENCE_CONFIRMED"
    new_dividend["notes"] = (
        "DPS=1700 IRR confirmed by CODAL AGM decisions notification 921904 "
        "(FY ended 1400/12/29; AGM held 1401/05/11); TSETMC PriceAdjust "
        "dEven=20220803: 11170->9470; factor=9470/11170=0.84780662; "
        f"duplicate ledger ID {DIVIDEND_DUPLICATE_ID} archived and merged into this event."
    )

    refs = external_references(DIVIDEND_DUPLICATE_ID)
    if refs:
        print("External references to duplicate event ID were found (or reference scan unavailable):")
        for line in refs[:40]:
            print("  " + line)
        fail(
            "Refusing to remove the duplicate ID until these references are reconciled. "
            "No files were changed."
        )

    archived = dict(dividend_duplicate)
    archive_fields = list(fields) + ["archive_reason", "merged_into_event_id", "archived_at_utc"]
    archived["archive_reason"] = "Duplicate ledger representation of the same 2022-08-03 DPS/PriceAdjust event"
    archived["merged_into_event_id"] = DIVIDEND_CANONICAL_ID
    archived["archived_at_utc"] = datetime.now(timezone.utc).isoformat()

    alias_fields = ["alias_event_id", "canonical_event_id", "reason"]
    alias_row = {
        "alias_event_id": DIVIDEND_DUPLICATE_ID,
        "canonical_event_id": DIVIDEND_CANONICAL_ID,
        "reason": "Duplicate 2022-08-03 dividend event row merged; archived source row retained",
    }

    proposed_rows = []
    for row in rows:
        if row["event_id"] == CAPITAL_ID:
            proposed_rows.append(new_capital)
        elif row["event_id"] == DIVIDEND_CANONICAL_ID:
            proposed_rows.append(new_dividend)
        elif row["event_id"] == DIVIDEND_DUPLICATE_ID:
            continue
        else:
            proposed_rows.append(row)

    print("\n=== PROPOSED EVENT LEDGER UPDATE ===")
    print(f"Capital row: {CAPITAL_ID}")
    print(f"  event_date_jalali: {capital['event_date_jalali']} -> {new_capital['event_date_jalali']}")
    print(f"  percentage: {capital['percentage']} -> {new_capital['percentage']}")
    print(f"  source_reference: {new_capital['source_reference']}")
    print(f"  notes: {new_capital['notes']}")
    print(f"Dividend canonical row: {DIVIDEND_CANONICAL_ID}")
    print(f"  status: {dividend_main['status']} -> {new_dividend['status']}")
    print(f"  source_reference: {new_dividend['source_reference']}")
    print(f"  notes: {new_dividend['notes']}")
    print(f"Duplicate row archived: {DIVIDEND_DUPLICATE_ID}")
    print(f"Active ledger rows: {len(rows)} -> {len(proposed_rows)}")

    if not args.apply:
        print("\nDRY RUN ONLY: no files changed.")
        print("Run with --apply to create backup/archive/alias and update the ledger.")
        return 0

    # Do not overwrite an existing alias with conflicting content.
    if ALIASES.exists():
        alias_existing_fields, alias_existing_rows = read_csv(ALIASES)
        existing = [r for r in alias_existing_rows if r.get("alias_event_id") == DIVIDEND_DUPLICATE_ID]
        if existing and any(r.get("canonical_event_id") != DIVIDEND_CANONICAL_ID for r in existing):
            fail("Alias file already maps this duplicate ID to a different canonical ID")
        alias_out = alias_existing_rows
        alias_out_fields = alias_existing_fields
    else:
        alias_out = []
        alias_out_fields = alias_fields

    if ARCHIVE.exists():
        archive_existing_fields, archive_existing_rows = read_csv(ARCHIVE)
        if not set(archive_fields).issubset(archive_existing_fields):
            fail(f"Existing archive schema differs: {ARCHIVE}")
        if any(r.get("event_id") == DIVIDEND_DUPLICATE_ID for r in archive_existing_rows):
            fail(f"Duplicate event already exists in archive: {ARCHIVE}")
        archive_out = archive_existing_rows + [archived]
        archive_out_fields = archive_existing_fields
    else:
        archive_out = [archived]
        archive_out_fields = archive_fields

    if not any(r.get("alias_event_id") == DIVIDEND_DUPLICATE_ID for r in alias_out):
        alias_out.append(alias_row)

    timestamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    BACKUPS.mkdir(parents=True, exist_ok=True)
    backup_path = BACKUPS / f"event-ledger.csv.{timestamp}.bak"
    shutil.copy2(LEDGER, backup_path)

    # Write auxiliary provenance files first, then replace the active ledger.
    write_csv(ARCHIVE, archive_out_fields, archive_out)
    write_csv(ALIASES, alias_out_fields, alias_out)
    write_csv(LEDGER, fields, proposed_rows)

    audit = {
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        "ledger": str(LEDGER),
        "backup": str(backup_path),
        "archived_duplicate_row": DIVIDEND_DUPLICATE_ID,
        "canonical_dividend_event": DIVIDEND_CANONICAL_ID,
        "capital_event_updated": CAPITAL_ID,
        "changes": {
            "capital_event_date_jalali": {
                "old": capital["event_date_jalali"],
                "new": "1401/05/18",
                "basis": "TSETMC dEven=20220809; Jalali calendar conversion",
            },
            "dividend_event": {
                "dps_irr_per_share": 1700,
                "codal_notification": 921904,
                "price_adjust": {"dEven": 20220803, "pClosingNotAdjusted": 11170, "pClosing": 9470},
                "factor": 9470 / 11170,
            },
            "capital_increase": {
                "old_shares": 293000000000,
                "new_shares": 530000000000,
                "source": "retained earnings",
                "codal_permit": "DPM-IOP-01A-036",
                "approval_jalali": "1401/05/11",
                "registration_jalali": "1401/07/30",
                "factor": 293 / 530,
            },
        },
    }
    AUDIT_LOG.write_text(json.dumps(audit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print("\nAPPLIED SUCCESSFULLY")
    print(f"Backup: {backup_path}")
    print(f"Active ledger: {LEDGER}")
    print(f"Archived duplicate: {ARCHIVE}")
    print(f"ID alias map: {ALIASES}")
    print(f"Audit log: {AUDIT_LOG}")
    print("Verify with: git diff -- data/market-research/iran-equities/adjustment-evidence/foolad/event-ledger.csv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
