from __future__ import annotations

import csv
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts.research.run_autonomous_iran_equity_universe import (
    UniverseRunError,
    load_catalog,
    run_universe,
)


def write_catalog(path: Path, count: int = 60) -> list[dict[str, str]]:
    rows = [
        {"symbol": f"S{i:02d}", "slug": f"ins-{1000+i}", "ins_code": str(1000+i)}
        for i in range(count)
    ]
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["symbol", "slug", "ins_code"])
        writer.writeheader()
        writer.writerows(rows)
    return rows


class UniverseCatalogTests(unittest.TestCase):
    def test_loads_exact_pilot60_and_hashes_input(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pilot_60_symbols.csv"
            rows = write_catalog(path)
            loaded, digest = load_catalog(path)
            self.assertEqual(len(loaded), 60)
            self.assertEqual(loaded[0], rows[0])
            self.assertEqual(len(digest), 64)

    def test_rejects_path_traversal_in_symbol_name(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "symbols.csv"
            rows = write_catalog(path)
            rows[0]["symbol"] = "../escape"
            with path.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=["symbol", "slug", "ins_code"])
                writer.writeheader()
                writer.writerows(rows)
            with self.assertRaisesRegex(UniverseRunError, "unsafe symbol"):
                load_catalog(path)

    def test_rejects_wrong_symbol_count_and_duplicate_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "symbols.csv"
            write_catalog(path, 59)
            with self.assertRaisesRegex(UniverseRunError, "expected exactly 60"):
                load_catalog(path)

            rows = write_catalog(path)
            rows[1]["ins_code"] = rows[0]["ins_code"]
            with path.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=["symbol", "slug", "ins_code"])
                writer.writeheader()
                writer.writerows(rows)
            with self.assertRaisesRegex(UniverseRunError, "duplicate ins_code"):
                load_catalog(path)


class UniverseExecutionTests(unittest.TestCase):
    def test_symbol_failures_are_isolated_and_summary_is_research_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = root / "pilot_60_symbols.csv"
            rows = write_catalog(catalog)
            output_root = root / "output"
            calls = []

            def fake_run(command, **kwargs):
                symbol = command[command.index("--symbol") + 1]
                calls.append(symbol)
                if symbol == rows[3]["symbol"]:
                    return subprocess.CompletedProcess(command, 2, "", "simulated provider failure")
                report_dir = output_root / f"{symbol}-test-run"
                report_dir.mkdir(parents=True, exist_ok=True)
                report_path = report_dir / "autonomous_adjustment_report.json"
                result_status = "COMPLETED_WITH_GAPS" if symbol == rows[5]["symbol"] else "COMPLETED"
                gaps = [{"source": "CODAL", "gap": "RATE_LIMIT"}] if result_status.endswith("GAPS") else []
                report_path.write_text(json.dumps({
                    "result_status": result_status,
                    "gaps": gaps,
                }), encoding="utf-8")
                return subprocess.CompletedProcess(
                    command,
                    0,
                    json.dumps({"run_dir": str(report_dir), "report": str(report_path)}),
                    "",
                )

            summary = run_universe(
                catalog,
                output_root,
                run_id="test-run",
                command_runner=fake_run,
            )
            self.assertEqual(len(calls), 60)
            self.assertEqual(summary["selected_symbol_count"], 60)
            self.assertEqual(summary["completed_count"], 58)
            self.assertEqual(summary["completed_with_gaps_count"], 1)
            self.assertEqual(summary["failed_count"], 1)
            self.assertEqual(summary["result_status"], "COMPLETED_WITH_GAPS")
            self.assertFalse(summary["production_approved"])
            self.assertFalse(summary["accepted_series_promoted"])
            failed = next(x for x in summary["symbols"] if x["symbol"] == rows[3]["symbol"])
            self.assertEqual(failed["status"], "FAILED")
            report_path = output_root / "universe-runs" / "test-run" / "universe_adjustment_report.json"
            persisted = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(persisted["failed_count"], 1)

    def test_child_command_is_sequential_and_uses_bounded_codal_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = root / "pilot_60_symbols.csv"
            write_catalog(catalog)
            output_root = root / "output"
            seen = []

            def fake_run(command, **kwargs):
                seen.append((command, kwargs))
                report_dir = output_root / f"{command[command.index('--symbol')+1]}-test"
                report_dir.mkdir(parents=True, exist_ok=True)
                report = report_dir / "report.json"
                report.write_text(json.dumps({"result_status": "COMPLETED", "gaps": []}), encoding="utf-8")
                return subprocess.CompletedProcess(command, 0, json.dumps({"report": str(report)}), "")

            run_universe(
                catalog,
                output_root,
                run_id="bounded-test",
                command_runner=fake_run,
            )
            self.assertEqual(len(seen), 60)
            first_command, first_kwargs = seen[0]
            self.assertEqual(first_command[first_command.index("--codal-max-search-requests")+1], "5")
            self.assertEqual(first_kwargs["check"], False)
            self.assertIsInstance(first_command, list)


if __name__ == "__main__":
    unittest.main()
