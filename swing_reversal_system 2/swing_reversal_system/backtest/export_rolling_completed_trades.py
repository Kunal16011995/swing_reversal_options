#!/usr/bin/env python3
"""Export settled option trades from rolling_extremes_ldp_udp_backtest CSV.

Completed = exit_reason is target_udp_opt or sl_day_low_opt (entry + exit with P&L).
"""
from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--input",
        type=Path,
        required=True,
        help="rolling_extremes_*.csv from rolling_extremes_ldp_udp_backtest.py",
    )
    p.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Default: <input_stem>_completed_trades.csv next to input",
    )
    args = p.parse_args()
    src: Path = args.input
    out: Path = (
        args.output
        if args.output is not None
        else src.with_name(f"{src.stem}_completed_trades.csv")
    )

    df = pd.read_csv(src)
    mask = df["exit_reason"].isin(["target_udp_opt", "sl_day_low_opt"])
    completed = df[mask].copy()
    completed.insert(0, "trade_id", range(1, len(completed) + 1))
    completed["outcome"] = completed["exit_reason"].map(
        {"target_udp_opt": "win", "sl_day_low_opt": "loss"}
    )
    et = pd.to_datetime(completed["entry_fut_time"], errors="coerce")
    xt = pd.to_datetime(completed["exit_fut_time"], errors="coerce")
    completed["hold_minutes"] = ((xt - et).dt.total_seconds() / 60.0).round(2)

    cols = [
        "trade_id",
        "outcome",
        "day",
        "side",
        "expiry",
        "strike",
        "ref_time",
        "ref_close",
        "ldp",
        "udp",
        "sl_index_level",
        "entry_fut_time",
        "exit_fut_time",
        "exit_reason",
        "entry_opt_px",
        "exit_opt_px",
        "gain_points",
        "gain_pct",
        "hold_minutes",
    ]
    cols = [c for c in cols if c in completed.columns]
    completed[cols].to_csv(out, index=False)
    print(f"Wrote {len(completed)} completed trades -> {out}")


if __name__ == "__main__":
    main()
