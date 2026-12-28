from __future__ import annotations

from enum import IntEnum
from typing import Protocol

from .candle_utils import (
    is_green,
    is_red,
    body,
    lower_wick,
)


class CandleLike(Protocol):
    open: float
    high: float
    low: float
    close: float


class PatternType(IntEnum):
    """
    Structural pattern types used for both futures and options:

    1 → SWING_IS_HAMMER  (ODR – swing low/high IS the hammer/first HH)
    2 → SWING_BEFORE_HAMMER (STR – swing is candle BEFORE hammer)
    3 → SWING_IS_STER   (STER – red exhaustion at swing)
    """

    SWING_IS_HAMMER = 1
    SWING_BEFORE_HAMMER = 2
    SWING_IS_STER = 3


# Backwards-compatible aliases for existing integer constants:
PATTERN_SWING_IS_HAMMER: int = PatternType.SWING_IS_HAMMER
PATTERN_SWING_BEFORE_HAMMER: int = PatternType.SWING_BEFORE_HAMMER
PATTERN_SWING_IS_STER: int = PatternType.SWING_IS_STER


def coerce_915_futures_swing_pattern(
    swing_time,
    pattern_type: int,
    first_c,
    swing_candle,
):
    """
    When the **futures** move is anchored on the session **09:15** or **09:25** bar, treat
    Phase 2 structure as **ODR / swing-is-hammer** only: never **STR** (swing-before-hammer
    / SLSTR).

    If the scanner matched STR, remap to ODR: hammer candle is the option swing, and
    downstream protection uses ODR rules (e.g. protect hammer low on Setup2).

    Returns ``(pattern_type, swing_candle)`` (possibly unchanged).
    """
    if swing_time is None:
        return pattern_type, swing_candle
    if swing_time.hour != 9 or swing_time.minute not in (15, 25):
        return pattern_type, swing_candle
    if int(pattern_type) != int(PATTERN_SWING_BEFORE_HAMMER):
        return pattern_type, swing_candle
    return int(PATTERN_SWING_IS_HAMMER), first_c


def is_odr(
    prev: CandleLike,
    curr: CandleLike,
    nxt: CandleLike,
    direction: str,
    require_hh: bool = True,
) -> bool:
    """
    ODR (Open Defence Rally) – UP structure:
      1) curr is the low between adjacent candles
      2) curr is a valid hammer (per shared hammer rules)
      3) prev is RED, curr is GREEN
      4) higher-high: nxt.high > curr.high (if require_hh=True)
    """
    if direction != "up":
        return False
    if not (curr.low <= prev.low and curr.low <= nxt.low):
        return False
    if not is_green(curr) or not is_red(prev):
        return False
    if not _is_hammer_shape(curr):
        return False
    return nxt.high > curr.high if require_hh else True


def is_str(
    prev: CandleLike,
    curr: CandleLike,
    nxt: CandleLike,
    direction: str,
    require_hh: bool = True,
) -> bool:
    """
    STR (Seller Trap Reversal) – UP structure:
      1) prev.low < curr.low  (swing low is on prev candle)
      2) curr is GREEN and prev is RED
      3) higher-high: nxt.high > curr.high (if require_hh=True)
    """
    if direction != "up":
        return False
    if not _is_hammer_shape(curr):
        return False
    if not (prev.low < curr.low):
        return False
    if not is_green(curr) or not is_red(prev):
        return False
    return nxt.high > curr.high if require_hh else True


def is_ster(
    prev: CandleLike,
    curr: CandleLike,
    nxt: CandleLike,
    direction: str,
    require_hh: bool = True,
) -> bool:
    """
    STER (Seller Exhaustion Reversal) – UP structure:
      1) curr is the low between adjacent candles
      2) curr is RED and lower wick > 2x body
      3) higher-high: nxt.high > curr.high (if require_hh=True)
    """
    if direction != "up":
        return False
    if not (curr.low <= prev.low and curr.low <= nxt.low):
        return False
    if not is_red(curr):
        return False
    b = body(curr)
    if b <= 0:
        return False
    if lower_wick(curr) <= 2.0 * b:
        return False
    return nxt.high > curr.high if require_hh else True


def _is_hammer_shape(candle: CandleLike) -> bool:
    """
    Internal helper so that pattern rules always use the same hammer condition
    that was previously defined in the engine.
    """
    return candle.low < min(candle.open, candle.close)

