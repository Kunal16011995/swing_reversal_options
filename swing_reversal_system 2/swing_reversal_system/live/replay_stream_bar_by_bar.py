#!/usr/bin/env python3
"""
Replay stream CSVs one completed candle at a time (futures and optionally options).

Futures-only (your recorded futures file):

  python -m swing_reversal_system.live.replay_stream_bar_by_bar \\
    --futures swing_reversal_system/live/data/stream/futures_2026-03-27.csv

Full stream folder (interleaves option_* CSVs after each activation’s history catch-up):

  python -m swing_reversal_system.live.replay_stream_bar_by_bar \\
    --stream-dir swing_reversal_system/live/data/stream --day 2026-03-27
"""

from __future__ import annotations

import argparse
import glob
import os
import re
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from swing_reversal_system.live.multi_swing_keeper import MultiSwingPaperTrader
from swing_reversal_system.live.paper_trader import PaperTrader, PaperTraderConfig


def _parse_ts(val: Any) -> datetime:
    if isinstance(val, datetime):
        return val
    s = str(val).replace("Z", "")
    if "T" in s:
        return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")
    return datetime.strptime(s[:16], "%Y-%m-%d %H:%M")


def load_futures_candles(path: str, day: Optional[date]) -> List[Dict[str, Any]]:
    df = PaperTrader._load_futures_df(path)
    if day is not None:
        df = df[df["timestamp"].dt.date == day]
    rows: List[Dict[str, Any]] = []
    for _, row in df.iterrows():
        rows.append(
            {
                "time": row["timestamp"].to_pydatetime(),
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "volume": float(row.get("volume", 0.0)),
            }
        )
    return rows


_OPTION_FILE_RE = re.compile(
    r"^option_(\d+)_(CE|PE)_(\d{4}-\d{2}-\d{2})\.csv$", re.I
)


def load_option_series_for_day(stream_dir: str, trade_date: date) -> Dict[Tuple[int, str], List[Dict[str, Any]]]:
    """Load Angel StreamRecorder-style option_*.csv files for one calendar day."""
    out: Dict[Tuple[int, str], List[Dict[str, Any]]] = {}
    pattern = os.path.join(stream_dir, f"option_*_{trade_date.isoformat()}.csv")
    for path in sorted(glob.glob(pattern)):
        name = os.path.basename(path)
        m = _OPTION_FILE_RE.match(name)
        if not m:
            continue
        strike = int(m.group(1))
        side = m.group(2).upper()
        df = pd.read_csv(path)
        if "time" not in df.columns:
            continue
        candles: List[Dict[str, Any]] = []
        for _, row in df.iterrows():
            ts = _parse_ts(row["time"])
            if ts.date() != trade_date:
                continue
            candles.append(
                {
                    "time": ts,
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                    "volume": float(row.get("volume", 0.0)),
                }
            )
        candles.sort(key=lambda x: x["time"])
        out[(strike, side)] = candles
    return out


def run_futures_bar_by_bar(
    futures_path: str,
    day: Optional[date],
    setup_name: str = "setup2",
) -> None:
    bars = load_futures_candles(futures_path, day)
    cfg = PaperTraderConfig(broker="dhan", mode="paper", setup_name=setup_name)  # type: ignore[arg-type]
    trader = MultiSwingPaperTrader(config=cfg)

    print(f"Futures file: {futures_path}")
    print(f"Bars to feed: {len(bars)}")
    print("-" * 72)

    for i, b in enumerate(bars, start=1):
        t = b["time"]
        ev, new_leg = trader.on_futures_candle(
            t, b["open"], b["high"], b["low"], b["close"], b["volume"]
        )
        line = (
            f"[{i:3d}] {t.isoformat()} "
            f"O={b['open']:.1f} H={b['high']:.1f} L={b['low']:.1f} C={b['close']:.1f}"
        )
        if ev is None:
            print(f"{line}  |  ev=None")
        else:
            extra = f"kind={ev.kind}"
            if getattr(ev, "direction", None):
                extra += f" dir={ev.direction}"
            if getattr(ev, "move_points", None) is not None:
                extra += f" pts={ev.move_points:.1f}"
            if getattr(ev, "strike", None):
                extra += f" strike={ev.strike}"
            print(f"{line}  |  {extra}")
        if new_leg:
            print(f"      >>> NEW LEG {new_leg} (active legs now: {sum(1 for x in trader.active_legs())})")

    print("-" * 72)
    print(f"Total legs spawned: {len(trader.legs)}")
    print(f"Active legs: {sum(1 for _ in trader.active_legs())}")


def run_stream_dir_bar_by_bar(stream_dir: str, trade_date: date, setup_name: str = "setup2") -> None:
    fut_path = os.path.join(stream_dir, f"futures_{trade_date.isoformat()}.csv")
    if not os.path.isfile(fut_path):
        raise FileNotFoundError(f"Missing {fut_path}")

    fut_bars = load_futures_candles(fut_path, trade_date)
    opt_series = load_option_series_for_day(stream_dir, trade_date)

    cfg = PaperTraderConfig(broker="dhan", mode="paper", setup_name=setup_name)  # type: ignore[arg-type]
    trader = MultiSwingPaperTrader(config=cfg)

    # Per (strike, side): index of next option bar not yet fed to "live" path
    opt_cursor: Dict[Tuple[int, str], int] = {k: 0 for k in opt_series}

    print(f"Stream dir: {stream_dir}  day={trade_date}")
    print(f"Futures bars: {len(fut_bars)}  option series: {list(opt_series.keys())}")
    print("-" * 72)

    def feed_option_history_for_leg(leg_id: str, strike: int, side: str, upto: datetime) -> int:
        key = (strike, side)
        series = opt_series.get(key)
        if not series:
            return 0
        keeper = trader.get_leg(leg_id)
        swing_t = keeper.swing_time if keeper else None
        n = 0
        for c in series:
            if swing_t and c["time"] < swing_t:
                continue
            if c["time"] > upto:
                break
            sig = trader.feed_option_candle_to_leg(
                leg_id,
                c["time"],
                c["open"],
                c["high"],
                c["low"],
                c["close"],
                c["volume"],
            )
            n += 1
            print(
                f"      opt hist {c['time'].isoformat()} {strike} {side} "
                f"C={c['close']:.1f}  sig={'YES' if sig else '-'}"
            )
            if sig:
                print(f"      >>> BUY SIGNAL leg={leg_id} {sig}")
        return n

    def advance_live_options_through(ts: datetime) -> None:
        for key, series in opt_series.items():
            strike, side = key
            idx = opt_cursor[key]
            while idx < len(series) and series[idx]["time"] <= ts:
                c = series[idx]
                results = trader.on_option_candle_for_strike(
                    c["time"],
                    strike,
                    side,
                    c["open"],
                    c["high"],
                    c["low"],
                    c["close"],
                    c["volume"],
                )
                idx += 1
                for leg_id, sig in results:
                    print(
                        f"      opt live {c['time'].isoformat()} {strike} {side} "
                        f"leg={leg_id} C={c['close']:.1f} sig={'YES' if sig else '-'}"
                    )
                    if sig:
                        print(f"      >>> BUY SIGNAL leg={leg_id} {sig}")
                    kpr = trader.get_leg(leg_id)
                    if kpr and (kpr.status != "active" or kpr.engine.setup.active_side is None):
                        print(f"      --- leg {leg_id} closed / reset")
            opt_cursor[key] = idx

    for i, b in enumerate(fut_bars, start=1):
        t = b["time"]
        ev, new_leg = trader.on_futures_candle(
            t, b["open"], b["high"], b["low"], b["close"], b["volume"]
        )
        line = (
            f"[{i:3d}] FUT {t.isoformat()} "
            f"C={b['close']:.1f}"
        )
        if ev is None:
            print(f"{line}  |  ev=None")
        else:
            ex = f"kind={ev.kind}"
            if getattr(ev, "strike", None):
                ex += f" strike={ev.strike}"
            print(f"{line}  |  {ex}")
        if new_leg and ev and ev.kind in ("seller_activated", "buyer_activated"):
            strike = int(ev.strike or 0)
            side = "CE" if ev.kind == "seller_activated" else "PE"
            feed_option_history_for_leg(new_leg, strike, side, t)
            # Align cursor so live replay does not duplicate history bars
            key = (strike, side)
            if key in opt_series:
                while (
                    opt_cursor[key] < len(opt_series[key])
                    and opt_series[key][opt_cursor[key]]["time"] <= t
                ):
                    opt_cursor[key] += 1

        advance_live_options_through(t)

    if fut_bars:
        last_t = fut_bars[-1]["time"]
        advance_live_options_through(
            datetime(last_t.year, last_t.month, last_t.day, 23, 59)
        )

    print("-" * 72)
    print(f"Total legs: {len(trader.legs)}  active: {sum(1 for _ in trader.active_legs())}")


def main() -> None:
    p = argparse.ArgumentParser(description="Replay futures/options one candle at a time")
    p.add_argument("--futures", default=None, help="Path to futures CSV")
    p.add_argument("--stream-dir", default=None, help="Stream folder with futures_YYYY-MM-DD.csv and option_*")
    p.add_argument("--day", default=None, help="Trade date YYYY-MM-DD (required with --stream-dir)")
    p.add_argument("--setup", default="setup2", choices=("setup1", "setup2", "setup3"))
    args = p.parse_args()

    if args.stream_dir:
        if not args.day:
            p.error("--day is required with --stream-dir")
        d = date.fromisoformat(args.day)
        run_stream_dir_bar_by_bar(args.stream_dir, d, setup_name=args.setup)
        return

    if not args.futures:
        p.error("Provide --futures or --stream-dir")

    d: Optional[date] = None
    if args.day:
        d = date.fromisoformat(args.day)
    run_futures_bar_by_bar(args.futures, d, setup_name=args.setup)


if __name__ == "__main__":
    main()
