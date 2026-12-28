#!/usr/bin/env python3
"""
Validate behaviour-candle placement vs Setup2 Phase3 rules using option OHLC.

For each completed-trade row (phase3 with behaviour_candle_time):
  - Load 5m option series (same paths as backtest, extra_calendar_days_before=1).
  - Locate the behaviour bar; require a consecutive 5m triplet (prev_prev, behaviour, next).

Rules (see setups/setup2/options_phase3.py):
  - STR (SWING_BEFORE_HAMMER): prev_prev.low < behaviour.low  (behaviour is NOT the triplet low).
  - ODR / STER (else branch): behaviour.low <= prev_prev.low and behaviour.low <= next.low
    (behaviour is the local low of the triplet).

Also flags behaviour_engulfs_prev_prev (same high/low engulf test as phase3 manipulation geometry:
 high > prev_high and low < prev_low). This is NOT the same as "was Phase3 manipulation" —
 manipulation runs once per activation and then skips marker times — but it helps spot
 hammer-like bars that swallow the prior range.

Usage (repo root)::
  python3 swing_reversal_system/backtest/validate_setup2_behaviour_completed_trades.py \\
    swing_reversal_system/data/backtests/banknifty_SETUP2_RH_paramwick_ON_2023-03-01_2026-03-31_buf0p5_completed_trades.csv
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from swing_reversal_system.backtest.banknifty_swing_reversal_backtest import OPTIONS_DIR
from swing_reversal_system.strategy.banknifty_swing_reversal_strategy import load_option_data
from swing_reversal_system.strategy.phase3 import is_high_low_cross_candle


def _norm_ts(t: Any):
    if t is None or (isinstance(t, float) and pd.isna(t)):
        return None
    ts = pd.Timestamp(t)
    if ts.tzinfo is not None:
        ts = ts.tz_convert("Asia/Kolkata").tz_localize(None)
    return ts.to_pydatetime()


def classify_pattern(pt: Any) -> str:
    if pd.isna(pt):
        return "UNKNOWN"
    ps = str(pt)
    if "SWING_BEFORE_HAMMER" in ps:
        return "STR"
    if "SWING_IS_STER" in ps:
        return "STER"
    if "SWING_IS_HAMMER" in ps:
        return "ODR"
    return "OTHER"


def load_df(strike: int, side: str, trade_date: date, extra_days: int) -> Optional[pd.DataFrame]:
    ds = trade_date.isoformat()
    if not os.path.isdir(OPTIONS_DIR):
        return None
    df = load_option_data(
        strike=strike,
        option_type=side,
        options_dir=OPTIONS_DIR,
        date_filter=ds,
        timeframe="5min",
        extra_calendar_days_before=extra_days,
    )
    if df is not None and not df.empty:
        return df.sort_values("timestamp").reset_index(drop=True)
    return None


def infer_interval(df: pd.DataFrame, i: int) -> timedelta:
    lo = max(0, i - 5)
    hi = min(len(df), i + 6)
    sub = df.iloc[lo:hi]
    ts = pd.to_datetime(sub["timestamp"], errors="coerce")
    deltas = ts.diff().dt.total_seconds().dropna()
    deltas = deltas[(deltas > 0) & (deltas <= 900)]
    if deltas.empty:
        return timedelta(minutes=5)
    return timedelta(seconds=float(deltas.min()))


def row_candle(df: pd.DataFrame, idx: int) -> Optional[Dict[str, Any]]:
    r = df.iloc[idx]
    t = pd.to_datetime(r["timestamp"], errors="coerce")
    if pd.isna(t):
        return None
    t = _norm_ts(t)
    return {
        "time": t,
        "open": float(r["open"]),
        "high": float(r["high"]),
        "low": float(r["low"]),
        "close": float(r["close"]),
    }


def consec(a: Dict, b: Dict, c: Dict, iv: timedelta) -> bool:
    tb, ta, tc = b["time"], a["time"], c["time"]
    return abs((tb - ta) - iv) < timedelta(seconds=30) and abs((tc - tb) - iv) < timedelta(seconds=30)


def validate_csv(
    completed_csv: Path,
    out_csv: Optional[Path],
    extra_days: int = 1,
) -> pd.DataFrame:
    rows_out: List[Dict[str, Any]] = []
    df_tr = pd.read_csv(completed_csv)

    for _, row in df_tr.iterrows():
        tid = int(row["trade_id"])
        strike = int(row["strike"])
        side = str(row["option_type"]).strip()
        act = _norm_ts(row["activation_time"])
        beh = _norm_ts(row["behaviour_candle_time"])
        pt = classify_pattern(row.get("pattern_type"))
        csv_close = row.get("behaviour_candle_close")

        rec: Dict[str, Any] = {
            "trade_id": tid,
            "pattern_class": pt,
            "strike": strike,
            "side": side,
            "behaviour_time": beh,
            "status": "",
            "triplet_ok": "",
            "pattern_rule_ok": "",
            "behaviour_engulfs_prev_prev": "",
            "min_low_of_triplet": "",
            "behaviour_low_rank": "",
            "note": "",
        }

        if act is None or beh is None:
            rec["status"] = "skip_bad_time"
            rows_out.append(rec)
            continue

        trade_date = act.date()
        df = load_df(strike, side, trade_date, extra_days)
        if df is None:
            rec["status"] = "no_option_data"
            rows_out.append(rec)
            continue

        ts_series = pd.to_datetime(df["timestamp"], errors="coerce")

        def norm_series(x):
            if pd.isna(x):
                return None
            return _norm_ts(x)

        matched_i = None
        for idx in range(len(df)):
            bt = norm_series(ts_series.iloc[idx])
            if bt == beh:
                matched_i = idx
                break
        if matched_i is None:
            nbeh = pd.Timestamp(beh)
            diffs = []
            for idx in range(len(df)):
                bt = norm_series(ts_series.iloc[idx])
                if bt is None:
                    continue
                diffs.append((abs((pd.Timestamp(bt) - nbeh).total_seconds()), idx))
            if not diffs or min(diffs)[0] > 120:
                rec["status"] = "behaviour_time_not_found"
                rows_out.append(rec)
                continue
            matched_i = min(diffs)[1]
        i = matched_i

        if i < 1 or i >= len(df) - 1:
            rec["status"] = "no_triplet_window"
            rows_out.append(rec)
            continue

        iv = infer_interval(df, i)
        pp = row_candle(df, i - 1)
        pr = row_candle(df, i)
        nx = row_candle(df, i + 1)
        if not pp or not pr or not nx:
            rec["status"] = "bad_ohlc"
            rows_out.append(rec)
            continue

        if not consec(pp, pr, nx, iv):
            rec["status"] = "triplet_not_consecutive"
            rec["note"] = f"iv={iv}"
            rows_out.append(rec)
            continue

        rec["status"] = "ok_triplet"
        rec["triplet_ok"] = "yes"

        lows = (pp["low"], pr["low"], nx["low"])
        rec["min_low_of_triplet"] = min(lows)
        if pr["low"] == min(lows):
            rec["behaviour_low_rank"] = "lowest"
        elif pr["low"] < max(lows):
            rec["behaviour_low_rank"] = "middle"
        else:
            rec["behaviour_low_rank"] = "highest"

        class O:
            pass

        o = O()
        o.high = pr["high"]
        o.low = pr["low"]
        eng = is_high_low_cross_candle(pp["high"], pp["low"], o)
        rec["behaviour_engulfs_prev_prev"] = "yes" if eng else "no"

        if pt == "STR":
            ok = pp["low"] < pr["low"]
        else:
            ok = pr["low"] <= pp["low"] and pr["low"] <= nx["low"]

        rec["pattern_rule_ok"] = "yes" if ok else "no"

        if csv_close == csv_close and abs(float(csv_close) - pr["close"]) > 0.05:
            rec["note"] = (
                str(rec["note"]) + f"; csv_close_mismatch csv={csv_close} bar={pr['close']}"
            ).strip("; ")

        rows_out.append(rec)

    out_df = pd.DataFrame(rows_out)
    if out_csv:
        out_csv.parent.mkdir(parents=True, exist_ok=True)
        out_df.to_csv(out_csv, index=False)
    return out_df


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("completed_trades_csv", type=Path)
    p.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Write validation rows CSV (default: <input_stem>_behaviour_validation.csv)",
    )
    p.add_argument(
        "--extra-calendar-days-before",
        type=int,
        default=1,
        help="Match backtest option load window (default 1)",
    )
    args = p.parse_args()
    src = args.completed_trades_csv
    out = args.output
    if out is None:
        out = src.with_name(src.stem + "_behaviour_validation.csv")

    df = validate_csv(src, out, extra_days=args.extra_calendar_days_before)
    print("Wrote:", out)
    print(df.status.value_counts())
    print("pattern_class:\n", df.pattern_class.value_counts())
    print("pattern_rule_ok:\n", df.pattern_rule_ok.value_counts())
    print("behaviour_engulfs_prev_prev:\n", df.behaviour_engulfs_prev_prev.value_counts())
    print("behaviour_low_rank:\n", df.behaviour_low_rank.value_counts())
    bad = df[df.pattern_rule_ok == "no"]
    print("pattern_rule failures:", len(bad))


if __name__ == "__main__":
    main()
