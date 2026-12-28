#!/usr/bin/env python3
"""
Rolling session low / high → Setup3 LDP/UDP backtest (standalone).

Scans 5m BankNifty **futures** bar-by-bar. When the current bar prints a **new**
session low (vs all prior bars that day) → **CE**: ref = that bar's **close**,
strike = floor(ref/100)*100. New session **high** → **PE**: ref close, strike ceil grid.

Setup3 LDP/UDP from ``price_levels`` (same as rest of repo). Futures path:
  - **CE:** after ref bar, first bar with high > LDP → entry; SL = session **low**
    from 09:15 through entry bar; target high > UDP; same-bar SL before target.
  - **PE:** mirror levels below ref (ldp_d, udp_d); entry low < ldp_d; SL = session
    **high** through entry; target low < udp_d.

Option data matches ``banknifty_swing_reversal_backtest``: load local 5m CSVs
(``OPTIONS_DIR`` only), require full-day bar count, then **Breeze** download
when needed, merge to disk + optional Postgres — same as the original backtest.
Unique (day, strike, side) series are still prefetched once per run and cached in memory.

Usage (repo root)::

  export BREEZE_SESSION_TOKEN=55177846
  python3 swing_reversal_system/backtest/rolling_extremes_ldp_udp_backtest.py \\
    --start 2026-02-25 --end 2026-03-27

  # Optional: --noop to skip Breeze (no option prices)
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Optional

import pandas as pd

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from swing_reversal_system.backtest.banknifty_swing_reversal_backtest import (
    _load_option_dataframe_for_activation,
)
from swing_reversal_system.data.futures_csv_loader import load_futures_ohlc_csv
from swing_reversal_system.strategy import price_levels
from swing_reversal_system.strategy.banknifty_swing_reversal_strategy import (
    _expiry_token_for_date,
)
from swing_reversal_system.backtest.providers import BreezeBrokerDataProvider


def _naive(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt.replace(tzinfo=None) if getattr(dt, "tzinfo", None) else dt


def _row_ts(row) -> datetime:
    ts = row["timestamp"]
    if hasattr(ts, "to_pydatetime"):
        return ts.to_pydatetime()
    return pd.to_datetime(ts).to_pydatetime()


def _simulate_ce(
    day_df: pd.DataFrame, activation_ts: datetime, ldp: float, udp: float
) -> tuple[Optional[datetime], Optional[datetime], str, float]:
    day = day_df.sort_values("timestamp").reset_index(drop=True)
    ts_a = pd.Timestamp(_naive(activation_ts))
    after_act = day[day["timestamp"] > ts_a]
    entry_t = None
    for _, row in after_act.iterrows():
        if float(row["high"]) > ldp:
            entry_t = _row_ts(row)
            break
    if entry_t is None:
        return None, None, "no_entry_high_above_ldp", float("nan")

    ts_ent = pd.Timestamp(_naive(entry_t))
    sess = day[day["timestamp"] <= ts_ent]
    sl_level = float(sess["low"].min())
    rest = day[day["timestamp"] > ts_ent]
    for _, row in rest.iterrows():
        lo, hi = float(row["low"]), float(row["high"])
        xt = _row_ts(row)
        if lo <= sl_level:
            return entry_t, xt, "sl_day_low", sl_level
        if hi > udp:
            return entry_t, xt, "target_udp", sl_level
    return entry_t, None, "eod_no_exit", sl_level


def _simulate_pe(
    day_df: pd.DataFrame,
    activation_ts: datetime,
    ldp: float,
    udp: float,
    ref_close: float,
) -> tuple[Optional[datetime], Optional[datetime], str, float]:
    ldp_d = 2.0 * ref_close - ldp
    udp_d = 2.0 * ref_close - udp
    day = day_df.sort_values("timestamp").reset_index(drop=True)
    ts_a = pd.Timestamp(_naive(activation_ts))
    after_act = day[day["timestamp"] > ts_a]
    entry_t = None
    for _, row in after_act.iterrows():
        if float(row["low"]) < ldp_d:
            entry_t = _row_ts(row)
            break
    if entry_t is None:
        return None, None, "no_entry_pe_mirror", float("nan")

    ts_ent = pd.Timestamp(_naive(entry_t))
    sess = day[day["timestamp"] <= ts_ent]
    sl_level = float(sess["high"].max())
    rest = day[day["timestamp"] > ts_ent]
    for _, row in rest.iterrows():
        lo, hi = float(row["low"]), float(row["high"])
        xt = _row_ts(row)
        if hi > sl_level:
            return entry_t, xt, "sl_day_high", sl_level
        if lo < udp_d:
            return entry_t, xt, "target_udp_mirror", sl_level
    return entry_t, None, "eod_no_exit_pe", sl_level


def _option_close_at_or_after(df_opt: pd.DataFrame, t: datetime) -> tuple[Optional[float], Optional[datetime]]:
    t_n = _naive(t)
    if t_n is None:
        return None, None
    for _, row in df_opt.iterrows():
        ts = _row_ts(row)
        if _naive(ts) >= t_n:
            return float(row["close"]), ts
    return None, None


@dataclass(frozen=True)
class _CacheKey:
    d: date
    strike: int
    side: str


def _get_option_5m_cached(
    broker_provider: Any,
    trade_date: date,
    strike: int,
    side: str,
    option_extra_calendar_days_before: int,
    cache: dict[_CacheKey, pd.DataFrame],
) -> Optional[pd.DataFrame]:
    """
    Same pipeline as ``banknifty_swing_reversal_backtest`` (local CSVs, bar-count
    gate, Breeze fetch + disk merge + resample to 5m). ``broker_provider=None``
    skips API (local files only).
    """
    key = _CacheKey(trade_date, strike, side)
    if key in cache:
        df0 = cache[key]
        return df0 if not df0.empty else None

    try:
        df = _load_option_dataframe_for_activation(
            trade_date,
            strike,
            side,
            broker_provider,
            option_extra_calendar_days_before,
        )
    except Exception as e:
        # Breeze can occasionally return non-JSON / empty payloads or expire.
        # For long backtests we prefer skipping that option key rather than
        # failing the entire run.
        print(
            f"[option_load_error] {trade_date} {side} {strike}: {type(e).__name__}: {e}",
            flush=True,
        )
        cache[key] = pd.DataFrame()
        return None
    if df is None or df.empty:
        cache[key] = pd.DataFrame()
        return None
    cache[key] = df
    return df


def _row_without_options(
    *,
    trade_date: date,
    side: str,
    ref_close: float,
    activation_ts: datetime,
    day_df: pd.DataFrame,
    setup_name: str,
) -> tuple[dict[str, Any], Optional[datetime], Optional[datetime]]:
    """Activation + strike only; option path is simulated later using option-low LDP/UDP."""
    strike = int(ref_close // 100) * 100 if side == "CE" else int((ref_close + 99) // 100) * 100

    row = {
        "day": str(trade_date),
        "side": side,
        "ref_time": activation_ts.isoformat(),
        "ref_close": round(ref_close, 2),
        "strike": strike,
        "ldp": "",
        "udp": "",
        "sl_index_level": "",
        "entry_fut_time": "",
        "exit_fut_time": "",
        "event_exit_fut_time": "",
        "exit_reason": "",
        "entry_opt_px": "",
        "exit_opt_px": "",
        "gain_points": "",
        "gain_pct": "",
        "expiry": _expiry_token_for_date(datetime.combine(trade_date, time(0, 0))),
    }
    return row, None, None


def _attach_option_prices(
    row: dict[str, Any],
    entry_t: Optional[datetime],
    exit_t: Optional[datetime],
    opt_cache: dict[_CacheKey, pd.DataFrame],
) -> None:
    k = _CacheKey(date.fromisoformat(row["day"]), int(row["strike"]), row["side"])
    df_opt = opt_cache.get(k)
    if df_opt is None or (hasattr(df_opt, "empty") and df_opt.empty):
        row["exit_reason"] = "no_option_data"
        return

    # Option-only trade simulation:
    # ref = option low at/after activation, LDP/UDP from that low.
    trade_day = date.fromisoformat(row["day"])
    act_ts = datetime.fromisoformat(str(row["ref_time"]))
    dfo = df_opt.copy()
    dfo["timestamp"] = pd.to_datetime(dfo["timestamp"])
    dfo = dfo[dfo["timestamp"].dt.date == trade_day].sort_values("timestamp").reset_index(drop=True)
    if dfo.empty:
        row["exit_reason"] = "no_option_data_trade_day"
        return

    ref_rows = dfo[dfo["timestamp"] >= pd.Timestamp(act_ts)]
    if ref_rows.empty:
        row["exit_reason"] = "no_option_bar_after_activation"
        return
    ref_bar = ref_rows.iloc[0]
    ref_low = float(ref_bar["close"])
    ldp = price_levels.ldp_from_pattern_close(ref_low, ref_date=trade_day, setup_name="setup3")
    udp = price_levels.udp_from_pattern_close(ref_low, ref_date=trade_day, setup_name="setup3")
    row["ldp"] = round(ldp, 2)
    row["udp"] = round(udp, 2)

    # Entry: first option bar after activation with high > LDP.
    after_act = dfo[dfo["timestamp"] > pd.Timestamp(act_ts)]
    entry_idx = None
    for i, r in after_act.iterrows():
        if float(r["high"]) > ldp:
            entry_idx = i
            break
    if entry_idx is None:
        row["exit_reason"] = "no_entry_opt_high_above_ldp"
        row["event_exit_fut_time"] = dfo.iloc[-1]["timestamp"].isoformat()
        return

    ent_row = dfo.iloc[entry_idx]
    ent_ts = pd.to_datetime(ent_row["timestamp"]).to_pydatetime()
    ent_px = ldp*1.005
    row["entry_fut_time"] = ent_ts.isoformat()
    row["entry_opt_px"] = round(ent_px, 2)

    # SL: option day low till entry.
    sl_level = float(dfo.iloc[: entry_idx + 1]["low"].min())
    row["sl_index_level"] = round(sl_level, 2)

    # Exit after entry: SL first, then UDP target.
    exit_ts = None
    exit_px = None
    reason = "eod_no_exit_opt"
    for _, r in dfo.iloc[entry_idx + 1 :].iterrows():
        lo, hi = float(r["low"]), float(r["high"])
        ts = pd.to_datetime(r["timestamp"]).to_pydatetime()
        if lo <= sl_level:
            exit_ts = ts
            exit_px = sl_level*0.995
            reason = "sl_day_low_opt"
            break
        if hi > udp:
            exit_ts = ts
            exit_px = float(r["close"]) * 0.995
            reason = "target_udp_opt"
            break

    if exit_ts is None:
        row["event_exit_fut_time"] = dfo.iloc[-1]["timestamp"].isoformat()
        row["exit_reason"] = reason
        return

    row["exit_fut_time"] = exit_ts.isoformat()
    row["event_exit_fut_time"] = exit_ts.isoformat()
    row["exit_reason"] = reason
    row["exit_opt_px"] = round(exit_px, 2)
    gp = float(exit_px) - ent_px
    row["gain_points"] = round(gp, 2)
    row["gain_pct"] = round((gp / ent_px) * 100.0, 2) if ent_px else ""


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument(
        "--futures",
        type=str,
        default=str(
            _REPO
            / "swing_reversal_system/data/historical/futures/Banknifty_Futures_Jan2023_Mar2026_merged.csv"
        ),
    )
    p.add_argument("--start", type=date.fromisoformat, required=True)
    p.add_argument("--end", type=date.fromisoformat, required=True)
    p.add_argument(
        "--output",
        type=str,
        default="",
        help="CSV path (default: data/backtests/rolling_extremes_setup3_{start}_{end}.csv)",
    )
    p.add_argument(
        "--session-token",
        type=str,
        default="",
        help="Breeze session id (default: BREEZE_SESSION_TOKEN env)",
    )
    p.add_argument(
        "--noop",
        action="store_true",
        help="Options: local CSVs only (no Breeze); same as main backtest with no broker",
    )
    p.add_argument(
        "--option-extra-calendar-days-before",
        type=int,
        default=1,
        help="Prior calendar days for option load (same as main backtest default)",
    )
    args = p.parse_args()

    token = (args.session_token or os.environ.get("BREEZE_SESSION_TOKEN", "")).strip()
    if args.noop or not token:
        broker_for_options = None
        breeze_note = "local_only" if args.noop else "local_only_no_token"
    else:
        broker_for_options = BreezeBrokerDataProvider(session_token=token)
        breeze_note = "breeze_when_needed"

    out = args.output or str(
        _REPO
        / "swing_reversal_system/data/backtests"
        / f"rolling_extremes_setup3_{args.start}_{args.end}.csv"
    )
    Path(out).parent.mkdir(parents=True, exist_ok=True)

    df, _ = load_futures_ohlc_csv(args.futures, validate=False)
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    mask = (df["timestamp"].dt.date >= args.start) & (df["timestamp"].dt.date <= args.end)
    df = df.loc[mask].sort_values("timestamp").reset_index(drop=True)
    if df.empty:
        raise SystemExit("No futures rows in range")

    # Stream per-day so we don't have to build/keep the whole event list in RAM.
    # Also reduces how long we wait before option downloads start.
    eps = 1e-9
    opt_cache: dict[_CacheKey, pd.DataFrame] = {}

    fieldnames = [
        "day",
        "side",
        "ref_time",
        "ref_close",
        "strike",
        "ldp",
        "udp",
        "sl_index_level",
        "entry_fut_time",
        "exit_fut_time",
        "event_exit_fut_time",
        "exit_reason",
        "entry_opt_px",
        "exit_opt_px",
        "gain_points",
        "gain_pct",
        "expiry",
    ]

    total_rows = 0
    total_opt_keys_fetched = 0
    days = sorted(df["timestamp"].dt.date.unique())
    PROGRESS_EVERY_N_DAYS = 10

    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()

        for day_idx, d in enumerate(days, start=1):
            day_df = (
                df[df["timestamp"].dt.date == d]
                .sort_values("timestamp")
                .reset_index(drop=True)
            )
            if day_df.empty:
                continue

            # i-1 confirmation mode:
            # At candle i, we check whether candle i-1 is the day low/high till i.
            # This uses one extra candle to confirm the prior candle's status.
            min_low_upto_i = float("inf")
            max_high_upto_i = float("-inf")

            events_today: list[tuple[dict[str, Any], Optional[datetime], Optional[datetime]]] = []
            opt_keys_today: set[_CacheKey] = set()

            for i in range(len(day_df)):
                curr = day_df.iloc[i]
                lo_curr = float(curr["low"])
                hi_curr = float(curr["high"])
                # Update running extremes through current candle i.
                if lo_curr < min_low_upto_i:
                    min_low_upto_i = lo_curr
                if hi_curr > max_high_upto_i:
                    max_high_upto_i = hi_curr

                # We can only confirm candle i-1 once candle i exists.
                if i == 0:
                    continue

                prev = day_df.iloc[i - 1]
                ts_prev = _row_ts(prev)
                lo_prev = float(prev["low"])
                hi_prev = float(prev["high"])
                cl_prev = float(prev["close"])

                # If prev is day-low till i, emit CE using prev close/time.
                if lo_prev <= min_low_upto_i + eps:
                    base, ent, ext = _row_without_options(
                        trade_date=d,
                        side="CE",
                        ref_close=cl_prev,
                        activation_ts=ts_prev,
                        day_df=day_df,
                        setup_name="setup3",
                    )
                    events_today.append((base, ent, ext))
                    opt_keys_today.add(_CacheKey(d, int(base["strike"]), base["side"]))

                # If prev is day-high till i, emit PE using prev close/time.
                if hi_prev >= max_high_upto_i - eps:
                    base, ent, ext = _row_without_options(
                        trade_date=d,
                        side="PE",
                        ref_close=cl_prev,
                        activation_ts=ts_prev,
                        day_df=day_df,
                        setup_name="setup3",
                    )
                    events_today.append((base, ent, ext))
                    opt_keys_today.add(_CacheKey(d, int(base["strike"]), base["side"]))

            if not events_today:
                continue

            # Prefetch all needed option series for this day.
            for k in sorted(opt_keys_today, key=lambda x: (x.d, x.strike, x.side)):
                before_len = len(opt_cache)
                _get_option_5m_cached(
                    broker_for_options,
                    k.d,
                    k.strike,
                    k.side,
                    args.option_extra_calendar_days_before,
                    opt_cache,
                )
                # Only count if the cache grew (i.e. we actually downloaded/loaded it).
                if len(opt_cache) > before_len:
                    total_opt_keys_fetched += 1

            # Attach option prices + write rows.
            for base, ent, ext in events_today:
                _attach_option_prices(base, ent, ext, opt_cache)
                w.writerow(base)
                total_rows += 1

            if day_idx % PROGRESS_EVERY_N_DAYS == 0:
                print(
                    f"[progress] day={d} rows={total_rows} opt_keys_total={total_opt_keys_fetched}",
                    flush=True,
                )

    if total_rows == 0:
        raise SystemExit("No rolling extreme events")

    print("Rolling extremes Setup3 LDP/UDP backtest")
    print("Futures:", args.futures)
    print("Range:", args.start, "..", args.end)
    print("Rows:", total_rows)
    print("Options source:", breeze_note)
    print("Output:", out)


if __name__ == "__main__":
    main()
