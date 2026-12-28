#!/usr/bin/env python3
"""
Offline simulator for the swing_reversal_system paper flow.

It "replays" completed candles from CSV into `SwingReversalEngine`:
  - stream futures candles until an activation occurs
  - then stream option candles for the activated strike/side (optional)

This is useful to debug why a live run did/did not generate a BUY signal.

Usage examples:

  # Only check futures activation/move detection
  python swing_reversal_system/live/simulate_paper_from_csv.py \
    --futures-csv swing_reversal_system/live/data/stream/futures_2026-03-25.csv \
    --setup setup2

  # Check full phases (requires local option data)
  python swing_reversal_system/live/simulate_paper_from_csv.py \
    --futures-csv swing_reversal_system/live/data/stream/futures_2026-03-25.csv \
    --options-dir swing_reversal_system/data/historical/options \
    --setup setup2 \
    --extra-calendar-days-before 1
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, datetime
import os
import sys
from typing import Optional, Tuple, List

import pandas as pd

# Ensure repo root is on sys.path so `swing_reversal_system` is importable.
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from swing_reversal_system.strategy import Candle, SwingReversalEngine
from swing_reversal_system.strategy.banknifty_swing_reversal_strategy import load_option_data
from swing_reversal_system.strategy.market_setups import setup_for_regime


@dataclass
class Activation:
    kind: str
    swing_time: Optional[datetime]
    activation_time: Optional[datetime]
    strike: Optional[int]
    option_type: Optional[str]  # "CE" / "PE"
    direction: Optional[str]


def _infer_datetime_col(df: pd.DataFrame) -> str:
    for cand in ("timestamp", "time"):
        if cand in df.columns:
            return cand
    # fallback: first col
    return df.columns[0]


def _read_futures_csv(path: str) -> pd.DataFrame:
    """
    Reads CSV written by StreamRecorder (or your attached "completed bars" files).

    Expected columns:
      - time/open/high/low/close/volume (header present), OR
      - time/open/high/low/close/volume (no header; 6 columns).
    """
    df = pd.read_csv(path, header=0)
    if len(df.columns) >= 5 and not {"time", "timestamp"}.intersection(set(df.columns)):
        # It might be header-less, but we already read with header=0.
        # Let the below heuristic handle it; this case is rare.
        pass

    if "time" in df.columns:
        df["timestamp"] = pd.to_datetime(df["time"], errors="coerce")
    elif "timestamp" in df.columns:
        df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")

    if "timestamp" in df.columns:
        df = df.rename(columns={"open": "open", "high": "high", "low": "low", "close": "close"})

    # If no timestamp parsed, try headerless format.
    if "timestamp" not in df.columns or df["timestamp"].isna().all():
        df2 = pd.read_csv(path, header=None)
        if df2.shape[1] < 5:
            raise ValueError(f"Futures CSV has unexpected shape: {df2.shape} ({path})")
        cols = ["timestamp", "open", "high", "low", "close"]
        if df2.shape[1] >= 6:
            cols.append("volume")
        df2.columns = cols[: df2.shape[1]]
        df2["timestamp"] = pd.to_datetime(df2["timestamp"], errors="coerce")
        df2 = df2.dropna(subset=["timestamp"]).reset_index(drop=True)
        return df2.sort_values("timestamp").reset_index(drop=True)

    # Ensure required OHLC columns exist (case-insensitive safety).
    lower_map = {c.lower(): c for c in df.columns}
    for need in ("open", "high", "low", "close"):
        if need not in lower_map:
            raise ValueError(f"Futures CSV missing column `{need}`: cols={list(df.columns)}")
    df = df.rename(columns={lower_map[k]: k for k in ("open", "high", "low", "close") if k in lower_map})

    if "volume" not in df.columns and "Volume" in lower_map:
        df["volume"] = df[lower_map["volume"]]
    if "volume" not in df.columns:
        df["volume"] = 0.0

    df = df.rename(columns={"timestamp": "timestamp"})
    df = df.dropna(subset=["timestamp"]).reset_index(drop=True)
    return df.sort_values("timestamp").reset_index(drop=True)


def _read_option_for_activation(
    options_dir: str,
    trade_date: date,
    strike: int,
    option_type: str,
    extra_calendar_days_before: int,
) -> Optional[pd.DataFrame]:
    opt_df = load_option_data(
        strike=strike,
        option_type=option_type,
        options_dir=options_dir,
        date_filter=trade_date.isoformat(),
        timeframe="5min",
        extra_calendar_days_before=extra_calendar_days_before,
    )
    if opt_df is None or opt_df.empty:
        return None
    if "timestamp" not in opt_df.columns:
        raise ValueError("Option dataframe does not contain `timestamp`")
    return opt_df.sort_values("timestamp").reset_index(drop=True)


def _read_option_from_live_stream(
    live_stream_dir: str,
    trade_date: date,
    strike: int,
    option_type: str,
) -> Optional[pd.DataFrame]:
    """
    Read option candles from StreamRecorder files:
      option_{strike}_{option_type}_{YYYY-MM-DD}.csv
    where columns are:
      time,strike,option_type,open,high,low,close,volume
    """
    fname = f"option_{strike}_{option_type}_{trade_date.isoformat()}.csv"
    path = os.path.join(live_stream_dir, fname)
    if not os.path.exists(path):
        return None
    df = pd.read_csv(path)
    if "time" not in df.columns:
        return None
    df["timestamp"] = pd.to_datetime(df["time"], errors="coerce")
    df = df.dropna(subset=["timestamp"]).sort_values("timestamp").reset_index(drop=True)
    # Normalize expected columns for Candle construction.
    for col in ("open", "high", "low", "close"):
        if col not in df.columns:
            raise ValueError(f"Live option CSV missing column `{col}`: {path}")
    if "volume" not in df.columns:
        df["volume"] = 0.0
    return df[["timestamp", "open", "high", "low", "close", "volume"]]


def replay_day(
    futures_csv: str,
    setup_name: str,
    options_dir: Optional[str],
    live_options_dir: Optional[str],
    extra_calendar_days_before: int,
    phase3_enable_reverse_hammer_trigger: bool,
    only_futures: bool,
) -> None:
    df_fut = _read_futures_csv(futures_csv)
    if df_fut.empty:
        print("Futures CSV is empty.")
        return

    trade_date = df_fut["timestamp"].dt.date.iloc[0]
    df_fut = df_fut[df_fut["timestamp"].dt.date == trade_date].reset_index(drop=True)
    if df_fut.empty:
        print(f"No futures rows for date={trade_date}")
        return

    setup_rules = setup_for_regime(
        setup_name,
        min_move_points=100.0,
        phase3_enable_reverse_hammer_trigger=phase3_enable_reverse_hammer_trigger,
    )
    engine = SwingReversalEngine(setup_rules=setup_rules)
    engine.reset_setup()

    print(f"=== Replay date={trade_date} setup={setup_name} ===")

    activation: Optional[Activation] = None
    for _, row in df_fut.iterrows():
        candle = Candle(
            time=row["timestamp"].to_pydatetime(),
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row.get("volume", 0.0)),
        )
        ev = engine.feed_futures_candle(candle)
        if ev is None:
            continue
        if ev.kind in ("move_detected",):
            continue
        if ev.kind in ("seller_activated", "buyer_activated"):
            activation = Activation(
                kind=ev.kind,
                swing_time=getattr(ev, "swing_time", None),
                activation_time=getattr(ev, "activation_time", None),
                strike=getattr(ev, "strike", None),
                option_type=("CE" if ev.kind == "seller_activated" else "PE"),
                direction=getattr(ev, "direction", None),
            )
            break

    if activation is None:
        print("No activation found in futures data.")
        return

    print(
        "Activation:",
        f"swing_time={activation.swing_time}",
        f"activation_time={activation.activation_time}",
        f"strike={activation.strike}",
        f"option_type={activation.option_type}",
    )

    if only_futures:
        return
    if options_dir is None and live_options_dir is None:
        return

    if activation.strike is None or activation.option_type is None or activation.activation_time is None:
        print("Activation missing required fields for option replay.")
        return

    opt_df = None
    # Prefer historical option loader (if you have them).
    if options_dir is not None:
        opt_df = _read_option_for_activation(
            options_dir=options_dir,
            trade_date=trade_date,
            strike=int(activation.strike),
            option_type=str(activation.option_type),
            extra_calendar_days_before=extra_calendar_days_before,
        )

    # Fallback to live stream CSVs if available.
    if opt_df is None and live_options_dir is not None:
        opt_df = _read_option_from_live_stream(
            live_stream_dir=live_options_dir,
            trade_date=trade_date,
            strike=int(activation.strike),
            option_type=str(activation.option_type),
        )

    if opt_df is None or opt_df.empty:
        print("No option candles found for this strike/side (local historical and live-stream fallback both missing).")
        return

    option_candles: List[Candle] = []
    for _, row in opt_df.iterrows():
        candle = Candle(
            time=row["timestamp"].to_pydatetime(),
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row.get("volume", 0.0)),
        )
        sig = engine.feed_option_candle(candle, option_candles)
        if sig:
            print("BUY signal:")
            print(
                f"  entry_time={sig.get('entry_time')}",
                f"  entry_price={sig.get('entry_price')}",
                f"  strike={sig.get('strike')}",
                f"  active_side={sig.get('active_side')}",
            )
            return

    print("No BUY signal produced for this activation (options replay ended).")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--futures-csv", required=True, help="CSV path of completed futures bars")
    ap.add_argument("--setup", default="setup2", choices=["setup1", "setup2", "setup3"])
    ap.add_argument("--options-dir", default=None, help="Directory containing option historical CSVs")
    ap.add_argument("--options-live-dir", default=None, help="Directory containing live stream option_*.csv files")
    ap.add_argument("--extra-calendar-days-before", type=int, default=1)
    ap.add_argument("--phase3-enable-reverse-hammer-trigger", action="store_true")
    ap.add_argument("--only-futures", action="store_true", help="Only run futures move/activation detection")
    args = ap.parse_args()

    replay_day(
        futures_csv=args.futures_csv,
        setup_name=args.setup,
        options_dir=args.options_dir,
        live_options_dir=args.options_live_dir,
        extra_calendar_days_before=args.extra_calendar_days_before,
        phase3_enable_reverse_hammer_trigger=args.phase3_enable_reverse_hammer_trigger,
        only_futures=args.only_futures,
    )


if __name__ == "__main__":
    main()

