from __future__ import annotations

import argparse
import json
from pathlib import Path

from .core import build_symbol


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Independent MarketSage adjustment engine v3 (A0-canonical trading OHLCV)"
    )
    parser.add_argument("--symbol-dir", required=True, help="Path to one symbol evidence directory")
    parser.add_argument("--output-dir", help="New output directory; defaults to <symbol-dir>/engine-v3")
    args = parser.parse_args()
    result = build_symbol(Path(args.symbol_dir), Path(args.output_dir) if args.output_dir else None)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
