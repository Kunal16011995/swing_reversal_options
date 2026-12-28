from __future__ import annotations

from typing import Optional
from datetime import timedelta

from ...patterns import (
    PATTERN_SWING_IS_HAMMER,
    PATTERN_SWING_BEFORE_HAMMER,
    coerce_915_futures_swing_pattern,
)
from ...phase1_levels import update_phase1_protection
from ... import price_levels


def _day_low_candle_before_swing(engine):
    """
    Return the option candle with the lowest low on swing day, up to swing_time + 10 minutes.
    Falls back to None if unavailable.
    """
    st = engine.setup.swing_time
    if st is None:
        return None
    day = st.date()
    window_end = st + timedelta(minutes=10)
    candidates = [
        c
        for c in engine.option_candles
        if c.time.date() == day and c.time <= window_end
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda c: (c.low, c.time))
def _detect_option_move_setup2(engine):
    """
    Setup2 pattern scan:
    - Keep only ODR / STR structural definitions.
    - Remove candle-colour requirements from pattern checks.
    - Ignore STER entirely for Setup2.
    """
    if engine.setup.swing_time is None or engine.setup.move_direction is None:
        return None

    from_swing = engine._option_candles_from_swing_time()
    if len(from_swing) < 3:
        return None

    recent = from_swing[-60:] if len(from_swing) > 60 else from_swing
    n = len(recent)
    if n < 3:
        return None

    interval = engine._infer_option_bar_interval(recent)

    # Scan consecutive triplets; first match wins.
    for i in range(1, n - 1):
        prev_c, curr_c, next_c = recent[i - 1], recent[i], recent[i + 1]
        if not engine._is_consecutive_triplet(prev_c, curr_c, next_c, interval):
            continue

        # ODR (no colour filter): swing candle IS hammer + higher-high.
        if (
            engine._is_hammer(curr_c)
            and curr_c.low <= prev_c.low
            and curr_c.low <= next_c.low
            and next_c.high > curr_c.high
        ):
            return (curr_c, next_c, PATTERN_SWING_IS_HAMMER, curr_c)

        # STR (no colour filter): swing before hammer + higher-high.
        if (
            engine._is_hammer(curr_c)
            and prev_c.low < curr_c.low
            and next_c.high > curr_c.high
        ):
            return (curr_c, next_c, PATTERN_SWING_BEFORE_HAMMER, prev_c)

    return None


def phase2_step(engine, candle) -> None:
    """
    Phase 2 pattern detection + activation for Setup1.

    Mutates `engine.setup` when an ODR/STR/STER pattern is found and validated.
    """
    if engine.setup.options_setup_active:
        return

    # Phase 2: Keep searching for (hammer + higher high) as long as Phase 1 is not broken.
    # We look from `phase2_search_from` (initially swing_time). When a pattern is invalidated
    # (protected broken), we advance `phase2_search_from` and keep searching.
    if engine.setup.phase2_search_from is None:
        interval = engine._infer_option_bar_interval(engine.option_candles)
        engine.setup.phase2_search_from = engine.setup.swing_time - interval

    # New Setup2 rule:
    # - Do not wait for HH pattern detection.
    # - Use option day-low candle prior to swing_time:
    #     phase2_close = day_low_candle.close
    #     protected_open = day_low_candle.low
    #     UDP/LDP from day_low_candle.close
    from_swing = engine._option_candles_from_swing_time()
    if not from_swing:
        return
    swing_candle = from_swing[0]
    phase2_ref_candle = _day_low_candle_before_swing(engine) or swing_candle
    # IMPORTANT: output `phase2_close` is sourced from `higher_high_first_candle.close`
    # in the backtest runner. To keep `phase2_close` consistent with your new rule,
    # we must anchor `higher_high_first_candle` to the *same* pre-swing day-low candle.
    first_c = phase2_ref_candle
    second_c = phase2_ref_candle
    pattern_type = PATTERN_SWING_IS_HAMMER

    # Pattern is valid - activate Phase 2.
    #
    # IMPORTANT (your rule): Phase 1 protected values are frozen only once a valid
    # Phase 2 structure is found for the first time.
    if (
        engine.setup.phase1_protected_low is None
        and engine.setup.phase1_protected_high is None
    ):
        update_phase1_protection(engine, candle)

    engine.setup.higher_high_first_candle = first_c
    engine.setup.higher_high_second_candle = second_c
    engine.setup.higher_high_pattern_type = pattern_type
    engine.setup.option_swing_candle = phase2_ref_candle

    # Futures structure classification mirrored from options pattern:
    # pattern_type 1 → ODR (Open Defence Rally)
    # pattern_type 2 → STR (Seller Trap Reversal)
    engine.setup.structure_pattern_type = pattern_type
    if pattern_type == PATTERN_SWING_IS_HAMMER:
        engine.setup.structure_pattern_label = "ODR"
    else:
        engine.setup.structure_pattern_label = "STR"

    engine.setup.options_setup_active = True
    engine.setup.upper_level_reached = False

    # Per requested rule, protected level is the day-low candle low (pre-swing).
    engine.setup.protected_open = phase2_ref_candle.low
    engine.setup.phase2_zone_from_second_c_15min = False
    engine.setup.pending_15min_close_time = None
    zone_ref = float(phase2_ref_candle.close)
    ref_date = phase2_ref_candle.time
    engine.setup.zone_upper = price_levels.udp_from_pattern_close(
        zone_ref, ref_date, setup_name=engine.rules.name
    )
    engine.setup.zone_lower = price_levels.ldp_from_pattern_close(
        zone_ref, ref_date, setup_name=engine.rules.name
    )

