from __future__ import annotations

import csv
import tempfile
from pathlib import Path

from marketsage_adjustment_engine_v4.core import build_symbol


REPO_ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = REPO_ROOT / "data/market-research/iran-equities/adjustment-evidence"
SYMBOL_DIR = EVIDENCE / "foolad"
A0 = EVIDENCE / "_shared/official_chart_validation/foolad_official_chart_raw.decoded.csv"


def _csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def test_committed_foolad_evidence_runs_through_v4_without_promoting_acceptance():
    """Exercise the real committed Foolad inputs, not only synthetic unit fixtures."""
    assert A0.is_file()
    assert (SYMBOL_DIR / "identity.json").is_file()
    assert (SYMBOL_DIR / "event-ledger.csv").is_file()

    # Keep generated artifacts ephemeral and inside the symbol directory because
    # V4 deliberately restricts output publication to a new child of that directory.
    with tempfile.TemporaryDirectory(prefix=".ci-v4-replay-", dir=SYMBOL_DIR) as temp:
        output = Path(temp) / "engine-v4"
        result = build_symbol(
            symbol_dir=SYMBOL_DIR,
            a0_file=A0,
            daily_json_file="raw/tsetmc/foolad_closing_daily_20261118.json",
            price_adjust_json_file="raw/tsetmc/foolad_price_adjust_raw.json",
            share_change_json_file="raw/tsetmc/foolad_share_change_raw.json",
            ledger_file="event-ledger.csv",
            output_dir=output,
        )

        assert result["engine_version"] == "4.0.0"
        assert result["primary_insCode"] == "46348559193224090"
        assert result["status"] in {
            "BLOCKED_SOURCE_OR_RECONCILIATION_ISSUES",
            "RESEARCH_REVIEW_REQUIRED_NOT_PRODUCTION_APPROVED",
        }
        assert result["quality_report"]["production_approved"] is False

        adjusted = _csv_rows(output / "adjusted_ohlcv.csv")
        decisions = _csv_rows(output / "event_decisions.csv")
        reconciliation = _csv_rows(output / "event_ledger_reconciliation.csv")
        assert len(adjusted) == result["quality_report"]["counts"]["a0_trading_rows_positive_volume"]
        assert len(adjusted) > 4000
        assert all(row["insCode"] == "46348559193224090" for row in adjusted)
        assert all(row["adjusted_close"] for row in adjusted)
        assert decisions
        assert reconciliation

        # The 1405/05/12 dividend is a known source observation. The engine must
        # expose its PA ratio as research-only, never as independent verification.
        dividend = [
            row for row in decisions
            if row["event_source"] == "TSETMC_PRICE_ADJUST"
            and row["source_dEven"] == "2026-08-03"
        ]
        assert len(dividend) == 1
        assert dividend[0]["decision"] == "RESEARCH_APPLIED_NOT_INDEPENDENTLY_VERIFIED"
        assert dividend[0]["factor"].startswith("0.9788786482334869431643625192")

        manifest = (output / "manifest.json").read_text(encoding="utf-8")
        assert '"production_approved": false' in manifest
        assert '"engine_version": "4.0.0"' in manifest
