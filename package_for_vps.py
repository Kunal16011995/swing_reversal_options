#!/usr/bin/env python3
r"""
Package only the essential source files for VPS deployment.

Excludes CSV data, __pycache__, .git, credentials, runtime DB, and old builds.

Usage:
    cd C:\Algos\NSE\FnO\Swing_Reversal_Harry
    python package_for_vps.py

Output:
    vps_deploy_package.zip
"""

from __future__ import annotations

import os
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PACKAGE = HERE / "vps_deploy_package.zip"

ROOT_FILES = [
    "build_binary.py",
    "dashboard.py",
    "dashboard.html",
    "deploy_to_vps.sh",
    "README_DEPLOY.md",
]

SOURCE_DIR = HERE / "swing_reversal_system 2" / "swing_reversal_system"

EXCLUDE_SUFFIXES = (
    ".csv",
    ".db",
    ".json",
    ".pyc",
    ".pyo",
    ".spec",
    ".env",
    ".gitignore",
    ".dockerignore",
    ".DS_Store",
    ".js",
)

EXCLUDE_NAMES = {
    "__pycache__",
    ".git",
    ".venv",
    ".pytest_cache",
    "data",
    "dist",
    "build",
    "__MACOSX",
    "tests",
    "run_dhan_paper_stream_entry.py",
    "DHAN_CREDS.json",
    "trade_setups.db",
    "vps_deploy_package.zip",
    ".env.example",
    "TEST_RESULTS.md",
    "TRADING_FLOW_DEMO.md",
    "chart_app",
}

# Keep only dashboard.html at the repo root.
EXCLUDE_HTML_EXCEPT = {"dashboard.html"}


def should_include(rel_path: str, entry_name: str) -> bool:
    parts = Path(rel_path).parts
    if any(part in EXCLUDE_NAMES for part in parts):
        return False
    if Path(rel_path).name in EXCLUDE_NAMES:
        return False
    if rel_path.endswith(EXCLUDE_SUFFIXES):
        return False
    if rel_path.endswith(".html") and entry_name not in EXCLUDE_HTML_EXCEPT:
        return False
    return True


def main() -> None:
    if PACKAGE.exists():
        PACKAGE.unlink()

    with zipfile.ZipFile(PACKAGE, "w", zipfile.ZIP_DEFLATED) as zf:
        # Root files.
        for name in ROOT_FILES:
            src = HERE / name
            if src.is_file():
                zf.write(src, arcname=name)
                print(f"Added: {name}")
            else:
                print(f"Missing root file: {name}")

        # Source tree.
        if SOURCE_DIR.is_dir():
            for src in sorted(SOURCE_DIR.rglob("*")):
                if not src.is_file():
                    continue
                rel = src.relative_to(HERE).as_posix()
                if not should_include(rel, src.name):
                    continue
                zf.write(src, arcname=rel)
            print(f"Added source tree: {SOURCE_DIR.relative_to(HERE)}")
        else:
            print(f"Source directory not found: {SOURCE_DIR}")

    size_mb = PACKAGE.stat().st_size / (1024 * 1024)
    print(f"\nPackage created: {PACKAGE}")
    print(f"Size: {size_mb:.2f} MB")


if __name__ == "__main__":
    main()
