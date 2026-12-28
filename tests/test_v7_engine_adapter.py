from datetime import date
from decimal import Decimal

import pytest

from marketsage_adjustment_engine_v7.contracts import (
    ApprovedPriceFactor,
    ApprovedVolumeFactor,
    DecisionDimension,
    InstrumentIdentity,
)
from marketsage_adjustment_engine_v7.engine_adapter import (
    ApprovedFactorAdapterError,
    adapt_approved_factors,
)
from marketsage_adjustment_engine_v7.gate import GateResult


def _price_gate(instrument, *, event="evt-price", factor="0.5", effective=date(2024, 1, 3)):
    approved = ApprovedPriceFactor(
        event, Decimal(factor), "decision-price", instrument.identity_hash,
        "pa-observation", effective, ("evidence-1",), ("a" * 64,), "v7.1",
    )
    return GateResult(True, event, DecisionDimension.PRICE_FACTOR, (), approved.factor,
                      approved.decision_id, approved)


def _volume_gate(instrument):
    approved = ApprovedVolumeFactor(
        "evt-volume", Decimal("2"), "decision-volume", instrument.identity_hash,
        "sc-observation", date(2024, 1, 3), ("evidence-2",), ("b" * 64,), "v7.1",
    )
    return GateResult(True, "evt-volume", DecisionDimension.VOLUME_FACTOR, (),
                      approved.factor, approved.decision_id, approved)


def _raw_rows():
    return [
        {"date": "2024-01-02", "raw_open": "100", "raw_high": "110",
         "raw_low": "90", "raw_close": "105", "raw_last": "104", "raw_volume": "10"},
        {"date": "2024-01-03", "raw_open": "80", "raw_high": "88",
         "raw_low": "72", "raw_close": "84", "raw_last": "83", "raw_volume": "20"},
    ]


def test_only_gate_approved_price_and_volume_factors_are_applied_before_boundary():
    instrument = InstrumentIdentity("فولاد", "46348559193224090")
    result = adapt_approved_factors(
        _raw_rows(), instrument, [_price_gate(instrument)], [_volume_gate(instrument)]
    )
    before, on_boundary = result.rows
    assert before["adjusted_close"] == Decimal("52.5")
    assert before["share_normalized_volume"] == Decimal("20")
    assert before["price_adjustment_factor_cumulative"] == Decimal("0.5")
    assert before["share_normalization_factor_cumulative"] == Decimal("2")
    assert on_boundary["adjusted_close"] == Decimal("84")
    assert on_boundary["share_normalized_volume"] == Decimal("20")
    assert result.policy_version == "v7.1"
    assert len(result.applied_factors) == 2


def test_unapproved_gate_result_is_rejected():
    instrument = InstrumentIdentity("فولاد", "46348559193224090")
    rejected = GateResult(False, "evt-price", DecisionDimension.PRICE_FACTOR,
                          ("NOT_MANUALLY_VERIFIED",))
    with pytest.raises(ApprovedFactorAdapterError, match="Unapproved"):
        adapt_approved_factors(_raw_rows(), instrument, [rejected], [])


def test_factor_for_another_instrument_is_rejected():
    instrument = InstrumentIdentity("فولاد", "46348559193224090")
    other = InstrumentIdentity("نماد دیگر", "11111111111111111")
    with pytest.raises(ApprovedFactorAdapterError, match="identity mismatch"):
        adapt_approved_factors(_raw_rows(), instrument, [_price_gate(other)], [])


def test_already_adjusted_rows_are_rejected_to_prevent_double_application():
    instrument = InstrumentIdentity("فولاد", "46348559193224090")
    rows = _raw_rows()
    rows[0]["adjusted_close"] = "50"
    with pytest.raises(ApprovedFactorAdapterError, match="already adjusted"):
        adapt_approved_factors(rows, instrument, [_price_gate(instrument)], [])


def test_duplicate_raw_dates_are_rejected():
    instrument = InstrumentIdentity("فولاد", "46348559193224090")
    rows = _raw_rows() + [_raw_rows()[0]]
    with pytest.raises(ApprovedFactorAdapterError, match="duplicate raw date"):
        adapt_approved_factors(rows, instrument)


def test_non_positive_factor_is_rejected_by_approved_contract():
    instrument = InstrumentIdentity("فولاد", "46348559193224090")
    with pytest.raises(ValueError, match="positive"):
        ApprovedPriceFactor("evt", Decimal("0"), "d", instrument.identity_hash,
                            "obs", date(2024, 1, 3), ("e",), ("c" * 64,))


def test_factor_sweep_is_deterministic_for_unsorted_rows_and_factors():
    instrument = InstrumentIdentity("فولاد", "46348559193224090")
    later = _price_gate(instrument, event="evt-later", factor="0.5", effective=date(2024, 1, 4))
    earlier = _price_gate(instrument, event="evt-earlier", factor="0.2", effective=date(2024, 1, 3))
    rows = _raw_rows() + [
        {"date": "2024-01-04", "raw_open": "40", "raw_high": "44",
         "raw_low": "36", "raw_close": "42", "raw_last": "41", "raw_volume": "30"}
    ]
    first = adapt_approved_factors(rows, instrument, [later, earlier], [])
    second = adapt_approved_factors(list(reversed(rows)), instrument, [earlier, later], [])
    assert [row["date"] for row in first.rows] == ["2024-01-02", "2024-01-03", "2024-01-04"]
    assert [row["adjusted_close"] for row in first.rows] == [
        Decimal("10.5"), Decimal("42"), Decimal("42")
    ]
    assert [row["adjusted_close"] for row in first.rows] == [
        row["adjusted_close"] for row in second.rows
    ]


def test_datetime_input_is_normalized_as_iso_date_not_mixed_with_date():
    from datetime import datetime
    instrument = InstrumentIdentity("فولاد", "46348559193224090")
    rows = _raw_rows()
    rows[0]["date"] = datetime(2024, 1, 2, 12, 0)
    result = adapt_approved_factors(rows, instrument, [_price_gate(instrument)], [])
    assert result.rows[0]["date"] == "2024-01-02"
