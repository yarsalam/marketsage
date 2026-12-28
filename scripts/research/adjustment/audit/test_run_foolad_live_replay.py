from __future__ import annotations

import importlib.util
from pathlib import Path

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
