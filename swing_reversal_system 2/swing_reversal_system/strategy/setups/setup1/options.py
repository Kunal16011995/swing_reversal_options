from __future__ import annotations

from typing import List, Optional, Any

from .options_phase1 import phase1_step
from .options_phase2 import phase2_step
from .options_phase3 import phase3_step


def feed_option_candle(engine, candle, option_candles) -> Optional[dict[str, Any]]:
    """
    Setup1 option-side processing.

    This is extracted from `SwingReversalEngine.feed_option_candle`, but split
    into Phase 1 / Phase 2 / Phase 3 modules for easier future edits.
    """
    # We must at least know which side/strike we are analysing, and where the swing started.
    if engine.setup.active_side is None or engine.setup.swing_time is None:
        return None

    # Buffer session bars before swing_time so Phase1 can use 09:15→swing_time;
    # do not run Phase1/2/3 until the swing bar or later.
    if candle.time < engine.setup.swing_time:
        option_candles.append(candle)
        engine.option_candles = option_candles
        _opt_cap = 220
        if len(engine.option_candles) > _opt_cap:
            engine.option_candles.pop(0)
        return None

    option_candles.append(candle)
    engine.option_candles = option_candles
    # Phase3 may reference prior session highs; keep enough 5m bars (same cap as Setup2).
    _opt_cap = 220
    if len(engine.option_candles) > _opt_cap:
        engine.option_candles.pop(0)

    # Phase 1 updates / breaker low / pending 15-min zone close.
    phase1_breached = phase1_step(engine, candle)
    if phase1_breached:
        # engine.reset_setup() was called
        return None

    # Phase 2 detection + activation (only if not already active).
    if not engine.setup.options_setup_active:
        phase2_step(engine, candle)

    # Phase 3 execution (if Phase2 active + protected_open present)
    return phase3_step(engine, candle)

