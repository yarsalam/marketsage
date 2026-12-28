#!/usr/bin/env python3
"""Safely consolidate duplicate Foolad event-ledger rows.

Default mode is a read-only dry run. Apply mode:
- removes the single repeated CSV header row;
- consolidates each PROVISIONAL/READY pair by Gregorian date + event_type;
- keeps the READY row as canonical without upgrading its verification level;
- preserves the PROVISIONAL row in an archive and records an ID alias;
- combines source references and retains legacy notes;
- backs up all files before writing UTF-8 (no BOM), LF-delimited CSV.

Run from adjustment-evidence root:
  python3 ~/Downloads/consolidate_foolad_event_ledger.py --dry-run
  python3 ~/Downloads/consolidate_foolad_event_ledger.py --apply
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict, Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BASE_COLUMNS = [
    "event_id", "task_id", "event_date_jalali", "event_date_gregorian",
    "event_type", "source", "source_reference", "percentage", "status",
    "verification_level", "notes",
]
ARCHIVE_EXTRA = ["archive_reason", "merged_into_event_id", "archived_at_utc"]
ALIAS_COLUMNS = ["alias_event_id", "canonical_event_id", "reason"]
EXPECTED_TOTAL = 51
EXPECTED_HEADER_ROWS = 1
EXPECTED_GROUPS = 30
EXPECTED_DUPLICATE_GROUPS = 21
EXPECTED_SINGLETON_GROUPS = 9


def fail(message: str, code: int = 2) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(code)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_csv(path: Path, required_columns: list[str]) -> tuple[list[str], list[dict[str, str]]]:
    if not path.exists():
        return required_columns[:], []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames or []
        if fields != required_columns:
            fail(
                f"Unexpected CSV columns in {path}.\n"
                f"Expected: {required_columns}\nFound: {fields}"
            )
        rows = list(reader)
    return fields, rows


def write_csv_bytes(columns: list[str], rows: list[dict[str, Any]]) -> bytes:
    import io
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(
        buf, fieldnames=columns, extrasaction="ignore", lineterminator="\n"
    )
    writer.writeheader()
    for row in rows:
        writer.writerow({c: row.get(c, "") for c in columns})
    return buf.getvalue().encode("utf-8")


def merge_semicolon_values(a: str, b: str) -> str:
    values: list[str] = []
    for raw in (a or "", b or ""):
        for item in raw.split(";"):
            item = item.strip()
            if item and item not in values:
                values.append(item)
    return ";".join(values)


def numeric_equal(a: str, b: str) -> bool:
    try:
        return abs(float(a.replace(",", "")) - float(b.replace(",", ""))) < 1e-8
    except Exception:
        return a.strip() == b.strip()


def repo_root_from_cwd() -> Path | None:
    try:
        p = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            check=True, capture_output=True, text=True,
        )
        return Path(p.stdout.strip())
    except Exception:
        return None


def find_external_references(repo_root: Path, alias_ids: list[str], ledger: Path,
                             archive: Path, aliases: Path) -> tuple[list[str], str | None]:
    rg = shutil.which("rg")
    if not rg:
        return [], "ripgrep (rg) is not installed"
    args = [
        rg, "-n", "--hidden", "--no-heading", "--color", "never", "-F",
        "--glob", "!.git/**",
        "--glob", "!**/node_modules/**",
        "--glob", "!**/.venv/**",
        "--glob", "!**/backups/**",
        "--glob", "!**/event-ledger.csv",
        "--glob", "!**/event-ledger-merged-rows.csv",
        "--glob", "!**/event-ledger-id-aliases.csv",
    ]
    for event_id in alias_ids:
        args.extend(["-e", event_id])
    args.append(str(repo_root))
    p = subprocess.run(args, capture_output=True, text=True)
    if p.returncode == 0:
        return p.stdout.splitlines(), None
    if p.returncode == 1:
        return [], None
    return [], (p.stderr.strip() or f"rg exited with code {p.returncode}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write changes; default is dry-run")
    parser.add_argument("--dry-run", action="store_true", help="explicit read-only mode")
    parser.add_argument("--repo-root", type=Path, default=None)
    args = parser.parse_args()

    root = Path.cwd().resolve()
    ledger = root / "foolad/event-ledger.csv"
    review = root / "foolad/validation/acceptance-review"
    archive = review / "event-ledger-merged-rows.csv"
    aliases = review / "event-ledger-id-aliases.csv"
    audit = review / "event-ledger-consolidation-audit.json"

    if not ledger.is_file():
        fail(f"Run this command from adjustment-evidence root; not found: {ledger}")

    raw_ledger = ledger.read_bytes()
    with ledger.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        columns = reader.fieldnames or []
        if columns != BASE_COLUMNS:
            fail(f"Unexpected Event Ledger header: {columns}")
        loaded = list(reader)

    repeated_headers = [r for r in loaded if r.get("event_id") == "event_id"]
    events = [r for r in loaded if r.get("event_id") not in (None, "", "event_id")]

    if len(repeated_headers) != EXPECTED_HEADER_ROWS:
        fail(f"Expected exactly {EXPECTED_HEADER_ROWS} repeated header row; found {len(repeated_headers)}")
    if len(events) != EXPECTED_TOTAL:
        fail(f"Expected {EXPECTED_TOTAL} logical input rows after header removal; found {len(events)}")

    by_key: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for row in events:
        if not row.get("event_id") or not row.get("event_date_gregorian") or not row.get("event_type"):
            fail(f"Incomplete event row: {row}")
        by_key[(row["event_date_gregorian"], row["event_type"])].append(row)

    duplicate_groups = {k: v for k, v in by_key.items() if len(v) > 1}
    singleton_groups = {k: v for k, v in by_key.items() if len(v) == 1}
    if (len(by_key), len(duplicate_groups), len(singleton_groups)) != (
        EXPECTED_GROUPS, EXPECTED_DUPLICATE_GROUPS, EXPECTED_SINGLETON_GROUPS
    ):
        fail(
            "Event grouping changed; refusing automatic consolidation. "
            f"groups={len(by_key)}, duplicate_groups={len(duplicate_groups)}, "
            f"singletons={len(singleton_groups)}"
        )

    canonical_by_key: dict[tuple[str, str], dict[str, str]] = {}
    archived_rows: list[dict[str, str]] = []
    aliases_to_add: list[dict[str, str]] = []
    conflicts: list[str] = []

    for key, records in by_key.items():
        if len(records) == 1:
            canonical_by_key[key] = records[0].copy()
            continue
        if len(records) != 2:
            conflicts.append(f"{key}: expected pair, got {len(records)} rows")
            continue
        ready = [r for r in records if r.get("status", "").upper() == "READY"]
        provisional = [r for r in records if r.get("status", "").upper() == "PROVISIONAL"]
        if len(ready) != 1 or len(provisional) != 1:
            conflicts.append(f"{key}: expected exactly one READY and one PROVISIONAL row")
            continue
        canonical = ready[0].copy()
        legacy = provisional[0].copy()

        for field in ("task_id", "event_date_gregorian", "event_type", "source"):
            if canonical.get(field) and legacy.get(field) and canonical[field] != legacy[field]:
                conflicts.append(f"{key}: conflicting {field}: {canonical[field]!r} vs {legacy[field]!r}")
        for field in ("event_date_jalali", "percentage", "verification_level"):
            a, b = canonical.get(field, "").strip(), legacy.get(field, "").strip()
            if a and b:
                equal = numeric_equal(a, b) if field == "percentage" else (a == b)
                if not equal:
                    conflicts.append(f"{key}: conflicting {field}: {a!r} vs {b!r}")

        canonical["source_reference"] = merge_semicolon_values(
            canonical.get("source_reference", ""), legacy.get("source_reference", "")
        )
        if not canonical.get("event_date_jalali"):
            canonical["event_date_jalali"] = legacy.get("event_date_jalali", "")
        if not canonical.get("percentage"):
            canonical["percentage"] = legacy.get("percentage", "")
        if not canonical.get("verification_level"):
            canonical["verification_level"] = legacy.get("verification_level", "")

        canonical_notes = canonical.get("notes", "").strip()
        legacy_notes = legacy.get("notes", "").strip()
        legacy_marker = f"Legacy evidence [{legacy['event_id']}]:"
        if legacy_notes and legacy_marker not in canonical_notes:
            canonical["notes"] = (canonical_notes + " | " if canonical_notes else "") + legacy_marker + " " + legacy_notes
        # Preserve canonical READY status; do not change verification_level.
        canonical["status"] = ready[0].get("status", "READY")
        canonical_by_key[key] = canonical

        archived = legacy.copy()
        archived.update({
            "archive_reason": "Duplicate date/type representation consolidated; original PROVISIONAL row preserved",
            "merged_into_event_id": canonical["event_id"],
            "archived_at_utc": "PENDING_TIMESTAMP",
        })
        archived_rows.append(archived)
        aliases_to_add.append({
            "alias_event_id": legacy["event_id"],
            "canonical_event_id": canonical["event_id"],
            "reason": "Duplicate date/type row consolidated; original row retained in event-ledger-merged-rows.csv",
        })

    if conflicts:
        fail("Conflicts detected; no files changed:\n  " + "\n  ".join(conflicts))

    if len(canonical_by_key) != EXPECTED_GROUPS or len(archived_rows) != EXPECTED_DUPLICATE_GROUPS:
        fail("Internal consolidation count mismatch; no files changed")

    # Sort by Gregorian event date, then type, while preserving stable group identity.
    final_rows = sorted(
        canonical_by_key.values(),
        key=lambda r: (r.get("event_date_gregorian", ""), r.get("event_type", ""), r.get("event_id", ""))
    )
    if len({r["event_id"] for r in final_rows}) != len(final_rows):
        fail("Duplicate canonical event IDs remain; no files changed")

    archive_columns = BASE_COLUMNS + ARCHIVE_EXTRA
    _, existing_archive = read_csv(archive, archive_columns)
    _, existing_aliases = read_csv(aliases, ALIAS_COLUMNS)

    existing_archive_ids = {r.get("event_id") for r in existing_archive}
    existing_alias_ids = {r.get("alias_event_id"): r.get("canonical_event_id") for r in existing_aliases}
    for row in archived_rows:
        if row["event_id"] in existing_archive_ids:
            fail(f"Legacy ID already exists in archive: {row['event_id']}; no files changed")
        if row["event_id"] in existing_alias_ids and existing_alias_ids[row["event_id"]] != row["merged_into_event_id"]:
            fail(f"Alias conflict for {row['event_id']}; no files changed")

    # Report duplicate Jalali dates assigned to different Gregorian dates; never auto-correct them.
    jalali_to_greg: dict[str, set[str]] = defaultdict(set)
    for r in final_rows:
        j, g = r.get("event_date_jalali", "").strip(), r.get("event_date_gregorian", "").strip()
        if j and g:
            jalali_to_greg[j].add(g)
    jalali_collisions = {j: sorted(gs) for j, gs in jalali_to_greg.items() if len(gs) > 1}

    repo_root = args.repo_root.resolve() if args.repo_root else repo_root_from_cwd()
    external_refs: list[str] = []
    reference_error: str | None = None
    if repo_root:
        external_refs, reference_error = find_external_references(
            repo_root, [r["alias_event_id"] for r in aliases_to_add], ledger, archive, aliases
        )

    print("========== CONSOLIDATION DRY-RUN SUMMARY ==========")
    print(f"Input data rows (excluding repeated header): {len(events)}")
    print(f"Repeated header rows to remove: {len(repeated_headers)}")
    print(f"Unique date/type events after consolidation: {len(final_rows)}")
    print(f"Duplicate READY/PROVISIONAL pairs to merge: {len(archived_rows)}")
    print(f"Singleton events to preserve unchanged: {len(singleton_groups)}")
    print("Canonical selection: existing READY row; no verification-level escalation")
    print("CSV output format: UTF-8 without BOM, LF line endings")

    print("\n========== PAIR MAPPING ==========")
    for a in aliases_to_add:
        print(f"{a['alias_event_id']} -> {a['canonical_event_id']}")

    print("\n========== JALALI DATE WARNINGS ==========")
    if jalali_collisions:
        for j, gs in sorted(jalali_collisions.items()):
            print(f"Jalali {j} is assigned to multiple Gregorian dates: {', '.join(gs)}")
        print("These dates are NOT changed by this script; review them separately.")
    else:
        print("No duplicate Jalali date assignments found.")

    print("\n========== EXTERNAL REFERENCE SCAN ==========")
    if reference_error:
        print("Reference scan unavailable:", reference_error)
    elif external_refs:
        print("References found outside ledger/archive/alias files:")
        for line in external_refs[:100]:
            print(line)
        if len(external_refs) > 100:
            print(f"... plus {len(external_refs) - 100} more")
    else:
        print("No external references found for the 21 legacy IDs.")

    if not args.apply:
        print("\nDRY RUN ONLY: no files changed.")
        print("Inspect the external-reference and Jalali-date warnings before --apply.")
        return 0

    if reference_error:
        fail("External-reference scan is unavailable; refusing --apply")
    if external_refs:
        fail("External references exist for legacy IDs; reconcile them before --apply")

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    timestamp_iso = datetime.now(timezone.utc).isoformat()
    for row in archived_rows:
        row["archived_at_utc"] = timestamp_iso

    new_archive = existing_archive + archived_rows
    alias_map = dict(existing_alias_ids)
    for a in aliases_to_add:
        alias_map[a["alias_event_id"]] = a["canonical_event_id"]
    new_aliases = [
        {"alias_event_id": old, "canonical_event_id": new,
         "reason": next((x["reason"] for x in existing_aliases if x.get("alias_event_id") == old), "")}
        for old, new in sorted(alias_map.items())
    ]
    # Keep existing reasons verbatim; populate reasons for newly created aliases.
    reason_by_id = {r.get("alias_event_id"): r.get("reason", "") for r in existing_aliases}
    reason_by_id.update({a["alias_event_id"]: a["reason"] for a in aliases_to_add})
    for a in new_aliases:
        a["reason"] = reason_by_id.get(a["alias_event_id"], a.get("reason", ""))

    audit_data = {
        "created_at_utc": timestamp_iso,
        "operation": "consolidate_foolad_event_ledger",
        "input_event_rows_excluding_repeated_header": len(events),
        "repeated_header_rows_removed": len(repeated_headers),
        "duplicate_pairs_consolidated": len(archived_rows),
        "singleton_events_preserved": len(singleton_groups),
        "active_event_rows_after": len(final_rows),
        "canonical_policy": "Keep READY row; preserve PROVISIONAL row in archive; do not escalate verification_level",
        "aliases_added": aliases_to_add,
        "jalali_date_collisions_not_modified": jalali_collisions,
        "external_reference_scan": "passed_no_hits",
        "backup_directory": str((review / "backups").resolve()),
    }

    review.mkdir(parents=True, exist_ok=True)
    backup_dir = review / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    files_to_write = {
        ledger: write_csv_bytes(BASE_COLUMNS, final_rows),
        archive: write_csv_bytes(archive_columns, new_archive),
        aliases: write_csv_bytes(ALIAS_COLUMNS, new_aliases),
        audit: json.dumps(audit_data, ensure_ascii=False, indent=2).encode("utf-8") + b"\n",
    }

    backups: dict[str, str] = {}
    for path in (ledger, archive, aliases):
        if path.exists():
            backup_path = backup_dir / f"{path.name}.{timestamp}.bak"
            shutil.copy2(path, backup_path)
            backups[str(path)] = str(backup_path)
    audit_data["backups"] = backups
    files_to_write[audit] = json.dumps(audit_data, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"

    temp_files: list[tuple[Path, Path]] = []
    try:
        for target, data in files_to_write.items():
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile("wb", delete=False, dir=target.parent,
                                             prefix=f".{target.name}.", suffix=".tmp") as tmp:
                tmp.write(data)
                temp_files.append((Path(tmp.name), target))
        for tmp, target in temp_files:
            tmp.replace(target)
    except Exception:
        for tmp, _ in temp_files:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
        fail("Write failed. Backups were created where possible; inspect files before retrying.")

    print("\nAPPLIED SUCCESSFULLY")
    print(f"Active ledger rows: {len(events)} -> {len(final_rows)}")
    print(f"Archived legacy rows added: {len(archived_rows)}")
    print(f"Alias mappings total: {len(new_aliases)}")
    print(f"Audit: {audit}")
    print("Backups:")
    for original, backup_path in backups.items():
        print(f"  {original} -> {backup_path}")
    if jalali_collisions:
        print("WARNING: Jalali date collisions remain and require separate validation.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
