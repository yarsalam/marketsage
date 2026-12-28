from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from .canonical import sha256_file


def runtime_metadata(repo_root: Path, package_root: Path, entrypoint_paths: list[Path]) -> dict[str, Any]:
    code_files = sorted(package_root.glob("*.py")) + entrypoint_paths
    code_hashes = []
    for path in code_files:
        if path.is_file():
            code_hashes.append({"path": str(path), "sha256": sha256_file(str(path)), "size_bytes": path.stat().st_size})
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=repo_root,
            capture_output=True, text=True, check=True, timeout=3,
        ).stdout.strip()
    except Exception:
        commit = None
    return {
        "python_version": sys.version,
        "python_implementation": sys.implementation.name,
        "platform": sys.platform,
        "git_commit": commit,
        "code_files": code_hashes,
    }


def input_file_metadata(paths: list[Path]) -> list[dict[str, Any]]:
    items = []
    for path in paths:
        if path is None or not path.is_file():
            continue
        items.append({
            "path": str(path.resolve()),
            "sha256": sha256_file(str(path)),
            "size_bytes": path.stat().st_size,
        })
    return items


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
