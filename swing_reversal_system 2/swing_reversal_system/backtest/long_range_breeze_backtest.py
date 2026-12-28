#!/usr/bin/env python3
"""
Run Setup2 BankNifty swing-reversal backtest over a long window using Breeze
for on-demand option OHLC when local CSV is incomplete.

Usage (from repo root):

    Put ``BREEZE_SESSION_TOKEN`` in a ``.env`` file at repo root (see ``.env.example``), or:
    export BREEZE_SESSION_TOKEN='your_session_token'
    python3 swing_reversal_system/backtest/long_range_breeze_backtest.py
    python3 swing_reversal_system/backtest/long_range_breeze_backtest.py --rh-only

Defaults: 2025-02-01 .. 2026-03-31. Override range, e.g.:
    python3 .../long_range_breeze_backtest.py --start 2026-02-25 --end 2026-03-27

Merged futures (Jan 2023–Mar 2026) example:
    export BREEZE_SESSION_TOKEN='...'
    python3 .../long_range_breeze_backtest.py --start 2023-01-01 --end 2026-03-31 \\
      --futures swing_reversal_system/data/historical/futures/Banknifty_Futures_Jan2023_Mar2026_merged.csv \\
      --no-rh

Writes CSVs under swing_reversal_system/data/backtests/ (baseline + RHBU by default; --rh-only or --no-rh to run one pass).
Setup2 RH uses paramwick ON unless you extend this script to pass ``phase3_parameter_wick_cross_without_close=False``.
Use --output-suffix latest (or any label) to fix filenames instead of using the token tail.
"""
from __future__ import annotations

import argparse
import os
import sys
from dataclasses import replace
from datetime import date
from pathlib import Path

# Repo root = parent of swing_reversal_system/
_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from swing_reversal_system.backtest.banknifty_swing_reversal_backtest import run_backtest
from swing_reversal_system.backtest.config import BACKTEST_CONFIG, BacktestConfig
from swing_reversal_system.backtest.load_repo_env import load_repo_dotenv
from swing_reversal_system.backtest.providers import BreezeBrokerDataProvider

DEFAULT_START = date(2025, 2, 1)
DEFAULT_END = date(2026, 3, 31)


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--start",
        type=date.fromisoformat,
        default=DEFAULT_START,
        help=f"Start date YYYY-MM-DD (default {DEFAULT_START})",
    )
    p.add_argument(
        "--end",
        type=date.fromisoformat,
        default=DEFAULT_END,
        help=f"End date YYYY-MM-DD (default {DEFAULT_END})",
    )
    p.add_argument(
        "--rh-only",
        action="store_true",
        help="Run only Setup2 + RHBU (skip baseline no-RH pass).",
    )
    p.add_argument(
        "--no-rh",
        action="store_true",
        help="Run only baseline Setup2 (skip reverse-hammer variant).",
    )
    p.add_argument(
        "--futures",
        type=str,
        default=None,
        help="Path to 5m BankNifty futures CSV (default: BACKTEST_CONFIG.futures_file).",
    )
    p.add_argument(
        "--trade-max-hold-minutes",
        type=float,
        default=None,
        metavar="N",
        help=(
            "Hard cap: exit open trades at bar close after N minutes from entry "
            "(default: omit to use BACKTEST_CONFIG defaults; pass 90 to match setup2 config)."
        ),
    )
    p.add_argument(
        "--output-suffix",
        type=str,
        default=None,
        metavar="LABEL",
        help=(
            "If set, use this label in output CSV names instead of the last 8 chars of "
            "BREEZE_SESSION_TOKEN (e.g. latest → ..._breeze_latest.csv)."
        ),
    )
    return p.parse_args()


def main() -> None:
    load_repo_dotenv()
    args = _parse_args()
    start_date = args.start
    end_date = args.end
    token = os.environ.get("BREEZE_SESSION_TOKEN", "").strip()
    if not token:
        raise SystemExit(
            "Set BREEZE_SESSION_TOKEN to a current Breeze session id (ICICI session expires daily)."
        )

    futures_path = args.futures or BACKTEST_CONFIG.futures_file
    if not os.path.isabs(futures_path):
        futures_path = str(_REPO / futures_path)

    suffix = (
        args.output_suffix.strip()
        if args.output_suffix and args.output_suffix.strip()
        else (token[-8:] if len(token) >= 8 else token)
    )
    bt_dir = _REPO / "swing_reversal_system" / "data" / "backtests"
    bt_dir.mkdir(parents=True, exist_ok=True)

    base = BacktestConfig(
        start_date=start_date,
        end_date=end_date,
        broker="breeze",
        instrument="BANKNIFTY",
        futures_file=futures_path,
        setup_name="setup2",
        option_extra_calendar_days_before=1,
        phase3_enable_reverse_hammer_trigger=False,
        fetch_missing_futures=False,
        output_csv=str(
            bt_dir
            / f"banknifty_swing_reversal_{start_date}_{end_date}_setup2_breeze_{suffix}.csv"
        ),
        trade_max_hold_minutes=args.trade_max_hold_minutes
        if args.trade_max_hold_minutes is not None
        else BACKTEST_CONFIG.trade_max_hold_minutes,
    )
    rh = replace(
        base,
        phase3_enable_reverse_hammer_trigger=True,
        phase3_parameter_wick_cross_without_close=True,
        output_csv=str(
            bt_dir
            / f"banknifty_swing_reversal_{start_date}_{end_date}_setup2_RH_breeze_{suffix}.csv"
        ),
    )

    if args.rh_only and args.no_rh:
        raise SystemExit("Use only one of --rh-only and --no-rh")

    print(f"Futures: {base.futures_file}", flush=True)
    print(f"Range: {start_date} .. {end_date}", flush=True)
    print(f"Output dir: {bt_dir}", flush=True)

    provider = BreezeBrokerDataProvider(session_token=token)
    if not args.rh_only:
        print("=== Setup2 (no RHBU) ===", flush=True)
        p1 = run_backtest(base, broker_provider=provider)
        print(f"Wrote: {p1}", flush=True)
    if not args.no_rh:
        print("=== Setup2 + RHBU ===", flush=True)
        p2 = run_backtest(rh, broker_provider=provider)
        print(f"Wrote: {p2}", flush=True)
    print("DONE.", flush=True)


if __name__ == "__main__":
    main()
