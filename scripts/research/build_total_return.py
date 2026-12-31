#!/usr/bin/env python3
"""Deprecated fail-closed entry point for legacy adjusted-close-only Total Return.

An adjusted close series alone is not a Total Return series: verified cash
dividends and a non-double-counting price basis are required. V7.2 now emits
total-return.csv from the typed cashflow gate inside v7_pipeline.py.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


class TotalReturnBasisError(ValueError):
    """The legacy input cannot support a defensible Total Return calculation."""


def build_total_return(adjusted_csv, out_csv):
    raise TotalReturnBasisError(
        "Refusing to label adjusted-close performance as Total Return. "
        "Use the V7 pipeline with manually approved cash dividends and a "
        "price series that excludes cash-dividend price factors."
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    adjusted = args.symbol_dir / "derived" / "adjusted_close.csv"
    output = args.symbol_dir / "derived" / "total_return.csv"
    try:
        build_total_return(adjusted, output)
    except TotalReturnBasisError as exc:
        print(f"TOTAL_RETURN_BLOCKED: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
