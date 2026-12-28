#!/usr/bin/env python3
"""
Offline replay for MultiSwingPaperTrader: stream a futures CSV (and optionally
option files) to verify multiple activations spawn separate legs.

Examples:

  cd /path/to/Traderbot12
  python -m swing_reversal_system.live.replay_multi_swing \\
    --futures swing_reversal_system/live/data/stream/futures_2026-03-27.csv

  # With local option OHLC under options_base_dir (BANKNIFTY_{strike}_{CE|PE}_1min.csv):
  python -m swing_reversal_system.live.replay_multi_swing \\
    --futures path/to/futures.csv --options-dir path/to/options --day 2026-03-27

  # Angel StreamRecorder folder (futures_YYYY-MM-DD.csv + option_*_YYYY-MM-DD.csv):
  python -m swing_reversal_system.live.replay_multi_swing \\
    --stream-dir swing_reversal_system/live/data/stream --day 2026-03-27
"""

from __future__ import annotations

import argparse
import os
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from swing_reversal_system.live.multi_swing_keeper import MultiSwingPaperTrader
from swing_reversal_system.live.paper_trader import PaperTrader, PaperTraderConfig
from swing_reversal_system.live.replay_stream_bar_by_bar import load_option_series_for_day


def _feed_options_for_leg(
    trader: MultiSwingPaperTrader,
    leg_id: str,
    strike: int,
    side: str,
    trade_date: date,
    options_dir: str,
    stream_series_cache: Optional[Dict[Tuple[int, str], List[Dict[str, Any]]]] = None,
) -> List[Tuple[str, dict]]:
    """Load option series (BANKNIFTY CSV or Angel stream option_* CSV) and feed from swing_time."""
    from swing_reversal_system.strategy.banknifty_swing_reversal_strategy import load_option_data

    keeper = trader.get_leg(leg_id)
    if not keeper:
        return []
    swing_t = keeper.swing_time
    signals: List[Tuple[str, dict]] = []

    opt_df = load_option_data(
        strike=strike,
        option_type=side,
        options_dir=options_dir,
        date_filter=trade_date.isoformat(),
        timeframe="5min",
        extra_calendar_days_before=1,
    )
    if opt_df is not None and not opt_df.empty:
        for _, orow in opt_df.iterrows():
            ots = orow["timestamp"]
            if not hasattr(ots, "to_pydatetime"):
                ots = datetime.fromisoformat(str(ots)[:19]) if isinstance(ots, str) else ots
            else:
                ots = ots.to_pydatetime()
            if ots.date() != trade_date:
                continue
            if swing_t and ots < swing_t:
                continue
            sig = trader.feed_option_candle_to_leg(
                leg_id,
                ots,
                float(orow["open"]),
                float(orow["high"]),
                float(orow["low"]),
                float(orow["close"]),
                float(orow.get("volume", 0.0)),
            )
            if sig:
                signals.append((leg_id, sig))
        return signals

    if stream_series_cache:
        series = stream_series_cache.get((int(strike), side.upper()))
        if series:
            for c in series:
                ots = c["time"]
                if swing_t and ots < swing_t:
                    continue
                sig = trader.feed_option_candle_to_leg(
                    leg_id,
                    ots,
                    c["open"],
                    c["high"],
                    c["low"],
                    c["close"],
                    c["volume"],
                )
                if sig:
                    signals.append((leg_id, sig))
    return signals


def replay_multi_swing_dataframe(
    df: pd.DataFrame,
    *,
    trade_date: date,
    options_dir: Optional[str] = None,
    setup_name: str = "setup2",
    max_open_legs: Optional[int] = None,
    restrict_to_trade_date: bool = True,
) -> Dict[str, Any]:
    """
    Feed futures rows (one session) into MultiSwingPaperTrader; optionally options per leg.

    If ``restrict_to_trade_date`` is True, keep only rows where ``timestamp`` falls on
    ``trade_date`` (use False when ``df`` is already session-filtered).
    """
    work = df.copy()
    work["timestamp"] = pd.to_datetime(work["timestamp"])
    if restrict_to_trade_date:
        work = work[work["timestamp"].dt.date == trade_date]
    work = work.sort_values("timestamp").reset_index(drop=True)
    if work.empty:
        return {
            "activations": [],
            "signals": [],
            "move_events": [],
            "final_leg_count": 0,
            "active_leg_count": 0,
            "error": "no rows after filter",
            "trade_date": trade_date.isoformat(),
        }

    cfg = PaperTraderConfig(broker="dhan", mode="paper", setup_name=setup_name)  # type: ignore[arg-type]
    trader = MultiSwingPaperTrader(config=cfg, max_open_legs=max_open_legs)

    stream_cache: Optional[Dict[Tuple[int, str], List[Dict[str, Any]]]] = None
    if options_dir:
        stream_cache = load_option_series_for_day(options_dir, trade_date)

    activations: List[Dict[str, Any]] = []
    move_events: List[Dict[str, Any]] = []
    all_signals: List[Tuple[str, dict]] = []

    for _, row in work.iterrows():
        ts = row["timestamp"]
        if hasattr(ts, "to_pydatetime"):
            ts_py = ts.to_pydatetime()
        else:
            ts_py = pd.Timestamp(ts).to_pydatetime()
        ev, new_leg_id = trader.on_futures_candle(
            ts=ts_py,
            open_price=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row.get("volume", 0.0)),
        )
        if ev is not None:
            if ev.kind == "move_detected":
                move_events.append(
                    {
                        "time": ts_py.isoformat(),
                        "direction": ev.direction,
                        "move_points": ev.move_points,
                    }
                )
            if ev.kind in ("seller_activated", "buyer_activated") and new_leg_id:
                side = "CE" if ev.kind == "seller_activated" else "PE"
                strike = int(ev.strike or 0)
                activations.append(
                    {
                        "leg_id": new_leg_id,
                        "time": ts_py.isoformat(),
                        "kind": ev.kind,
                        "strike": strike,
                        "side": side,
                        "swing_time": ev.swing_time.isoformat() if ev.swing_time else "",
                    }
                )
                if options_dir and strike and side:
                    sigs = _feed_options_for_leg(
                        trader,
                        new_leg_id,
                        strike,
                        side,
                        trade_date,
                        options_dir,
                        stream_series_cache=stream_cache,
                    )
                    all_signals.extend(sigs)

    open_active = sum(1 for k in trader.legs.values() if k.status == "active")
    return {
        "trade_date": trade_date.isoformat(),
        "activations": activations,
        "signals": [{"leg_id": a, **b} for a, b in all_signals],
        "move_events": move_events,
        "final_leg_count": len(trader.legs),
        "active_leg_count": open_active,
    }


def replay_multi_swing_csv(
    futures_path: str,
    *,
    options_dir: Optional[str] = None,
    day: Optional[date] = None,
    setup_name: str = "setup2",
    max_open_legs: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Load a futures CSV and replay one day (if ``day`` set) or the full file as one run.

    Returns summary dict: activations, signals, move_events, final_leg_count.
    """
    df = PaperTrader._load_futures_df(futures_path)
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    if day is not None:
        df = df[df["timestamp"].dt.date == day]
    if df.empty:
        return {
            "activations": [],
            "signals": [],
            "move_events": [],
            "final_leg_count": 0,
            "error": "no rows after filter",
        }
    td = day if day is not None else pd.Timestamp(df["timestamp"].iloc[0]).date()
    return replay_multi_swing_dataframe(
        df,
        trade_date=td,
        options_dir=options_dir,
        setup_name=setup_name,
        max_open_legs=max_open_legs,
        restrict_to_trade_date=(day is not None),
    )


def main() -> None:
    p = argparse.ArgumentParser(description="Replay futures CSV through MultiSwingPaperTrader")
    p.add_argument("--futures", default=None, help="Path to futures CSV (time/timestamp + OHLC)")
    p.add_argument(
        "--stream-dir",
        default=None,
        help="With --day, uses futures_{day}.csv inside this dir and Angel option_*_{day}.csv",
    )
    p.add_argument(
        "--options-dir",
        default=None,
        help="Directory with BANKNIFTY_*_{CE|PE}_1min.csv and/or option_*_{date}.csv (stream)",
    )
    p.add_argument("--day", default=None, help="Trade date YYYY-MM-DD (default: all rows in file)")
    p.add_argument("--setup", default="setup2", choices=("setup1", "setup2", "setup3"))
    p.add_argument("--max-open-legs", type=int, default=None)
    args = p.parse_args()

    d: Optional[date] = None
    if args.day:
        d = date.fromisoformat(args.day)

    futures_path = args.futures
    options_dir = args.options_dir
    if args.stream_dir:
        if not d:
            p.error("--day is required with --stream-dir")
        futures_path = os.path.join(args.stream_dir, f"futures_{d.isoformat()}.csv")
        if not os.path.isfile(futures_path):
            p.error(f"Missing futures file: {futures_path}")
        options_dir = options_dir or args.stream_dir

    if not futures_path:
        p.error("Provide --futures or --stream-dir with --day")

    out = replay_multi_swing_csv(
        futures_path,
        options_dir=options_dir,
        day=d,
        setup_name=args.setup,
        max_open_legs=args.max_open_legs,
    )

    if out.get("error"):
        print("Error:", out["error"])
        return

    print("Move-detected events:", len(out["move_events"]))
    for m in out["move_events"][:20]:
        print(" ", m)
    if len(out["move_events"]) > 20:
        print("  ...")

    print("Activations (legs spawned):", len(out["activations"]))
    for a in out["activations"]:
        print(" ", a)

    print("BUY signals:", len(out["signals"]))
    for s in out["signals"]:
        print(" ", s)

    print("Total legs (including closed):", out["final_leg_count"])
    print("Active legs at end:", out["active_leg_count"])


if __name__ == "__main__":
    main()
