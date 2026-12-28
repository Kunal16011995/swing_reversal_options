#!/usr/bin/env python3
"""Quick comparison of the two backtest CSV files."""

import pandas as pd
import os

BACKTEST_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "data", "backtests"
)

ORIGINAL_CSV = os.path.join(BACKTEST_DIR, "banknifty_2023-03-01_2026-03-31_setup1_ORIGINAL_AUTO.csv")
DUAL_CSV = os.path.join(BACKTEST_DIR, "banknifty_2023-03-01_2026-03-31_setup1_DUAL_5M_15M.csv")

def analyze(csv_path, label):
    """Analyze CSV."""
    print(f"\n{'='*100}")
    print(f"{label}")
    print('='*100)

    df = pd.read_csv(csv_path)
    print(f"\nTotal rows in CSV: {len(df)}")

    # Filter completed trades only
    df_completed = df[df["entry_time"].notna() & df["exit_time"].notna()].copy()
    print(f"Completed trades (with entry & exit): {len(df_completed)}")

    total = len(df_completed)
    wins = len(df_completed[df_completed["gain_points"] > 0])
    losses = len(df_completed[df_completed["gain_points"] < 0])
    breakeven = len(df_completed[df_completed["gain_points"] == 0])

    print(f"\nWins: {wins}")
    print(f"Losses: {losses}")
    print(f"Breakeven: {breakeven}")
    print(f"Win Rate: {wins/total*100:.2f}%")

    total_points = df_completed["gain_points"].sum()
    print(f"\nTotal Points: {total_points:.2f}")
    print(f"Avg Points/Trade: {total_points/total:.4f}")

    avg_win = df_completed[df_completed["gain_points"] > 0]["gain_points"].mean()
    avg_loss = df_completed[df_completed["gain_points"] < 0]["gain_points"].mean()

    print(f"Avg Win: {avg_win:.2f}")
    print(f"Avg Loss: {avg_loss:.2f}")

    # Profit factor
    total_wins = df_completed[df_completed["gain_points"] > 0]["gain_points"].sum()
    total_losses = abs(df_completed[df_completed["gain_points"] < 0]["gain_points"].sum())
    pf = total_wins / total_losses if total_losses > 0 else 0

    print(f"Profit Factor: {pf:.2f}x")

    # Pattern breakdown
    if "phase2_pattern_chart" in df_completed.columns:
        print(f"\n--- Pattern Breakdown ---")
        for chart in df_completed["phase2_pattern_chart"].unique():
            if pd.isna(chart) or chart == "":
                continue
            subset = df_completed[df_completed["phase2_pattern_chart"] == chart]
            subset_wins = len(subset[subset["gain_points"] > 0])
            subset_total = len(subset)
            subset_wr = subset_wins/subset_total*100 if subset_total > 0 else 0
            subset_points = subset["gain_points"].sum()
            subset_avg = subset_points/subset_total if subset_total > 0 else 0

            print(f"{chart:6} | Count: {subset_total:4} | Win Rate: {subset_wr:6.2f}% | Total Pts: {subset_points:8.2f} | Avg: {subset_avg:7.4f}")

    return {
        "total": total,
        "wins": wins,
        "losses": losses,
        "breakeven": breakeven,
        "win_rate": wins/total*100 if total > 0 else 0,
        "total_points": total_points,
        "avg_per_trade": total_points/total if total > 0 else 0,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "pf": pf,
    }

# Analyze both
orig_metrics = analyze(ORIGINAL_CSV, "ORIGINAL (AUTO MODE)")
dual_metrics = analyze(DUAL_CSV, "DUAL (5M + 15M MODE)")

# Comparison
print(f"\n{'='*100}")
print("COMPARISON SUMMARY")
print('='*100)

print(f"\n{'METRIC':<30} {'ORIGINAL':<20} {'DUAL':<20} {'CHANGE':<20}")
print("-" * 90)

metrics = [
    ("Total Trades", "total", "int"),
    ("Wins", "wins", "int"),
    ("Losses", "losses", "int"),
    ("Win Rate (%)", "win_rate", "float"),
    ("Total Points", "total_points", "float"),
    ("Avg Points/Trade", "avg_per_trade", "float"),
    ("Avg Win", "avg_win", "float"),
    ("Avg Loss", "avg_loss", "float"),
    ("Profit Factor", "pf", "float"),
]

for label, key, dtype in metrics:
    orig = orig_metrics[key]
    dual = dual_metrics[key]

    if dtype == "int":
        change = dual - orig
        print(f"{label:<30} {orig:<20} {dual:<20} {change:+d}")
    else:
        change = dual - orig
        print(f"{label:<30} {orig:<20.4f} {dual:<20.4f} {change:+.4f}")

print("\n" + "="*100)
points_gain = dual_metrics["total_points"] - orig_metrics["total_points"]
points_pct = (points_gain / orig_metrics["total_points"] * 100) if orig_metrics["total_points"] != 0 else 0
wr_gain = dual_metrics["win_rate"] - orig_metrics["win_rate"]

if points_gain > 0:
    print(f"✓ DUAL MODE IS BETTER: +{points_gain:.2f} points ({points_pct:+.2f}%), WR: {wr_gain:+.2f}pp")
elif points_gain < 0:
    print(f"✗ DUAL MODE IS WORSE: {points_gain:.2f} points ({points_pct:.2f}%), WR: {wr_gain:+.2f}pp")
else:
    print(f"= Both modes are equivalent")

print("="*100)
