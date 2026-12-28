from __future__ import annotations
import argparse
import json
from pathlib import Path
from .core import run_repository

def main():
    parser = argparse.ArgumentParser(description="MarketSage corporate-action adjustment engine V2")
    parser.add_argument("--repo-root", default=".", help="MarketSage repository root")
    parser.add_argument("--symbols", nargs="+", default=["foolad"], choices=["foolad", "parsian", "vaghdir"])
    args = parser.parse_args()
    results = run_repository(Path(args.repo_root).resolve(), args.symbols)
    print(json.dumps(results, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
