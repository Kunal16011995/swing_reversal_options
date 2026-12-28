#!/usr/bin/env python3
"""
Run multi-swing replay for each session day between two dates (inclusive).

Uses the combined BankNifty futures CSV by default and optional historical options dir.

  python -m swing_reversal_system.live.replay_multi_swing_range \\
    --from-date 2026-02-25 --to-date 2026-03-27

  python -m swing_reversal_system.live.replay_multi_swing_range \\
    --from-date 2026-02-25 --to-date 2026-03-27 \\
    --futures path/to/BANKNIFTY_FUTURES.csv \\
    --options-dir path/to/options
"""

from __future__ import annotations

import argparse
import csv
import os
from datetime import date
from typing import Any, Dict, List, Optional

import pandas as pd

from swing_reversal_system.data.futures_csv_loader import load_futures_ohlc_csv
from swing_reversal_system.live.replay_multi_swing import replay_multi_swing_dataframe


def _default_futures_path() -> str:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for name in ("BANKNIFTY_FUTURES_COMBINED_PLUS.csv", "BANKNIFTY_FUTURES.csv"):
        p = os.path.join(root, "data", "historical", "futures", name)
        if os.path.isfile(p):
            return p
    return os.path.join(root, "data", "historical", "futures", "BANKNIFTY_FUTURES_COMBINED_PLUS.csv")


def _default_options_dir() -> str:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, "data", "historical", "options")


def load_futures_slice(
    futures_path: str,
    start: date,
    end: date,
    *,
    validate: bool = False,
) -> pd.DataFrame:
    df, _ = load_futures_ohlc_csv(
        futures_path,
        tz="Asia/Kolkata",
        expected_freq="5min",
        keep_timezone_aware=False,
        duplicate_policy="aggregate",
        validate=validate,
    )
    dts = pd.to_datetime(df["timestamp"]).dt.date
    return df[(dts >= start) & (dts <= end)].sort_values("timestamp").reset_index(drop=True)


def replay_multi_swing_date_range(
    futures_path: str,
    start: date,
    end: date,
    *,
    options_dir: Optional[str] = None,
    setup_name: str = "setup2",
    max_open_legs: Optional[int] = None,
    validate_futures: bool = False,
) -> List[Dict[str, Any]]:
    df = load_futures_slice(futures_path, start, end, validate=validate_futures)
    if df.empty:
        return [{"error": "no futures rows in range", "trade_date": ""}]

    days = sorted(pd.to_datetime(df["timestamp"]).dt.date.unique())
    results: List[Dict[str, Any]] = []
    for d in days:
        if d < start or d > end:
            continue
        day_df = df[pd.to_datetime(df["timestamp"]).dt.date == d]
        out = replay_multi_swing_dataframe(
            day_df,
            trade_date=d,
            options_dir=options_dir,
            setup_name=setup_name,
            max_open_legs=max_open_legs,
            restrict_to_trade_date=False,
        )
        results.append(out)
    return results


def main() -> None:
    p = argparse.ArgumentParser(description="Multi-swing replay over a calendar date range")
    p.add_argument("--from-date", required=True, help="Start date YYYY-MM-DD (inclusive)")
    p.add_argument("--to-date", required=True, help="End date YYYY-MM-DD (inclusive)")
    p.add_argument("--futures", default=None, help="Futures CSV (default: historical combined file)")
    p.add_argument(
        "--options-dir",
        default=None,
        help="Options directory for BANKNIFTY_*_1min.csv (default: data/historical/options)",
    )
    p.add_argument("--setup", default="setup2", choices=("setup1", "setup2", "setup3"))
    p.add_argument("--max-open-legs", type=int, default=None)
    p.add_argument(
        "--validate-futures",
        action="store_true",
        help="Run strict futures CSV validation (slower)",
    )
    p.add_argument(
        "--summary-csv",
        default=None,
        help="Write per-day summary rows to this path",
    )
    args = p.parse_args()

    start = date.fromisoformat(args.from_date)
    end = date.fromisoformat(args.to_date)
    if end < start:
        p.error("--to-date must be >= --from-date")

    fut = args.futures or _default_futures_path()
    if not os.path.isfile(fut):
        raise FileNotFoundError(f"Futures file not found: {fut}")

    opt = args.options_dir if args.options_dir is not None else _default_options_dir()
    opt_arg: Optional[str] = opt if os.path.isdir(opt) else None
    if args.options_dir is not None and opt_arg is None:
        raise FileNotFoundError(f"Options directory not found: {opt}")

    print(f"Futures: {fut}")
    print(f"Options: {opt_arg or '(none — futures-only)'}")
    print(f"Range: {start} .. {end} (inclusive)")
    print("-" * 72)

    rows = replay_multi_swing_date_range(
        fut,
        start,
        end,
        options_dir=opt_arg,
        setup_name=args.setup,
        max_open_legs=args.max_open_legs,
        validate_futures=args.validate_futures,
    )

    tot_act = tot_sig = tot_legs = tot_moves = 0
    summary_lines: List[Dict[str, Any]] = []

    for r in rows:
        if r.get("error"):
            print(f"{r.get('trade_date', '?')}: ERROR {r['error']}")
            continue
        d = r["trade_date"]
        na = len(r["activations"])
        ns = len(r["signals"])
        nl = r["final_leg_count"]
        nm = len(r["move_events"])
        tot_act += na
        tot_sig += ns
        tot_legs += nl
        tot_moves += nm
        print(f"{d}  moves={nm:3d}  activations={na:3d}  BUY={ns:3d}  legs={nl:3d}")
        summary_lines.append(
            {
                "trade_date": d,
                "move_events": nm,
                "activations": na,
                "buy_signals": ns,
                "legs": nl,
                "active_legs_end": r.get("active_leg_count", 0),
            }
        )

    print("-" * 72)
    print(f"Sessions: {len(summary_lines)}  total moves={tot_moves}  activations={tot_act}  BUY={tot_sig}  legs={tot_legs}")

    if args.summary_csv:
        parent = os.path.dirname(os.path.abspath(args.summary_csv))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(args.summary_csv, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(
                f,
                fieldnames=[
                    "trade_date",
                    "move_events",
                    "activations",
                    "buy_signals",
                    "legs",
                    "active_legs_end",
                ],
            )
            w.writeheader()
            w.writerows(summary_lines)
        print(f"Wrote {args.summary_csv}")


if __name__ == "__main__":
    main()
