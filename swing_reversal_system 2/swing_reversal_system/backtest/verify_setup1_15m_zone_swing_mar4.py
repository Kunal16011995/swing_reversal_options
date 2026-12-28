#!/usr/bin/env python3
"""
One-off: verify whether Setup1 zone/UDP for a specific activation uses 15m aggregate
vs 5m hammer close (Mar 2026 10:20 swing, 58900 PE — same shape as backtest row).

Run from repo root:
  python3 swing_reversal_system/backtest/verify_setup1_15m_zone_swing_mar4.py
"""
from __future__ import annotations

import os
import sys
from datetime import date, datetime
from typing import Any, Dict, List, Optional

import pandas as pd

_repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _repo not in sys.path:
    sys.path.insert(0, _repo)

from swing_reversal_system.backtest.banknifty_swing_reversal_backtest import (
    _analyze_activation_with_options,
    _derive_udp_ldp,
    _seed_futures_915_through_925_for_first_15m_odr_str,
    _setup_rules_for_regime,
    _load_option_dataframe_for_activation,
)
from swing_reversal_system.backtest.providers import NoopBrokerDataProvider
from swing_reversal_system.strategy import price_levels
from swing_reversal_system.strategy.swing_reversal_engine import Candle, SwingReversalEngine


def _replay_with_zone_trace() -> Dict[str, Any]:
    trade_date = date(2026, 3, 4)
    swing_time = datetime(2026, 3, 4, 10, 20, 0)
    activation_time = datetime(2026, 3, 4, 11, 0, 0)
    strike = 58900
    side = "PE"

    df_option = _load_option_dataframe_for_activation(
        trade_date,
        strike,
        side,
        NoopBrokerDataProvider(),
        option_extra_calendar_days_before=1,
    )
    if df_option is None or df_option.empty:
        return {"error": "no_option_data"}

    engine = SwingReversalEngine(
        setup_rules=_setup_rules_for_regime(
            "setup1",
            min_move_points=100.0,
            setup1_odr_str_from_first_15m_at_925=True,
        )
    )
    engine.setup.active_side = side
    engine.setup.selected_strike = strike
    engine.setup.activation_time = activation_time
    engine.setup.swing_time = swing_time
    engine.setup.move_direction = "down"
    engine.setup.seller_activated = False
    engine.setup.buyer_activated = True

    _seed_futures_915_through_925_for_first_15m_odr_str(engine, None, trade_date)

    option_candles: List[Candle] = []
    target_snap: Optional[Dict[str, Any]] = None
    zone_filled: Optional[Dict[str, Any]] = None
    second_c_time: Optional[datetime] = None

    for _, row in df_option.iterrows():
        ts = row["timestamp"]
        ts_dt = ts.to_pydatetime() if hasattr(ts, "to_pydatetime") else pd.to_datetime(ts).to_pydatetime()
        opt = Candle(
            ts_dt,
            float(row["open"]),
            float(row["high"]),
            float(row["low"]),
            float(row["close"]),
            float(row.get("volume", 0) or 0),
        )
        if opt.time < swing_time:
            option_candles.append(opt)
            continue

        before_p2 = engine.setup.options_setup_active
        engine.feed_option_candle(opt, option_candles)
        after_p2 = engine.setup.options_setup_active

        if (not before_p2) and after_p2:
            hh = engine.setup.higher_high_first_candle
            sc = engine.setup.higher_high_second_candle
            if hh and hh.time == datetime(2026, 3, 5, 11, 10, 0):
                prev = engine._prev_candle_to(hh)
                use15 = engine._use_15min_zone_for_higher_high(hh)
                second_c_time = sc.time if sc is not None else None
                target_snap = {
                    "hammer_time": hh.time.isoformat(),
                    "hammer_close_5m": float(hh.close),
                    "second_c_time": sc.time.isoformat() if sc else None,
                    "use_15min_zone_branch": bool(use15),
                    "pending_15min_close_time": engine.setup.pending_15min_close_time.isoformat()
                    if engine.setup.pending_15min_close_time
                    else None,
                    "prev_for_55_time": prev.time.isoformat() if prev else None,
                }

        if (
            target_snap is not None
            and zone_filled is None
            and engine.setup.zone_upper is not None
            and engine.setup.pending_15min_close_time is None
            and engine.setup.phase2_zone_from_second_c_15min is False
        ):
            agg_at_fill = (
                engine._build_15min_candle_for(second_c_time)
                if second_c_time is not None
                else None
            )
            ref_date = second_c_time or opt.time
            udp_from_agg = (
                float(
                    price_levels.udp_from_pattern_close(
                        float(agg_at_fill.close), ref_date, setup_name=engine.rules.name
                    )
                )
                if agg_at_fill is not None
                else None
            )
            zone_filled = {
                "first_bar_with_zone_time": opt.time.isoformat(),
                "zone_upper": float(engine.setup.zone_upper),
                "zone_lower": float(engine.setup.zone_lower),
                "15m_agg_close_at_zone_fill": float(agg_at_fill.close) if agg_at_fill else None,
                "udp_from_that_agg_same_ref_date": udp_from_agg,
            }

    hammer_close = target_snap["hammer_close_5m"] if target_snap else None
    agg_close = zone_filled.get("15m_agg_close_at_zone_fill") if zone_filled else None
    ref_date = (
        datetime.fromisoformat(target_snap["second_c_time"])
        if target_snap and target_snap.get("second_c_time")
        else activation_time
    )
    udp_hammer, ldp_hammer = (
        _derive_udp_ldp(hammer_close, ref_date, setup_name="setup1")
        if hammer_close is not None
        else (None, None)
    )
    udp_agg, ldp_agg = (
        _derive_udp_ldp(agg_close, ref_date, setup_name="setup1")
        if agg_close is not None
        else (None, None)
    )

    out: Dict[str, Any] = {"target_phase2": target_snap, "zone_filled": zone_filled}
    if zone_filled and target_snap:
        zu = zone_filled["zone_upper"]
        out["engine_zone_matches_15m_derived"] = (
            agg_close is not None and udp_agg is not None and abs(zu - udp_agg) < 0.01
        )
        out["engine_zone_matches_5m_hammer_derived"] = (
            hammer_close is not None
            and udp_hammer is not None
            and abs(zu - udp_hammer) < 0.01
        )
    return out


def main() -> None:
    summary = _analyze_activation_with_options(
        trade_date=date(2026, 3, 4),
        swing_time=datetime(2026, 3, 4, 10, 20, 0),
        activation_time=datetime(2026, 3, 4, 11, 0, 0),
        strike=58900,
        side="PE",
        direction=None,
        broker_provider=NoopBrokerDataProvider(),
        setup_name="setup1",
        option_extra_calendar_days_before=1,
        futures_day_df=None,
        setup1_odr_str_from_first_15m_at_925=True,
    )
    trace = _replay_with_zone_trace()

    print("=== Backtest phase_summary (CSV-style) ===")
    print("phase2_close:", summary.get("phase2_close"))
    print("udp / ldp:", summary.get("udp"), "/", summary.get("ldp"))

    print("\n=== Engine replay (11:10 hammer leg) ===")
    if trace.get("error"):
        print(trace)
        return
    print("target_phase2:", trace.get("target_phase2"))
    print("zone_filled:", trace.get("zone_filled"))
    print("engine_zone_matches_15m_derived:", trace.get("engine_zone_matches_15m_derived"))
    print("engine_zone_matches_5m_hammer_derived:", trace.get("engine_zone_matches_5m_hammer_derived"))

    print("\n=== Conclusion ===")
    if trace.get("engine_zone_matches_15m_derived"):
        print(
            "Zone upper in engine matches UDP derived from **15m aggregate close** "
            "(same bucket as second_c), not from 5m hammer close alone."
        )
    elif trace.get("engine_zone_matches_5m_hammer_derived"):
        print("Zone upper matches 5m hammer-derived UDP (15m path not used for zone).")
    else:
        print("Could not match zone to either hypothesis (check trace / rounding).")


if __name__ == "__main__":
    main()
