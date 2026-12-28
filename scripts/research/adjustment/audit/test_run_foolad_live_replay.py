from __future__ import annotations

import importlib.util
from pathlib import Path
import tempfile

MODULE_PATH = Path(__file__).with_name("run_foolad_live_replay.py")
SPEC = importlib.util.spec_from_file_location("run_foolad_live_replay", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def identity(**overrides):
    record = {
        "insCode": "0",
        "lVal18AFC": "فولاد",
        "lVal30": "فولاد مباركه اصفهان",
        "cIsin": "IRO1FOLD0009",
        "instrumentID": "IRO1FOLD0001",
    }
    record.update(overrides)
    return record


def validate(record):
    return MODULE.validate_identity_record(
        record,
        ins_code="46348559193224090",
        expected_ticker="فولاد",
        expected_issuer="فولاد مباركه اصفهان",
    )


def test_accepts_provider_sentinel_zero_when_ticker_and_issuer_match():
    result = validate(identity())
    assert result["match_method"] == "sentinel_insCode_zero_verified_by_ticker_and_issuer"
    assert result["reported_ins_codes"] == ["0"]
    assert result["cIsin"] == "IRO1FOLD0009"


def test_accepts_exact_ins_code_when_names_match():
    result = validate(identity(insCode="46348559193224090"))
    assert result["match_method"] == "exact_insCode_and_names"


def test_rejects_sentinel_zero_when_ticker_differs():
    try:
        validate(identity(lVal18AFC="فملی"))
    except ValueError as exc:
        assert "ticker/issuer did not match" in str(exc)
    else:
        raise AssertionError("mismatched ticker must be rejected")


def test_rejects_sentinel_zero_when_issuer_differs():
    try:
        validate(identity(lVal30="شرکت دیگر"))
    except ValueError as exc:
        assert "ticker/issuer did not match" in str(exc)
    else:
        raise AssertionError("mismatched issuer must be rejected")


def test_rejects_conflicting_nonzero_ins_code_even_when_names_match():
    try:
        validate(identity(insCode="999999999"))
    except ValueError as exc:
        assert "conflicting insCode" in str(exc)
    else:
        raise AssertionError("conflicting nonzero insCode must be rejected")


def test_normalizes_arabic_yah_and_kaf_and_whitespace():
    result = validate(identity(lVal30="فولاد مبارکه   اصفهان"))
    assert result["match_method"] == "sentinel_insCode_zero_verified_by_ticker_and_issuer"



def test_persist_artifacts_copies_complete_workspace_without_overwriting():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        workspace = root / "temporary-workspace"
        (workspace / "raw" / "tsetmc").mkdir(parents=True)
        (workspace / "raw" / "tsetmc" / "a0.csv").write_text("date,close\\n1400,100\\n", encoding="utf-8")
        (workspace / "foolad" / "engine-v4").mkdir(parents=True)
        (workspace / "foolad" / "engine-v4" / "manifest.json").write_text("{}", encoding="utf-8")
        destination = root / "retained" / "run-001"

        retained = MODULE.persist_artifacts(workspace, destination)

        assert retained == destination.resolve()
        assert (retained / "raw" / "tsetmc" / "a0.csv").read_text(encoding="utf-8").startswith("date,close")
        assert (retained / "foolad" / "engine-v4" / "manifest.json").read_text(encoding="utf-8") == "{}"


def test_persist_artifacts_refuses_to_overwrite_existing_destination():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        workspace = root / "workspace"
        workspace.mkdir()
        (workspace / "source.txt").write_text("new", encoding="utf-8")
        destination = root / "existing"
        destination.mkdir()
        sentinel = destination / "keep.txt"
        sentinel.write_text("do not replace", encoding="utf-8")

        try:
            MODULE.persist_artifacts(workspace, destination)
        except FileExistsError:
            pass
        else:
            raise AssertionError("existing artifact destination must be rejected")

        assert sentinel.read_text(encoding="utf-8") == "do not replace"


def test_persist_artifacts_rejects_destination_inside_temporary_workspace():
    with tempfile.TemporaryDirectory() as tmp:
        workspace = Path(tmp) / "workspace"
        workspace.mkdir()
        try:
            MODULE.persist_artifacts(workspace, workspace / "nested-output")
        except ValueError as exc:
            assert "inside the temporary replay workspace" in str(exc)
        else:
            raise AssertionError("nested artifact destination must be rejected")
