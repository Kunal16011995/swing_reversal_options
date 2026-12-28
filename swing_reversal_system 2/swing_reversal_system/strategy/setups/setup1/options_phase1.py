from __future__ import annotations

from datetime import time as time_cls

from ... import price_levels
from ...phase1_levels import _in_session


def phase1_step(engine, candle) -> bool:
    """
    Phase 1: option structure before Phase 2.

    Setup1 uses swing-window anchor (see `rules.phase1_anchor` on BaseSetupRules).

    Returns:
      - True if Phase 1 breached and engine state was reset (caller should return None).
      - False otherwise.
    """
    # Setup1 Phase1 protection needs to be "sticky" for the re-anchor rule:
    # phase1_levels.update_phase1_protection() rebuilds the level from the original
    # swing_time window (<= swing_time). That would overwrite our re-anchor on
    # candles after the swing. So we manage protection directly here.

    if engine.setup.swing_time is None:
        return False

    # Initialize once from the swing_window (09:15..swing_time) and then keep updating
    # only when newer lows break it.
    if engine.setup.phase1_protected_low is None:
        st = engine.setup.swing_time
        window = [
            c
            for c in engine.option_candles
            if c.time.date() == st.date() and _in_session(c) and c.time <= st
        ]
        if window:
            engine.setup.phase1_protected_low = min(float(c.low) for c in window)
            engine.setup.phase1_protected_high = None

    prev_pl = engine.setup.phase1_protected_low
    if prev_pl is not None and float(candle.low) < float(prev_pl):
        # Treat the breach candle as the new Phase1 breaker low.
        engine.setup.phase1_protected_low = float(candle.low)

        # Restart Phase2 scanning from the breach candle (until futures swing-open
        # breach exits the option walk).
        if not engine.setup.phase3_active:
            engine.setup.options_setup_active = False
            engine.setup.upper_level_reached = False
            engine.setup.pending_15min_close_time = None
            engine.setup.phase2_zone_from_second_c_15min = False
            engine.setup.protected_open = None
            engine.setup.zone_upper = None
            engine.setup.zone_lower = None
            engine.setup.higher_high_first_candle = None
            engine.setup.higher_high_second_candle = None
            engine.setup.higher_high_pattern_type = None
            engine.setup.option_swing_candle = None
            engine.setup.phase2_search_from = candle.time

    # Phase 1 zone update (15-min close rule) - only when Phase 2 setup is active.
    if engine.setup.options_setup_active and engine.setup.pending_15min_close_time is not None:
        if candle.time >= engine.setup.pending_15min_close_time:
            if (
                engine.setup.phase2_zone_from_second_c_15min
                and engine.setup.higher_high_second_candle is not None
            ):
                agg = engine._build_15min_candle_for(
                    engine.setup.higher_high_second_candle.time
                )
                if agg is not None:
                    zone_ref = float(agg.close)
                    ref_date = engine.setup.higher_high_second_candle.time
                else:
                    zone_ref = float(candle.close)
                    ref_date = candle.time
                engine.setup.phase2_zone_from_second_c_15min = False
            else:
                zone_ref = float(candle.close)
                ref_date = candle.time
            engine.setup.zone_upper = price_levels.udp_from_pattern_close(
                zone_ref, ref_date, setup_name=engine.rules.name
            )
            engine.setup.zone_lower = price_levels.ldp_from_pattern_close(
                zone_ref, ref_date, setup_name=engine.rules.name
            )
            engine.setup.pending_15min_close_time = None

    return False
