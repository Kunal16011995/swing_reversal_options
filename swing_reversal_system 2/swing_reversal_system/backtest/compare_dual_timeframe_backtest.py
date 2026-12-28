#!/usr/bin/env python3
"""
Backtest comparison script: Original (auto mode) vs Dual 5-min 15-min mode

Usage:
    python3 swing_reversal_system/backtest/compare_dual_timeframe_backtest.py

This runs Setup1 backtests from Mar 2023 to Mar 2026 with:
  1. Original: setup1_phase2_pattern_source = "auto" (5-min priority, can upgrade to 15-min)
  2. Dual:     setup1_phase2_pattern_source = "dual_5m_15m" (detect both, trade both)

Outputs:
  - Original CSV: banknifty_*_setup1_ORIGINAL_AUTO.csv
  - Dual CSV:     banknifty_*_setup1_DUAL_5M_15M.csv
  - Comparison:   Side-by-side metrics printed to stdout
"""

from __future__ import annotations

import os
import sys
import pandas as pd
from datetime import date
from dataclasses import replace

# Setup path
_here = os.path.abspath(__file__)
repo_root = os.path.dirname(os.path.dirname(os.path.dirname(_here)))
if repo_root not in sys.path:
    sys.path.insert(0, repo_root)

from swing_reversal_system.backtest.banknifty_swing_reversal_backtest import (
    run_backtest,
)
from swing_reversal_system.backtest.config import (
    BacktestConfig,
    BANKNIFTY_START_2026,
    BANKNIFTY_END_2026,
    FUTURES_FILE_JAN2023_MAR2026_MERGED,
)

BACKTEST_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "backtests",
)


def create_config(pattern_source: str, output_suffix: str) -> BacktestConfig:
    """Create backtest config for given pattern source."""
    return BacktestConfig(
        start_date=BANKNIFTY_START_2026,
        end_date=BANKNIFTY_END_2026,
        broker="noop",
        instrument="BANKNIFTY",
        futures_file=FUTURES_FILE_JAN2023_MAR2026_MERGED,
        output_csv=os.path.join(
            BACKTEST_DIR,
            f"banknifty_2023-03-01_2026-03-31_setup1_{output_suffix}.csv",
        ),
        setup_name="setup1",
        option_extra_calendar_days_before=1,
        trade_max_hold_minutes=4320.0,
        setup1_odr_str_from_first_15m_at_925=True,
        setup1_phase2_pattern_source=pattern_source,
    )


def analyze_csv(csv_path: str) -> dict:
    """Analyze backtest CSV and return metrics."""
    if not os.path.exists(csv_path):
        return {"error": f"CSV not found: {csv_path}"}

    df = pd.read_csv(csv_path)

    # Filter only completed trades (those with entry_time and exit_time)
    df_completed = df[df["entry_time"].notna() & df["exit_time"].notna()].copy()

    # Basic stats
    total_trades = len(df_completed)
    winning_trades = len(df_completed[df_completed["gain_points"] > 0])
    losing_trades = len(df_completed[df_completed["gain_points"] < 0])
    breakeven_trades = len(df_completed[df_completed["gain_points"] == 0])
    win_rate = (winning_trades / total_trades * 100) if total_trades > 0 else 0

    # P&L stats
    total_points = df_completed["gain_points"].sum()
    avg_points_per_trade = total_points / total_trades if total_trades > 0 else 0
    avg_win = df_completed[df_completed["gain_points"] > 0]["gain_points"].mean() if winning_trades > 0 else 0
    avg_loss = df_completed[df_completed["gain_points"] < 0]["gain_points"].mean() if losing_trades > 0 else 0

    # Profit factor
    total_wins = df_completed[df_completed["gain_points"] > 0]["gain_points"].sum()
    total_losses = abs(df_completed[df_completed["gain_points"] < 0]["gain_points"].sum())
    profit_factor = total_wins / total_losses if total_losses > 0 else 0

    # Pattern origin breakdown (if available)
    pattern_by_origin = {}
    if "phase2_pattern_chart" in df_completed.columns:
        for origin in df_completed["phase2_pattern_chart"].unique():
            if pd.isna(origin) or origin == "":
                continue
            origin_df = df_completed[df_completed["phase2_pattern_chart"] == origin]
            origin_win_rate = (
                len(origin_df[origin_df["gain_points"] > 0]) / len(origin_df) * 100
                if len(origin_df) > 0
                else 0
            )
            pattern_by_origin[origin] = {
                "count": len(origin_df),
                "win_rate": origin_win_rate,
                "avg_points": origin_df["gain_points"].mean(),
            }

    return {
        "total_trades": total_trades,
        "winning_trades": winning_trades,
        "losing_trades": losing_trades,
        "breakeven_trades": breakeven_trades,
        "win_rate_pct": win_rate,
        "total_points": total_points,
        "avg_points_per_trade": avg_points_per_trade,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "profit_factor": profit_factor,
        "pattern_by_origin": pattern_by_origin,
    }


def print_comparison(original_metrics: dict, dual_metrics: dict):
    """Print side-by-side comparison."""
    print("\n" + "=" * 100)
    print("SETUP1 BACKTEST COMPARISON: Mar 2023 - Mar 2026 (3 years)")
    print("=" * 100)

    if "error" in original_metrics:
        print(f"ERROR - Original: {original_metrics['error']}")
        return
    if "error" in dual_metrics:
        print(f"ERROR - Dual: {dual_metrics['error']}")
        return

    print("\n{:<40} {:<25} {:<25}".format("METRIC", "ORIGINAL (AUTO)", "DUAL (5M+15M)"))
    print("-" * 90)

    metrics_to_show = [
        ("Total Trades", "total_trades"),
        ("Winning Trades", "winning_trades"),
        ("Losing Trades", "losing_trades"),
        ("Breakeven Trades", "breakeven_trades"),
        ("Win Rate %", "win_rate_pct"),
        ("Total Points", "total_points"),
        ("Avg Points/Trade", "avg_points_per_trade"),
        ("Avg Win (points)", "avg_win"),
        ("Avg Loss (points)", "avg_loss"),
        ("Profit Factor", "profit_factor"),
    ]

    for label, key in metrics_to_show:
        orig_val = original_metrics.get(key, "N/A")
        dual_val = dual_metrics.get(key, "N/A")

        if isinstance(orig_val, float):
            orig_str = f"{orig_val:.2f}"
            dual_str = f"{dual_val:.2f}"
            change = dual_val - orig_val
            change_str = f"({change:+.2f})" if isinstance(change, float) else ""
        else:
            orig_str = str(orig_val)
            dual_str = str(dual_val)
            change_str = ""

        print("{:<40} {:<25} {:<25} {}".format(label, orig_str, dual_str, change_str))

    # Pattern breakdown if available
    print("\n" + "=" * 100)
    print("PATTERN ORIGIN BREAKDOWN (if dual mode detected patterns)")
    print("=" * 100)

    if dual_metrics.get("pattern_by_origin"):
        print("\nDual Mode - Breakdown by Pattern Origin:")
        print("{:<15} {:<15} {:<20} {:<20}".format("ORIGIN", "COUNT", "WIN RATE %", "AVG POINTS"))
        print("-" * 70)
        for origin, stats in dual_metrics["pattern_by_origin"].items():
            print(
                "{:<15} {:<15} {:<20.2f} {:<20.2f}".format(
                    origin,
                    stats["count"],
                    stats["win_rate"],
                    stats["avg_points"],
                )
            )

    print("\n" + "=" * 100)
    print("IMPROVEMENT ANALYSIS")
    print("=" * 100)

    orig_total = original_metrics.get("total_points", 0)
    dual_total = dual_metrics.get("total_points", 0)
    points_change = dual_total - orig_total
    points_change_pct = (points_change / orig_total * 100) if orig_total != 0 else 0

    orig_wr = original_metrics.get("win_rate_pct", 0)
    dual_wr = dual_metrics.get("win_rate_pct", 0)
    wr_change = dual_wr - orig_wr

    print(f"\nTotal Points Change: {points_change:+.2f} ({points_change_pct:+.2f}%)")
    print(f"Win Rate Change: {wr_change:+.2f}pp")
    print(f"Avg Points/Trade Change: {dual_metrics.get('avg_points_per_trade', 0) - original_metrics.get('avg_points_per_trade', 0):+.4f}")

    if points_change > 0:
        print(f"\n✓ DUAL MODE IS BETTER: +{points_change:.2f} additional points")
    elif points_change < 0:
        print(f"\n✗ DUAL MODE IS WORSE: {points_change:.2f} fewer points")
    else:
        print("\n= Both modes are equivalent")

    print("\n" + "=" * 100)


def main():
    """Run both backtests and compare."""
    print("\n" + "=" * 100)
    print("DUAL TIMEFRAME BACKTEST COMPARISON")
    print("=" * 100)

    # Create configs
    config_original = create_config("auto", "ORIGINAL_AUTO")
    config_dual = create_config("dual_5m_15m", "DUAL_5M_15M")

    print("\n[1/4] Running ORIGINAL backtest (auto mode: 5-min priority)...")
    print(f"Output: {config_original.output_csv}")
    run_backtest(config_original)

    print("\n[2/4] Running DUAL backtest (dual mode: detect both 5-min & 15-min)...")
    print(f"Output: {config_dual.output_csv}")
    run_backtest(config_dual)

    print("\n[3/4] Analyzing results...")
    original_metrics = analyze_csv(config_original.output_csv)
    dual_metrics = analyze_csv(config_dual.output_csv)

    print("\n[4/4] Generating comparison report...")
    print_comparison(original_metrics, dual_metrics)

    print("\n✓ Backtest comparison complete!")
    print(f"  Original CSV: {config_original.output_csv}")
    print(f"  Dual CSV:     {config_dual.output_csv}")


if __name__ == "__main__":
    main()
