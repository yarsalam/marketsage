#!/usr/bin/env python3
"""Coordinate the existing CODAL/TSETMC collectors and adjustment engine. No formulas live here."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

SCHEMA = 1
VOLATILE = {"manifest.json", "run_manifest.json", "summary.json", "download_report.json",
            "status.json", "run.json"}


class PipelineError(RuntimeError):
    pass


class StageExecutionError(PipelineError):
    """An individual external stage failed without invalidating run integrity."""



def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def default_run_id() -> str:
    return datetime.now(ZoneInfo("Asia/Tehran")).strftime("%Y%m%d")


def safe_id(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", value):
        raise PipelineError(f"Unsafe run id or symbol slug: {value!r}")
    return value


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fingerprint(root: Path) -> dict:
    if not root.is_dir():
        raise PipelineError(f"Missing collector output: {root}")
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise PipelineError(f"Symlink found in immutable capture: {path}")
        if not path.is_file():
            continue
        name = path.name.lower()
        if name in VOLATILE or name.endswith((".lock", ".log", ".tmp", ".part")):
            continue
        if "manifest" in name and name.endswith(".json"):
            continue
        if "transport" in name and name.endswith(".json"):
            continue
        rel = path.relative_to(root).as_posix()
        files[rel] = {"sha256": sha256(path), "size": path.stat().st_size}
    if not files:
        raise PipelineError(f"No payload files found under {root}")
    canonical = json.dumps(files, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {"sha256": hashlib.sha256(canonical.encode()).hexdigest(),
            "file_count": len(files), "files": files}


def file_diff(old: dict | None, new: dict) -> dict:
    a = (old or {}).get("files", {})
    b = new.get("files", {})
    return {
        "added": sorted(set(b) - set(a)),
        "removed": sorted(set(a) - set(b)),
        "modified": sorted(k for k in set(a) & set(b) if a[k]["sha256"] != b[k]["sha256"]),
    }


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)


def append_event(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


@contextmanager
def run_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise PipelineError(f"Orchestrator lock exists: {path}. Verify no run is active.") from exc
    try:
        os.write(fd, f"pid={os.getpid()} at={now()}\n".encode())
        os.fsync(fd)
        yield
    finally:
        os.close(fd)
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def _load_symbol_universe(config: dict, config_path: Path) -> list[dict]:
    inline = config.get("symbols")
    source = config.get("symbols_file")
    if inline and source:
        raise PipelineError("Use either symbols or symbols_file, not both")
    if source:
        path = Path(source)
        if not path.is_absolute():
            path = config_path.parent / path
        try:
            with path.open("r", encoding="utf-8-sig", newline="") as stream:
                reader = csv.DictReader(stream)
                required = {"symbol", "slug", "ins_code"}
                if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
                    raise PipelineError(
                        "symbols_file must be CSV with symbol,slug,ins_code columns"
                    )
                symbols = [
                    {key: (row.get(key) or "").strip() for key in required}
                    for row in reader
                    if any((row.get(key) or "").strip() for key in required)
                ]
        except OSError as exc:
            raise PipelineError(f"Cannot read symbols_file {path}: {exc}") from exc
    else:
        symbols = inline or []
    if not isinstance(symbols, list) or not symbols:
        raise PipelineError("Invalid config schema or empty symbol universe")
    return symbols


def read_config(path: Path) -> dict:
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PipelineError(f"Cannot read config: {exc}") from exc
    if cfg.get("schema_version") != SCHEMA:
        raise PipelineError("Invalid config schema")
    cfg["symbols"] = _load_symbol_universe(cfg, path.resolve())
    slugs, ins_codes = set(), set()
    for symbol in cfg["symbols"]:
        if any(not isinstance(symbol.get(k), str) or not symbol[k].strip()
               for k in ("symbol", "slug", "ins_code")):
            raise PipelineError("Each symbol needs non-empty symbol, slug and ins_code strings")
        safe_id(symbol["slug"])
        if symbol["slug"] in slugs:
            raise PipelineError(f"Duplicate symbol slug: {symbol['slug']}")
        if symbol["ins_code"] in ins_codes:
            raise PipelineError(f"Duplicate instrument code: {symbol['ins_code']}")
        slugs.add(symbol["slug"])
        ins_codes.add(symbol["ins_code"])
    for name in ("codal", "tsetmc"):
        if not cfg.get("collectors", {}).get(name, {}).get("argv"):
            raise PipelineError(f"collectors.{name}.argv is required")
    codal_processing = cfg.get("codal_document_processing")
    if codal_processing is not None and not codal_processing.get("argv"):
        raise PipelineError("codal_document_processing.argv is required when configured")
    reviewed_packet = cfg.get("reviewed_codal_packet_to_v7")
    if reviewed_packet is not None and (
        not reviewed_packet.get("packet_path") or not reviewed_packet.get("argv")
    ):
        raise PipelineError(
            "reviewed_codal_packet_to_v7.packet_path and argv are required when configured"
        )
    return cfg


def render(argv: list[str], ctx: dict) -> list[str]:
    try:
        return [str(part).format_map(ctx) for part in argv]
    except KeyError as exc:
        raise PipelineError(f"Unknown command placeholder: {exc.args[0]}") from exc


def execute(argv: list[str], cwd: Path, timeout: int, dry: bool = False) -> dict:
    if dry:
        return {"status": "DRY_RUN", "argv": argv}
    try:
        result = subprocess.run(argv, cwd=cwd, timeout=timeout, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"status": "FAILED", "error": str(exc), "argv": argv}

    def tail(value: str) -> str:
        value = re.sub(r"(?i)(token|password|secret|authorization)(\s*[:=]\s*)[^\s,;]+",
                       r"\1\2[REDACTED]", value or "")
        return value[-1200:]

    return {"status": "SUCCEEDED" if result.returncode == 0 else "FAILED",
            "exit_code": result.returncode, "argv": argv,
            "stdout_tail": tail(result.stdout), "stderr_tail": tail(result.stderr)}


def command_fingerprint(argv: list[str]) -> str:
    canonical = json.dumps(argv, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def run_stage(manifest: dict, name: str, argv: list[str], output: Path, root: Path,
              manifest_path: Path, history: Path, timeout: int, resume_safe: bool,
              resume: bool, dry: bool, fail_run: bool = True) -> None:
    previous = manifest.setdefault("stages", {}).get(name)
    command_hash = command_fingerprint(argv)
    if previous and previous.get("status") == "SUCCEEDED":
        if not output.is_dir():
            raise PipelineError(f"{name} stage says SUCCEEDED but output is missing")
        expected_output = previous.get("output_fingerprint")
        expected_command = previous.get("command_sha256")
        if not expected_output or not expected_command:
            raise PipelineError(
                f"{name} successful stage has no integrity metadata; start a new run id"
            )
        actual_output = fingerprint(output)
        if actual_output["sha256"] != expected_output:
            raise PipelineError(
                f"{name} output changed after successful capture; refusing to reuse it"
            )
        if command_hash != expected_command:
            raise PipelineError(
                f"{name} command changed after successful capture; start a new run id"
            )
        return
    if output.exists() and not resume_safe and not dry:
        raise PipelineError(f"{name} output exists but is incomplete; use a new run id")
    if not dry:
        output.parent.mkdir(parents=True, exist_ok=True)
        manifest["stages"][name] = {"status": "STARTED", "started_at": now(),
                                    "output_dir": str(output)}
        atomic_json(manifest_path, manifest)
        append_event(history, {"at": now(), "run_id": manifest["run_id"],
                               "stage": name, "state": "STARTED"})
    result = execute(argv, root, timeout, dry)
    if dry:
        manifest["stages"][name] = result
        return
    manifest["stages"][name].update(result)
    if result["status"] != "SUCCEEDED":
        atomic_json(manifest_path, manifest)
        append_event(history, {"at": now(), "run_id": manifest["run_id"],
                               "stage": name, "state": result["status"]})
        if fail_run:
            manifest.update({"state": "FAILED", "failed_stage": name, "completed_at": now()})
        atomic_json(manifest_path, manifest)
        raise StageExecutionError(f"{name} collector failed: {result.get('stderr_tail', result.get('error', ''))}")
    if not output.is_dir():
        manifest["stages"][name]["status"] = "FAILED"
        manifest["stages"][name]["error"] = f"successful command did not create {output}"
        atomic_json(manifest_path, manifest)
        append_event(history, {"at": now(), "run_id": manifest["run_id"],
                               "stage": name, "state": "FAILED"})
        if fail_run:
            manifest.update({"state": "FAILED", "failed_stage": name, "completed_at": now()})
            atomic_json(manifest_path, manifest)
        raise StageExecutionError(f"{name} reported success but did not create {output}")
    manifest["stages"][name]["command_sha256"] = command_hash
    manifest["stages"][name]["output_fingerprint"] = fingerprint(output)["sha256"]
    atomic_json(manifest_path, manifest)
    append_event(history, {"at": now(), "run_id": manifest["run_id"],
                           "stage": name, "state": "SUCCEEDED"})


def latest_approval(path: Path) -> dict:
    if not path.is_file():
        return {}
    last = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise PipelineError(f"Invalid review approval line {number}: {exc}") from exc
        if not item.get("reviewer") or not item.get("reviewed_at"):
            raise PipelineError(f"Review approval line {number} needs reviewer and reviewed_at")
        last = item
    return last


def json_records(path: Path, array_path: str, key_field: str) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PipelineError(f"Cannot parse record source {path}: {exc}") from exc
    for part in array_path.split(".") if array_path else []:
        if not isinstance(value, dict) or part not in value:
            raise PipelineError(f"JSON path {array_path!r} missing in {path}")
        value = value[part]
    if not isinstance(value, list):
        raise PipelineError(f"JSON path {array_path!r} is not an array in {path}")
    indexed = {}
    for row in value:
        if not isinstance(row, dict) or row.get(key_field) in (None, ""):
            raise PipelineError(f"Record is missing key {key_field!r} in {path}")
        key = str(row[key_field])
        if key in indexed:
            raise PipelineError(f"Duplicate {key_field}={key!r} in {path}")
        indexed[key] = row
    return indexed


def compare_records(old_path: Path | None, new_path: Path, rule: dict) -> dict:
    old = json_records(old_path, rule.get("array_path", ""), rule["key_field"]) if old_path else {}
    new = json_records(new_path, rule.get("array_path", ""), rule["key_field"])
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    modified = []
    for key in sorted(set(old) & set(new)):
        fields = sorted(set(old[key]) | set(new[key]))
        changed = [field for field in fields if old[key].get(field) != new[key].get(field)]
        if changed:
            modified.append({"key": key, "changed_fields": changed})
    return {"old_records": len(old), "new_records": len(new),
            "added": added, "removed": removed, "modified": modified}


def symbol_recalculation_plan(symbols: list[dict], source_changes: dict,
                               input_changes: dict, identity_changes: dict,
                               codal_changed: bool, pending: bool) -> dict[str, bool]:
    """Determine recalculation independently for each symbol.

    A shared CODAL revision or a pending prior run fans out to the full universe;
    TSETMC, ledger, and identity changes remain scoped to their symbol.
    """
    plan = {}
    for symbol in symbols:
        slug = symbol["slug"]
        source_diff = source_changes.get(f"tsetmc:{slug}", {})
        tsetmc_changed = any(source_diff.get(key) for key in ("added", "removed", "modified"))
        input_changed = any(key.startswith(f"{slug}:") for key in input_changes)
        plan[slug] = bool(
            codal_changed or pending or tsetmc_changed
            or input_changed or slug in identity_changes
        )
    return plan


def previous_run(run_root: Path, current_id: str) -> dict:
    candidates = []
    for path in run_root.glob("*/run_manifest.json"):
        if path.parent.name == current_id:
            continue
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if item.get("source_fingerprints") and item.get("state") != "RUNNING":
            candidates.append(item)
    return max(candidates, key=lambda x: x.get("completed_at", x.get("created_at", ""))) if candidates else {}


def run(config_path: Path, run_id: str | None = None, resume: bool = False,
        dry_run: bool = False) -> dict:
    config_path = config_path.resolve()
    cfg = read_config(config_path)
    run_id = safe_id(run_id or default_run_id())
    root_value = Path(cfg.get("repo_root", "."))
    root = (config_path.parent / root_value).resolve() if not root_value.is_absolute() else root_value
    evidence_value = Path(cfg.get("evidence_root", "data/market-research/iran-equities/adjustment-evidence"))
    evidence = (root / evidence_value).resolve() if not evidence_value.is_absolute() else evidence_value
    run_root_value = Path(cfg.get("run_root", evidence / "_shared/orchestrator/runs"))
    run_root = (root / run_root_value).resolve() if not run_root_value.is_absolute() else run_root_value
    run_dir = run_root / run_id
    manifest_path = run_dir / "run_manifest.json"
    history = run_root / "history.jsonl"

    if manifest_path.exists() and not resume:
        raise PipelineError(f"Run {run_id} already exists; use --resume or choose a new id")
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("state") == "COMPLETED":
            return manifest
    else:
        manifest = {"schema_version": SCHEMA, "run_id": run_id, "created_at": now(), "stages": {}}

    if dry_run:
        lock_context = _no_lock()
    else:
        run_dir.mkdir(parents=True, exist_ok=True)
        lock_context = run_lock(run_root / ".orchestrator.lock")

    with lock_context:
        manifest["state"] = "RUNNING"
        if not dry_run:
            atomic_json(manifest_path, manifest)
            append_event(history, {"at": now(), "run_id": run_id, "state": "RUNNING"})
        timeout = int(cfg.get("timeout_seconds", 7200))
        symbols = cfg["symbols"]
        collectors = cfg["collectors"]
        codal_output = run_dir / "sources" / "codal"
        codal = collectors["codal"]
        symbols_file = (root / codal.get("symbols_file", "")).resolve()
        common = {"repo_root": str(root), "run_id": run_id, "run_dir": str(run_dir),
                  "output_dir": str(codal_output), "symbols_file": str(symbols_file)}
        codal_collection_error = None
        try:
            run_stage(manifest, "codal", render(codal["argv"], common), codal_output, root,
                      manifest_path, history, int(codal.get("timeout_seconds", timeout)),
                      bool(codal.get("resume_safe", True)), resume, dry_run,
                      fail_run=False)
        except StageExecutionError as exc:
            # CODAL is a shared evidence source, but its outage must not prevent
            # independent TSETMC acquisition for every pilot symbol.
            codal_collection_error = str(exc)
            codal_output.mkdir(parents=True, exist_ok=True)

        source_dirs = {"codal": str(codal_output)}
        symbol_states = manifest.setdefault("symbol_states", {})
        for symbol in symbols:
            slug = safe_id(symbol["slug"])
            output = run_dir / "sources" / "tsetmc" / slug
            tsetmc = collectors["tsetmc"]
            ctx = {**common, "output_dir": str(output), "symbol": symbol["symbol"],
                   "slug": slug, "ins_code": symbol["ins_code"],
                   "symbol_dir": str(evidence / slug)}
            try:
                run_stage(manifest, f"tsetmc:{slug}", render(tsetmc["argv"], ctx), output, root,
                          manifest_path, history, int(tsetmc.get("timeout_seconds", timeout)),
                          bool(tsetmc.get("resume_safe", False)), resume, dry_run,
                          fail_run=False)
            except StageExecutionError as exc:
                symbol_states[slug] = {"state": "BLOCKED_TSETMC_COLLECTION", "error": str(exc)}
                if not dry_run:
                    atomic_json(manifest_path, manifest)
                continue
            source_dirs[f"tsetmc:{slug}"] = str(output)
            symbol_states[slug] = {"state": "SOURCES_CAPTURED"}

        if dry_run:
            manifest["symbol_states"] = symbol_states
            manifest["state"] = "DRY_RUN"
            return manifest

        sources = {}
        for key, directory in source_dirs.items():
            try:
                sources[key] = fingerprint(Path(directory))
            except PipelineError as exc:
                if (key != "codal" or codal_collection_error is None
                        or not str(exc).startswith("No payload files found under")):
                    raise
                # Stable sentinel: absence is explicit and cannot be mistaken
                # for a valid empty CODAL snapshot or human-approved evidence.
                unavailable = {"status": "UNAVAILABLE", "files": {}, "file_count": 0}
                canonical = json.dumps(unavailable, ensure_ascii=False, sort_keys=True,
                                       separators=(",", ":"))
                unavailable["sha256"] = hashlib.sha256(canonical.encode()).hexdigest()
                sources[key] = unavailable
        if codal_collection_error:
            sources["codal"]["collection_status"] = "FAILED_OR_INCOMPLETE"
        previous = previous_run(run_root, run_id)
        old_sources = previous.get("source_fingerprints", {})
        source_changes = {key: file_diff(old_sources.get(key), value)
                          for key, value in sources.items()}

        record_changes = {}
        for rule in cfg.get("record_comparison", []):
            for symbol in symbols:
                key = rule["source_key"].format(**symbol)
                if key not in source_dirs:
                    continue
                new_matches = sorted(Path(source_dirs[key]).rglob(rule["glob"]))
                if len(new_matches) != 1:
                    raise PipelineError(f"Expected one {rule['glob']!r} under {source_dirs[key]}, found {len(new_matches)}")
                old_matches = []
                old_dir = previous.get("source_directories", {}).get(key)
                if old_dir and Path(old_dir).is_dir():
                    old_matches = sorted(Path(old_dir).rglob(rule["glob"]))
                if len(old_matches) > 1:
                    raise PipelineError(f"Multiple prior files match {rule['glob']!r} under {old_dir}")
                record_changes[f"{key}:{new_matches[0].name}"] = compare_records(
                    old_matches[0] if old_matches else None, new_matches[0], rule)

        adjustment_inputs = {}
        for symbol in symbols:
            for template in cfg.get("adjustment_input_files", ["{slug}/event-ledger.csv"]):
                rel = template.format(**symbol)
                path = evidence / rel
                adjustment_inputs[f"{symbol['slug']}:{Path(rel).name}"] = sha256(path) if path.is_file() else None
        old_inputs = previous.get("adjustment_input_fingerprints", {})
        input_changes = {key: {"old": old_inputs.get(key), "new": value}
                         for key, value in adjustment_inputs.items() if old_inputs.get(key) != value}

        identity_hashes = {}
        for symbol in symbols:
            slug = symbol["slug"]
            if f"tsetmc:{slug}" not in source_dirs:
                continue
            canonical = evidence / slug / "identity.json"
            captured_dir = Path(source_dirs[f"tsetmc:{slug}"])
            captured = sorted(captured_dir.rglob(cfg.get("identity_glob", "*identity*.json")))
            if not canonical.is_file() or len(captured) != 1:
                symbol_states[slug] = {
                    "state": "BLOCKED_IDENTITY_MISMATCH",
                    "error": f"canonical={canonical.is_file()}, captured_matches={len(captured)}",
                }
                continue
            material = {"canonical": sha256(canonical), "captured": sha256(captured[0])}
            identity_hashes[slug] = hashlib.sha256(
                json.dumps(material, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        old_identities = previous.get("identity_fingerprints", {})
        identity_changes = {slug: {"old": old_identities.get(slug), "new": value}
                            for slug, value in identity_hashes.items()
                            if old_identities.get(slug) != value}

        codal_hash = sources["codal"]["sha256"]
        approval_path = Path(cfg.get("review_approvals_file",
                                    evidence / "_shared/orchestrator/review_approvals.jsonl"))
        approval_path = (root / approval_path).resolve() if not approval_path.is_absolute() else approval_path
        approval = latest_approval(approval_path)
        codal_unapproved = (
            codal_collection_error is not None
            or approval.get("codal_snapshot_sha256") != codal_hash
        )
        approved_ids = approval.get("identity_sha256", {})
        identity_unapproved_slugs = {
            slug for slug, value in identity_hashes.items()
            if approved_ids.get(slug) != value
        }
        for slug in identity_unapproved_slugs:
            symbol_states[slug] = {
                "state": "BLOCKED_IDENTITY_REVIEW_REQUIRED",
                "error": "Instrument identity has no matching owner approval for this exact fingerprint.",
            }

        codal_changed = any(source_changes["codal"].values())
        tsetmc_changed = any(any(source_changes[key].values())
                             for key in source_changes if key.startswith("tsetmc:"))
        input_changed = bool(input_changes)
        identity_changed = bool(identity_changes)
        pending = bool(previous.get("change_plan", {}).get("recalculation_required")
                       and not previous.get("adjustment_completed", False))
        symbol_recalculation_required = symbol_recalculation_plan(
            symbols, source_changes, input_changes, identity_changes, codal_changed, pending
        )
        recalculate = any(symbol_recalculation_required.values())
        # CODAL collection/review gaps are data-quality blockers for affected
        # events, not universe-wide execution blockers. Continue per-symbol
        # reconciliation so each symbol can produce a complete or explicitly
        # partial research result. Instrument identity mismatches remain
        # symbol-scoped hard blockers below.
        blocked = False

        plan = {
            "codal_changed": codal_changed,
            "codal_collection_failed": codal_collection_error is not None,
            "codal_collection_error": codal_collection_error,
            "tsetmc_changed": tsetmc_changed,
            "adjustment_ledger_changed": input_changed, "identity_changed": identity_changed,
            "source_file_changes": source_changes, "daily_record_changes": record_changes,
            "adjustment_input_changes": input_changes, "identity_changes": identity_changes,
            "recalculation_required": recalculate,
            "symbol_recalculation_required": symbol_recalculation_required,
            "previous_recalculation_pending": pending,
            "human_review_required": codal_changed or identity_changed or blocked,
            "review_acknowledged": not blocked,
            "recalculation_blocked_by_review": False,
            "codal_review_pending": codal_unapproved,
            "codal_review_pending_reason": (
                "CODAL acquisition failed or exact snapshot has no matching owner acknowledgement."
                if codal_unapproved else None
            ),
            "identity_review_blocked_symbols": sorted(identity_unapproved_slugs),
            "symbol_states": symbol_states,
        }
        manifest.update({"source_fingerprints": sources, "source_directories": source_dirs,
                         "adjustment_input_fingerprints": adjustment_inputs,
                         "identity_fingerprints": identity_hashes,
                         "symbol_states": symbol_states,
                         "review_approval_file": str(approval_path), "change_plan": plan})

        # Optional, resumable CODAL document-processing stage. Its output is a
        # review artifact only; it is not wired into V7 approvals or factors.
        codal_processing = cfg.get("codal_document_processing")
        if codal_processing:
            processing_output = run_dir / "processed" / "codal"
            processing_ctx = {
                **common,
                "codal_output_dir": str(codal_output),
                "codal_processing_dir": str(processing_output),
                "codal_snapshot_sha256": codal_hash,
            }
            try:
                run_stage(
                    manifest, "codal_document_processing",
                    render(codal_processing["argv"], processing_ctx),
                    processing_output, root, manifest_path, history,
                    int(codal_processing.get("timeout_seconds", timeout)),
                    bool(codal_processing.get("resume_safe", True)),
                    resume, False, fail_run=False,
                )
                plan["codal_document_processing_status"] = "SUCCEEDED"
            except StageExecutionError as exc:
                plan["codal_document_processing_status"] = "FAILED"
                plan["codal_document_processing_error"] = str(exc)
            manifest["change_plan"] = plan
            atomic_json(manifest_path, manifest)

        # Optional human-reviewed CODAL packet -> V7 bundle bridge. This stage
        # runs only when a packet file is explicitly supplied by a reviewer.
        # Its exact byte hash is part of the command fingerprint and is checked
        # again by the adapter, so a changed packet cannot be silently resumed.
        reviewed_packet_cfg = cfg.get("reviewed_codal_packet_to_v7")
        reviewed_packet_status = {}
        reviewed_bundle_paths = {}
        if reviewed_packet_cfg:
            for symbol in symbols:
                slug = safe_id(symbol["slug"])
                packet_ctx = {
                    **common,
                    "evidence_root": str(evidence),
                    "symbol": symbol["symbol"],
                    "slug": slug,
                    "ins_code": symbol["ins_code"],
                }
                packet_value = render([reviewed_packet_cfg["packet_path"]], packet_ctx)[0]
                packet_path = Path(packet_value)
                if not packet_path.is_absolute():
                    packet_path = (root / packet_path).resolve()
                stage_name = f"reviewed_codal_packet_to_v7:{slug}"
                previous_stage = manifest.setdefault("stages", {}).get(stage_name, {})
                if not packet_path.is_file():
                    if previous_stage.get("status") == "SUCCEEDED":
                        raise PipelineError(
                            f"{stage_name} input packet disappeared after successful conversion"
                        )
                    reviewed_packet_status[slug] = "AWAITING_HUMAN_REVIEW"
                    manifest["stages"][stage_name] = {
                        "status": "AWAITING_HUMAN_REVIEW",
                        "input_packet": str(packet_path),
                    }
                    symbol_states[slug] = {
                        "state": "BLOCKED_REVIEWED_CODAL_PACKET_PENDING",
                        "review_packet": str(packet_path),
                    }
                    continue

                packet_digest = sha256(packet_path)
                bundle_output = run_dir / "reviewed-v7" / slug
                bundle_file = bundle_output / "v7-review-bundle.json"
                bridge_ctx = {
                    **packet_ctx,
                    "review_packet_file": str(packet_path),
                    "review_packet_sha256": packet_digest,
                    "reviewed_v7_output_dir": str(bundle_output),
                    "reviewed_v7_bundle_file": str(bundle_file),
                }
                try:
                    run_stage(
                        manifest, stage_name,
                        render(reviewed_packet_cfg["argv"], bridge_ctx),
                        bundle_output, root, manifest_path, history,
                        int(reviewed_packet_cfg.get("timeout_seconds", timeout)),
                        bool(reviewed_packet_cfg.get("resume_safe", True)),
                        resume, False, fail_run=False,
                    )
                    reviewed_packet_status[slug] = "SUCCEEDED"
                    reviewed_bundle_paths[slug] = str(bundle_file)
                except StageExecutionError as exc:
                    reviewed_packet_status[slug] = "FAILED"
                    symbol_states[slug] = {
                        "state": "BLOCKED_REVIEWED_CODAL_PACKET_CONVERSION",
                        "error": str(exc),
                    }
            plan["reviewed_codal_packet_to_v7_status"] = reviewed_packet_status
            manifest["reviewed_v7_bundle_paths"] = reviewed_bundle_paths
            manifest["change_plan"] = plan
            manifest["symbol_states"] = symbol_states
            atomic_json(manifest_path, manifest)

        # Deliberately do not return here for CODAL acquisition/review gaps.
        # The per-symbol reconcile/adjustment stages below decide whether the
        # available evidence is sufficient and record unresolved symbols.

        output_fingerprints = {}
        if recalculate:
            reconcile = cfg.get("reconcile", {})
            adjustment = cfg.get("adjustment", {})
            if not reconcile.get("argv") or not adjustment.get("argv"):
                manifest.update({"state": "BLOCKED_RECONCILIATION_NOT_CONFIGURED",
                                 "blocked_reason": "V7 evidence-gate pipeline and research-artifact publisher are required.",
                                 "completed_at": now()})
                atomic_json(manifest_path, manifest)
                append_event(history, {"at": now(), "run_id": run_id, "state": manifest["state"]})
                return manifest

            for symbol in symbols:
                slug = safe_id(symbol["slug"])
                if not symbol_recalculation_required.get(slug, False):
                    symbol_states[slug] = {"state": "UNCHANGED_NO_RECALCULATION"}
                    continue
                if (f"tsetmc:{slug}" not in source_dirs or slug not in identity_hashes
                        or slug in identity_unapproved_slugs):
                    symbol_states.setdefault(slug, {"state": "BLOCKED_PREREQUISITE"})
                    continue
                if reviewed_packet_cfg and reviewed_packet_status.get(slug) != "SUCCEEDED":
                    symbol_states.setdefault(slug, {
                        "state": "BLOCKED_REVIEWED_CODAL_PACKET_PENDING",
                        "review_packet": str(render(
                            [reviewed_packet_cfg["packet_path"]],
                            {**common, "evidence_root": str(evidence), **symbol},
                        )[0]),
                    })
                    continue
                workspace = run_dir / "adjustment-input" / slug
                output = run_dir / "adjustment-output" / slug
                bundle_file = (
                    Path(reviewed_bundle_paths[slug]) if reviewed_packet_cfg
                    else evidence / slug / "v7-review-bundle.json"
                )
                ctx = {
                    **common, "evidence_root": str(evidence),
                    "symbol": symbol["symbol"], "slug": slug, "ins_code": symbol["ins_code"],
                    "bundle_file": str(bundle_file),
                    "raw_csv": str(evidence / slug / "raw" / f"{symbol['symbol']}_raw.csv"),
                    "workspace_dir": str(workspace), "output_dir": str(output),
                    "manifest_path": str(manifest_path),
                }
                try:
                    run_stage(manifest, f"reconcile:{slug}", render(reconcile["argv"], ctx),
                              workspace, root, manifest_path, history,
                              int(reconcile.get("timeout_seconds", timeout)),
                              bool(reconcile.get("resume_safe", True)), resume, False,
                              fail_run=False)
                except StageExecutionError as exc:
                    symbol_states[slug] = {"state": "BLOCKED_RECONCILIATION", "error": str(exc)}
                    atomic_json(manifest_path, manifest)
                    continue
                try:
                    run_stage(manifest, f"adjustment:{slug}", render(adjustment["argv"], ctx),
                              output, root, manifest_path, history,
                              int(adjustment.get("timeout_seconds", timeout)),
                              bool(adjustment.get("resume_safe", True)), resume, False,
                              fail_run=False)
                except StageExecutionError as exc:
                    symbol_states[slug] = {"state": "BLOCKED_ADJUSTMENT", "error": str(exc)}
                    atomic_json(manifest_path, manifest)
                    continue
                output_fingerprints[slug] = fingerprint(output)
                symbol_states[slug] = {"state": "RESEARCH_OUTPUT_CAPTURED"}
            manifest["adjustment_output_fingerprints"] = output_fingerprints

        blocked_symbol_states = any(
            state.get("state", "").startswith("BLOCKED_")
            for state in symbol_states.values()
        )
        missing_recalculation_outputs = any(
            required and slug not in output_fingerprints
            for slug, required in symbol_recalculation_required.items()
        )
        has_symbol_blockers = blocked_symbol_states or missing_recalculation_outputs
        final_state = "COMPLETED_WITH_SYMBOL_BLOCKERS" if has_symbol_blockers else "COMPLETED"
        manifest.update({"adjustment_completed": bool(recalculate and not has_symbol_blockers),
                         "state": final_state, "symbol_states": symbol_states,
                         "completed_at": now()})
        atomic_json(manifest_path, manifest)
        append_event(history, {"at": now(), "run_id": run_id, "state": final_state,
                               "recalculation_required": recalculate,
                               "symbol_blockers": sorted(
                                   slug for slug, item in symbol_states.items()
                                   if item.get("state") != "RESEARCH_OUTPUT_CAPTURED"
                               ) if has_symbol_blockers else []})
        return manifest


@contextmanager
def _no_lock():
    yield


def status(run_root: Path, run_id: str | None = None) -> dict:
    if run_id:
        path = run_root / safe_id(run_id) / "run_manifest.json"
    else:
        manifests = list(run_root.glob("*/run_manifest.json"))
        if not manifests:
            raise PipelineError(f"No run manifests under {run_root}")
        path = max(manifests, key=lambda item: item.stat().st_mtime)
    if not path.is_file():
        raise PipelineError(f"Run manifest not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    run_parser = sub.add_parser("run")
    run_parser.add_argument("--config", type=Path, required=True)
    run_parser.add_argument("--run-id")
    run_parser.add_argument("--resume", action="store_true")
    run_parser.add_argument("--dry-run", action="store_true")
    status_parser = sub.add_parser("status")
    status_parser.add_argument("--run-root", type=Path, required=True)
    status_parser.add_argument("--run-id")
    args = parser.parse_args(argv)
    try:
        result = (run(args.config, args.run_id, args.resume, args.dry_run)
                  if args.action == "run" else status(args.run_root, args.run_id))
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        state = result.get("state", "")
        return 3 if state.startswith("BLOCKED_") or state == "COMPLETED_WITH_SYMBOL_BLOCKERS" else 0
    except PipelineError as exc:
        print(f"ORCHESTRATOR_ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
