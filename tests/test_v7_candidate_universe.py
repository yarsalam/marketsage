from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.research.adjustment.acquisition.build_tsetmc_candidate_universe import (
    UniverseError, build_universe,
)


def _row(ins, isin, symbol, kind="1", status="A", market="N1", sector="57"):
    cols = [ins, isin, "X", "English name", "ABC", symbol, "Issuer", "ALT", "20200101",
            kind, "Issuer", status, market, "NO", "3", "34", sector, "5719"]
    return ",".join(cols)


def test_builds_only_active_iro1_common_share_candidates(tmp_path):
    source = tmp_path / "instruments.csv"
    source.write_text("\\n".join([
        _row("1001", "IRO1AAA00001", "الف"),
        _row("1002", "IRR1AAA00001", "حق"),
        _row("1003", "IRO1BBB00001", "صندوق", kind="2"),
        _row("1004", "IRO1CCC00001", "غیرفعال", status="I"),
    ]) + "\\n", encoding="utf-8")
    rows, summary = build_universe(source)
    assert [item["ins_code"] for item in rows] == ["1001"]
    assert summary["candidate_count"] == 1
    assert summary["status"] == "CANDIDATE_UNIVERSE_ONLY"
    assert summary["source_snapshot_as_of"] is None
    assert summary["pilot_60_selected"] is False


def test_duplicate_ins_code_fails_closed(tmp_path):
    source = tmp_path / "instruments.csv"
    source.write_text(_row("1001", "IRO1AAA00001", "الف") + "\\n" +
                      _row("1001", "IRO1BBB00001", "ب") + "\\n", encoding="utf-8")
    with pytest.raises(UniverseError, match="duplicate insCode"):
        build_universe(source)


def test_short_catalog_row_fails_closed(tmp_path):
    source = tmp_path / "instruments.csv"
    source.write_text("1001,IRO1AAA00001,too,short\\n", encoding="utf-8")
    with pytest.raises(UniverseError, match="expected at least"):
        build_universe(source)
