from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.research import adjustment_orchestrator as orchestrator
from scripts.research.adjustment_orchestrator import (
    PipelineError, StageExecutionError, compare_records, file_diff, fingerprint, previous_run,
    run_stage, symbol_recalculation_plan,
)


def test_fingerprint_ignores_manifests_but_detects_payload_revision(tmp_path):
    root = tmp_path / "capture"
    root.mkdir()
    raw = root / "foolad_daily_raw.json"
    raw.write_text(json.dumps({"closingPriceDaily": [{"dEven": 20261125, "pClosing": 5420}]}))
    (root / "manifest.json").write_text('{"created_at":"first"}')
    first = fingerprint(root)
    (root / "manifest.json").write_text('{"created_at":"second"}')
    assert fingerprint(root)["sha256"] == first["sha256"]
    raw.write_text(json.dumps({"closingPriceDaily": [{"dEven": 20261125, "pClosing": 5430}]}))
    assert fingerprint(root)["sha256"] != first["sha256"]


def test_file_diff_reports_added_removed_and_modified():
    old = {"files": {"a": {"sha256": "1"}, "b": {"sha256": "2"}}}
    new = {"files": {"b": {"sha256": "3"}, "c": {"sha256": "4"}}}
    assert file_diff(old, new) == {
        "added": ["c"], "removed": ["a"], "modified": ["b"]
    }


def test_compare_records_finds_new_trading_day_and_corrected_old_day(tmp_path):
    old = tmp_path / "old.json"
    new = tmp_path / "new.json"
    old.write_text(json.dumps({"closingPriceDaily": [
        {"dEven": 20261125, "pClosing": 5420, "qTotTran5J": 100}
    ]}))
    new.write_text(json.dumps({"closingPriceDaily": [
        {"dEven": 20261125, "pClosing": 5430, "qTotTran5J": 101},
        {"dEven": 20261126, "pClosing": 5500, "qTotTran5J": 200}
    ]}))
    result = compare_records(old, new, {
        "array_path": "closingPriceDaily", "key_field": "dEven"
    })
    assert result["added"] == ["20261126"]
    assert result["removed"] == []
    assert result["modified"] == [
        {"key": "20261125", "changed_fields": ["pClosing", "qTotTran5J"]}
    ]


def test_duplicate_record_keys_fail_closed(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"rows": [{"dEven": 1}, {"dEven": 1}]}))
    with pytest.raises(PipelineError, match="Duplicate"):
        compare_records(None, path, {"array_path": "rows", "key_field": "dEven"})


def test_fingerprint_rejects_symlinks_and_empty_capture(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(PipelineError):
        fingerprint(empty)
    outside = tmp_path / "outside.json"
    outside.write_text("{}")
    capture = tmp_path / "capture"
    capture.mkdir()
    (capture / "linked.json").symlink_to(outside)
    with pytest.raises(PipelineError, match="Symlink"):
        fingerprint(capture)


def test_previous_run_keeps_blocked_recalculation_pending(tmp_path):
    runs = tmp_path / "runs"
    prior = runs / "20261125"
    current = runs / "20261126"
    prior.mkdir(parents=True)
    current.mkdir()
    (prior / "run_manifest.json").write_text(json.dumps({
        "run_id": "20261125",
        "state": "BLOCKED_RECONCILIATION_NOT_CONFIGURED",
        "completed_at": "2026-11-25T18:00:00+03:30",
        "source_fingerprints": {"tsetmc:foolad": {"sha256": "abc"}},
        "change_plan": {"recalculation_required": True},
        "adjustment_completed": False
    }))
    assert previous_run(runs, "20261126")["run_id"] == "20261125"



def _run_stage_once(tmp_path, monkeypatch, *, argv=None, create_output=True):
    root = tmp_path / "repo"
    root.mkdir()
    output = root / "capture"
    manifest_path = tmp_path / "run_manifest.json"
    history = tmp_path / "history.jsonl"
    manifest = {"run_id": "test-run", "stages": {}}
    command = argv or ["collector", "--symbol", "فولاد"]

    def fake_execute(_argv, _cwd, _timeout, _dry=False):
        if create_output:
            output.mkdir(parents=True, exist_ok=True)
            (output / "payload.json").write_text('{"rows":[1]}', encoding="utf-8")
        return {"status": "SUCCEEDED", "exit_code": 0, "argv": _argv}

    monkeypatch.setattr(orchestrator, "execute", fake_execute)
    run_stage(manifest, "capture", command, output, root, manifest_path, history,
              60, True, False, False)
    return manifest, command, output, root, manifest_path, history


def test_successful_stage_records_command_and_output_fingerprints(tmp_path, monkeypatch):
    manifest, command, output, root, manifest_path, history = _run_stage_once(
        tmp_path, monkeypatch
    )
    stage = manifest["stages"]["capture"]
    assert stage["status"] == "SUCCEEDED"
    assert stage["command_sha256"] == orchestrator.command_fingerprint(command)
    assert stage["output_fingerprint"] == fingerprint(output)["sha256"]


def test_resume_rejects_output_mutated_after_success(tmp_path, monkeypatch):
    manifest, command, output, root, manifest_path, history = _run_stage_once(
        tmp_path, monkeypatch
    )
    (output / "payload.json").write_text('{"rows":[2]}', encoding="utf-8")
    with pytest.raises(PipelineError, match="output changed"):
        run_stage(manifest, "capture", command, output, root, manifest_path, history,
                  60, True, True, False)


def test_resume_rejects_changed_collector_command(tmp_path, monkeypatch):
    manifest, command, output, root, manifest_path, history = _run_stage_once(
        tmp_path, monkeypatch
    )
    changed = [*command, "--new-option"]
    with pytest.raises(PipelineError, match="command changed"):
        run_stage(manifest, "capture", changed, output, root, manifest_path, history,
                  60, True, True, False)


def test_isolated_symbol_stage_failure_does_not_fail_universe_run(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    output = root / "failed-symbol"
    manifest_path = tmp_path / "run_manifest.json"
    history = tmp_path / "history.jsonl"
    manifest = {"run_id": "test-run", "state": "RUNNING", "stages": {}}
    monkeypatch.setattr(
        orchestrator, "execute",
        lambda *_args, **_kwargs: {"status": "FAILED", "exit_code": 2,
                                   "stderr_tail": "symbol-specific source unavailable"},
    )
    with pytest.raises(StageExecutionError, match="collector failed"):
        run_stage(manifest, "tsetmc:bad-symbol", ["collector"], output, root,
                  manifest_path, history, 60, False, False, False, fail_run=False)
    assert manifest["stages"]["tsetmc:bad-symbol"]["status"] == "FAILED"
    assert manifest["state"] == "RUNNING"
    persisted = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert persisted["state"] == "RUNNING"


def test_resume_integrity_violation_is_not_an_isolated_stage_failure(tmp_path, monkeypatch):
    manifest, command, output, root, manifest_path, history = _run_stage_once(
        tmp_path, monkeypatch
    )
    (output / "payload.json").write_text('{"rows":[tampered]}', encoding="utf-8")
    with pytest.raises(PipelineError, match="output changed") as exc:
        run_stage(manifest, "capture", command, output, root, manifest_path, history,
                  60, True, True, False, fail_run=False)
    assert not isinstance(exc.value, StageExecutionError)


def test_success_exit_without_output_is_recorded_as_failed(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    output = root / "missing-capture"
    manifest_path = tmp_path / "run_manifest.json"
    history = tmp_path / "history.jsonl"
    manifest = {"run_id": "test-run", "stages": {}}
    monkeypatch.setattr(
        orchestrator, "execute",
        lambda *_args, **_kwargs: {"status": "SUCCEEDED", "exit_code": 0},
    )
    with pytest.raises(PipelineError, match="did not create"):
        run_stage(manifest, "capture", ["collector"], output, root, manifest_path,
                  history, 60, True, False, False)
    assert manifest["stages"]["capture"]["status"] == "FAILED"



def _minimal_config():
    return {
        "schema_version": 1,
        "collectors": {
            "codal": {"argv": ["codal"]},
            "tsetmc": {"argv": ["tsetmc"]},
        },
    }


def test_recalculation_plan_scopes_symbol_changes_and_broadcasts_shared_changes():
    symbols = [
        {"symbol": "الف", "slug": "alpha", "ins_code": "1"},
        {"symbol": "ب", "slug": "beta", "ins_code": "2"},
        {"symbol": "ج", "slug": "gamma", "ins_code": "3"},
    ]
    plan = symbol_recalculation_plan(
        symbols,
        {
            "tsetmc:alpha": {"added": ["20261228"], "removed": [], "modified": []},
            "tsetmc:beta": {"added": [], "removed": [], "modified": []},
        },
        {"beta:event-ledger.csv": {"old": None, "new": "abc"}},
        {"gamma": {"old": None, "new": "def"}},
        codal_changed=False,
        pending=False,
    )
    assert plan == {"alpha": True, "beta": True, "gamma": True}
    unchanged = symbol_recalculation_plan(
        symbols,
        {"tsetmc:alpha": {"added": ["1"], "removed": [], "modified": []}},
        {}, {}, codal_changed=False, pending=False,
    )
    assert unchanged == {"alpha": True, "beta": False, "gamma": False}
    shared = symbol_recalculation_plan(
        symbols, {}, {}, {}, codal_changed=True, pending=False
    )
    assert shared == {"alpha": True, "beta": True, "gamma": True}


def test_config_loads_multi_symbol_csv_universe(tmp_path):
    config_path = tmp_path / "orchestrator.json"
    symbols_path = tmp_path / "universe.csv"
    symbols_path.write_text(
        "symbol,slug,ins_code\nفولاد,foolad,46348559193224090\nوغدیر,vaghdir,12345678901234567\n",
        encoding="utf-8",
    )
    config = _minimal_config()
    config["symbols_file"] = "universe.csv"
    config_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    loaded = orchestrator.read_config(config_path)
    assert [(x["symbol"], x["slug"], x["ins_code"]) for x in loaded["symbols"]] == [
        ("فولاد", "foolad", "46348559193224090"),
        ("وغدیر", "vaghdir", "12345678901234567"),
    ]


def test_config_rejects_duplicate_ins_codes_in_universe(tmp_path):
    config_path = tmp_path / "orchestrator.json"
    symbols_path = tmp_path / "universe.csv"
    symbols_path.write_text(
        "symbol,slug,ins_code\nفولاد,foolad,11111111111111111\nوغدیر,vaghdir,11111111111111111\n",
        encoding="utf-8",
    )
    config = _minimal_config()
    config["symbols_file"] = "universe.csv"
    config_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(PipelineError, match="Duplicate instrument code"):
        orchestrator.read_config(config_path)


def test_config_rejects_inline_and_file_universes_together(tmp_path):
    config_path = tmp_path / "orchestrator.json"
    config = _minimal_config()
    config["symbols"] = [{"symbol": "فولاد", "slug": "foolad", "ins_code": "46348559193224090"}]
    config["symbols_file"] = "universe.csv"
    config_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(PipelineError, match="either symbols or symbols_file"):
        orchestrator.read_config(config_path)



def test_codal_failure_does_not_prevent_tsetmc_acquisition(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    evidence = root / "evidence"
    canonical = evidence / "foolad" / "identity.json"
    canonical.parent.mkdir(parents=True)
    canonical.write_text('{"insCode":"123"}', encoding="utf-8")
    config_path = root / "orchestrator.json"
    config_path.write_text(json.dumps({
        "schema_version": 1,
        "repo_root": ".",
        "evidence_root": "evidence",
        "run_root": "runs",
        "symbols": [{"symbol": "فولاد", "slug": "foolad", "ins_code": "123"}],
        "collectors": {
            "codal": {"argv": ["codal"], "resume_safe": True},
            "tsetmc": {"argv": ["tsetmc"], "resume_safe": True},
        },
        "identity_glob": "*identity*.json",
    }, ensure_ascii=False), encoding="utf-8")

    calls = []

    def fake_run_stage(manifest, name, argv, output, *_args, **_kwargs):
        calls.append(name)
        if name == "codal":
            raise StageExecutionError("CODAL network unavailable")
        output.mkdir(parents=True, exist_ok=True)
        (output / "identity.json").write_text('{"insCode":"123"}', encoding="utf-8")
        manifest.setdefault("stages", {})[name] = {"status": "SUCCEEDED"}

    monkeypatch.setattr(orchestrator, "run_stage", fake_run_stage)
    result = orchestrator.run(config_path, run_id="codal-outage-test")

    assert calls == ["codal", "tsetmc:foolad"]
    # CODAL failure is retained as a gap but must not stop universe
    # processing before the per-symbol reconciliation stage is reached.
    assert result["state"] == "BLOCKED_RECONCILIATION_NOT_CONFIGURED"
    assert result["change_plan"]["codal_collection_failed"] is True
    assert result["change_plan"]["codal_review_pending"] is True
    assert result["change_plan"]["recalculation_blocked_by_review"] is False
    assert "tsetmc:foolad" in result["source_directories"]
    assert result["stages"]["tsetmc:foolad"]["status"] == "SUCCEEDED"


def test_optional_codal_document_processing_stage_is_resumable_and_review_only(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    evidence = root / "evidence"
    canonical = evidence / "foolad" / "identity.json"
    canonical.parent.mkdir(parents=True)
    canonical.write_text('{"insCode":"123"}', encoding="utf-8")
    config_path = root / "orchestrator.json"
    config_path.write_text(json.dumps({
        "schema_version": 1,
        "repo_root": ".",
        "evidence_root": "evidence",
        "run_root": "runs",
        "symbols": [{"symbol": "فولاد", "slug": "foolad", "ins_code": "123"}],
        "collectors": {
            "codal": {"argv": ["codal"], "resume_safe": True},
            "tsetmc": {"argv": ["tsetmc"], "resume_safe": True},
        },
        "codal_document_processing": {
            "resume_safe": True,
            "argv": [
                "python3", "process_codal_collector_run.py",
                "--collector-root", "{codal_output_dir}",
                "--run-id", "{run_id}",
                "--collector-sha256", "{codal_snapshot_sha256}",
                "--output-dir", "{codal_processing_dir}",
            ],
        },
        "identity_glob": "*identity*.json",
    }, ensure_ascii=False), encoding="utf-8")

    calls = []

    def fake_run_stage(manifest, name, argv, output, *_args, **_kwargs):
        calls.append((name, argv))
        output.mkdir(parents=True, exist_ok=True)
        if name == "tsetmc:foolad":
            (output / "identity.json").write_text('{"insCode":"123"}', encoding="utf-8")
        else:
            (output / "artifact.json").write_text('{"review_only":true}', encoding="utf-8")
        manifest.setdefault("stages", {})[name] = {"status": "SUCCEEDED", "argv": argv}

    monkeypatch.setattr(orchestrator, "run_stage", fake_run_stage)
    result = orchestrator.run(config_path, run_id="codal-processing-test")

    names = [name for name, _argv in calls]
    assert names == ["codal", "tsetmc:foolad", "codal_document_processing"]
    processing_argv = dict((name, argv) for name, argv in calls)["codal_document_processing"]
    assert "--collector-sha256" in processing_argv
    assert result["change_plan"]["codal_document_processing_status"] == "SUCCEEDED"
    assert result["stages"]["codal_document_processing"]["status"] == "SUCCEEDED"
    assert result["stages"]["codal_document_processing"]["argv"] == processing_argv



def test_reviewed_codal_packet_bridge_runs_before_reconcile_and_binds_exact_packet_hash(tmp_path, monkeypatch):
    import hashlib

    root = tmp_path / "repo"
    root.mkdir()
    evidence = root / "evidence"
    canonical_identity = evidence / "foolad" / "identity.json"
    canonical_identity.parent.mkdir(parents=True)
    identity_bytes = b'{"insCode":"123"}'
    canonical_identity.write_bytes(identity_bytes)

    packet_path = evidence / "foolad" / "codal-review-packet-with-claims.json"
    packet_path.parent.mkdir(parents=True, exist_ok=True)
    packet_bytes = b'{"schema":"review-packet-fixture"}'
    packet_path.write_bytes(packet_bytes)
    packet_digest = hashlib.sha256(packet_bytes).hexdigest()

    identity_file_sha = hashlib.sha256(identity_bytes).hexdigest()
    identity_material = {
        "canonical": identity_file_sha,
        "captured": identity_file_sha,
    }
    identity_fingerprint = hashlib.sha256(
        json.dumps(identity_material, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    approval_path = evidence / "review-approvals.jsonl"
    approval_path.write_text(json.dumps({
        "reviewer": "owner",
        "reviewed_at": "2026-12-30T12:00:00+03:30",
        "identity_sha256": {"foolad": identity_fingerprint},
    }) + "\n", encoding="utf-8")

    config_path = root / "orchestrator.json"
    config_path.write_text(json.dumps({
        "schema_version": 1,
        "repo_root": ".",
        "evidence_root": "evidence",
        "run_root": "runs",
        "review_approvals_file": "evidence/review-approvals.jsonl",
        "symbols": [{"symbol": "فولاد", "slug": "foolad", "ins_code": "123"}],
        "collectors": {
            "codal": {"argv": ["codal"], "resume_safe": True},
            "tsetmc": {"argv": ["tsetmc"], "resume_safe": True},
        },
        "reviewed_codal_packet_to_v7": {
            "packet_path": "{evidence_root}/{slug}/codal-review-packet-with-claims.json",
            "resume_safe": True,
            "argv": [
                "python3", "build_v7_bundle_from_reviewed_codal_packet.py",
                "--review-packet", "{review_packet_file}",
                "--symbol", "{symbol}",
                "--ins-code", "{ins_code}",
                "--output", "{reviewed_v7_bundle_file}",
                "--expected-packet-sha256", "{review_packet_sha256}",
            ],
        },
        "reconcile": {
            "resume_safe": True,
            "argv": ["reconcile", "--bundle", "{bundle_file}"],
        },
        "adjustment": {
            "resume_safe": True,
            "argv": ["publish", "--input-dir", "{workspace_dir}", "--output-dir", "{output_dir}"],
        },
        "adjustment_input_files": [],
        "identity_glob": "*identity*.json",
    }, ensure_ascii=False), encoding="utf-8")

    calls = []

    def fake_run_stage(manifest, name, argv, output, *_args, **_kwargs):
        calls.append((name, list(argv)))
        output.mkdir(parents=True, exist_ok=True)
        if name == "codal":
            (output / "collector-payload.json").write_text('{"letters":[]}', encoding="utf-8")
        elif name == "tsetmc:foolad":
            (output / "identity.json").write_bytes(identity_bytes)
        elif name == "reviewed_codal_packet_to_v7:foolad":
            assert packet_digest in argv
            target = Path(argv[argv.index("--output") + 1])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('{"schema_version":1}', encoding="utf-8")
        elif name.startswith("reconcile:"):
            assert str(root / "runs" / "reviewed-bridge-test" / "reviewed-v7" / "foolad" / "v7-review-bundle.json") == argv[argv.index("--bundle") + 1]
            (output / "reconcile.json").write_text('{"ok":true}', encoding="utf-8")
        elif name.startswith("adjustment:"):
            (output / "published.json").write_text('{"ok":true}', encoding="utf-8")
        manifest.setdefault("stages", {})[name] = {
            "status": "SUCCEEDED",
            "argv": argv,
            "command_sha256": orchestrator.command_fingerprint(argv),
            "output_fingerprint": fingerprint(output)["sha256"],
        }

    monkeypatch.setattr(orchestrator, "run_stage", fake_run_stage)
    result = orchestrator.run(config_path, run_id="reviewed-bridge-test")

    names = [name for name, _argv in calls]
    assert names == [
        "codal",
        "tsetmc:foolad",
        "reviewed_codal_packet_to_v7:foolad",
        "reconcile:foolad",
        "adjustment:foolad",
    ]
    reconcile_argv = dict(calls)["reconcile:foolad"]
    assert reconcile_argv[reconcile_argv.index("--bundle") + 1].endswith(
        "reviewed-v7/foolad/v7-review-bundle.json"
    )
    assert result["reviewed_v7_bundle_paths"]["foolad"].endswith(
        "reviewed-v7/foolad/v7-review-bundle.json"
    )
    assert result["change_plan"]["reviewed_codal_packet_to_v7_status"]["foolad"] == "SUCCEEDED"
    assert result["symbol_states"]["foolad"]["state"] == "RESEARCH_OUTPUT_CAPTURED"


def test_reviewed_codal_packet_bridge_waits_for_human_file_without_running_reconcile(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    evidence = root / "evidence"
    canonical = evidence / "foolad" / "identity.json"
    canonical.parent.mkdir(parents=True)
    canonical.write_text('{"insCode":"123"}', encoding="utf-8")
    config_path = root / "orchestrator.json"
    config_path.write_text(json.dumps({
        "schema_version": 1,
        "repo_root": ".",
        "evidence_root": "evidence",
        "run_root": "runs",
        "symbols": [{"symbol": "فولاد", "slug": "foolad", "ins_code": "123"}],
        "collectors": {
            "codal": {"argv": ["codal"], "resume_safe": True},
            "tsetmc": {"argv": ["tsetmc"], "resume_safe": True},
        },
        "reviewed_codal_packet_to_v7": {
            "packet_path": "{evidence_root}/{slug}/human-review.json",
            "resume_safe": True,
            "argv": ["convert", "--packet", "{review_packet_file}",
                     "--expected-packet-sha256", "{review_packet_sha256}",
                     "--output", "{reviewed_v7_bundle_file}"],
        },
        "reconcile": {"argv": ["reconcile", "{bundle_file}"]},
        "adjustment": {"argv": ["publish", "{workspace_dir}", "{output_dir}"]},
        "identity_glob": "*identity*.json",
    }, ensure_ascii=False), encoding="utf-8")

    calls = []

    def fake_run_stage(manifest, name, argv, output, *_args, **_kwargs):
        calls.append(name)
        output.mkdir(parents=True, exist_ok=True)
        (output / "payload.json").write_text('{"ok":true}', encoding="utf-8")
        manifest.setdefault("stages", {})[name] = {"status": "SUCCEEDED"}

    monkeypatch.setattr(orchestrator, "run_stage", fake_run_stage)
    result = orchestrator.run(config_path, run_id="await-review-test")

    assert calls == ["codal", "tsetmc:foolad"]
    assert result["change_plan"]["reviewed_codal_packet_to_v7_status"]["foolad"] == "AWAITING_HUMAN_REVIEW"
    assert result["symbol_states"]["foolad"]["state"] == "BLOCKED_REVIEWED_CODAL_PACKET_PENDING"
