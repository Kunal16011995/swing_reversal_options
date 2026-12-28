"""
Phase 1 option protection levels (CE: floor / PE: floor).

- swing_window (Setup 1): min option low from session open (09:15) on the swing
  candle's calendar day through the futures swing_time bar inclusive (fixed once
  swing_time is known; does not extend with later bars).
- day_session: recompute from session open (09:15) on the activation session date
  through the current bar (Setup 2).
"""

from __future__ import annotations

from datetime import time as time_cls


def _in_session(c) -> bool:
    return c.time.time() >= time_cls(9, 15)


def _option_window_for_phase1(engine, candle) -> list:
    """Bars to aggregate for Phase 1 protection (option_candles already includes `candle`)."""
    anchor = getattr(engine.rules, "phase1_anchor", "swing_window")
    opt = engine.option_candles
    if anchor == "day_session":
        # From **activation session date** through `candle` (can span calendar days) so
        # levels built on e.g. 25 Feb still apply on 26 Feb until reset (matches multi-day charts).
        act = engine.setup.activation_time
        anchor_day = act.date() if act is not None else candle.time.date()
        return [
            c
            for c in opt
            if c.time.date() >= anchor_day
            and c.time <= candle.time
            and _in_session(c)
        ]
    # swing_window: session 09:15 through swing_time (same calendar day as swing)
    st = engine.setup.swing_time
    if st is None:
        return []
    day = st.date()
    return [
        c
        for c in opt
        if c.time.date() == day and _in_session(c) and c.time <= st
    ]


def update_phase1_protection(engine, candle) -> None:
    """Refresh phase1 protected levels from the active window."""
    side = engine.setup.active_side
    anchor = getattr(engine.rules, "phase1_anchor", "swing_window")
    window = _option_window_for_phase1(engine, candle)
    if side == "CE":
        lows = [c.low for c in window]
        engine.setup.phase1_protected_low = min(lows) if lows else None
        engine.setup.phase1_protected_high = None
    elif side == "PE":
        # PE uses the same low-floor protection as CE for both anchors.
        lows = [c.low for c in window]
        engine.setup.phase1_protected_low = min(lows) if lows else None
        engine.setup.phase1_protected_high = None
    else:
        engine.setup.phase1_protected_low = None
        engine.setup.phase1_protected_high = None


def phase1_breached_this_bar(engine, candle) -> bool:
    """
    Compare current bar against Phase 1 levels *before* folding this bar into the window,
    then refresh levels including this bar (caller should call update after, or we do both here).
    """
    prev_pl = engine.setup.phase1_protected_low
    prev_ph = engine.setup.phase1_protected_high
    update_phase1_protection(engine, candle)
    off = engine.rules.protected_breach_offset
    if engine.setup.active_side == "CE" and prev_pl is not None and candle.low < prev_pl - off:
        return True
    if engine.setup.active_side == "PE":
        if prev_pl is not None and candle.low < prev_pl - off:
            return True
    return False
