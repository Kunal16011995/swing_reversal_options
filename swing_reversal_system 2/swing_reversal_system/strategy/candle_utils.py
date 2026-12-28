from __future__ import annotations

from datetime import timedelta
from typing import List, Protocol


class CandleLike(Protocol):
    """Minimal candle interface used across futures and options logic."""

    time: object  # datetime-like; kept loose to avoid import cycles
    open: float
    high: float
    low: float
    close: float


def is_green(c: CandleLike) -> bool:
    return c.close > c.open


def is_red(c: CandleLike) -> bool:
    return c.close < c.open


def body(c: CandleLike) -> float:
    return abs(c.close - c.open)


def lower_wick(c: CandleLike) -> float:
    return min(c.open, c.close) - c.low


def is_hammer(c: CandleLike) -> bool:
    """
    Hammer definition (kept identical to previous inline version):
    - Candle has a tail on the downside, i.e. the low is below both open and close.
    - No specific wick/body ratio required.
    """
    return c.low < min(c.open, c.close)


def infer_bar_interval(candles: List[CandleLike], default_minutes: int = 5) -> timedelta:
    """
    Infer bar interval from recent candles.
    Logic mirrors the previous _infer_option_bar_interval helper.
    """
    from datetime import timedelta as _td

    if len(candles) < 2:
        return _td(minutes=default_minutes)
    recent = candles[-20:] if len(candles) > 20 else candles
    deltas = []
    for a, b in zip(recent, recent[1:]):
        dt = getattr(b, "time", None) - getattr(a, "time", None)
        if dt is not None and hasattr(dt, "total_seconds") and dt.total_seconds() > 0:
            deltas.append(dt)
    if not deltas:
        return _td(minutes=default_minutes)
    return min(deltas)


def is_consecutive_triplet(
    prev: CandleLike,
    curr: CandleLike,
    nxt: CandleLike,
    interval: timedelta,
) -> bool:
    """True iff prev→curr and curr→nxt match the expected interval."""
    return (curr.time - prev.time) == interval and (nxt.time - curr.time) == interval

