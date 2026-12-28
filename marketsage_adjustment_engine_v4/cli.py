from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core import build_symbol


def main() -> None:
    parser = argparse.ArgumentParser(
        description="MarketSage Adjustment Engine V4 (independent, explicit-source, audit-first)"
    )
    parser.add_argument("--symbol-dir", required=True, help="Symbol evidence directory")
    parser.add_argument("--a0", required=True, help="Explicit A0 chart CSV path, relative to symbol-dir or absolute")
    parser.add_argument("--daily-json", required=True, help="Explicit closingPriceDaily JSON path")
    parser.add_argument("--price-adjust-json", required=True, help="Explicit PriceAdjust JSON path")
    parser.add_argument("--share-change-json", required=True, help="Explicit ShareChange JSON path")
    parser.add_argument("--ledger", default="event-ledger.csv", help="Ledger CSV path; default: event-ledger.csv")
    parser.add_argument("--output-dir", required=True, help="New output directory under symbol-dir; must not exist")
    parser.add_argument("--expected-through", help="Expected final trading date YYYY-MM-DD; older source is BLOCKED")
    args = parser.parse_args()

    try:
        result = build_symbol(
            symbol_dir=Path(args.symbol_dir),
            a0_file=args.a0,
            daily_json_file=args.daily_json,
            price_adjust_json_file=args.price_adjust_json,
            share_change_json_file=args.share_change_json,
            ledger_file=args.ledger,
            output_dir=Path(args.output_dir),
            expected_through=args.expected_through,
        )
    except Exception as exc:
        print(f"ENGINE_ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1)

    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    if result["status"].startswith("BLOCKED"):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
