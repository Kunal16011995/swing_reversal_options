#!/usr/bin/env python3
"""
Build a single executable binary for the Dhan paper bot using PyInstaller.

Run this on the VPS (Linux) inside the project venv:
    source venv/bin/activate
    python build_binary.py

Output: dist/run_dhan_paper_stream

Note: PyInstaller bundles Python source into an executable. It deters casual
reading but is not strong obfuscation.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENTRY_SCRIPT = HERE / "run_dhan_paper_stream_entry.py"
SPEC_FILE = HERE / "swing_bot.spec"
DIST_DIR = HERE / "dist"
BUILD_DIR = HERE / "build"


def _create_entry_script() -> None:
    """Create a small entry script that PyInstaller can bundle."""
    entry = r'''#!/usr/bin/env python3
import sys
import os

# Ensure project root is importable
ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "swing_reversal_system 2"))

from swing_reversal_system.live.run_dhan_paper_stream import main

if __name__ == "__main__":
    main()
'''
    ENTRY_SCRIPT.write_text(entry)


def _create_spec() -> None:
    """Create PyInstaller .spec file with required hidden imports."""
    spec = f'''# -*- mode: python ; coding: utf-8 -*-

block_cipher = None

a = Analysis(
    [r'{ENTRY_SCRIPT.as_posix()}'],
    pathex=[r'{HERE.as_posix()}'],
    binaries=[],
    datas=[],
    hiddenimports=[
        '_cffi_backend',
        'dhanhq',
        'dhanhq.dhan_context',
        'dhanhq.dhan_http',
        'dhanhq.marketfeed',
        'dhanhq._market_feed',
        'dhanhq._security',
        'dhanhq._historical_data',
        'websockets',
        'pandas',
        'pytz',
        'swing_reversal_system.live.paper_trader',
        'swing_reversal_system.live.multi_swing_keeper',
        'swing_reversal_system.live.setup_tracker',
        'swing_reversal_system.live.state_persistence',
        'swing_reversal_system.live.dhan_stream',
        'swing_reversal_system.live.telegram_notifier',
        'swing_reversal_system.strategy.swing_reversal_engine',
        'swing_reversal_system.strategy.market_setups',
        'swing_reversal_system.strategy.setups',
        'swing_reversal_system.strategy.setups.setup1',
        'swing_reversal_system.strategy.setups.setup2',
        'swing_reversal_system.strategy.setups.setup3',
        'swing_reversal_system.strategy.patterns',
        'swing_reversal_system.strategy.phase3',
        'swing_reversal_system.strategy.price_levels',
        'swing_reversal_system.strategy.candle_utils',
    ],
    hookspath=[],
    hooksconfig={{}},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='run_dhan_paper_stream',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='run_dhan_paper_stream',
)
'''
    SPEC_FILE.write_text(spec)


def build() -> None:
    print("Building Dhan paper bot binary...")
    _create_entry_script()
    _create_spec()

    # Clean old builds
    for d in (BUILD_DIR, DIST_DIR):
        if d.exists():
            shutil.rmtree(d)

    # Run PyInstaller
    cmd = [sys.executable, "-m", "PyInstaller", str(SPEC_FILE), "--clean", "--noconfirm"]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(HERE / "swing_reversal_system 2")
    subprocess.check_call(cmd, cwd=HERE, env=env)

    binary = DIST_DIR / "run_dhan_paper_stream"
    if not binary.exists():
        raise RuntimeError("PyInstaller did not produce dist/run_dhan_paper_stream")

    print(f"Binary built: {binary}")
    print(f"Size: {binary.stat().st_size / 1024 / 1024:.1f} MB")


if __name__ == "__main__":
    build()
