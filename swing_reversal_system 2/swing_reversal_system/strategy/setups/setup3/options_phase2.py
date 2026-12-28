from __future__ import annotations

from typing import Optional

from ...patterns import (
    PATTERN_SWING_IS_HAMMER,
    PATTERN_SWING_BEFORE_HAMMER,
    PATTERN_SWING_IS_STER,
    coerce_915_futures_swing_pattern,
)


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

    result = engine._detect_option_move()
    if result is None:
        return

    first_c, second_c, pattern_type, swing_candle = result
    pattern_type, swing_candle = coerce_915_futures_swing_pattern(
        engine.setup.swing_time, pattern_type, first_c, swing_candle
    )

    if not engine._is_hammer(first_c):
        return

    # Determine protected level for immediate validation.
    if pattern_type == PATTERN_SWING_IS_HAMMER:
        protected_level = first_c.low
    elif pattern_type == PATTERN_SWING_BEFORE_HAMMER:
        protected_level = first_c.open
    else:
        protected_level = first_c.low

    # If it does, reject this pattern and skip past it so we can try the next pair.
    if second_c.low < protected_level - engine.rules.protected_breach_offset:
        engine.setup.phase2_search_from = second_c.time
        return

    # Pattern is valid - activate Phase 2
    engine.setup.higher_high_first_candle = first_c
    engine.setup.higher_high_second_candle = second_c
    engine.setup.higher_high_pattern_type = pattern_type
    engine.setup.option_swing_candle = swing_candle

    # Futures structure classification mirrored from options pattern:
    # pattern_type 1 → ODR (Open Defence Rally)
    # pattern_type 2 → STR (Seller Trap Reversal)
    # pattern_type 3 → STER (Seller Exhaustion Reversal)
    engine.setup.structure_pattern_type = pattern_type
    if pattern_type == PATTERN_SWING_IS_HAMMER:
        engine.setup.structure_pattern_label = "ODR"
    elif pattern_type == PATTERN_SWING_BEFORE_HAMMER:
        engine.setup.structure_pattern_label = "STR"
    else:
        engine.setup.structure_pattern_label = "STER"

    engine.setup.options_setup_active = True
    engine.setup.upper_level_reached = False

    # Protection:
    # - For ODR, always protect the LOW of first_c (regardless of colour)
    # - For STR/STER, keep existing behaviour (GREEN → open, RED → low)
    if pattern_type == PATTERN_SWING_IS_HAMMER:
        engine.setup.protected_open = first_c.low
    else:
        is_red = first_c.close < first_c.open
        engine.setup.protected_open = first_c.low if is_red else first_c.open

    # Zone: 55% recovery (ODR/STR/STER); if fail → 15m aggregate of second_c slot for UDP/LDP.
    engine._apply_phase2_zone_udp_ldp(first_c, second_c, candle)

