from __future__ import annotations

from ... import price_levels
from ...patterns import PATTERN_SWING_IS_HAMMER


def phase1_step(engine, candle) -> bool:
    """
    Phase 1: option structure before Phase 2.

    Setup2 uses session day-to-current-bar anchor (`phase1_anchor="day_session"`).

    Returns:
      - True if Phase 1 breached and engine state was reset (caller should return None).
      - False otherwise.
    """
    # Setup2 custom Phase1 handling (same repair workflow as Setup3):
    # - low-side only (phase1_protected_low)
    # - late breach (after swing + 3 candles) does not immediately reset
    # - wait for reclaim to midpoint ((p1_low + LDP)/2)
    # - on reclaim, update p1_low to the lowest breached low seen in waiting window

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

    lvl = engine.setup.phase1_protected_low
    if lvl is None:
        return False
    lvl = float(lvl)

    # Ongoing repair window: track lowest low after breach and wait for midpoint reclaim.
    if engine.setup.phase1_low_repair_pending:
        cur_min = engine.setup.phase1_low_repair_min_low
        if cur_min is None or candle.low < cur_min:
            engine.setup.phase1_low_repair_min_low = float(candle.low)
            engine.setup.phase1_low_repair_anchor_candle = candle
        mid = engine.setup.phase1_low_repair_midpoint
        if mid is not None and candle.high >= mid:
            # Reclaim confirmed: reseed Phase1/Phase2 using the lowest breached candle.
            anchor = engine.setup.phase1_low_repair_anchor_candle
            if anchor is not None:
                engine.setup.phase1_protected_low = float(anchor.low)
                engine.setup.protected_open = float(anchor.low)
                engine.setup.higher_high_first_candle = anchor
                engine.setup.higher_high_second_candle = anchor
                engine.setup.option_swing_candle = anchor
                engine.setup.higher_high_pattern_type = PATTERN_SWING_IS_HAMMER
                engine.setup.structure_pattern_type = PATTERN_SWING_IS_HAMMER
                engine.setup.structure_pattern_label = "ODR"
                zone_ref = float(anchor.close)
                ref_date = anchor.time
                engine.setup.zone_upper = price_levels.udp_from_pattern_close(
                    zone_ref, ref_date, setup_name=engine.rules.name
                )
                engine.setup.zone_lower = price_levels.ldp_from_pattern_close(
                    zone_ref, ref_date, setup_name=engine.rules.name
                )
                engine.setup.pending_15min_close_time = None
                engine.setup.phase2_zone_from_second_c_15min = False
                # Re-derive with new Phase2 references; restart Phase3 discovery.
                engine.setup.options_setup_active = True
                engine.setup.upper_level_reached = False
                engine.setup.phase3_active = False
                engine.setup.zone_breaking_candle = None
                engine._phase3_state = None
            engine.setup.phase1_low_repair_pending = False
            engine.setup.phase1_low_repair_midpoint = None
            engine.setup.phase1_low_repair_min_low = None
            engine.setup.phase1_low_repair_anchor_candle = None
        return False

    if not engine.setup.options_setup_active:
        return False

    # Start repair window only for late low breaches (after swing + first 3 candles).
    if candle.low < lvl:
        st = engine.setup.swing_time
        if st is not None:
            idx = sum(1 for c in engine.option_candles if c.time <= candle.time and c.time >= st) - 1
        else:
            idx = 9999
        if idx > 3:
            zl = engine.setup.zone_lower
            if zl is None:
                engine.reset_setup()
                return True
            midpoint = (lvl + float(zl)) / 2.0
            engine.setup.phase1_low_repair_pending = True
            engine.setup.phase1_low_repair_midpoint = midpoint
            engine.setup.phase1_low_repair_min_low = float(candle.low)
            engine.setup.phase1_low_repair_anchor_candle = candle

    return False
