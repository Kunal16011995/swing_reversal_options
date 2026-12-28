#!/usr/bin/env python3
"""
Compare month-by-month option P&L between two *completed-trades* CSVs.

Uses ``gain_points`` summed by calendar month of ``exit_time`` (realized exit month).
Also prints trade counts, wins/losses, win rate, mean win / mean loss (among wins and
losses respectively), and total points per month for each file.

Example (repo root)::

  python3 swing_reversal_system/backtest/compare_banknifty_monthly_gains.py \\
    swing_reversal_system/data/backtests/banknifty_SETUP2_RH_paramwick_ON_2023-03-01_2026-03-31_buf0p5_completed_trades.csv \\
    /path/to/second_completed_trades.csv
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd


def _full_sample_stats(df: pd.DataFrame) -> tuple[int, float, float, float, float]:
    """n, win_rate_pct, avg_win, avg_loss, total_gain_points."""
    if df.empty or "gain_points" not in df.columns:
        return 0, 0.0, float("nan"), float("nan"), 0.0
    n = len(df)
    if "outcome" in df.columns:
        w = df.loc[df["outcome"] == "win", "gain_points"]
        l = df.loc[df["outcome"] == "loss", "gain_points"]
        wr = 100.0 * len(w) / n if n else 0.0
        avg_w = float(w.mean()) if len(w) else float("nan")
        avg_l = float(l.mean()) if len(l) else float("nan")
    else:
        wr = 0.0
        avg_w = float("nan")
        avg_l = float("nan")
    total = float(df["gain_points"].sum())
    return n, wr, avg_w, avg_l, total


def monthly_gains_table(df: pd.DataFrame, *, time_col: str = "exit_time") -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(
            columns=[
                "month",
                "trades",
                "wins",
                "losses",
                "win_rate_pct",
                "avg_win",
                "avg_loss",
                "sum_gain_points",
            ]
        )
    if time_col not in df.columns:
        raise ValueError(f"Missing column {time_col!r}")
    if "gain_points" not in df.columns:
        raise ValueError("Missing column 'gain_points'")

    x = df.copy()
    x["_t"] = pd.to_datetime(x[time_col], errors="coerce")
    x = x[x["_t"].notna()]
    x["month"] = x["_t"].dt.to_period("M")
    if "outcome" in x.columns:
        x["_win"] = (x["outcome"] == "win").astype(int)
        x["_loss"] = (x["outcome"] == "loss").astype(int)
        x["_win_pts"] = x["gain_points"].where(x["outcome"] == "win")
        x["_loss_pts"] = x["gain_points"].where(x["outcome"] == "loss")
    else:
        x["_win"] = 0
        x["_loss"] = 0
        x["_win_pts"] = float("nan")
        x["_loss_pts"] = float("nan")

    out = (
        x.groupby("month", sort=True)
        .agg(
            trades=("gain_points", "count"),
            wins=("_win", "sum"),
            losses=("_loss", "sum"),
            sum_gain_points=("gain_points", "sum"),
            avg_win=("_win_pts", "mean"),
            avg_loss=("_loss_pts", "mean"),
        )
        .reset_index()
    )
    out["win_rate_pct"] = (100.0 * out["wins"] / out["trades"].replace(0, float("nan"))).round(1)
    out["win_rate_pct"] = out["win_rate_pct"].fillna(0.0)
    out["month"] = out["month"].astype(str)
    return out


def print_comparison(
    before_path: Path,
    after_path: Path,
    *,
    time_col: str = "exit_time",
) -> None:
    b = pd.read_csv(before_path)
    a = pd.read_csv(after_path)
    tb = monthly_gains_table(b, time_col=time_col)
    ta = monthly_gains_table(a, time_col=time_col)

    tb = tb.rename(
        columns={
            "trades": "n_before",
            "wins": "w_before",
            "losses": "l_before",
            "win_rate_pct": "wr_before",
            "avg_win": "avg_win_before",
            "avg_loss": "avg_loss_before",
            "sum_gain_points": "pts_before",
        }
    )
    ta = ta.rename(
        columns={
            "trades": "n_after",
            "wins": "w_after",
            "losses": "l_after",
            "win_rate_pct": "wr_after",
            "avg_win": "avg_win_after",
            "avg_loss": "avg_loss_after",
            "sum_gain_points": "pts_after",
        }
    )

    merged = tb.merge(ta, on="month", how="outer").sort_values("month")
    merged["delta_pts"] = merged["pts_after"] - merged["pts_before"]

    print(f"BEFORE: {before_path.name}")
    print(f"AFTER:  {after_path.name}")
    print(f"Time bucket: month of {time_col}\n")
    pd.set_option("display.max_columns", None)
    pd.set_option("display.width", 200)
    print(merged.to_string(index=False, float_format=lambda x: f"{x:,.2f}"))

    tb_total = float(b["gain_points"].sum()) if len(b) else 0.0
    ta_total = float(a["gain_points"].sum()) if len(a) else 0.0
    print(
        f"\nAll-month total gain_points: BEFORE {tb_total:,.2f}  |  AFTER {ta_total:,.2f}  "
        f"|  delta {ta_total - tb_total:,.2f}"
    )
    print(f"Completed trades count: BEFORE {len(b)}  |  AFTER {len(a)}")

    nb, wrb, awb, alb, _ = _full_sample_stats(b)
    na, wra, awa, ala, _ = _full_sample_stats(a)
    print(
        "\nFull sample (all months): "
        f"BEFORE n={nb} win_rate={wrb:.2f}% avg_win={awb:.4f} avg_loss={alb:.4f} total_pts={tb_total:,.2f}"
    )
    print(
        f"                          AFTER  n={na} win_rate={wra:.2f}% avg_win={awa:.4f} avg_loss={ala:.4f} total_pts={ta_total:,.2f}"
    )


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("before_csv", type=Path, help="Earlier / baseline completed_trades CSV")
    p.add_argument("after_csv", type=Path, help="New run completed_trades CSV")
    p.add_argument(
        "--time-col",
        default="exit_time",
        help="Column to assign month (default: exit_time)",
    )
    args = p.parse_args()
    print_comparison(args.before_csv, args.after_csv, time_col=args.time_col)


if __name__ == "__main__":
    main()
