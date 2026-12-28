#!/usr/bin/env python3
"""
Configuration for BankNifty swing reversal backtests.

Edit this file to change:
  - backtest start/end dates,
  - broker,
  - instrument symbol,
  - explicit futures CSV path (default: ``Banknifty_Futures_Jan2023_Mar2026_merged.csv``),
  - explicit output CSV path (optional).

The main backtest runner (`banknifty_swing_reversal_backtest.py`) imports
`BACKTEST_CONFIG` from here when run as a script (default: Setup1 for the Feb–Mar 2026 window).
CLI: ``rh`` / ``--rh`` → Setup2 RH
(paramwick **on** — wick may cross parameter without close above);
``rh_pw_on_long`` / ``rh-long`` → long-range Mar 2023–Mar 2026 RH + paramwick ON (noop broker);
``rh-long-breeze`` → same window with Breeze (output ``*_buf0p5_breeze.csv``; ``BREEZE_SESSION_TOKEN`` in repo-root ``.env`` or env);
``setup3`` / ``--setup3`` → ``BACKTEST_CONFIG_SETUP3`` (Feb 25 – Mar 31, 2026 window).
``setup1_parameter_off`` / ``parameter-off`` → ``BACKTEST_CONFIG_SETUP1_PARAMETER_OFF``:
same window as default Setup1 but **close > parameter** required (wick-only parameter cross disabled).
``setup1-long`` / ``setup1_long`` → ``BACKTEST_CONFIG_SETUP1_LONG`` (Mar 2023–Mar 2026, noop, default param wick);
``setup1-long-parameter-off`` → ``BACKTEST_CONFIG_SETUP1_LONG_PARAMETER_OFF`` (same window, close>parameter only).

Setup1 9:15 / 9:25 knobs (see ``BacktestConfig.setup1_futures_move_detector`` and
``setup1_odr_str_from_first_15m_at_925``): optional session-style futures move from 9:15;
ODR/STR freeze from the **aggregated first 15m futures** bar once 9:25 exists; day-low at 9:25
still drives UDP/LDP from the **9:25 5m close**.
"""

from dataclasses import dataclass, replace
import os
from datetime import date
from typing import Literal, Optional


@dataclass
class BacktestConfig:
    """Configuration for a backtest run."""

    start_date: date
    end_date: date
    broker: Literal["dhan", "breeze", "noop"]
    instrument: str = "BANKNIFTY"
    futures_file: Optional[str] = None
    output_csv: Optional[str] = None
    setup_name: Literal["setup1", "setup2", "setup3"] = "setup1"
    # Include this many calendar days *before* trade_date when loading option CSVs (for prior-day high).
    option_extra_calendar_days_before: int = 0
    # Setup2 only: allow Phase3 to start on reverse-hammer without prior UDP touch.
    phase3_enable_reverse_hammer_trigger: bool = False
    # Setup2 Phase3: if True/False, override ``phase3_use_15min_close_for_levels`` on rules.
    # None = use setup defaults (Setup2: False — 5m behaviour close for param/target on 15m path).
    phase3_use_15min_close_for_levels: Optional[bool] = None
    # None = setup default (Setup2: True — parameter wick cross without close above allowed).
    phase3_parameter_wick_cross_without_close: Optional[bool] = None
    # Optional time stop: after N minutes from entry, exit only when trade is in loss
    # (option close below entry at that check bar). None disables this rule.
    max_hold_minutes_exit_if_loss: Optional[float] = None
    # Hard cap: after N minutes from trade entry, exit at that bar's close (+ exit slippage)
    # if still open, regardless of P&L. None disables.
    trade_max_hold_minutes: Optional[float] = None
    # When True and the broker implements get_futures_ohlc, merge downloaded 5m
    # futures into the configured CSV for business days missing in that file.
    # Skipped when Postgres already has non-empty BANKNIFTY futures data.
    fetch_missing_futures: bool = True
    # Setup3-style: skip phase1/2/3 option walk; futures entry at LDP, target UDP,
    # SL = session low (CE) or session high at entry (PE); PE uses mirror levels below ref.
    simple_ldp_udp: bool = False
    # If True, do not record option analysis for activations on the calendar month's
    # last Wednesday (trade_date = session date in the futures loop).
    skip_last_wednesday_of_month: bool = False
    # Setup1 only: ``"session_915"`` = futures move anchors like Setup2 (day high/low from 9:15);
    # ``None`` / omitted = default ``swing_920`` (local swing from session open 9:15 in lookback).
    setup1_futures_move_detector: Optional[str] = None
    # Setup1 only: derive ODR/STR from aggregated first 15m futures (9:15–9:30) once 9:25 exists.
    setup1_odr_str_from_first_15m_at_925: Optional[bool] = None
    # Setup1 only: if False, swing move does not require the next 5m higher-high / lower-low leg.
    setup1_futures_require_higher_high_leg: Optional[bool] = None
    # Setup1 only: pattern source mode - "auto" (5m priority), "5m" (5m only), "15m" (15m only), or "dual_5m_15m" (both)
    setup1_phase2_pattern_source: Optional[str] = None


BANKNIFTY_START_2026 = date(2023, 3, 1)
BANKNIFTY_END_2026 = date(2026, 3, 31)

# Long-range BankNifty 5m futures (Jan 2023 – Mar 2026) for multi-year backtests.
_SWING_REV_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FUTURES_FILE_JAN2023_MAR2026_MERGED = os.path.join(
    _SWING_REV_ROOT,
    "data",
    "historical",
    "futures",
    "Banknifty_Futures_Jan2023_Mar2026_merged.csv",
)

BACKTEST_CONFIG = BacktestConfig(
    # Backtest window – 25 Feb 2026 to 31 Mar 2026
    start_date=BANKNIFTY_START_2026,
    end_date=BANKNIFTY_END_2026,
    # Use Breeze so missing option data is fetched on-demand.
    broker="noop",
    instrument="BANKNIFTY",
    futures_file=FUTURES_FILE_JAN2023_MAR2026_MERGED,
    # Optional: fix the output CSV path; if None, a dated file under
    # `swing_reversal_system/data/backtests/` is created.
    # Use a range-specific filename for this run.
    output_csv=os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "data",
        "backtests",
        "banknifty_swing_reversal_2023-03-01_2026-03-31_setup1_bc_change.csv",
    ),
    setup_name="setup1",
    option_extra_calendar_days_before=1,
    trade_max_hold_minutes=4320.0,
    setup1_odr_str_from_first_15m_at_925=True,
)

_BACKTEST_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "backtests",
)

BACKTEST_CONFIG_RH = BacktestConfig(
    start_date=BANKNIFTY_START_2026,
    end_date=BANKNIFTY_END_2026,
    broker="breeze",
    instrument="BANKNIFTY",
    futures_file=BACKTEST_CONFIG.futures_file,
    output_csv=os.path.join(
        _BACKTEST_DIR,
        "banknifty_swing_reversal_2026-02-25_2026-03-31_setup2_RH_latest.csv",
    ),
    setup_name="setup2",
    option_extra_calendar_days_before=1,
    phase3_enable_reverse_hammer_trigger=True,
    phase3_parameter_wick_cross_without_close=True,
    trade_max_hold_minutes=360.0,
)

# Long-range Setup2 RH + paramwick ON (default phase3 buffer 0.5 in rules → buf0p5 in filenames).
RH_LONG_START = date(2023, 3, 1)
RH_LONG_END = date(2026, 3, 31)

BACKTEST_CONFIG_RH_PARAMWICK_ON_LONG = BacktestConfig(
    start_date=RH_LONG_START,
    end_date=RH_LONG_END,
    broker="noop",
    instrument="BANKNIFTY",
    futures_file=FUTURES_FILE_JAN2023_MAR2026_MERGED,
    output_csv=os.path.join(
        _BACKTEST_DIR,
        f"banknifty_SETUP2_RH_paramwick_ON_{RH_LONG_START.isoformat()}_{RH_LONG_END.isoformat()}_buf0p5.csv",
    ),
    setup_name="setup2",
    option_extra_calendar_days_before=1,
    phase3_enable_reverse_hammer_trigger=True,
    phase3_parameter_wick_cross_without_close=True,
    trade_max_hold_minutes=360.0,
    fetch_missing_futures=False,
)

# Same as ``BACKTEST_CONFIG_RH_PARAMWICK_ON_LONG`` but Breeze for options (and optional futures fill).
BACKTEST_CONFIG_RH_PARAMWICK_ON_LONG_BREEZE = BacktestConfig(
    start_date=RH_LONG_START,
    end_date=RH_LONG_END,
    broker="breeze",
    instrument="BANKNIFTY",
    futures_file=FUTURES_FILE_JAN2023_MAR2026_MERGED,
    output_csv=os.path.join(
        _BACKTEST_DIR,
        f"banknifty_SETUP2_RH_paramwick_ON_{RH_LONG_START.isoformat()}_{RH_LONG_END.isoformat()}_buf0p5_breeze.csv",
    ),
    setup_name="setup2",
    option_extra_calendar_days_before=1,
    phase3_enable_reverse_hammer_trigger=True,
    phase3_parameter_wick_cross_without_close=True,
    trade_max_hold_minutes=360.0,
    # Use merged futures CSV as-is; Breeze is still used for option OHLC. Setting True can
    # block a long time merging many missing spot days via the API.
    fetch_missing_futures=False,
)

# Setup3 (Feb 25 – Mar 31, 2026): run with ``python banknifty_swing_reversal_backtest.py setup3``
BACKTEST_CONFIG_SETUP3 = BacktestConfig(
    start_date=BANKNIFTY_START_2026,
    end_date=BANKNIFTY_END_2026,
    broker="breeze",
    instrument="BANKNIFTY",
    futures_file=BACKTEST_CONFIG.futures_file,
    output_csv=os.path.join(
        _BACKTEST_DIR,
        "banknifty_swing_reversal_2026-02-25_2026-03-31_setup3.csv",
    ),
    setup_name="setup3",
    option_extra_calendar_days_before=1,
    simple_ldp_udp=True,
    trade_max_hold_minutes=360.0,
)

# Setup1: Phase3 parameter must be crossed by **close** (no high-only wick cross) before entry.
BACKTEST_CONFIG_SETUP1_PARAMETER_OFF = replace(
    BACKTEST_CONFIG,
    output_csv=os.path.join(
        _BACKTEST_DIR,
        "banknifty_swing_reversal_2026-02-25_2026-03-31_setup1_parameterOff.csv",
    ),
    phase3_parameter_wick_cross_without_close=False,
)

# Setup1 long window (same calendar span as ``RH_LONG_*``): local option CSVs + noop broker typical.
BACKTEST_CONFIG_SETUP1_LONG = BacktestConfig(
    start_date=RH_LONG_START,
    end_date=RH_LONG_END,
    broker="noop",
    instrument="BANKNIFTY",
    futures_file=FUTURES_FILE_JAN2023_MAR2026_MERGED,
    output_csv=os.path.join(
        _BACKTEST_DIR,
        f"banknifty_SETUP1_{RH_LONG_START.isoformat()}_{RH_LONG_END.isoformat()}.csv",
    ),
    setup_name="setup1",
    option_extra_calendar_days_before=1,
    trade_max_hold_minutes=360.0,
    setup1_odr_str_from_first_15m_at_925=True,
    fetch_missing_futures=False,
)

BACKTEST_CONFIG_SETUP1_LONG_PARAMETER_OFF = replace(
    BACKTEST_CONFIG_SETUP1_LONG,
    output_csv=os.path.join(
        _BACKTEST_DIR,
        f"banknifty_SETUP1_{RH_LONG_START.isoformat()}_{RH_LONG_END.isoformat()}_parameterOff.csv",
    ),
    phase3_parameter_wick_cross_without_close=False,
)

