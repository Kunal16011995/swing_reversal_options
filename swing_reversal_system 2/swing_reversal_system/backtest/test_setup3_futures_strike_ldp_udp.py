#!/usr/bin/env python3
"""
Setup3-style index LDP/UDP test on BankNifty futures (5m).

**Activation modes**

1) ``day_extremes`` (default): **rolling** session extremes — walk 5m bars in time order.
   Whenever the session prints a **new** low (lower than all prior bars that day) → **CE**
   activation at that bar; ref = that bar's **close**, strike = floor(ref/100)*100.
   Whenever the session prints a **new** high → **PE** activation; ref = that bar's **close**,
   strike = ceil(ref/100)*100. So 9:15 sets first low/high; a lower low at 14:00 is another CE row.

   Use ``--eod-snapshot`` for the legacy behaviour: only the **last** bar that touches the
   day's min low (CE) and last bar that touches max high (PE), two rows per day.

   LDP/UDP from ``price_levels`` with ``setup_name="setup3"`` (UDP like setup2, LDP pi/1.9).

2) ``setup3_engine``: first ``seller_activated`` / ``buyer_activated`` from
   ``SwingReversalEngine(Setup3Rules())`` (previous behaviour).

**Index path (both legs):** after activation bar time, first bar with ``high > LDP`` → entry
at LDP; then first bar with ``high > UDP`` → exit at UDP (same-day futures only).

**Breeze:** with ``BREEZE_SESSION_TOKEN`` and ``--use-breeze`` (default: on if token set),
fetch 1m option OHLC for that strike/side for the session and report row count.

Usage (repo root):
  export BREEZE_SESSION_TOKEN=55177761
  python3 swing_reversal_system/backtest/test_setup3_futures_strike_ldp_udp.py \\
    --start 2026-02-25 --end 2026-03-27 --use-breeze
"""
from __future__ import annotations

import argparse
import os
import sys
import time as time_mod
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path

import pandas as pd

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from swing_reversal_system.data.futures_csv_loader import load_futures_ohlc_csv
from swing_reversal_system.strategy import Candle, SwingReversalEngine
from swing_reversal_system.strategy.market_setups import Setup3Rules
from swing_reversal_system.strategy import price_levels


def _row_to_candle(row) -> Candle:
    ts = row["timestamp"]
    if hasattr(ts, "to_pydatetime"):
        ts = ts.to_pydatetime()
    return Candle(
        time=ts,
        open=float(row["open"]),
        high=float(row["high"]),
        low=float(row["low"]),
        close=float(row["close"]),
        volume=float(row.get("volume", 0) or 0),
    )


@dataclass
class ActivationRecord:
    day: date
    kind: str  # CE / PE
    activation_time: datetime
    strike: int
    ref_close: float
    ldp: float
    udp: float
    entry_time: datetime | None
    exit_time: datetime | None
    outcome: str
    breeze_rows: int | None = None


def simulate_ldp_udp_path(
    day_df: pd.DataFrame,
    activation_time: datetime,
    ldp: float,
    udp: float,
) -> tuple[datetime | None, datetime | None, str]:
    """First bar after activation with high > LDP → enter LDP; then high > UDP → exit UDP."""
    after = day_df[day_df["timestamp"] > pd.Timestamp(activation_time)]
    entry_t = None
    for _, row in after.iterrows():
        if float(row["high"]) > ldp:
            entry_t = row["timestamp"]
            if hasattr(entry_t, "to_pydatetime"):
                entry_t = entry_t.to_pydatetime()
            break
    if entry_t is None:
        return None, None, "no_entry_high_above_ldp"
    rest = day_df[day_df["timestamp"] > pd.Timestamp(entry_t)]
    exit_t = None
    for _, row in rest.iterrows():
        if float(row["high"]) > udp:
            exit_t = row["timestamp"]
            if hasattr(exit_t, "to_pydatetime"):
                exit_t = exit_t.to_pydatetime()
            break
    if exit_t is None:
        return entry_t, None, "entry_no_udp_exit_same_day"
    return entry_t, exit_t, "full_round_trip"


def breeze_probe_option(
    strike: int,
    day: date,
    token: str,
    option_type: str,
) -> int:
    from swing_reversal_system.backtest.providers import BreezeBrokerDataProvider

    prov = BreezeBrokerDataProvider(session_token=token)
    start = datetime.combine(day, time(9, 15))
    end = datetime.combine(day, time(15, 30))
    df = prov.get_option_ohlc(strike, option_type, start, end)
    time_mod.sleep(0.12)
    return 0 if df is None or df.empty else len(df)


def day_extreme_bar(day_df: pd.DataFrame, *, which: str) -> pd.Series:
    """Last bar that prints session low (which='low') or session high (which='high')."""
    if which == "low":
        m = day_df["low"].min()
        hit = day_df[day_df["low"] <= m + 1e-9]
    else:
        m = day_df["high"].max()
        hit = day_df[day_df["high"] >= m - 1e-9]
    return hit.iloc[-1]


def _ts_to_dt(ts) -> datetime:
    if hasattr(ts, "to_pydatetime"):
        return ts.to_pydatetime()
    return ts


def run_day_extremes(
    days: list,
    df: pd.DataFrame,
    token: str,
    use_breeze: bool,
    *,
    eod_snapshot: bool,
    breeze_max_calls: int | None,
) -> list[ActivationRecord]:
    if eod_snapshot:
        return _run_day_extremes_eod(days, df, token, use_breeze)
    return _run_day_extremes_intraday(days, df, token, use_breeze, breeze_max_calls or 0)


def _run_day_extremes_eod(
    days: list,
    df: pd.DataFrame,
    token: str,
    use_breeze: bool,
) -> list[ActivationRecord]:
    records: list[ActivationRecord] = []
    for d in days:
        day_df = df[df["timestamp"].dt.date == d].copy()
        if day_df.empty:
            continue

        low_row = day_extreme_bar(day_df, which="low")
        ts_low = _ts_to_dt(low_row["timestamp"])
        ref_ce = float(low_row["close"])
        strike_ce = int(ref_ce // 100) * 100
        ldp_ce = price_levels.ldp_from_pattern_close(ref_ce, ref_date=d, setup_name="setup3")
        udp_ce = price_levels.udp_from_pattern_close(ref_ce, ref_date=d, setup_name="setup3")
        ent, ext, out = simulate_ldp_udp_path(day_df, ts_low, ldp_ce, udp_ce)
        br_ce = breeze_probe_option(strike_ce, d, token, "CE") if use_breeze and token else None
        records.append(
            ActivationRecord(
                day=d,
                kind="CE",
                activation_time=ts_low,
                strike=strike_ce,
                ref_close=ref_ce,
                ldp=ldp_ce,
                udp=udp_ce,
                entry_time=ent,
                exit_time=ext,
                outcome=out,
                breeze_rows=br_ce,
            )
        )

        high_row = day_extreme_bar(day_df, which="high")
        ts_high = _ts_to_dt(high_row["timestamp"])
        ref_pe = float(high_row["close"])
        strike_pe = int((ref_pe + 99) // 100) * 100
        ldp_pe = price_levels.ldp_from_pattern_close(ref_pe, ref_date=d, setup_name="setup3")
        udp_pe = price_levels.udp_from_pattern_close(ref_pe, ref_date=d, setup_name="setup3")
        entp, extp, outp = simulate_ldp_udp_path(day_df, ts_high, ldp_pe, udp_pe)
        br_pe = breeze_probe_option(strike_pe, d, token, "PE") if use_breeze and token else None
        records.append(
            ActivationRecord(
                day=d,
                kind="PE",
                activation_time=ts_high,
                strike=strike_pe,
                ref_close=ref_pe,
                ldp=ldp_pe,
                udp=udp_pe,
                entry_time=entp,
                exit_time=extp,
                outcome=outp,
                breeze_rows=br_pe,
            )
        )
    return records


def _run_day_extremes_intraday(
    days: list,
    df: pd.DataFrame,
    token: str,
    use_breeze: bool,
    breeze_max_calls: int,
) -> list[ActivationRecord]:
    """Each new session low → CE; each new session high → PE (ref = that bar's close)."""
    eps = 1e-9
    records: list[ActivationRecord] = []
    budget = max(0, breeze_max_calls)
    for d in days:
        day_df = df[df["timestamp"].dt.date == d].sort_values("timestamp").reset_index(drop=True)
        if day_df.empty:
            continue

        for i in range(len(day_df)):
            row = day_df.iloc[i]
            before = day_df.iloc[:i]
            min_low_before = float(before["low"].min()) if i > 0 else float("inf")
            max_high_before = float(before["high"].max()) if i > 0 else float("-inf")
            lo, hi, ref_c = float(row["low"]), float(row["high"]), float(row["close"])
            ts = _ts_to_dt(row["timestamp"])

            if lo < min_low_before - eps:
                strike_ce = int(ref_c // 100) * 100
                ldp_ce = price_levels.ldp_from_pattern_close(ref_c, ref_date=d, setup_name="setup3")
                udp_ce = price_levels.udp_from_pattern_close(ref_c, ref_date=d, setup_name="setup3")
                ent, ext, out = simulate_ldp_udp_path(day_df, ts, ldp_ce, udp_ce)
                br_ce = None
                if use_breeze and token and budget > 0:
                    br_ce = breeze_probe_option(strike_ce, d, token, "CE")
                    budget -= 1
                records.append(
                    ActivationRecord(
                        day=d,
                        kind="CE",
                        activation_time=ts,
                        strike=strike_ce,
                        ref_close=ref_c,
                        ldp=ldp_ce,
                        udp=udp_ce,
                        entry_time=ent,
                        exit_time=ext,
                        outcome=out,
                        breeze_rows=br_ce,
                    )
                )

            if hi > max_high_before + eps:
                strike_pe = int((ref_c + 99) // 100) * 100
                ldp_pe = price_levels.ldp_from_pattern_close(ref_c, ref_date=d, setup_name="setup3")
                udp_pe = price_levels.udp_from_pattern_close(ref_c, ref_date=d, setup_name="setup3")
                entp, extp, outp = simulate_ldp_udp_path(day_df, ts, ldp_pe, udp_pe)
                br_pe = None
                if use_breeze and token and budget > 0:
                    br_pe = breeze_probe_option(strike_pe, d, token, "PE")
                    budget -= 1
                records.append(
                    ActivationRecord(
                        day=d,
                        kind="PE",
                        activation_time=ts,
                        strike=strike_pe,
                        ref_close=ref_c,
                        ldp=ldp_pe,
                        udp=udp_pe,
                        entry_time=entp,
                        exit_time=extp,
                        outcome=outp,
                        breeze_rows=br_pe,
                    )
                )
    return records


def run_setup3_engine(
    days: list,
    df: pd.DataFrame,
    token: str,
    use_breeze: bool,
    probe_budget: int,
) -> list[ActivationRecord]:
    records: list[ActivationRecord] = []
    budget = max(0, probe_budget)
    for d in days:
        day_df = df[df["timestamp"].dt.date == d].copy()
        eng = SwingReversalEngine(setup_rules=Setup3Rules())
        activation: ActivationRecord | None = None

        for _, row in day_df.iterrows():
            ev = eng.feed_futures_candle(_row_to_candle(row))
            if ev is None:
                continue
            if ev.kind == "seller_activated":
                ref = eng.setup.bottom_most_candle
                ref_close = float(ref.close) if ref is not None else float(row["close"])
                ldp = price_levels.ldp_from_pattern_close(ref_close, ref_date=d, setup_name="setup3")
                udp = price_levels.udp_from_pattern_close(ref_close, ref_date=d, setup_name="setup3")
                ent, ext, out = simulate_ldp_udp_path(day_df, ev.activation_time, ldp, udp)
                br = None
                if budget > 0 and use_breeze and token:
                    br = breeze_probe_option(ev.strike, d, token, "CE")
                    budget -= 1
                activation = ActivationRecord(
                    day=d,
                    kind="CE",
                    activation_time=ev.activation_time,
                    strike=int(ev.strike),
                    ref_close=ref_close,
                    ldp=ldp,
                    udp=udp,
                    entry_time=ent,
                    exit_time=ext,
                    outcome=out,
                    breeze_rows=br,
                )
                break
            if ev.kind == "buyer_activated":
                ref = eng.setup.topmost_candle
                ref_close = float(ref.close) if ref is not None else float(row["close"])
                ldp = price_levels.ldp_from_pattern_close(ref_close, ref_date=d, setup_name="setup3")
                udp = price_levels.udp_from_pattern_close(ref_close, ref_date=d, setup_name="setup3")
                ent, ext, out = simulate_ldp_udp_path(day_df, ev.activation_time, ldp, udp)
                br = None
                if budget > 0 and use_breeze and token:
                    br = breeze_probe_option(ev.strike, d, token, "PE")
                    budget -= 1
                activation = ActivationRecord(
                    day=d,
                    kind="PE",
                    activation_time=ev.activation_time,
                    strike=int(ev.strike),
                    ref_close=ref_close,
                    ldp=ldp,
                    udp=udp,
                    entry_time=ent,
                    exit_time=ext,
                    outcome=out,
                    breeze_rows=br,
                )
                break

        if activation:
            records.append(activation)
    return records


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--futures", type=str, default=str(_REPO / "swing_reversal_system/data/historical/futures/Banknifty_Futures_Jan2023_Mar2026_merged.csv"))
    p.add_argument("--start", type=date.fromisoformat, required=True)
    p.add_argument("--end", type=date.fromisoformat, required=True)
    p.add_argument(
        "--activation",
        choices=("day_extremes", "setup3_engine"),
        default="day_extremes",
        help="day_extremes: rolling new low/high per bar (default) or --eod-snapshot; setup3_engine: engine",
    )
    p.add_argument(
        "--eod-snapshot",
        action="store_true",
        help="day_extremes only: one CE + one PE per day (last bar at min low / max high), not rolling",
    )
    p.add_argument(
        "--use-breeze",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Fetch Breeze 1m option OHLC per row (default: True if BREEZE_SESSION_TOKEN set)",
    )
    p.add_argument(
        "--breeze-max-calls",
        type=int,
        default=None,
        help="day_extremes rolling only: max Breeze probes (default 0 = skip Breeze; use large N for all rows)",
    )
    p.add_argument(
        "--breeze-probe-days",
        type=int,
        default=0,
        help="setup3_engine only: probe Breeze for first N calendar days with activation (0=all when use-breeze)",
    )
    args = p.parse_args()

    df, _report = load_futures_ohlc_csv(args.futures, validate=False)
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    mask = (df["timestamp"].dt.date >= args.start) & (df["timestamp"].dt.date <= args.end)
    df = df.loc[mask].sort_values("timestamp").reset_index(drop=True)
    if df.empty:
        raise SystemExit("No futures rows in range")

    token = os.environ.get("BREEZE_SESSION_TOKEN", "").strip()
    use_breeze = args.use_breeze if args.use_breeze is not None else bool(token)

    days = sorted(df["timestamp"].dt.date.unique())

    if args.activation == "day_extremes":
        breeze_mc = args.breeze_max_calls
        if breeze_mc is None and not args.eod_snapshot:
            breeze_mc = 0
        records = run_day_extremes(
            days,
            df,
            token,
            use_breeze,
            eod_snapshot=args.eod_snapshot,
            breeze_max_calls=breeze_mc,
        )
        if args.eod_snapshot:
            mode_note = "day_extremes EOD (last bar at session min low / max high)"
        else:
            mode_note = "day_extremes rolling (new session low → CE, new session high → PE)"
    else:
        records = run_setup3_engine(days, df, token, use_breeze, args.breeze_probe_days)
        mode_note = "setup3_engine (first CE/PE activation per day)"

    print("Mode:", mode_note)
    print("Futures load:", args.futures)
    print("Range:", args.start, "..", args.end, "| 5m rows:", len(df))
    print("Trading days:", len(days))
    print("Result rows:", len(records))
    print("Breeze:", "on" if use_breeze and token else ("off (no token)" if not token else "off"))
    print()

    rows = []
    for r in records:
        rows.append(
            {
                "day": str(r.day),
                "side": r.kind,
                "strike": r.strike,
                "ref_close": round(r.ref_close, 2),
                "LDP": round(r.ldp, 2),
                "UDP": round(r.udp, 2),
                "act_time": r.activation_time.strftime("%H:%M"),
                "entry_t": r.entry_time.strftime("%H:%M") if r.entry_time else "",
                "exit_t": r.exit_time.strftime("%H:%M") if r.exit_time else "",
                "outcome": r.outcome,
                "idx_pts_udp_ldp": round(r.udp - r.ldp, 2) if r.udp > r.ldp else "",
                "breeze_1m_rows": r.breeze_rows if r.breeze_rows is not None else "",
            }
        )
    out_df = pd.DataFrame(rows)
    if not out_df.empty:
        pd.set_option("display.max_rows", 200)
        pd.set_option("display.width", 220)
        print(out_df.to_string(index=False))
    else:
        print("No records.")

    if use_breeze and not token:
        print("\nNote: --use-breeze but BREEZE_SESSION_TOKEN missing; set token to fetch options.", flush=True)


if __name__ == "__main__":
    main()
